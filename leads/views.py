from django.conf import settings
from django.contrib import messages
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from . import services, usage
from .forms import SearchForm
from .models import Search


def visible_searches():
    """Searches you are allowed to see: test ones only while TEST_MODE is on."""
    searches = Search.objects.all()
    if not settings.TEST_MODE:
        searches = searches.filter(is_test=False)
    return searches


def home(request):
    """The search page."""
    if request.method == 'POST':
        form = SearchForm(request.POST)
        if form.is_valid():
            try:
                search, is_new = usage.reserve_search(
                    form.cleaned_data['product'], form.cleaned_data['city']
                )
            except usage.LimitReached:
                resets = usage.month_bounds()[1]
                form.add_error(None, (
                    f'You have used all {settings.MONTHLY_LIMIT} results for this month. '
                    f'The limit resets on {resets.day} {resets:%B %Y}.'
                ))
            else:
                return _after_reserving(request, search, is_new)
    else:
        form = SearchForm()

    recent = visible_searches().annotate(lead_count=Count('leads')).order_by('-created_at')
    return render(request, 'leads/search.html', {
        'form': form,
        'recent_searches': recent[:10],
    })


def _after_reserving(request, search, is_new):
    """Start a new search, or show the matching one we already have."""
    if is_new:
        asked_for = search.reserved_count
        if asked_for < min(settings.RESULTS_PER_SEARCH, usage.HARD_MAX_PER_SEARCH):
            messages.info(request, f'Only {asked_for} results were left this month, '
                                   f'so this search asked for {asked_for}.')
        services.start_search(search)
    elif search.status == Search.Status.DONE:
        messages.success(request, 'Saved results, no credit used')
        return redirect('search_results', pk=search.pk)
    else:
        messages.info(request, 'This search is already running, so no new one was started.')
    return redirect('search_progress', pk=search.pk)


def search_progress(request, pk):
    """Shows 'Searching...' and checks the status every 5 seconds."""
    search = get_object_or_404(visible_searches(), pk=pk)
    if search.status == Search.Status.DONE:
        return redirect('search_results', pk=search.pk)
    paused = (search.status != Search.Status.FAILED
              and search.is_test != settings.TEST_MODE)
    return render(request, 'leads/progress.html', {'search': search, 'paused': paused})


@require_GET
def search_status(request, pk):
    """Small JSON answer for the 'Searching...' page."""
    search = get_object_or_404(visible_searches(), pk=pk)
    services.refresh_search(search)
    search.refresh_from_db()
    return JsonResponse({
        'status': search.status,
        'error': search.error_message,
        'results_url': reverse('search_results', args=[search.pk]),
    })


def search_results(request, pk):
    """The leads found by one search."""
    search = get_object_or_404(visible_searches(), pk=pk)
    partial = search.status == Search.Status.FAILED and search.leads.exists()
    if search.status != Search.Status.DONE and not partial:
        return redirect('search_progress', pk=search.pk)

    leads = search.leads.all().order_by('name')
    if not settings.TEST_MODE:
        leads = leads.filter(is_test=False)

    return render(request, 'leads/results.html', {'search': search, 'leads': leads})
