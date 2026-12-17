from django.conf import settings

from . import usage


def test_mode(request):
    """Makes {{ test_mode }} available on every page (for the yellow banner)."""
    return {'test_mode': settings.TEST_MODE}


def monthly_usage(request):
    """"Used X of 800 this month", shown at the top of every page."""
    if not request.user.is_authenticated:
        return {}
    return {
        'used_this_month': usage.used_this_month(settings.TEST_MODE),
        'monthly_limit': settings.MONTHLY_LIMIT,
    }
