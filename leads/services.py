"""Talking to Apify (or faking it in TEST_MODE) and saving leads.

Flow:
  start_search(search)   -> starts the Apify run (or creates fake leads in TEST_MODE)
  refresh_search(search) -> checks the run; when finished, saves the leads
"""

import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from apify_client import ApifyClient
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import safety, usage
from .models import Lead, Search

logger = logging.getLogger(__name__)

ACTOR_ID = 'compass/google-maps-extractor'
MAX_CHARGE_USD = Decimal('0.30')  # Safety cap: Apify stops the run at this cost.

# Apify run statuses that mean "finished, but not successfully".
# ABORTING and TIMING-OUT are left out: the run is still adding results then.
FAILED_STATUSES = {'FAILED', 'ABORTED', 'TIMED-OUT'}

# A search still "pending" after this long was interrupted while starting.
STUCK_PENDING = timedelta(minutes=5)

FINISHED = {Search.Status.DONE, Search.Status.FAILED}


def _client(**options):
    return ApifyClient(settings.APIFY_TOKEN, **options)


def build_run_input(product, city, max_places):
    """The exact input sent to the Actor. No other options on purpose (extras cost money)."""
    # Last line of defence: never more than 50, and never 0 (which could mean "no limit").
    max_places = max(1, min(max_places, usage.HARD_MAX_PER_SEARCH))
    return {
        'searchStringsArray': [product],
        'locationQuery': f'{city}, India',
        'maxCrawledPlacesPerSearch': max_places,
        'language': 'en',
    }


def _fail(search, message, counted=0):
    """Mark a search failed. 'counted' is what still counts against the month."""
    search.status = Search.Status.FAILED
    search.error_message = message
    search.reserved_count = 0
    search.result_count = counted
    search.save(update_fields=['status', 'error_message', 'reserved_count', 'result_count'])


# ---------------------------------------------------------------- starting

def start_search(search):
    """Start a reserved search. In TEST_MODE it finishes immediately with fake data."""
    if settings.TEST_MODE:
        _run_fake_search(search)
        return

    if not settings.APIFY_TOKEN:
        _fail(search, 'APIFY_TOKEN is missing. Add it to your .env file and restart the app.')
        return

    try:
        # No automatic retries: retrying a "start" could start, and charge, twice.
        run = _client(max_retries=0).actor(ACTOR_ID).start(
            run_input=build_run_input(search.product, search.city, search.reserved_count),
            max_total_charge_usd=MAX_CHARGE_USD,
        )
    except Exception as exc:  # network error, bad token, no credit, ...
        logger.error('Could not start Apify run: %s', safety.log_line(exc))
        if safety.was_not_started(exc):
            _fail(search, safety.explain(exc))
        else:
            # Apify may have started the run, so keep counting it.
            _fail(search, safety.explain(exc) + ' The run may still have started: check '
                  'Runs in Apify before searching again.', search.reserved_count)
        return

    search.apify_run_id = run.id
    search.status = Search.Status.RUNNING
    search.save(update_fields=['apify_run_id', 'status'])


# ---------------------------------------------------------------- checking

def refresh_search(search):
    """Check a running search on Apify. Saves the leads once it has finished.

    Returns a warning to show if Apify could not be checked just now.
    """
    if search.status == Search.Status.PENDING:
        if timezone.now() - search.created_at > STUCK_PENDING:
            # Apify may have started it, so keep counting the reservation.
            _fail(search, 'This search was interrupted while starting.', search.reserved_count)
        return
    if search.status != Search.Status.RUNNING:
        return
    if settings.TEST_MODE != search.is_test:
        # Never call Apify for a test search, and never fake a real one.
        return
    if not settings.APIFY_TOKEN:
        return 'APIFY_TOKEN is missing. Add it to your .env file and restart the app.'

    try:
        run = _client().run(search.apify_run_id).get()
    except Exception as exc:
        # A temporary problem should not fail the search; try again next time.
        logger.warning('Could not check Apify run: %s', safety.log_line(exc))
        return safety.explain(exc)

    if run is None:
        # We cannot know what it cost, so keep counting the reservation.
        _fail(search, 'Apify could not find this run.', search.reserved_count)
        return

    if run.status == 'SUCCEEDED':
        error = ''
    elif run.status in FAILED_STATUSES:
        error = f'The Apify run ended with status {run.status}.'
        if run.status_message:
            error += f' Apify said: {run.status_message}'
    else:
        return  # READY / RUNNING: still working, nothing to do yet.

    # A failed run can still have returned (and charged for) some results.
    try:
        items = _client().dataset(run.default_dataset_id).list_items().items
    except Exception as exc:
        logger.warning('Could not read Apify results: %s', safety.log_line(exc))
        return safety.explain(exc)  # try again on the next check
    save_results(search, items, is_test=False, error=error)


# ---------------------------------------------------------------- saving

def _text(item, key):
    """A text value from Apify, or blank if missing. Never invented."""
    value = item.get(key)
    if value is None:
        return ''
    return str(value).strip()


def _rating(item):
    value = item.get('totalScore')
    if value in (None, ''):
        return None
    try:
        rating = Decimal(str(value)).quantize(Decimal('0.1'))
    except (InvalidOperation, ValueError):
        return None
    if rating < 0 or rating > 5:
        return None
    return rating


def map_item(item):
    """Turn one Apify result into Lead field values."""
    return {
        'name': _text(item, 'title'),
        'category': _text(item, 'categoryName'),
        'phone': _text(item, 'phone'),
        'website': safety.web_url(_text(item, 'website')),
        'address': _text(item, 'address'),
        'city': _text(item, 'city'),
        'rating': _rating(item),
        'maps_url': safety.web_url(_text(item, 'url')),
        'permanently_closed': item.get('permanentlyClosed') is True,
    }


@transaction.atomic
def save_results(search, items, is_test, error=''):
    """Create or update leads and link them to the search.

    If a place_id already exists, its details are updated but the status you
    chose (New / Contacted / ...) is kept. The reservation is replaced by the
    number of results returned, duplicates included, because Apify charges for
    them. Pass 'error' if the run failed after returning these results.
    """
    search = Search.objects.select_for_update().get(pk=search.pk)
    if search.status in FINISHED:
        return  # already saved by an earlier check

    leads = []
    for item in items:
        place_id = _text(item, 'placeId')
        if not place_id:
            continue  # cannot store a lead without its unique Google id
        values = map_item(item)
        values['is_test'] = is_test
        # update_or_create never touches 'status', so your chosen status is kept.
        lead, _ = Lead.objects.update_or_create(place_id=place_id, defaults=values)
        leads.append(lead)

    search.leads.add(*leads)
    search.reserved_count = 0
    search.result_count = len(items)
    search.status = Search.Status.FAILED if error else Search.Status.DONE
    search.error_message = error
    search.save(update_fields=['reserved_count', 'result_count', 'status', 'error_message'])


# ---------------------------------------------------------------- test mode

FAKE_NAMES = [
    'Sunrise', 'Lotus', 'Green Leaf', 'Royal', 'Metro', 'Star',
    'Silver Oak', 'Blue Lake', 'Golden', 'City Plus', 'Prime', 'Urban Nest',
]


def fake_items(product, city):
    """50 made-up businesses in the same shape Apify returns."""
    items = []
    for i in range(1, 51):
        prefix = FAKE_NAMES[(i - 1) % len(FAKE_NAMES)]
        branch = '' if i <= len(FAKE_NAMES) else f' {(i - 1) // len(FAKE_NAMES) + 1}'
        items.append({
            'placeId': f'TEST-{product}-{city}-{i}'.lower().replace(' ', '-'),
            'title': f'{prefix} {product.title()}{branch} (TEST)',
            'categoryName': product.title(),
            'phone': f'+91 90000 000{i:02d}',
            'website': f'https://example.com/test-{i}',
            'address': f'{i} Test Street, {city}',
            'city': city,
            'totalScore': round(3.5 + (i % 6) * 0.3, 1),
            'url': 'https://www.google.com/maps',
            'permanentlyClosed': i == 12,
        })
    return items


def _run_fake_search(search):
    items = fake_items(search.product, search.city)[:search.reserved_count]
    save_results(search, items, is_test=True)
