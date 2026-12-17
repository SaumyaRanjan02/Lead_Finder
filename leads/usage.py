"""Protecting the Apify credit: the monthly limit and reusing saved results.

Each Search holds what it counts against the month:
  reserved_count - set aside while the search is still going
  result_count   - what Apify actually returned (duplicates included)
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Sum
from django.utils import timezone

from .models import Lead, Search

MONTH_ZONE = ZoneInfo('Asia/Kolkata')
HARD_MAX_PER_SEARCH = 50  # One search never asks for more, whatever the settings say.


class LimitReached(Exception):
    """No results are left for this month."""


def month_bounds():
    """Start of this calendar month and of the next one, in India time."""
    now = timezone.now().astimezone(MONTH_ZONE)
    start = datetime(now.year, now.month, 1, tzinfo=MONTH_ZONE)
    following = (start + timedelta(days=32)).replace(day=1)
    return start, following


def used_this_month(is_test):
    """Results used or reserved this month. Test and real searches are counted apart."""
    start, following = month_bounds()
    totals = Search.objects.filter(
        is_test=is_test, created_at__gte=start, created_at__lt=following
    ).aggregate(reserved=Sum('reserved_count'), results=Sum('result_count'))
    return (totals['reserved'] or 0) + (totals['results'] or 0)


def normalise(text):
    """Ignore capital letters and extra spaces when comparing searches."""
    return ' '.join(text.split()).casefold()


def _find_same(product, city, is_test):
    """A recent finished (or still going) search for the same product and city."""
    since = timezone.now() - timedelta(days=settings.CACHE_DAYS)
    wanted = (normalise(product), normalise(city))
    recent = Search.objects.filter(
        is_test=is_test,
        more_of__isnull=True,
        created_at__gte=since,
        status__in=[Search.Status.PENDING, Search.Status.RUNNING, Search.Status.DONE],
    ).order_by('-created_at')
    for search in recent:
        if (normalise(search.product), normalise(search.city)) == wanted:
            return search
    return None


@transaction.atomic
def reserve_search(product, city):
    """Return (search, is_new). A new search already has its results reserved.

    The whole check-and-reserve runs in one transaction that locks the database
    (see DATABASES in settings.py), so two quick clicks cannot both pass.
    """
    is_test = settings.TEST_MODE

    existing = _find_same(product, city, is_test)
    if existing:
        return existing, False

    amount = min(settings.RESULTS_PER_SEARCH, HARD_MAX_PER_SEARCH, _remaining(is_test))
    if amount <= 0:
        raise LimitReached

    return _create(product, city, is_test, amount), True


def _remaining(is_test):
    return settings.MONTHLY_LIMIT - used_this_month(is_test)


def _create(product, city, is_test, amount, more_of=None):
    return Search.objects.create(
        product=product, city=city, is_test=is_test, more_of=more_of,
        reserved_count=amount, requested_count=amount,
    )


def more_amount():
    """How many results "Next" asks for."""
    return min(settings.RESULTS_FOR_MORE, HARD_MAX_PER_SEARCH)


def current_more(search):
    """The bigger search already going or finished for this one, if any."""
    return search.more.filter(
        status__in=[Search.Status.PENDING, Search.Status.RUNNING, Search.Status.DONE]
    ).first()


def can_get_more(search):
    """True if asking Apify for a bigger number could turn up new leads."""
    asked = search.requested_count or settings.RESULTS_PER_SEARCH
    return (
        search.status == Search.Status.DONE
        and search.more_of_id is None
        and search.is_test == settings.TEST_MODE
        and asked < more_amount()
        and search.result_count >= asked  # fewer than asked means there are no more
        and current_more(search) is None
    )


@transaction.atomic
def reserve_more(search):
    """Return (bigger_search, is_new), with its results reserved.

    Apify cannot skip what was already fetched, so this asks for up to 50 and
    all of them count, including the ones we already have.
    """
    existing = current_more(search)
    if existing:
        return existing, False

    amount = min(more_amount(), _remaining(search.is_test))
    if amount <= search.result_count:
        raise LimitReached  # too little left to bring anything new
    return _create(search.product, search.city, search.is_test, amount, more_of=search), True


def leads_of(search):
    """A search's leads plus those fetched by "Next". The first ones come first."""
    links = Search.leads.through.objects
    family = links.filter(Q(search=search) | Q(search__more_of=search))
    return (
        Lead.objects.filter(pk__in=family.values('lead_id'))
        .annotate(is_first=Exists(links.filter(search=search, lead=OuterRef('pk'))))
        .order_by('-is_first', 'name', 'pk')
    )
