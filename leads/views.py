from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from . import services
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
            search = Search.objects.create(
                product=form.cleaned_data['product'],
                city=form.cleaned_data['city'],
                is_test=settings.TEST_MODE,
            )
            services.start_search(search)
            return redirect('search_progress', pk=search.pk)
    else:
        form = SearchForm()

    return render(request, 'leads/search.html', {
        'form': form,
        'recent_searches': visible_searches()[:10],
    })


def search_progress(request, pk):
    """Shows 'Searching...' and checks the status every 5 seconds."""
    search = get_object_or_404(visible_searches(), pk=pk)
    if search.status == Search.Status.DONE:
        return redirect('search_results', pk=search.pk)
    return render(request, 'leads/progress.html', {'search': search})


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
    if search.status != Search.Status.DONE:
        return redirect('search_progress', pk=search.pk)

    leads = search.leads.all().order_by('name')
    if not settings.TEST_MODE:
        leads = leads.filter(is_test=False)

    return render(request, 'leads/results.html', {'search': search, 'leads': leads})
