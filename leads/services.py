"""Talking to Apify (or faking it in TEST_MODE) and saving leads.

Flow:
  start_search(search)   -> starts the Apify run (or creates fake leads in TEST_MODE)
  refresh_search(search) -> checks the run; when finished, saves the leads
"""

import logging
from decimal import Decimal, InvalidOperation

from apify_client import ApifyClient
from django.conf import settings
from django.db import transaction

from .models import Lead, Search

logger = logging.getLogger(__name__)

ACTOR_ID = 'compass/google-maps-extractor'
MAX_PLACES = 50
MAX_CHARGE_USD = Decimal('0.30')  # Safety cap: Apify stops the run at this cost.

# Apify run statuses that mean "finished, but not successfully".
FAILED_STATUSES = {'FAILED', 'ABORTED', 'TIMED-OUT', 'ABORTING', 'TIMING-OUT'}


def _client():
    return ApifyClient(settings.APIFY_TOKEN)


def build_run_input(product, city):
    """The exact input sent to the Actor. No other options on purpose (extras cost money)."""
    return {
        'searchStringsArray': [product],
        'locationQuery': f'{city}, India',
        'maxCrawledPlacesPerSearch': MAX_PLACES,
        'language': 'en',
    }


def _fail(search, message):
    search.status = Search.Status.FAILED
    search.error_message = message
    search.save(update_fields=['status', 'error_message'])


# ---------------------------------------------------------------- starting

def start_search(search):
    """Start a search. In TEST_MODE it finishes immediately with fake data."""
    if settings.TEST_MODE:
        _run_fake_search(search)
        return

    if not settings.APIFY_TOKEN:
        _fail(search, 'APIFY_TOKEN is missing. Add it to your .env file and restart the app.')
        return

    try:
        run = _client().actor(ACTOR_ID).start(
            run_input=build_run_input(search.product, search.city),
            max_total_charge_usd=MAX_CHARGE_USD,
        )
    except Exception as exc:  # network error, bad token, no credit, ...
        logger.exception('Could not start Apify run')
        _fail(search, f'Could not start the Apify search: {exc}')
        return

    search.apify_run_id = run.id
    search.status = Search.Status.RUNNING
    search.save(update_fields=['apify_run_id', 'status'])


# ---------------------------------------------------------------- checking

def refresh_search(search):
    """Check a running search on Apify. Saves the leads once it has finished."""
    if search.status != Search.Status.RUNNING:
        return
    if settings.TEST_MODE != search.is_test:
        # Never call Apify for a test search, and never fake a real one.
        return

    try:
        run = _client().run(search.apify_run_id).get()
    except Exception as exc:
        # A temporary network hiccup should not fail the search; try again next time.
        logger.warning('Could not check Apify run %s: %s', search.apify_run_id, exc)
        return

    if run is None:
        _fail(search, 'Apify could not find this run.')
        return

    if run.status == 'SUCCEEDED':
        try:
            items = _client().dataset(run.default_dataset_id).list_items().items
        except Exception as exc:
            logger.warning('Could not read Apify results: %s', exc)
            return  # try again on the next check
        save_results(search, items, is_test=False)
    elif run.status in FAILED_STATUSES:
        _fail(search, f'The Apify run ended with status {run.status}.')
    # READY / RUNNING: still working, nothing to do yet.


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
        'website': _text(item, 'website'),
        'address': _text(item, 'address'),
        'city': _text(item, 'city'),
        'rating': _rating(item),
        'maps_url': _text(item, 'url'),
        'permanently_closed': item.get('permanentlyClosed') is True,
    }


@transaction.atomic
def save_results(search, items, is_test):
    """Create or update leads and link them to the search.

    If a place_id already exists, its details are updated but the status you
    chose (New / Contacted / ...) is kept.
    """
    search = Search.objects.select_for_update().get(pk=search.pk)
    if search.status == Search.Status.DONE:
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
    search.result_count = len(leads)
    search.status = Search.Status.DONE
    search.error_message = ''
    search.save(update_fields=['result_count', 'status', 'error_message'])


# ---------------------------------------------------------------- test mode

FAKE_NAMES = [
    'Sunrise', 'Lotus', 'Green Leaf', 'Royal', 'Metro', 'Star',
    'Silver Oak', 'Blue Lake', 'Golden', 'City Plus', 'Prime', 'Urban Nest',
]


def fake_items(product, city):
    """12 made-up businesses in the same shape Apify returns."""
    items = []
    for i, prefix in enumerate(FAKE_NAMES, start=1):
        items.append({
            'placeId': f'TEST-{product}-{city}-{i}'.lower().replace(' ', '-'),
            'title': f'{prefix} {product.title()} (TEST)',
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
    save_results(search, fake_items(search.product, search.city), is_test=True)
