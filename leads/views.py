from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST

from . import services, table, usage
from .forms import SearchForm
from .models import Lead, Search


def visible_searches():
    """Searches you are allowed to see: test ones only while TEST_MODE is on."""
    searches = Search.objects.all()
    if not settings.TEST_MODE:
        searches = searches.filter(is_test=False)
    return searches


def visible_leads(leads):
    """Test leads are never shown once TEST_MODE is off."""
    if not settings.TEST_MODE:
        leads = leads.filter(is_test=False)
    return leads


def has_results(search):
    """Finished, or failed after some leads had already come back."""
    if search.status == Search.Status.FAILED:
        return search.leads.exists()
    return search.status == Search.Status.DONE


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

    recent = list(visible_searches().filter(more_of__isnull=True).order_by('-created_at')[:10])
    for search in recent:
        search.lead_count = visible_leads(usage.leads_of(search)).count()
    return render(request, 'leads/search.html', {
        'form': form,
        'recent_searches': recent,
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


def results_url(search):
    """Where to go once a search has finished.

    A "Next" search adds to the first one, so go there, to the first new lead.
    """
    if search.more_of_id is None:
        return reverse('search_results', args=[search.pk])
    first = visible_leads(usage.leads_of(search.more_of)).filter(is_first=True).count()
    url = reverse('search_results', args=[search.more_of_id])
    return f'{url}?page={first // table.PER_PAGE + 1}'


@require_POST
def get_more(request, pk):
    """The "Next" button on the last page: fetch up to 50, only when asked."""
    search = get_object_or_404(visible_searches(), pk=pk, more_of__isnull=True)
    bigger = usage.current_more(search)
    if bigger is None:
        if not usage.can_get_more(search):
            return redirect('search_results', pk=search.pk)
        try:
            bigger, is_new = usage.reserve_more(search)
        except usage.LimitReached:
            resets = usage.month_bounds()[1]
            messages.error(request, (
                'Not enough of this month\'s limit is left to find new leads. '
                f'It resets on {resets.day} {resets:%B %Y}.'
            ))
            return redirect('search_results', pk=search.pk)
        if is_new:
            services.start_search(bigger)
    return redirect('search_progress', pk=bigger.pk)


def search_progress(request, pk):
    """Shows 'Searching...' and checks the status every 5 seconds."""
    search = get_object_or_404(visible_searches(), pk=pk)
    if search.status == Search.Status.DONE:
        return redirect(results_url(search))
    paused = (search.status != Search.Status.FAILED
              and search.is_test != settings.TEST_MODE)
    return render(request, 'leads/progress.html', {'search': search, 'paused': paused})


@require_GET
def search_status(request, pk):
    """Small JSON answer for the 'Searching...' page."""
    search = get_object_or_404(visible_searches(), pk=pk)
    warning = services.refresh_search(search)
    search.refresh_from_db()
    return JsonResponse({
        'status': search.status,
        'error': search.error_message,
        'warning': warning or '',
        'results_url': results_url(search),
    })


def search_results(request, pk):
    """The leads found by one search, with filters and pages."""
    search = get_object_or_404(visible_searches(), pk=pk)
    if search.more_of_id:
        return redirect('search_results', pk=search.more_of_id)
    if not has_results(search):
        return redirect('search_progress', pk=search.pk)

    all_leads = visible_leads(usage.leads_of(search))
    filters = table.read_filters(request.GET)
    leads = table.apply_filters(all_leads, filters)
    bigger = usage.current_more(search)
    more_cost = usage.more_amount() * settings.PRICE_PER_RESULT_USD

    return render(request, 'leads/results.html', {
        'search': search,
        'page': Paginator(leads, table.PER_PAGE).get_page(request.GET.get('page')),
        'total': all_leads.count(),
        'can_get_more': usage.can_get_more(search),
        'more_running': bigger if bigger and bigger.status != Search.Status.DONE else None,
        'more_amount': usage.more_amount(),
        'more_cost': f'{more_cost:.2f}',
        'filters': filters,
        'filtering': any(filters.values()),
        'cities': all_leads.exclude(city='').values_list('city', flat=True)
                           .order_by('city').distinct(),
        'statuses': Lead.Status.choices,
    })


@require_GET
def export_csv(request, pk):
    """Download the filtered leads (all pages) as a CSV file."""
    search = get_object_or_404(visible_searches(), pk=pk)
    filters = table.read_filters(request.GET)
    leads = table.apply_filters(visible_leads(usage.leads_of(search)), filters)

    name = slugify(f'{search.product} {search.city}') or f'search-{search.pk}'
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="leads-{name}.csv"'
    table.write_csv(response, leads)
    return response


@require_POST
def set_lead_status(request, pk):
    """Save the status picked in the table's dropdown."""
    lead = get_object_or_404(visible_leads(Lead.objects.all()), pk=pk)
    status = request.POST.get('status')
    if status not in Lead.Status.values:
        return HttpResponseBadRequest('Unknown status.')
    lead.status = status
    lead.save(update_fields=['status'])

    if request.headers.get('X-Requested-With') == 'fetch':
        return JsonResponse({'status': lead.status})
    # Without JavaScript the page reloads, so go back where we came from.
    back = request.POST.get('next', '')
    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}):
        back = reverse('home')
    return redirect(back)
