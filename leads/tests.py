import csv
import io
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from . import services, usage
from .models import Lead, Search


class LoginRequiredTests(TestCase):
    def test_home_redirects_to_login_when_logged_out(self):
        response = self.client.get('/')
        self.assertRedirects(response, '/login/?next=/')

    def test_login_page_is_public(self):
        self.assertEqual(self.client.get('/login/').status_code, 200)

    def test_home_works_when_logged_in(self):
        User.objects.create_user('tester', password='pass12345!')
        self.client.login(username='tester', password='pass12345!')
        self.assertEqual(self.client.get('/').status_code, 200)

    def test_logout_logs_user_out(self):
        User.objects.create_user('tester', password='pass12345!')
        self.client.login(username='tester', password='pass12345!')
        self.client.post('/logout/')
        self.assertEqual(self.client.get('/').status_code, 302)

    def test_status_endpoint_requires_login(self):
        search = Search.objects.create(product='x', city='y')
        response = self.client.get(f'/search/{search.pk}/status/')
        self.assertEqual(response.status_code, 302)


class ModelTests(TestCase):
    def test_lead_can_belong_to_several_searches(self):
        lead = Lead.objects.create(place_id='abc', name='Cafe One')
        s1 = Search.objects.create(product='cafe', city='Berlin')
        s2 = Search.objects.create(product='coffee', city='Berlin')
        s1.leads.add(lead)
        s2.leads.add(lead)
        self.assertEqual(lead.searches.count(), 2)
        self.assertEqual(lead.status, 'new')
        self.assertEqual(s1.status, 'pending')


class LoggedInTestCase(TestCase):
    def setUp(self):
        User.objects.create_user('tester', password='pass12345!')
        self.client.login(username='tester', password='pass12345!')


@override_settings(TEST_MODE=True)
class TestModeTests(LoggedInTestCase):
    @mock.patch('leads.services.ApifyClient')
    def test_search_creates_12_fake_leads_without_calling_apify(self, apify):
        response = self.client.post('/', {'product': 'dentist', 'city': 'Pune'})
        search = Search.objects.get()
        self.assertRedirects(response, f'/search/{search.pk}/', target_status_code=302)
        apify.assert_not_called()
        self.assertEqual(search.status, 'done')
        self.assertTrue(search.is_test)
        self.assertEqual(search.result_count, 12)
        self.assertEqual(search.leads.filter(is_test=True).count(), 12)

    def test_results_page_shows_banner(self):
        self.client.post('/', {'product': 'dentist', 'city': 'Pune'})
        search = Search.objects.get()
        response = self.client.get(f'/search/{search.pk}/results/')
        self.assertContains(response, 'TEST MODE')
        self.assertContains(response, 'Sunrise Dentist (TEST)')

    def test_both_fields_required(self):
        response = self.client.post('/', {'product': '', 'city': ''})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Search.objects.count(), 0)


def apify_item(**overrides):
    item = {
        'placeId': 'ChIJ_real_1', 'title': 'Smile Dental', 'categoryName': 'Dentist',
        'phone': '+91 98765 43210', 'website': 'https://smile.example',
        'address': 'MG Road, Pune', 'city': 'Pune', 'totalScore': 4.6,
        'url': 'https://maps.google.com/?cid=1', 'permanentlyClosed': False,
    }
    item.update(overrides)
    return item


def fake_apify(run_status='SUCCEEDED', items=()):
    client = mock.MagicMock()
    client.actor.return_value.start.return_value = SimpleNamespace(
        id='RUN1', status='READY', default_dataset_id='DS1')
    client.run.return_value.get.return_value = SimpleNamespace(
        id='RUN1', status=run_status, default_dataset_id='DS1')
    client.dataset.return_value.list_items.return_value = SimpleNamespace(items=list(items))
    return client


@override_settings(TEST_MODE=False, APIFY_TOKEN='dummy-token')
class RealModeTests(LoggedInTestCase):
    def start(self, client):
        with mock.patch('leads.services.ApifyClient', return_value=client):
            self.client.post('/', {'product': 'dentist', 'city': 'Pune'})
        return Search.objects.get()

    def poll(self, search, client):
        with mock.patch('leads.services.ApifyClient', return_value=client):
            return self.client.get(f'/search/{search.pk}/status/').json()

    def test_start_sends_exact_input_and_cost_cap(self):
        client = fake_apify()
        search = self.start(client)
        client.actor.assert_called_once_with('compass/google-maps-extractor')
        client.actor.return_value.start.assert_called_once_with(
            run_input={
                'searchStringsArray': ['dentist'],
                'locationQuery': 'Pune, India',
                'maxCrawledPlacesPerSearch': 50,
                'language': 'en',
            },
            max_total_charge_usd=Decimal('0.30'),
        )
        self.assertEqual(search.status, 'running')
        self.assertEqual(search.apify_run_id, 'RUN1')
        self.assertFalse(search.is_test)

    def test_still_running(self):
        client = fake_apify(run_status='RUNNING')
        search = self.start(client)
        self.assertEqual(self.poll(search, client)['status'], 'running')

    def test_finished_saves_mapped_leads(self):
        missing = apify_item(placeId='ChIJ_2', title='No Phone Clinic', totalScore=None)
        del missing['phone']
        del missing['website']
        client = fake_apify(items=[apify_item(), missing, apify_item(placeId=None)])
        search = self.start(client)
        data = self.poll(search, client)
        self.assertEqual(data['status'], 'done')

        lead = Lead.objects.get(place_id='ChIJ_real_1')
        self.assertEqual(lead.name, 'Smile Dental')
        self.assertEqual(lead.category, 'Dentist')
        self.assertEqual(lead.rating, Decimal('4.6'))
        self.assertEqual(lead.maps_url, 'https://maps.google.com/?cid=1')
        self.assertFalse(lead.is_test)

        blank = Lead.objects.get(place_id='ChIJ_2')
        self.assertEqual(blank.phone, '')
        self.assertEqual(blank.website, '')
        self.assertIsNone(blank.rating)

        search.refresh_from_db()
        self.assertEqual(search.leads.count(), 2)  # the item without placeId is not saved
        self.assertEqual(search.result_count, 3)  # but Apify still charged for it

    def test_existing_lead_is_updated_but_keeps_status(self):
        Lead.objects.create(place_id='ChIJ_real_1', name='Old name', status='contacted', is_test=False)
        client = fake_apify(items=[apify_item()])
        search = self.start(client)
        self.poll(search, client)
        lead = Lead.objects.get(place_id='ChIJ_real_1')
        self.assertEqual(lead.name, 'Smile Dental')
        self.assertEqual(lead.status, 'contacted')
        self.assertEqual(lead.searches.count(), 1)

    def test_failed_run(self):
        client = fake_apify(run_status='FAILED')
        search = self.start(client)
        data = self.poll(search, client)
        self.assertEqual(data['status'], 'failed')
        self.assertIn('FAILED', data['error'])

    def test_missing_token_fails_clearly(self):
        with self.settings(APIFY_TOKEN=''):
            with mock.patch('leads.services.ApifyClient') as apify:
                self.client.post('/', {'product': 'dentist', 'city': 'Pune'})
                apify.assert_not_called()
        search = Search.objects.get()
        self.assertEqual(search.status, 'failed')
        self.assertIn('APIFY_TOKEN', search.error_message)

    def test_test_leads_are_hidden(self):
        test_search = Search.objects.create(product='x', city='y', is_test=True, status='done')
        test_lead = Lead.objects.create(place_id='TEST-1', name='Fake Biz', is_test=True)
        test_search.leads.add(test_lead)
        self.assertEqual(self.client.get(f'/search/{test_search.pk}/results/').status_code, 404)
        self.assertNotContains(self.client.get('/'), 'TEST MODE')

        real_search = Search.objects.create(product='a', city='b', is_test=False, status='done')
        real_search.leads.add(test_lead)
        self.assertNotContains(self.client.get(f'/search/{real_search.pk}/results/'), 'Fake Biz')


def add_usage(results=0, reserved=0, is_test=False, **fields):
    """An earlier search that already counts against the month."""
    fields.setdefault('status', 'done')
    return Search.objects.create(
        product=fields.pop('product', 'old'), city=fields.pop('city', 'town'),
        result_count=results, reserved_count=reserved, is_test=is_test, **fields)


@override_settings(TEST_MODE=False, APIFY_TOKEN='dummy-token')
class MonthlyLimitTests(LoggedInTestCase):
    def search(self, client, product='dentist', city='Pune'):
        with mock.patch('leads.services.ApifyClient', return_value=client):
            return self.client.post('/', {'product': product, 'city': city}, follow=True)

    def poll(self, search, client):
        with mock.patch('leads.services.ApifyClient', return_value=client):
            return self.client.get(f'/search/{search.pk}/status/').json()

    def asked_for(self, client):
        call = client.actor.return_value.start.call_args
        return call.kwargs['run_input']['maxCrawledPlacesPerSearch']

    def test_reserves_50_then_counts_what_came_back_including_duplicates(self):
        client = fake_apify(items=[apify_item(), apify_item(), apify_item(placeId=None)])
        self.search(client)
        search = Search.objects.get()
        self.assertEqual((search.reserved_count, search.result_count), (50, 0))
        self.assertEqual(usage.used_this_month(False), 50)

        self.poll(search, client)
        search.refresh_from_db()
        self.assertEqual((search.reserved_count, search.result_count), (0, 3))
        self.assertEqual(usage.used_this_month(False), 3)
        self.assertEqual(search.leads.count(), 1)
        home = self.client.get('/')
        self.assertContains(home, 'Used 3 of 800 this month')
        self.assertEqual(home.context['recent_searches'][0].lead_count, 1)

    def test_only_requests_what_remains(self):
        add_usage(results=780)
        client = fake_apify()
        response = self.search(client)
        self.assertEqual(self.asked_for(client), 20)
        self.assertContains(response, 'Only 20 results were left')
        self.assertEqual(usage.used_this_month(False), 800)

    def test_blocks_at_the_limit_and_says_when_it_resets(self):
        add_usage(results=750)
        add_usage(reserved=50, status='running', product='other')
        client = fake_apify()
        response = self.search(client)
        client.actor.assert_not_called()
        resets = usage.month_bounds()[1]
        self.assertContains(response, f'resets on {resets.day} {resets:%B %Y}')
        self.assertEqual(Search.objects.count(), 2)

    @override_settings(RESULTS_PER_SEARCH=500)
    def test_one_search_never_asks_for_more_than_50(self):
        client = fake_apify()
        self.search(client)
        self.assertEqual(self.asked_for(client), 50)

    def test_month_is_counted_in_india_time(self):
        # 31 Dec 20:00 UTC is already 1 January in India.
        now = datetime(2026, 12, 31, 20, 0, tzinfo=dt_timezone.utc)
        old = add_usage(results=40)
        new = add_usage(results=7)
        Search.objects.filter(pk=old.pk).update(created_at=now - timedelta(hours=2))  # 31 Dec in India
        Search.objects.filter(pk=new.pk).update(created_at=now - timedelta(hours=1))  # 1 Jan in India
        with mock.patch('django.utils.timezone.now', return_value=now):
            self.assertEqual(usage.used_this_month(False), 7)
            self.assertEqual(usage.month_bounds()[1].strftime('%d %B %Y'), '01 February 2027')

    def test_test_searches_are_not_in_the_real_count(self):
        add_usage(results=800, is_test=True)
        client = fake_apify()
        self.search(client)
        self.assertEqual(self.asked_for(client), 50)
        self.assertEqual(usage.used_this_month(True), 800)

    def test_failed_run_counts_and_keeps_returned_results(self):
        client = fake_apify(run_status='FAILED', items=[apify_item()])
        self.search(client)
        search = Search.objects.get()
        self.assertEqual(self.poll(search, client)['status'], 'failed')
        self.assertEqual(usage.used_this_month(False), 1)
        self.assertContains(self.client.get(f'/search/{search.pk}/results/'), 'Smile Dental')

    def test_run_that_is_still_stopping_keeps_its_reservation(self):
        client = fake_apify(run_status='ABORTING')
        self.search(client)
        self.assertEqual(self.poll(Search.objects.get(), client)['status'], 'running')
        self.assertEqual(usage.used_this_month(False), 50)

    def test_run_that_cannot_start_releases_the_reservation(self):
        client = fake_apify()
        client.actor.return_value.start.side_effect = RuntimeError('no network')
        with self.assertLogs('leads.services', 'ERROR'):
            self.search(client)
        self.assertEqual(Search.objects.get().status, 'failed')
        self.assertEqual(usage.used_this_month(False), 0)

    def test_interrupted_start_is_failed_but_still_counted(self):
        search = add_usage(reserved=50, status='pending')
        Search.objects.filter(pk=search.pk).update(created_at=timezone.now() - timedelta(minutes=6))
        self.assertEqual(self.poll(search, fake_apify())['status'], 'failed')
        search.refresh_from_db()
        self.assertEqual((search.reserved_count, search.result_count), (0, 50))


@override_settings(TEST_MODE=False, APIFY_TOKEN='dummy-token')
class RepeatSearchTests(LoggedInTestCase):
    def search(self, product='Peanut Butter', city='Ahmedabad'):
        self.apify = fake_apify()
        with mock.patch('leads.services.ApifyClient', return_value=self.apify):
            return self.client.post('/', {'product': product, 'city': city}, follow=True)

    def earlier(self, **fields):
        return add_usage(product='Peanut Butter', city='Ahmedabad', **fields)

    def test_reuses_saved_results_ignoring_case_and_spaces(self):
        saved = self.earlier(results=800)  # works even with no results left
        response = self.search('  peanut    BUTTER ', 'ahmedabad ')
        self.assertContains(response, 'Saved results, no credit used')
        self.assertEqual(response.redirect_chain[-1][0], f'/search/{saved.pk}/results/')
        self.apify.actor.assert_not_called()
        self.assertEqual(Search.objects.count(), 1)

    def test_searches_again_after_30_days(self):
        saved = self.earlier(results=5)
        Search.objects.filter(pk=saved.pk).update(created_at=timezone.now() - timedelta(days=31))
        self.search()
        self.apify.actor.assert_called_once()

    def test_failed_and_test_searches_are_not_reused(self):
        self.earlier(status='failed')
        self.earlier(is_test=True)
        self.search()
        self.apify.actor.assert_called_once()

    def test_second_click_does_not_start_a_second_run(self):
        running = self.earlier(reserved=50, status='running')
        response = self.search()
        self.apify.actor.assert_not_called()
        self.assertContains(response, 'already running')
        self.assertEqual(response.redirect_chain[-1][0], f'/search/{running.pk}/')

    def test_real_search_is_paused_in_test_mode(self):
        running = self.earlier(reserved=50, status='running')
        with self.settings(TEST_MODE=True):
            self.assertContains(self.client.get(f'/search/{running.pk}/'), 'Paused.')


@override_settings(TEST_MODE=False)
class LeadTableTests(LoggedInTestCase):
    def setUp(self):
        super().setUp()
        self.search = add_usage(results=3, product='dentist', city='Pune')
        self.url = f'/search/{self.search.pk}/results/'
        self.alpha = self.add('Alpha', phone='+91 98765 43210', city='Pune')
        self.beta = self.add('Beta', website='https://beta.example', city='Mumbai',
                             status='contacted', permanently_closed=True)
        self.gamma = self.add('=cmd()', address='-1 Road', category='@x', city='Pune')

    def add(self, name, **fields):
        lead = Lead.objects.create(place_id=name, name=name, is_test=False, **fields)
        self.search.leads.add(lead)
        return lead

    def names(self, query):
        return [lead.name for lead in self.client.get(self.url + query).context['page']]

    def export(self, query=''):
        response = self.client.get(f'/search/{self.search.pk}/export/{query}')
        text = response.content.decode('utf-8')
        self.assertTrue(text.startswith('﻿'))
        return response, list(csv.DictReader(io.StringIO(text[1:], newline='')))

    def test_each_filter(self):
        self.assertEqual(self.names('?city=Mumbai'), ['Beta'])
        self.assertEqual(self.names('?status=contacted'), ['Beta'])
        self.assertEqual(self.names('?has_phone=on'), ['Alpha'])
        self.assertEqual(self.names('?has_website=on'), ['Beta'])
        self.assertEqual(self.names('?q=alph'), ['Alpha'])
        self.assertEqual(self.names('?q=beta.example&city=Pune'), [])
        self.assertContains(self.client.get(self.url), 'class="closed">Closed<')

    def test_25_per_page_and_filters_stay_on_the_next_page(self):
        for i in range(27):
            self.add(f'Clinic {i:02d}', city='Delhi')
        response = self.client.get(self.url + '?city=Delhi')
        self.assertEqual(len(response.context['page']), 25)
        self.assertContains(response, '?city=Delhi&amp;page=2')
        self.assertEqual(len(self.names('?city=Delhi&page=2')), 2)
        self.assertEqual(len(self.export('?city=Delhi&page=2')[1]), 27)

    def test_export_has_only_filtered_leads(self):
        response, rows = self.export('?status=contacted')
        self.assertIn('attachment; filename="leads-dentist-pune.csv"', response['Content-Disposition'])
        self.assertEqual([r['Name'] for r in rows], ['Beta'])
        self.assertEqual((rows[0]['Status'], rows[0]['Closed']), ('Contacted', 'Yes'))

    def test_export_neutralises_formulas_and_keeps_phones_and_indian_text(self):
        self.add('ଓଡ଼ିଶା क्लिनिक')
        rows = {r['Name']: r for r in self.export()[1]}
        risky = rows['\t=cmd()']
        self.assertEqual((risky['Address'], risky['Category']), ('\t-1 Road', '\t@x'))
        self.assertEqual(rows['Alpha']['Phone'], '\t+91 98765 43210')
        self.assertIn('ଓଡ଼ିଶା क्लिनिक', rows)

    def test_status_change_is_saved(self):
        response = self.client.post(f'/lead/{self.alpha.pk}/status/', {'status': 'interested'},
                                    headers={'X-Requested-With': 'fetch'})
        self.assertEqual(response.json(), {'status': 'interested'})
        self.alpha.refresh_from_db()
        self.assertEqual(self.alpha.status, 'interested')

    def test_status_without_javascript_never_redirects_off_site(self):
        url = f'/lead/{self.alpha.pk}/status/'
        response = self.client.post(url, {'status': 'new', 'next': self.url + '?page=1'})
        self.assertEqual(response['Location'], self.url + '?page=1')
        response = self.client.post(url, {'status': 'new', 'next': 'https://evil.example/'})
        self.assertEqual(response['Location'], '/')

    def test_status_rejects_bad_requests(self):
        url = f'/lead/{self.alpha.pk}/status/'
        self.assertEqual(self.client.post(url, {'status': 'nonsense'}).status_code, 400)
        self.assertEqual(self.client.get(url).status_code, 405)
        strict = Client(enforce_csrf_checks=True)
        strict.login(username='tester', password='pass12345!')
        self.assertEqual(strict.post(url, {'status': 'new'}).status_code, 403)
        fake = Lead.objects.create(place_id='TEST-x', name='Fake', is_test=True)
        self.assertEqual(self.client.post(f'/lead/{fake.pk}/status/', {'status': 'new'}).status_code, 404)

    def test_table_pages_require_login(self):
        self.client.logout()
        for path in [self.url, f'/search/{self.search.pk}/export/']:
            self.assertEqual(self.client.get(path).status_code, 302)
        response = self.client.post(f'/lead/{self.alpha.pk}/status/', {'status': 'interested'})
        self.assertEqual(response.status_code, 302)
        self.alpha.refresh_from_db()
        self.assertEqual(self.alpha.status, 'new')
