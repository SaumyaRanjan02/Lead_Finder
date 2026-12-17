from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from . import services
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
        self.assertEqual(search.result_count, 2)  # the item without placeId is skipped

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
