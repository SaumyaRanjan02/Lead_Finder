from django.db import models

from .safety import web_url


class Search(models.Model):
    """One search request, e.g. 'dentists' in 'Berlin'."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        RUNNING = 'running', 'Running'
        DONE = 'done', 'Done'
        FAILED = 'failed', 'Failed'

    product = models.CharField(max_length=200)
    city = models.CharField(max_length=200)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    is_test = models.BooleanField(default=True)
    apify_run_id = models.CharField(max_length=100, blank=True)
    reserved_count = models.PositiveIntegerField(default=0)
    requested_count = models.PositiveIntegerField(default=0)  # how many were asked for
    # Set on the bigger search started by "Next": the search it adds results to.
    more_of = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True, related_name='more'
    )
    result_count = models.PositiveIntegerField(default=0)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # One lead can appear in several searches, and one search has many leads.
    leads = models.ManyToManyField('Lead', related_name='searches', blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name_plural = 'searches'

    def __str__(self):
        return f'{self.product} in {self.city} ({self.status})'


class Lead(models.Model):
    """One business found on Google Maps."""

    class Status(models.TextChoices):
        NEW = 'new', 'New'
        CONTACTED = 'contacted', 'Contacted'
        INTERESTED = 'interested', 'Interested'
        NOT_RELEVANT = 'not_relevant', 'Not relevant'

    place_id = models.CharField(max_length=255, unique=True)
    name = models.CharField(max_length=255)
    category = models.CharField(max_length=255, blank=True)
    phone = models.CharField(max_length=50, blank=True)
    website = models.URLField(max_length=500, blank=True)
    address = models.CharField(max_length=500, blank=True)
    city = models.CharField(max_length=200, blank=True)
    rating = models.DecimalField(max_digits=2, decimal_places=1, null=True, blank=True)
    maps_url = models.URLField(max_length=1000, blank=True)
    permanently_closed = models.BooleanField(default=False)
    is_test = models.BooleanField(default=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.NEW
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.name

    # Use these for links on screen and in exports.
    @property
    def safe_website(self):
        return web_url(self.website)

    @property
    def safe_maps_url(self):
        return web_url(self.maps_url)
