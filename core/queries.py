"""Shared page-query helpers — DRY the repeated live/public/dated chains used by
the dynamic-module blocks (streams/blocks.py). Free functions (not a custom page
manager) so they work uniformly on model managers AND related managers
(e.g. ``program.content_pages``) without touching Wagtail's page-manager setup.
"""

from django.core.exceptions import FieldDoesNotExist


def discoverable_pages(queryset):
    """Pages eligible for automatic listings and search-like modules."""
    try:
        queryset.model._meta.get_field('exclude_from_search')
    except FieldDoesNotExist:
        pass
    else:
        queryset = queryset.filter(exclude_from_search=False)

    from core.models import ContentPage
    from events.models import EventPage
    if issubclass(queryset.model, EventPage):
        return queryset.exclude(event_type=EventPage.EventTypes.INTERNAL_EVENT)
    if issubclass(EventPage, queryset.model) and issubclass(queryset.model, ContentPage):
        return queryset.exclude(eventpage__event_type=EventPage.EventTypes.INTERNAL_EVENT)
    return queryset


def live_dated(queryset, require_date=True):
    """Live + public pages, newest first by ``publishing_date``.

    ``queryset`` is any Page queryset or related manager. Set
    ``require_date=False`` to keep undated pages. Chain ``.specific()`` /
    slicing after as the caller needs.
    """
    qs = discoverable_pages(queryset.live().public())
    if require_date:
        qs = qs.filter(publishing_date__isnull=False)
    return qs.order_by('-publishing_date')
