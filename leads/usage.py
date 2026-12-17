"""Protecting the Apify credit: the monthly limit and reusing saved results.

Each Search holds what it counts against the month:
  reserved_count - set aside while the search is still going
  result_count   - what Apify actually returned (duplicates included)
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import Search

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

    remaining = settings.MONTHLY_LIMIT - used_this_month(is_test)
    amount = min(settings.RESULTS_PER_SEARCH, HARD_MAX_PER_SEARCH, remaining)
    if amount <= 0:
        raise LimitReached

    search = Search.objects.create(
        product=product, city=city, is_test=is_test, reserved_count=amount
    )
    return search, True
