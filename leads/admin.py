from django.contrib import admin

from .models import Lead, Search


@admin.register(Search)
class SearchAdmin(admin.ModelAdmin):
    list_display = ('product', 'city', 'status', 'is_test', 'result_count', 'created_at')
    list_filter = ('status', 'is_test')
    search_fields = ('product', 'city', 'apify_run_id')
    filter_horizontal = ('leads',)


@admin.register(Lead)
class LeadAdmin(admin.ModelAdmin):
    list_display = ('name', 'category', 'city', 'phone', 'rating', 'status', 'is_test')
    list_filter = ('status', 'is_test', 'permanently_closed', 'city')
    search_fields = ('name', 'category', 'city', 'phone', 'website', 'place_id')
