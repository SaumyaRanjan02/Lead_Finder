from django.conf import settings


def test_mode(request):
    """Makes {{ test_mode }} available on every page (for the yellow banner)."""
    return {'test_mode': settings.TEST_MODE}
