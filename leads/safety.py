"""Keeping outside data from doing harm, and explaining Apify errors simply."""

from urllib.parse import urlsplit

import impit
from apify_client.errors import ApifyApiError

# The request never reached Apify, so nothing can have been started or charged.
NEVER_SENT = (impit.ConnectError, impit.ConnectTimeout)


def web_url(url):
    """The address if it is a normal http or https link, otherwise blank.

    Blocks things like 'javascript:...', which would run code when clicked.
    """
    url = (url or '').strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return ''
    if parts.scheme.lower() in ('http', 'https') and parts.netloc:
        return url
    return ''


def explain(exc):
    """A clear message for the screen. Never includes the raw error or the token."""
    if isinstance(exc, ApifyApiError):
        status = exc.status_code
        details = f'{exc.type} {exc.message}'.lower()
        if status == 401:
            return 'Apify rejected your token. Check APIFY_TOKEN in .env, then restart the app.'
        if status == 402 or 'usage' in details or 'credit' in details:
            return 'Your Apify credit or monthly usage limit is used up. Check Billing in Apify.'
        if status == 403:
            return 'Apify refused the request. Check your token permissions and your Apify credit.'
        if status == 429:
            return 'Apify is getting too many requests. Wait a minute and try again.'
        return f'Apify returned an error (HTTP {status}). Try again later.'
    if isinstance(exc, impit.HTTPError):
        return 'Could not reach Apify. Check your internet connection.'
    return 'Something unexpected went wrong while talking to Apify.'


def was_not_started(exc):
    """True only when we are sure Apify did not start a run."""
    if isinstance(exc, ApifyApiError):
        return 400 <= exc.status_code < 500
    return isinstance(exc, NEVER_SENT)


def log_line(exc):
    """What is safe to write to the log: the kind of error, not its contents."""
    status = getattr(exc, 'status_code', None)
    return f'{type(exc).__name__} (HTTP {status})' if status else type(exc).__name__
