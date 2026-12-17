from datetime import timedelta

from .forms_admin import EventPageAdminForm
from .panels import (
    EmailCampaignPreviewPanel,
    EmailCampaignTestSendPanel,
    RegistrationFormFieldPanel,
)
from core.routers import RouterServeMixin
from core.models import (
    BasicPageAbstract,
    ContentPage,
    FeatureablePageAbstract,
    HeroContentTogglesAbstract,
    SearchablePageAbstract,
    ShareablePageAbstract,
    ThemeablePageAbstract
)
from django.contrib import messages
from django.contrib.auth.hashers import check_password
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
import logging
from django.utils.translation import gettext_lazy as _
from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from mediavalet.panels import MediaValetImageChooserPanel
from modelcluster.fields import ParentalKey
from modelcluster.models import ClusterableModel
from streams.blocks import AbstractSubmissionBlock
from wagtail.admin.panels import (
    FieldPanel,
    InlinePanel,
    MultiFieldPanel,
    PageChooserPanel,
    HelpPanel,
)
from wagtail.admin.panels import TabbedInterface, ObjectList
from wagtail.fields import RichTextField, StreamField
from wagtail.models import Orderable, Page, PreviewableMixin
from wagtail.documents.blocks import DocumentChooserBlock
from wagtail.search import index
from wagtail.snippets.models import register_snippet
from wagtail import blocks
from wagtail.contrib.forms.models import AbstractFormField
from wagtail.contrib.routable_page.models import RoutablePageMixin, route
from wagtail.images.blocks import ImageChooserBlock
import pytz
import re
import urllib.parse
import uuid


def _safe_int(value, default=0) -> int:
    """Parse an integer from a query param, returning *default* on failure."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _split_slugs(s: str):
    # Preserve original behaviour (case-sensitive) for existing callers.
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def _split_tokens(s: str):
    """Split a comma-separated string into normalized tokens."""

    return [x.strip().lower() for x in (s or "").split(",") if x.strip()]


def _match(rule: str, slugs: list[str], current_slug: str) -> bool:
    S = set(slugs)
    if rule == "all":
        return True
    if rule == "only":
        return current_slug in S
    if rule == "except":
        return current_slug not in S
    return True


class EventListPage(RouterServeMixin, BasicPageAbstract, SearchablePageAbstract,
                    ThemeablePageAbstract, Page):
    max_count = 2
    parent_page_types = ['home.HomePage', 'home.Think7HomePage']
    subpage_types = ['events.EventPage']
    templates = 'events/event_list_page.html'

    content_panels = [
        BasicPageAbstract.title_panel,
        BasicPageAbstract.hero_link_panel,
        BasicPageAbstract.body_panel,
        BasicPageAbstract.images_panel,
        MultiFieldPanel(
            [
                InlinePanel(
                    'featured_events',
                    max_num=6,
                    min_num=0,
                    label='Event',
                ),
            ],
            heading='Featured Events',
            classname='collapsible collapsed',
        ),
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.submenu_panel,
        # Page-level light/dark choice (BugHerd #136): the KP runs the events
        # landing on the dark surface, header included. The theme panel stays
        # off — the legacy theme fork would bypass the DS template.
        ThemeablePageAbstract.surface_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields + SearchablePageAbstract.search_fields

    def get_featured_events(self):
        featured_event_ids = self.featured_events.order_by('sort_order').values_list('event_page', flat=True)[:6]
        pages = Page.objects.specific().prefetch_related(
            'topics',
        ).in_bulk(featured_event_ids)
        return [pages[x] for x in featured_event_ids]

    def get_featured_events_preview(self):
        featured_events = self.featured_events.order_by('sort_order')
        featured_event_ids = [x.event_page.id for x in featured_events]
        pages = Page.objects.specific().prefetch_related(
            'topics',
        ).in_bulk(featured_event_ids)
        return [pages[x] for x in featured_event_ids]

    def get_context(self, request):
        from core.heroes import _breadcrumb

        context = super().get_context(request)
        context['hero_crumbs'] = _breadcrumb(self)
        # featured_events feeds the Think 7 template only — the DS events page
        # composes via body modules (BugHerd #135): the browse listing is an
        # authored faceted-listing block (card type: Event); its filter logic
        # lives in core.faceted_listing._event_handler and RouterServeMixin
        # serves the AJAX partial swaps.
        if hasattr(context['request'], 'is_preview'):
            if context['request'].is_preview:
                context['featured_events'] = self.get_featured_events_preview()
            else:
                context['featured_events'] = self.get_featured_events()
        else:
            context['featured_events'] = self.get_featured_events()
        return context

    def get_template(self, request, *args, **kwargs):
        if self.get_site().site_name == 'Think 7 Canada':
            return 'think7/event_list_page.html'
        return super().get_template(request, *args, **kwargs)

    class Meta:
        verbose_name = 'Event List Page'


class EventListPageFeaturedEvent(Orderable):
    event_list_page = ParentalKey(
        'events.EventListPage',
        related_name='featured_events',
    )
    event_page = models.ForeignKey(
        'wagtailcore.Page',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='+',
        verbose_name='Event',
    )

    panels = [
        PageChooserPanel(
            'event_page',
            ['events.EventPage'],
        ),
    ]


class EventPage(
    RoutablePageMixin,
    BasicPageAbstract,
    HeroContentTogglesAbstract,
    ContentPage,
    FeatureablePageAbstract,
    ShareablePageAbstract,
    ThemeablePageAbstract,
):
    logger = logging.getLogger(__name__)

    # Events default the hero banner OFF (override of HeroContentTogglesAbstract):
    # only ~17% of live events have a hero-sized (≥1920w) image; most authored
    # images are small posters that upscale badly. Authors flip it on per event
    # when a suitable image is set.
    show_hero_banner = models.BooleanField(
        default=False,
        verbose_name='Show image banner',
        help_text='Off by default for events. Turn on when a suitably large '
                  '(at least 1920px-wide) hero image is set.',
    )

    class EventAccessOptions(models.IntegerChoices):
        PRIVATE = (0, 'Private')
        PUBLIC = (1, 'Public')

    class EventFormats(models.TextChoices):
        HYBRID = ('hybrid', 'Hybrid')
        VIRTUAL = ('virtual', 'Virtual')
        IN_PERSON = ('in-person', 'In Person')

    class EventTypes(models.TextChoices):
        CIGI_SPONSORED = ('cigi_sponsored', 'CIGI Sponsored')
        CINEMA_SERIES = ('cinema_series', 'Cinema Series')
        COMMUNITY_EVENT = ('community_event', 'Community Event')
        CONFERENCE = ('conference', 'Conference')
        GLOBAL_POLICY_FORUM = ('global_policy_forum', 'Global Policy Forum')
        INTERNAL_EVENT = ('internal_event', 'Internal Event')
        LAUNCH_EVENT = ('launch_event', 'Launch Event')
        NOON_LECTURE_SERIES = ('noon_lecture_series', 'Noon Lecture Series')
        PANEL_DISCUSSION = ('panel_discussion', 'Panel Discussion')
        PUBLICATION_LAUNCH = ('publication_launch', 'Publication Launch')
        ROUNDTABLE = ('roundtable', 'Round Table')
        SEMINAR = ('seminar', 'Seminar')
        SIGNATURE_LECTURE = ('signature_lecture', 'Lecture')
        VIRTUAL_EVENT = ('virtual_event', 'Virtual Event')
        WORKSHOP = ('workshop', 'Workshop')

    class InvitationTypes(models.IntegerChoices):
        RSVP_REQUIRED = (0, 'RSVP Required')
        INVITATION_ONLY = (1, 'Invitation Only')
        NO_RSVP = (2, 'No RSVP Required')

    class EventTimeZones(models.TextChoices):
        HAWAII = ('US/Hawaii', '(UTC–10:00) Hawaiian Time')
        LOS_ANGELES = ('America/Los_Angeles', '(UTC–08:00/09:00) Pacific Time')
        DENVER = ('America/Denver', '(UTC–06:00/07:00) Mountain Time')
        CHICAGO = ('America/Chicago', '(UTC–05:00/06:00) Central Time')
        TORONTO = ('America/Toronto', '(UTC–04:00/05:00) Eastern Time')
        CARACAS = ('America/Caracas', '(UTC–04:30) Venezuela Time')
        HALIFAX = ('America/Halifax', '(UTC–03:00/04:00) Atlantic Time')
        SAO_PAULO = ('America/Sao_Paulo', '(UTC–03:00) E. South America Time')
        CAPE_VERDE = ('Atlantic/Cape_Verde', '(UTC–01:00) Cape Verde Time')
        LONDON = ('Europe/London', '(UTC+00:00/01:00) GMT/BST')
        BERLIN = ('Europe/Berlin', '(UTC+01:00/02:00) Central European Time')
        BEIRUT = ('Asia/Beirut', '(UTC+02:00/03:00) Eastern European Time')
        MOSCOW = ('Europe/Moscow', '(UTC+03:00) Russian Time')
        TEHRAN = ('Asia/Tehran', '(UTC+02:30/03:30) Iran Time')
        DUBAI = ('Asia/Dubai', '(UTC+04:00) Arabian Time')
        KABUL = ('Asia/Kabul', '(UTC+04:30) Afghanistan Time')
        ASHGABAT = ('Asia/Ashgabat', '(UTC+05:00) West Asia Time')
        KOLKATA = ('Asia/Kolkata', '(UTC+05:30) India Time')
        KATHMANDU = ('Asia/Kathmandu', '(UTC+05:45) Nepal Time')
        YANGON = ('Asia/Yangon', '(UTC+06:30) Myanmar Time')
        BANGKOK = ('Asia/Bangkok', '(UTC+07:00) SE Asia Time')
        SHANGHAI = ('Asia/Shanghai', '(UTC+08:00) China Time')
        TOKYO = ('Asia/Tokyo', '(UTC+09:00) Tokyo Time')
        SYDNEY = ('Australia/Sydney', '(UTC+10:00/11:00) AUS Eastern Time')
        AUCKLAND = ('Pacific/Auckland', '(UTC+12:00/13:00) New Zealand Time')

    base_form_class = EventPageAdminForm

    body = StreamField(
        BasicPageAbstract.body_default_blocks + [
            ('abstract_submission_block', AbstractSubmissionBlock()),
        ],
        blank=True,
    )
    embed_youtube = models.URLField(blank=True)
    event_agenda = models.ForeignKey(
        'wagtaildocs.Document',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Event agenda',
    )
    event_access = models.IntegerField(choices=EventAccessOptions.choices, default=EventAccessOptions.PUBLIC, null=True, blank=True)
    add_to_calendar = models.BooleanField(
        default=True,
        help_text='Show this event on the event list page calendar.',
    )
    event_end = models.DateTimeField(blank=True, null=True)
    event_format = models.CharField(
        blank=True,
        max_length=32,
        null=True,
        choices=EventFormats.choices,
    )
    event_type = models.CharField(
        blank=True,
        max_length=32,
        null=True,
        choices=EventTypes.choices,
    )
    email_recipient = models.EmailField(
        blank=True,
        null=True,
        help_text='Email address to send notifications to when a file is uploaded via submission form.',
    )
    flickr_album_url = models.URLField(blank=True)
    invitation_type = models.IntegerField(choices=InvitationTypes.choices, default=InvitationTypes.RSVP_REQUIRED)
    location_address1 = models.CharField(blank=True, max_length=255, verbose_name='Address (Line 1)')
    location_address2 = models.CharField(blank=True, max_length=255, verbose_name='Address (Line 2)')
    location_city = models.CharField(blank=True, max_length=255, verbose_name='City')
    location_country = models.CharField(blank=True, max_length=255, verbose_name='Country')
    location_name = models.CharField(blank=True, max_length=255)
    location_postal_code = models.CharField(blank=True, max_length=32, verbose_name='Postal Code')
    location_province = models.CharField(blank=True, max_length=255, verbose_name='Province/State')
    multimedia_page = models.ForeignKey(
        'wagtailcore.Page',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Multimedia',
    )
    registration_url = models.URLField(blank=True, max_length=512)
    registration_text = models.CharField(blank=True, max_length=64)
    registration_image_banner = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Banner Image',
        help_text='A banner image to be displayed as background of the hero section.',
    )
    related_files = StreamField(
        [
            ('file', DocumentChooserBlock()),
        ],
        blank=True,
        use_json_field=True,
    )
    short_description = RichTextField(
        blank=True,
        null=False,
        features=['bold', 'italic', 'link'],
    )
    time_zone = models.CharField(
        blank=True,
        max_length=64,
        choices=EventTimeZones.choices,
        default=EventTimeZones.TORONTO,
    )
    twitter_hashtag = models.CharField(blank=True, max_length=64)
    website_button_text = models.CharField(
        blank=True,
        max_length=64,
        help_text='Override the button text for the event website. If empty, the button will read "Event Website".'
    )
    website_url = models.URLField(blank=True, null=True, max_length=512)

    # Registration related fields
    registration_open = models.BooleanField(default=False)
    mailchimp_tag = models.CharField(
        blank=True,
        max_length=255,
        help_text='Mailchimp tag(s) to apply to subscribers who opt in via the registration form. Separate multiple tags with commas.',
    )
    registration_report_password_hash = models.CharField(
        blank=True,
        editable=False,
        max_length=128,
    )
    is_private_registration = models.BooleanField(
        default=False, help_text="Require invite token or private link to register."
    )
    confirmation_template = models.ForeignKey(
        'events.EmailTemplate', null=True, blank=True, on_delete=models.SET_NULL, related_name='+'
    )
    waitlist_template = models.ForeignKey(
        'events.EmailTemplate', null=True, blank=True, on_delete=models.SET_NULL, related_name='+'
    )
    reminder_template = models.ForeignKey(
        'events.EmailTemplate', null=True, blank=True, on_delete=models.SET_NULL, related_name='+'
    )
    registration_form_template = models.ForeignKey(
        "events.RegistrationFormTemplate",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="Choose a reusable set of registration fields."
    )

    # Reference field for the Drupal-Wagtail migrator. Can be removed after.
    drupal_node_id = models.IntegerField(blank=True, null=True)

    def location_string(self):
        # Show event format if it is not virtual only
        if self.event_format in [self.EventFormats.HYBRID, self.EventFormats.IN_PERSON]:
            location_strings = [
                self.location_address1,
                self.location_address2,
                self.location_city,
                self.location_province,
                self.location_postal_code,
                self.location_country
            ]
            return ', '.join([x for x in location_strings if x])
        return ''

    def location_map_url(self):
        return f'https://www.google.com/maps/search/?api=1&query={urllib.parse.quote(self.location_string())}'

    @property
    def calendar_feed_url(self):
        return f'/events/feed.ics?id={self.id}'

    @property
    def calendar_end_time_utc(self):
        if self.event_end:
            return self.event_end_time_utc
        return self.event_start_time_utc + timedelta(hours=1)

    def _google_calendar_datetime(self, value):
        return value.astimezone(pytz.utc).strftime('%Y%m%dT%H%M%SZ')

    @property
    def google_calendar_url(self):
        event_url = self.full_url or self.url
        params = {
            'action': 'TEMPLATE',
            'text': self.title,
            'dates': (
                f'{self._google_calendar_datetime(self.event_start_time_utc)}/'
                f'{self._google_calendar_datetime(self.calendar_end_time_utc)}'
            ),
            'details': f'More Event Information: {event_url}',
            'location': self.location_string(),
            'trp': 'false',
            'sprop': 'www.cigionline.org',
            'pli': '1',
            'sf': 'true',
            'output': 'xml',
        }
        if self.time_zone:
            params['ctz'] = self.time_zone
        return f'https://www.google.com/calendar/render?{urllib.parse.urlencode(params)}'

    def event_format_string(self):
        return self.get_event_format_display()

    @property
    def multimedia_url(self):
        if self.multimedia_page:
            return self.multimedia_page.url
        return ''

    def is_past(self):
        now = timezone.now()
        if self.event_end:
            return self.event_end < now
        else:
            return self.publishing_date < now

    @property
    def event_start_time_utc(self):
        '''
        returns UTC datetime object
        - The datetime value entered in EventPage is currently assumed tzinfo="America/Toronto",
        regardless of the "time_zone" field specified; eg. "07:00:00AM America/Los_Angelos"
        - This is then converted to UTC and stored as "publishing_date"; eg. "11:00:00 (during daylight saving)."
        - So to allow specifying different timezones for the "time_zone" field, we need to first
        convert "publishing_date" from UTC back to "America/Toronto", then replace tzinfo with "time_zone"
        - If in the future, "publishing_date" is fixed to have user-specified timezone instead,
        this conversion and replacement would be unnecessary (and incorrect);
        can pass `return item.publishing_date` instead
        - This applies to item.event_end as well
        '''
        if self.time_zone == '' or not self.time_zone:
            return self.publishing_date
        else:
            default_tz = pytz.timezone('America/Toronto')
            correct_tz = pytz.timezone(self.time_zone)
            return pytz.utc.normalize(
                correct_tz.localize(
                    self.publishing_date.astimezone(default_tz).replace(tzinfo=None)
                )
            )

    @property
    def event_end_time_utc(self):
        if self.time_zone == '' or not self.time_zone:
            return self.event_end
        else:
            default_tz = pytz.timezone('America/Toronto')
            correct_tz = pytz.timezone(self.time_zone)
            return pytz.utc.normalize(
                correct_tz.localize(
                    self.event_end.astimezone(default_tz).replace(tzinfo=None)
                )
            )

    @property
    def time_zone_label(self):
        # timezone could have been assigned in freeform (previous version), or from a list of options (post change)
        # if it's from a list of options post change:
        if self.time_zone in self.EventTimeZones.values:
            '''
            timezone name set to short code based on self.time_zone value; in case no name is available,
            "%Z" returns offset: (eg "+0430" for Iran Time, together with offset this becomes "+0430 (UTC+0430)");
            use regex matching to remove the short code and only display offset in this case.
            '''
            tz = re.sub(r'[-+]\d{2,4} ',
                        '',
                        f'{self.event_start_time_utc.astimezone(pytz.timezone(self.time_zone)).strftime("%Z")} ')
            offset = self.event_start_time_utc.astimezone(pytz.timezone(self.time_zone)).strftime('%z')
            # return string format: "TZ (OFFSET)"" eg. "EDT (UTC-04:00)"
            label = f'{tz}(UTC{offset[:3].replace("-", "–")}:{offset[3:]})'
        # if it's not assigned: default to eastern
        elif not self.time_zone:
            tz_and_offset = self.event_start_time_utc.astimezone(pytz.timezone('America/Toronto')).strftime('%Z%z')
            label = f'{tz_and_offset[:3]} (UTC{tz_and_offset[3:6].replace("-", "–")}:{tz_and_offset[6:]})'
        # if it was assigned in freeform - preserve
        else:
            label = self.time_zone
        return label

    def get_context(self, request):
        # Allow invite links to point at the event page itself (not /register/).
        # Visiting /event/?invite=TOKEN should persist the token in session so that
        # clicking "Register" later uses the same invite rules.
        invite = self._get_invite_from_request(request)
        context = super().get_context(request)
        context['location_string'] = self.location_string()
        context['event_format_string'] = self.get_event_format_display()
        context['location_map_url'] = self.location_map_url()
        context['invite'] = invite
        return context

    legacy_fork_template = 'event_page.html'

    def get_template(self, request, *args, **kwargs):
        standard_template = super(EventPage, self).get_template(request, *args, **kwargs)

        if self.get_site().site_name == 'Think 7 Canada':
            return 'think7/event_page.html'

        # A themed event (Digital Finance) keeps its pre-redesign design
        # (CIGI, sync 2026-09-21), like the themed articles and episodes.
        return self.themed_template(self.legacy_fork_template, standard_template)

    def serve(self, request, *args, **kwargs):
        response = super().serve(request, *args, **kwargs)
        if self.registration_open:
            add_never_cache_headers(response)
        return response

    @property
    def total_confirmed(self):
        return self.registrants.filter(status=Registrant.Status.CONFIRMED).count()

    @property
    def register_url(self):
        return self.url + "register/"

    def is_registration_type_open(self, registration_type, now=None) -> bool:
        if not self.registration_open:
            return False

        deadline = registration_type.close_date
        if deadline is None and self.event_end:
            deadline = self.event_end_time_utc
        return deadline is None or deadline > (now or timezone.now())

    def _registration_types_for_invite(self, invite=None):
        valid_invite = invite and invite.is_valid()
        if self.is_private_registration:
            if not valid_invite:
                return self.registration_types.filter(id__in=[])
            types_qs = self.registration_types.all()
        elif valid_invite:
            types_qs = self.registration_types.all()
        else:
            types_qs = self.registration_types.filter(is_public=True)

        if valid_invite:
            allowed = set(_split_tokens(invite.allowed_type_slugs))
            if allowed:
                types_qs = types_qs.filter(slug__in=allowed)
        return types_qs

    @property
    def public_registration_available(self) -> bool:
        return bool(self.open_registration_types())

    @property
    def registration_report_url(self):
        base = self.url
        if base and not base.endswith("/"):
            base += "/"
        return f"{base}registration-report/" if base else ""

    @property
    def registration_report_full_url(self):
        base = self.full_url or self.url
        if base and not base.endswith("/"):
            base += "/"
        return f"{base}registration-report/" if base else ""

    def _registration_report_base_url(self, request):
        base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
        if not base.endswith("/"):
            base += "/"
        return f"{base}registration-report/"

    def _registration_report_session_key(self):
        return f"events.registration_report:{self.pk}"

    def _has_registration_report_access(self, request):
        return (
            bool(self.registration_report_password_hash)
            and request.session.get(self._registration_report_session_key())
            == self.registration_report_password_hash
        )

    def _registration_report_password_gate(self, request):
        if not self.registration_report_password_hash:
            raise Http404

        if self._has_registration_report_access(request):
            return None

        from django import forms
        from django.template.response import TemplateResponse

        class RegistrationReportPasswordForm(forms.Form):
            password = forms.CharField(
                label=_("Password"),
                strip=False,
                widget=forms.PasswordInput(
                    attrs={
                        "autocomplete": "current-password",
                        "class": "form-control",
                    }
                ),
            )

        if request.method == "POST":
            form = RegistrationReportPasswordForm(request.POST)
            if form.is_valid():
                if check_password(
                    form.cleaned_data["password"],
                    self.registration_report_password_hash,
                ):
                    request.session[
                        self._registration_report_session_key()
                    ] = self.registration_report_password_hash
                    return redirect(request.get_full_path())

                form.add_error("password", _("The password you entered was incorrect."))
        else:
            form = RegistrationReportPasswordForm()

        return TemplateResponse(
            request,
            "events/registration_report_password.html",
            {
                "page": self,
                "event": self,
                "form": form,
                "report_base_url": self._registration_report_base_url(request),
            },
        )

    def open_registration_types(self, invite=None, now=None):
        """Registration types a visitor may register for right now.

        The type chooser (``register/``) and the DS hero's per-type Register
        buttons (core.heroes.event_hero_data; Event Template 1705:20640) share
        this so the two never drift. Private events need a valid invite; a
        valid invite narrows or expands the set to its allowed slugs even on
        public events (non-public types stay reachable by invite). A blank
        type close date inherits the event end; an explicit close date
        overrides it. Order is the editor's sort order.
        """
        now = now or timezone.now()
        return [
            registration_type
            for registration_type in self._registration_types_for_invite(invite).order_by("sort_order")
            if self.is_registration_type_open(registration_type, now)
        ]

    # ---------- ROUTES ----------

    @route(r"^registration-report/$")
    def registration_report(self, request, *args, **kwargs):
        gate_response = self._registration_report_password_gate(request)
        if gate_response:
            return gate_response

        from .reporting import build_choice_summary_rows, build_type_rows

        return self.render(
            request,
            template="events/registration_report_public.html",
            context_overrides={
                "event": self,
                "report_base_url": self._registration_report_base_url(request),
                "type_rows": build_type_rows(self),
                "choice_summary_rows": build_choice_summary_rows(self),
            },
        )

    @route(r"^registration-report/type/(?P<type_slug>[-\w]+)/$")
    def registration_report_type(self, request, type_slug: str, *args, **kwargs):
        gate_response = self._registration_report_password_gate(request)
        if gate_response:
            return gate_response

        from django.shortcuts import get_object_or_404
        from django.template.response import TemplateResponse

        from .reporting import (
            attach_answer_cells,
            build_answer_columns,
            filter_registrants_queryset,
            paginate_queryset,
        )

        rtype = get_object_or_404(self.registration_types, slug=type_slug)
        q = (request.GET.get("q") or "").strip()
        status = (request.GET.get("status") or "").strip().lower()

        registrants = filter_registrants_queryset(event=self, rtype=rtype, q=q, status=status)
        columns = build_answer_columns(self)
        page_obj = paginate_queryset(registrants, request=request, per_page=50)
        attach_answer_cells(page_obj, columns=columns)

        return TemplateResponse(
            request,
            "events/registration_report_type_public.html",
            {
                "page": self,
                "event": self,
                "rtype": rtype,
                "page_obj": page_obj,
                "q": q,
                "status": status,
                "columns": [c.__dict__ for c in columns],
                "report_base_url": self._registration_report_base_url(request),
            },
        )

    @route(r"^registration-report/type/(?P<type_slug>[-\w]+)/export/?$")
    def registration_report_type_csv(self, request, type_slug: str, *args, **kwargs):
        gate_response = self._registration_report_password_gate(request)
        if gate_response:
            return gate_response

        from django.shortcuts import get_object_or_404

        from .reporting import registrants_csv_response

        rtype = get_object_or_404(self.registration_types, slug=type_slug)
        registrants = (
            Registrant.objects.filter(event=self, registration_type=rtype)
            .select_related("registration_type", "invite")
            .only(
                "id",
                "created_at",
                "status",
                "first_name",
                "last_name",
                "email",
                "registration_type__name",
                "registration_type__slug",
                "answers",
                "invite_id",
                "invite__email",
            )
            .order_by("created_at")
        )
        return registrants_csv_response(
            request=request,
            event=self,
            registrants_qs=registrants,
            filename_prefix=f"{self.title}-{rtype.slug}",
        )

    @route(r"^register/$")
    def register_entry(self, request, *args, **kwargs):
        """
        Landing step. Validates invite token (if required) and shows
        allowed RegistrationType choices OR skips straight to form
        if only one type is available.
        """
        if not self.registration_open:
            return self.render(
                request,
                template="events/registration_no_types.html",
                context_overrides={"event": self},
            )

        invite = self._get_invite_from_request(request)

        if self.is_private_registration and not (invite and invite.is_valid()):
            return self.render(
                request,
                context_overrides={
                    "registration_error": "Private registration. Please use your invite link."
                },
            )

        types_qs = self._registration_types_for_invite(invite)
        types = self.open_registration_types(invite)
        if not types:
            return self.render(
                request,
                template="events/registration_no_types.html",
                context_overrides={
                    "event": self,
                    "registration_closed": types_qs.exists(),
                },
            )

        # If this is an invite flow and the invite restricts allowed types to a
        # single option, skip the chooser and send them straight to that form.
        # This should work even when the target type is non-public.
        if invite:
            allowed = [t for t in types if invite.allows_type_slug(t.slug)]
            if len(allowed) == 1:
                base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
                return redirect(f"{base}register/type/{allowed[0].slug}/?invite={invite.token}")

        if len(types) == 1:
            base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
            if invite:
                return redirect(f"{base}register/type/{types[0].slug}/?invite={invite.token}")
            return redirect(f"{base}register/type/{types[0].slug}/")

        return self.render(
            request,
            template="events/registration_type_select.html",
            context_overrides={"event": self, "types": types, "invite": invite},
        )

    @route(r"^register/result/$")
    def register_result(self, request, *args, **kwargs):
        from .models import Registrant
        status = request.GET.get("s")
        rid = request.GET.get("rid")
        registrant = None
        if rid and status in {"ok", "wait"}:
            registrant = (
                Registrant.objects.select_related("registration_type")
                .filter(pk=rid, event=self).first()
            )
        return self.render(
            request,
            template="events/registration_result.html",
            context_overrides={"event": self, "status": status, "registrant": registrant},
        )

    @route(r"^register/type/(?P<type_slug>[-\w]+)/$")
    def register_form(self, request, type_slug: str, *args, **kwargs):
        from django.conf import settings
        from django.db import transaction
        from .forms import add_choice_limit_errors, validate_choice_limits
        from .utils import save_registrant_from_form
        from .models import Registrant
        from .emailing import (
            send_confirmation_email,
            send_duplicate_registration_manage_email,
            send_group_confirmation_email,
            send_group_duplicate_manage_email,
        )
        from .guest_registration import build_primary_and_guest_forms
        from .utils import verify_turnstile_token

        if not self.registration_open:
            return self.render(
                request,
                template="events/registration_no_types.html",
                context_overrides={"event": self},
            )

        try:
            reg_type = self.registration_types.get(slug=type_slug)
        except RegistrationType.DoesNotExist:
            return self.render(
                request, template="events/registration_no_types.html", context_overrides={"event": self}
            )

        invite = self._get_invite_from_request(request)
        if not self._registration_types_for_invite(invite).filter(pk=reg_type.pk).exists():
            return self.render(
                request,
                template="events/registration_no_types.html",
                context_overrides={"event": self},
            )

        if not self.is_registration_type_open(reg_type):
            return self.render(
                request,
                template="events/registration_no_types.html",
                context_overrides={"event": self, "registration_closed": True},
            )

        # Primary form + optional guest formset (if enabled on the event)
        forms_obj = None

        if request.method == "POST":
            self.logger.info(
                "register_form POST start event_id=%s type_slug=%s allow_guests=%s",
                self.pk,
                type_slug,
                getattr(reg_type, "allow_group_registrations", False),
            )
            if request.POST.get("website"):
                base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
                return redirect(f"{base}register/result/?s=bot")

            turnstile_token = request.POST.get("cf-turnstile-response", "")
            if not verify_turnstile_token(turnstile_token, request.META.get("REMOTE_ADDR")):
                self.logger.warning("Turnstile verification failed event_id=%s", self.pk)
                base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
                return redirect(f"{base}register/result/?s=bot")

            forms_obj = build_primary_and_guest_forms(
                event=self,
                reg_type=reg_type,
                invite=invite,
                post_data=request.POST,
                files_data=request.FILES,
            )

            self.logger.info(
                "built forms primary_bound=%s guest_formset=%s guest_total=%s",
                True,
                bool(forms_obj.guest_formset is not None),
                (forms_obj.guest_formset.total_form_count() if forms_obj.guest_formset is not None else None),
            )

            form = forms_obj.primary_form
            guest_formset = forms_obj.guest_formset

            forms_valid = form.is_valid() and (guest_formset.is_valid() if guest_formset is not None else True)

            if not forms_valid and form.errors:
                self.logger.warning(
                    "primary form invalid event_id=%s errors=%s",
                    self.pk,
                    dict(form.errors),
                )
            if not forms_valid and guest_formset is not None and guest_formset.errors:
                # formset.errors is a list of dicts (per-form)
                self.logger.warning(
                    "guest formset invalid event_id=%s non_form_errors=%s errors=%s management=%s",
                    self.pk,
                    list(guest_formset.non_form_errors()),
                    guest_formset.errors,
                    {
                        "TOTAL_FORMS": request.POST.get("guests-TOTAL_FORMS"),
                        "INITIAL_FORMS": request.POST.get("guests-INITIAL_FORMS"),
                        "MIN_NUM_FORMS": request.POST.get("guests-MIN_NUM_FORMS"),
                        "MAX_NUM_FORMS": request.POST.get("guests-MAX_NUM_FORMS"),
                    },
                )

            if forms_valid:
                self.logger.info("forms valid event_id=%s", self.pk)
                # Best-practice duplicate handling (privacy-safe): if this email is
                # already registered for this event, don't create another Registrant.
                # Instead, email a management link to that address.
                #
                # NOTE: We treat this like a successful submission to avoid leaking
                # whether an email is registered.
                email = (form.cleaned_data.get("email") or "").strip().lower()
                if invite and getattr(invite, "email", None):
                    email = invite.email.strip().lower()

                self.logger.info(
                    "effective email=%s invite_id=%s",
                    email,
                    getattr(invite, "pk", None),
                )

                # Use select_for_update inside a transaction to serialize
                # concurrent duplicate checks for the same email address.
                # NOTE: This prevents the most common race (two requests both
                # finding the same existing registrant).  For the rarer case
                # where NO registrant yet exists and two requests arrive
                # simultaneously, consider adding a partial unique index:
                #   CREATE UNIQUE INDEX ... ON events_registrant
                #     (event_id, LOWER(email)) WHERE status != 'cancelled';
                with transaction.atomic():
                    if email:
                        existing = (
                            Registrant.objects.select_for_update()
                            .select_related("registration_type")
                            .filter(event=self, email__iexact=email)
                            .exclude(status=Registrant.Status.CANCELLED)
                            .order_by("-id")
                            .first()
                        )
                    else:
                        existing = None
                if existing:
                    self.logger.info(
                        "duplicate registration detected event_id=%s existing_registrant_id=%s group_id=%s",
                        self.pk,
                        existing.pk,
                        getattr(existing, "group_id", None),
                    )
                    # Ensure the existing registrant has a usable manage token
                    # and email them. We keep the UI message generic.
                    try:
                        if getattr(existing, "group_id", None):
                            send_group_duplicate_manage_email(existing.group)
                        else:
                            send_duplicate_registration_manage_email(existing)
                    except Exception:
                        # Don't break the registration flow if email sending fails, but log it.
                        self.logger.exception(
                            "Failed to send duplicate-manage email for registrant_id=%s event_id=%s",
                            existing.pk,
                            self.pk,
                        )

                    base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
                    return redirect(f"{base}register/result/?s=dup")

                # If there are guests, create a group and one Registrant per attendee.
                # Don't treat an empty extra form as a guest submission.
                def _has_guest_data(fs) -> bool:
                    if fs is None:
                        return False
                    for f in fs.forms:
                        cd = getattr(f, "cleaned_data", None) or {}
                        if any((cd.get(k) or "").strip() for k in ("first_name", "last_name")):
                            return True
                        # Any other non-empty value counts too (e.g., dynamic fields).
                        for v in cd.values():
                            if v not in (None, "", [], {}, False):
                                return True
                    return False

                use_guests = _has_guest_data(guest_formset)
                self.logger.info(
                    "guest detection event_id=%s use_guests=%s",
                    self.pk,
                    use_guests,
                )

                if use_guests:
                    self.logger.info("group registration path start event_id=%s", self.pk)

                    # Create group + attendees. Capacity is applied per-attendee
                    # (confirm-until-full).
                    try:
                        with transaction.atomic():
                            locked_event = EventPage.objects.select_for_update().get(pk=self.pk)
                            locked_type = RegistrationType.objects.select_for_update().get(pk=reg_type.pk)
                            if not locked_event.is_registration_type_open(locked_type):
                                return self.render(
                                    request,
                                    template="events/registration_no_types.html",
                                    context_overrides={"event": self, "registration_closed": True},
                                )
                            cleaned_forms = [form.cleaned_data] + [
                                gf.cleaned_data for gf in guest_formset.forms if gf.cleaned_data
                            ]
                            quota_errors = validate_choice_limits(self, reg_type, cleaned_forms)
                            if quota_errors:
                                add_choice_limit_errors(form, quota_errors)
                                for gf in guest_formset.forms:
                                    add_choice_limit_errors(gf, quota_errors)
                                return self.render(
                                    request,
                                    template="events/registration_form.html",
                                    context_overrides={
                                        "event": self,
                                        "reg_type": reg_type,
                                        "form": form,
                                        "guest_formset": guest_formset,
                                        "invite": invite,
                                        "turnstile_site_key": getattr(settings, "CLOUDFLARE_TURNSTILE_SITE_KEY", ""),
                                    },
                                )

                            # Reserve invite usage *inside the same transaction* so
                            # nothing persists if the invite is maxed out.
                            if invite:
                                updated = Invite.objects.filter(
                                    pk=invite.pk, used_count__lt=models.F("max_uses")
                                ).update(used_count=models.F("used_count") + 1)
                                self.logger.info(
                                    "invite usage reserved invite_id=%s updated=%s",
                                    invite.pk,
                                    updated,
                                )
                                if updated != 1:
                                    messages.error(
                                        request,
                                        "This invite link has already been used the maximum number of times.",
                                    )
                                    return self.render(
                                        request,
                                        template="events/registration_no_types.html",
                                        context_overrides={
                                            "event": self,
                                            "registration_error": "This invite link has already been used the maximum number of times.",
                                        },
                                    )

                            group = RegistrationGroup.objects.create(
                                event=self,
                                registration_type=reg_type,
                                primary_email=email,
                            )

                            self.logger.info(
                                "created RegistrationGroup group_id=%s event_id=%s",
                                group.pk,
                                self.pk,
                            )

                            raw_group_token = group.ensure_manage_token()
                            if not raw_group_token:
                                group.manage_token_hash = ""
                                raw_group_token = group.ensure_manage_token()

                            self.logger.info(
                                "group manage token created=%s group_id=%s",
                                bool(raw_group_token),
                                group.pk,
                            )

                            base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
                            # Prefer a fully-qualified URL in emails — but keep it
                            # off `base`: the result redirect below reuses `base`,
                            # and the absolute form sent a staging group registration
                            # to the production host, which 500'd (Evan, BugHerd #239
                            # QA). WAGTAILADMIN_BASE_URL is unset on staging, so the
                            # settings default (cigionline.org) leaked into the redirect.
                            email_base = base
                            if email_base and email_base.startswith("/"):
                                site_base = getattr(settings, "WAGTAILADMIN_BASE_URL", "").rstrip("/")
                                if site_base:
                                    email_base = f"{site_base}{email_base}"
                            manage_url = f"{email_base}register/manage/group/?gid={group.pk}&t={raw_group_token}"

                            created: list[Registrant] = []
                            # Double opt-in: new registrants start PENDING and only
                            # become CONFIRMED/WAITLISTED after they click their email link.

                            primary = save_registrant_from_form(self, reg_type, form, invite)
                            self.logger.info(
                                "created primary registrant registrant_id=%s group_id=%s",
                                primary.pk,
                                group.pk,
                            )
                            primary.group = group
                            primary.email = email  # normalized / invite override
                            primary.save(update_fields=["group", "email"])
                            created.append(primary)

                            # Guests: no file support in v1.
                            for gf in guest_formset.forms:
                                if not gf.cleaned_data:
                                    continue
                                self.logger.debug(
                                    "processing guest form cleaned_keys=%s",
                                    sorted(list(gf.cleaned_data.keys())),
                                )
                                class _F:
                                    cleaned_data = {}
                                fake = _F()
                                fake.cleaned_data = {
                                    **gf.cleaned_data,
                                    "email": email,
                                    "website": "",
                                }
                                guest = save_registrant_from_form(self, reg_type, fake, invite)
                                self.logger.info(
                                    "created guest registrant registrant_id=%s group_id=%s",
                                    guest.pk,
                                    group.pk,
                                )
                                guest.group = group
                                guest.email = email
                                guest.save(update_fields=["group", "email"])
                                created.append(guest)

                        # End transaction.atomic (DB writes committed here)

                    except Exception:
                        self.logger.exception(
                            "group registration failed event_id=%s",
                            self.pk,
                        )
                        raise

                    # Immediately confirm/waitlist each attendee and send the confirmation email.
                    confirmed_flags = []
                    for r in created:
                        try:
                            confirmed_flags.append(bool(r.confirm_with_capacity()))
                        except Exception:
                            self.logger.exception(
                                "confirm_with_capacity failed for registrant_id=%s group_id=%s",
                                r.pk,
                                group.pk,
                            )
                            confirmed_flags.append(False)

                    try:
                        send_group_confirmation_email(
                            group=group,
                            registrants=created,
                            confirmed_flags=confirmed_flags,
                            manage_url=manage_url,
                        )
                    except Exception:
                        self.logger.exception(
                            "Failed to send group confirmation email for group_id=%s event_id=%s",
                            group.pk,
                            self.pk,
                        )

                    self.logger.info(
                        "group registration path complete group_id=%s created_registrants=%s",
                        group.pk,
                        [r.pk for r in created],
                    )

                    any_confirmed = any(confirmed_flags)
                    return redirect(
                        f"{base}register/result/?s={'ok' if any_confirmed else 'wait'}&rid={primary.pk}"
                    )

                else:
                    with transaction.atomic():
                        locked_event = EventPage.objects.select_for_update().get(pk=self.pk)
                        locked_type = RegistrationType.objects.select_for_update().get(pk=reg_type.pk)
                        if not locked_event.is_registration_type_open(locked_type):
                            return self.render(
                                request,
                                template="events/registration_no_types.html",
                                context_overrides={"event": self, "registration_closed": True},
                            )
                        quota_errors = validate_choice_limits(self, reg_type, [form.cleaned_data])
                        if quota_errors:
                            add_choice_limit_errors(form, quota_errors)
                            return self.render(
                                request,
                                template="events/registration_form.html",
                                context_overrides={
                                    "event": self,
                                    "reg_type": reg_type,
                                    "form": form,
                                    "guest_formset": (forms_obj.guest_formset if forms_obj else None),
                                    "invite": invite,
                                    "turnstile_site_key": getattr(settings, "CLOUDFLARE_TURNSTILE_SITE_KEY", ""),
                                },
                            )

                        # Reserve invite usage *inside the same transaction* so
                        # nothing persists if the invite is maxed out.
                        if invite:
                            updated = Invite.objects.filter(
                                pk=invite.pk, used_count__lt=models.F("max_uses")
                            ).update(used_count=models.F("used_count") + 1)
                            self.logger.info(
                                "invite usage reserved invite_id=%s updated=%s",
                                invite.pk,
                                updated,
                            )
                            if updated != 1:
                                messages.error(
                                    request,
                                    "This invite link has already been used the maximum number of times.",
                                )
                                return self.render(
                                    request,
                                    template="events/registration_no_types.html",
                                    context_overrides={
                                        "event": self,
                                        "registration_error": "This invite link has already been used the maximum number of times.",
                                    },
                                )
                        registrant = save_registrant_from_form(self, reg_type, form, invite)

                # Immediately confirm/waitlist the registrant and send the outcome email.
                confirmed = registrant.confirm_with_capacity()
                try:
                    send_confirmation_email(registrant, confirmed)
                except Exception:
                    self.logger.exception(
                        "Failed to send confirmation email registrant_id=%s event_id=%s",
                        registrant.pk,
                        self.pk,
                    )

                base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
                result_status = "ok" if confirmed else "wait"
                return redirect(f"{base}register/result/?s={result_status}&rid={registrant.pk}")
            else:
                base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
                return self.render(
                    request,
                    template="events/registration_form.html",
                    context_overrides={
                        "event": self,
                        "reg_type": reg_type,
                        "form": form,
                        "guest_formset": (forms_obj.guest_formset if forms_obj else None),
                        "invite": invite,
                        "turnstile_site_key": getattr(settings, "CLOUDFLARE_TURNSTILE_SITE_KEY", ""),
                    },
                )
        else:
            forms_obj = build_primary_and_guest_forms(event=self, reg_type=reg_type, invite=invite)
            form = forms_obj.primary_form

        return self.render(
            request,
            template="events/registration_form.html",
            context_overrides={
                "event": self,
                "reg_type": reg_type,
                "form": form,
                "guest_formset": (forms_obj.guest_formset if forms_obj else None),
                "invite": invite,
                "turnstile_site_key": getattr(settings, "CLOUDFLARE_TURNSTILE_SITE_KEY", ""),
            },
        )

    @route(r"^register/manage/$")
    def manage_registration(self, request, *args, **kwargs):
        """Self-service page: review + update answers or cancel."""

        from .registrant_management import (
            get_registrant_for_manage_link,
            get_registrant_for_group_manage_link,
        )
        from .forms import build_dynamic_form, strip_non_answer_data

        token = request.GET.get("t", "")
        rid = request.GET.get("rid", "")
        gid = request.GET.get("gid", "")

        # If gid is present, treat token as a group token and ensure the registrant belongs to that group.
        if gid:
            registrant = get_registrant_for_group_manage_link(
                group_id=_safe_int(gid),
                registrant_id=_safe_int(rid),
                token=token,
                event_id=self.id,
            )
        else:
            registrant = get_registrant_for_manage_link(registrant_id=_safe_int(rid), token=token, event_id=self.id)

        reg_type = registrant.registration_type
        form_class = build_dynamic_form(
            self,
            reg_type,
            registrant.invite,
            require_email=False,
            current_registrant=registrant,
        )

        # Pre-fill initial values from stored answers + core fields.
        initial = {}
        if isinstance(registrant.answers, dict):
            initial.update(registrant.answers)

        # Backfill conditional 'Other' textbox initial values.
        # Conditional "Other" field types use two fields:
        #   - f_<uuid> (select value or selected values list)
        #   - f_<uuid>__other (textbox)
        # If the textbox key is absent from stored answers, the select can still
        # show "Other" but the textbox will render blank.
        try:
            tpl = getattr(self, "registration_form_template", None)
            if tpl and isinstance(initial, dict):
                for ff in tpl.fields.all().only(
                    "field_key",
                    "field_type",
                    "conditional_other_value",
                ):
                    if getattr(ff, "field_type", "") not in (
                        "conditional_dropdown_other",
                        "conditional_multiselect_other",
                    ):
                        continue

                    base_key = f"f_{ff.field_key}"
                    other_key = f"{base_key}__other"

                    trigger = (getattr(ff, "conditional_other_value", "") or "").strip() or "Other"
                    selected = initial.get(base_key)
                    if isinstance(selected, (list, tuple, set)):
                        has_trigger = trigger in {str(value).strip() for value in selected}
                    else:
                        has_trigger = (selected or "").strip() == trigger

                    # Ensure the key exists in initial so the form binds it.
                    if other_key not in initial:
                        initial[other_key] = ""

                    # If they previously chose the trigger value, restore the typed text.
                    if has_trigger and registrant.answers and isinstance(registrant.answers, dict):
                        prev_other = (registrant.answers.get(other_key) or "").strip()
                        if prev_other and not (initial.get(other_key) or "").strip():
                            initial[other_key] = prev_other
        except Exception:
            pass
        initial.update({
            "first_name": registrant.first_name,
            "last_name": registrant.last_name,
        })

        form = form_class(initial=initial)

        return self.render(
            request,
            template="events/registration_manage.html",
            context_overrides={
                "event": self,
                "registrant": registrant,
                "reg_type": reg_type,
                "form": form,
                "token": token,
            },
        )

    @route(r"^register/manage/update/$")
    def manage_registration_update(self, request, *args, **kwargs):
        from .registrant_management import (
            get_registrant_for_manage_link,
            get_registrant_for_group_manage_link,
        )
        from .forms import add_choice_limit_errors, build_dynamic_form, strip_non_answer_data, validate_choice_limits
        from .utils import _jsonable, _try_mailchimp_optin

        if request.method != "POST":
            return HttpResponse("Method not allowed", status=405)

        token = request.GET.get("t", "")
        rid = request.GET.get("rid", "")
        gid = request.GET.get("gid", "")

        if gid:
            registrant = get_registrant_for_group_manage_link(
                group_id=_safe_int(gid),
                registrant_id=_safe_int(rid),
                token=token,
                event_id=self.id,
            )
        else:
            registrant = get_registrant_for_manage_link(registrant_id=_safe_int(rid), token=token, event_id=self.id)

        reg_type = registrant.registration_type
        form_class = build_dynamic_form(
            self,
            reg_type,
            registrant.invite,
            require_email=False,
            current_registrant=registrant,
        )
        form = form_class(request.POST, request.FILES or None)

        if not form.is_valid():
            return self.render(
                request,
                template="events/registration_manage.html",
                context_overrides={
                    "event": self,
                    "registrant": registrant,
                    "reg_type": reg_type,
                    "form": form,
                    "token": token,
                },
            )

        # Extra safety: even if a bot bypasses form validation or a future change removes
        # the honeypot clean(), we still want to hard-block here.
        if request.POST.get("website"):
            return HttpResponse("Invalid submission.", status=400)

        cleaned = form.cleaned_data.copy()
        cleaned.pop("website", None)

        registrant.first_name = cleaned.pop("first_name", registrant.first_name)
        registrant.last_name = cleaned.pop("last_name", registrant.last_name)
        # We intentionally do NOT allow changing email via self-service.
        # Ignore posted value and also prevent storing it into answers.
        cleaned.pop("email", None)
        strip_non_answer_data(self, cleaned)

        with transaction.atomic():
            EventPage.objects.select_for_update().get(pk=self.pk)
            quota_errors = validate_choice_limits(
                self,
                reg_type,
                [cleaned],
                current_registrant=registrant,
            )
            if quota_errors:
                add_choice_limit_errors(form, quota_errors)
                return self.render(
                    request,
                    template="events/registration_manage.html",
                    context_overrides={
                        "event": self,
                        "registrant": registrant,
                        "reg_type": reg_type,
                        "form": form,
                        "token": token,
                    },
                )

            # Persist answers (basic JSON-ability). File handling isn't supported in update yet.
            registrant.answers = _jsonable(cleaned)
            registrant.save(update_fields=["first_name", "last_name", "answers"])

        _try_mailchimp_optin(
            email=registrant.email,
            first_name=registrant.first_name,
            last_name=registrant.last_name,
            answers=registrant.answers,
            form_template=getattr(self, "registration_form_template", None),
            mailchimp_tag=getattr(self, "mailchimp_tag", ""),
        )

        base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
        if gid:
            return redirect(f"{base}register/manage/group/?gid={gid}&t={token}&updated=1")
        return redirect(f"{base}register/manage/?rid={registrant.pk}&t={token}&updated=1")

    @route(r"^register/manage/cancel/$")
    def manage_registration_cancel(self, request, *args, **kwargs):
        from .registrant_management import (
            get_registrant_for_manage_link,
            get_registrant_for_group_manage_link,
        )

        if request.method != "POST":
            return HttpResponse("Method not allowed", status=405)

        token = request.GET.get("t", "")
        rid = request.GET.get("rid", "")
        gid = request.GET.get("gid", "")

        if gid:
            registrant = get_registrant_for_group_manage_link(
                group_id=_safe_int(gid),
                registrant_id=_safe_int(rid),
                token=token,
                event_id=self.id,
            )
        else:
            registrant = get_registrant_for_manage_link(registrant_id=_safe_int(rid), token=token, event_id=self.id)

        send_cancel_email = False
        if registrant.status != Registrant.Status.CANCELLED:
            registrant.status = Registrant.Status.CANCELLED
            registrant.save(update_fields=["status"])
            send_cancel_email = True

        if send_cancel_email:
            try:
                from .emailing import send_registration_cancelled_email

                send_registration_cancelled_email(registrant)
            except Exception:
                self.logger.exception(
                    "Failed to send cancellation email registrant_id=%s event_id=%s",
                    registrant.pk,
                    self.pk,
                )

        base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
        if gid:
            return redirect(f"{base}register/manage/group/?gid={gid}&t={token}&cancelled=1")
        return redirect(f"{base}register/cancelled/")

    @route(r"^register/manage/group/$")
    def manage_registration_group(self, request, *args, **kwargs):
        """Group self-service page: list/edit/cancel each attendee."""

        from .registrant_management import get_group_for_manage_link

        token = request.GET.get("t", "")
        gid = request.GET.get("gid", "")
        group = get_group_for_manage_link(group_id=_safe_int(gid), token=token)
        if group.event_id != self.id:
            return HttpResponse("Not found", status=404)

        registrants = list(group.registrants.select_related("registration_type").order_by("id"))
        return self.render(
            request,
            template="events/registration_manage_group.html",
            context_overrides={
                "event": self,
                "group": group,
                "registrants": registrants,
                "token": token,
            },
        )

    @route(r"^register/manage/group/cancel/$")
    def manage_registration_group_cancel(self, request, *args, **kwargs):
        """Cancel a single attendee within a group using the group token."""

        from .registrant_management import get_registrant_for_group_manage_link

        if request.method != "POST":
            return HttpResponse("Method not allowed", status=405)

        token = request.GET.get("t", "")
        gid = request.GET.get("gid", "")
        rid = request.GET.get("rid", "")

        registrant = get_registrant_for_group_manage_link(
            group_id=_safe_int(gid),
            registrant_id=_safe_int(rid),
            token=token,
            event_id=self.id,
        )

        send_cancel_email = False
        if registrant.status != Registrant.Status.CANCELLED:
            registrant.status = Registrant.Status.CANCELLED
            registrant.save(update_fields=["status"])
            send_cancel_email = True

        if send_cancel_email:
            try:
                from .emailing import send_registration_cancelled_email

                send_registration_cancelled_email(registrant)
            except Exception:
                self.logger.exception(
                    "Failed to send cancellation email registrant_id=%s event_id=%s",
                    registrant.pk,
                    self.pk,
                )

        base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
        return redirect(f"{base}register/manage/group/?gid={gid}&t={token}&cancelled=1")

    @route(r"^register/cancelled/$")
    def registration_cancelled(self, request, *args, **kwargs):
        """Friendly landing page after a cancellation action."""

        # Intentionally does not require any query params.
        # The cancel endpoint already verified token/rid and performed the
        # state transition; this page is just a friendly confirmation.
        return self.render(
            request,
            template="events/registration_cancelled.html",
            context_overrides={
                "event": self,
            },
        )

    @route(r"^register/confirm/$")
    def confirm_registration(self, request, *args, **kwargs):
        """Email confirmation endpoint for double opt-in registrations."""

        from django.conf import settings
        from django.http import HttpResponse
        from .models import Registrant

        token = (request.GET.get("t") or "").strip()
        rid = request.GET.get("rid")
        if not (token and rid):
            return HttpResponse("Not found", status=404)

        registrant = (
            Registrant.objects.select_related("registration_type")
            .filter(pk=rid, event=self)
            .first()
        )
        if not registrant:
            return HttpResponse("Not found", status=404)

        token_hash = Registrant.hash_manage_token(token)
        if not registrant.manage_token_hash or registrant.manage_token_hash != token_hash:
            return HttpResponse("Not found", status=404)

        # If already processed, just show the confirmation UI.
        if registrant.status in {Registrant.Status.CONFIRMED, Registrant.Status.WAITLISTED}:
            return self.render(
                request,
                template="events/registration_confirm.html",
                context_overrides={
                    "event": self,
                    "registrant": registrant,
                    "confirmed": registrant.status == Registrant.Status.CONFIRMED,
                },
            )

        if registrant.status != Registrant.Status.PENDING:
            # Cancelled or unknown state.
            return self.render(
                request,
                template="events/registration_confirm_invalid.html",
                context_overrides={
                    "event": self,
                    "registrant": registrant,
                },
            )

        confirmed = registrant.confirm_with_capacity()

        # Optional: send the existing confirmation/waitlist email now that
        # they are confirmed/waitlisted.
        try:
            from .emailing import send_confirmation_email

            send_confirmation_email(registrant, confirmed)
        except Exception:
            self.logger.exception(
                "Failed to send post-confirmation email registrant_id=%s event_id=%s",
                registrant.pk,
                self.pk,
            )

        return self.render(
            request,
            template="events/registration_confirm.html",
            context_overrides={
                "event": self,
                "registrant": registrant,
                "confirmed": confirmed,
            },
        )

    @route(r"^register/confirm-group/$")
    def confirm_group_registration(self, request, *args, **kwargs):
        """Email confirmation endpoint for group (multi-registrant) registrations."""

        from django.conf import settings
        from django.http import HttpResponse
        from .models import Registrant
        from .registrant_management import get_group_for_manage_link
        from .emailing import send_group_confirmation_email

        token = (request.GET.get("t") or "").strip()
        gid = request.GET.get("gid")
        if not (token and gid):
            return HttpResponse("Not found", status=404)

        group = get_group_for_manage_link(group_id=_safe_int(gid), token=token)
        if group.event_id != self.id:
            return HttpResponse("Not found", status=404)

        registrants = list(
            Registrant.objects.select_related("registration_type")
            .filter(group=group, event=self)
            .order_by("id")
        )
        if not registrants:
            return HttpResponse("Not found", status=404)

        confirmed_flags: list[bool] = []
        any_changed = False

        for r in registrants:
            # If already processed, preserve the state.
            if r.status in {Registrant.Status.CONFIRMED, Registrant.Status.WAITLISTED}:
                confirmed_flags.append(r.status == Registrant.Status.CONFIRMED)
                continue
            if r.status != Registrant.Status.PENDING:
                # Cancelled or unknown state; treat as not confirmed.
                confirmed_flags.append(False)
                continue

            try:
                confirmed_flags.append(bool(r.confirm_with_capacity()))
                any_changed = True
            except Exception:
                self.logger.exception(
                    "confirm_with_capacity failed for registrant_id=%s",
                    r.pk,
                )
                confirmed_flags.append(False)

        # Build manage_url (absolute preferred, like the other emails)
        base = self.get_url(request=request) or ("/" + self.url_path.lstrip("/"))
        if base and base.startswith("/"):
            site_base = getattr(settings, "WAGTAILADMIN_BASE_URL", "").rstrip("/")
            if site_base:
                base = f"{site_base}{base}"
        manage_url = f"{base}register/manage/group/?gid={group.pk}&t={token}"

        # Send the existing group confirmation email after confirm.
        # Avoid resending if nothing changed (e.g., link revisited).
        if any_changed:
            try:
                send_group_confirmation_email(
                    group=group,
                    registrants=registrants,
                    confirmed_flags=confirmed_flags,
                    manage_url=manage_url,
                )
            except Exception:
                self.logger.exception(
                    "Failed to send group confirmation email for group_id=%s event_id=%s",
                    group.pk,
                    self.pk,
                )

        any_confirmed = any(bool(x) for x in confirmed_flags)

        return self.render(
            request,
            template="events/registration_confirm.html",
            context_overrides={
                "event": self,
                "registrant": registrants[0],
                "confirmed": any_confirmed,
                "group": group,
                "people": [
                    (
                        (f"{r.first_name} {r.last_name}").strip() or r.email,
                        "Confirmed" if ok else "Waitlisted",
                    )
                    for (r, ok) in zip(registrants, confirmed_flags)
                ],
            },
        )

    def _get_invite_from_request(self, request):
        session_key = f"invite:{self.id}"
        token = request.GET.get("invite")
        if token:
            inv = Invite.objects.filter(event=self, token=token).first()
            if inv:
                request.session[session_key] = token
                return inv
        token = request.session.get(session_key)
        if token:
            inv = Invite.objects.filter(event=self, token=token).first()
            if inv and inv.is_valid():
                return inv
            # Token expired or revoked — clear stale session entry.
            del request.session[session_key]
        return None

    content_panels = [
        BasicPageAbstract.title_panel,
        MultiFieldPanel(
            [
                FieldPanel('short_description'),
                FieldPanel('body'),
            ],
            heading='Body',
            classname='collapsible collapsed'
        ),
        BasicPageAbstract.images_panel,
        FieldPanel('publishing_date', heading='Event start'),
        FieldPanel('event_end'),
        FieldPanel('time_zone'),
        FieldPanel('add_to_calendar'),
        MultiFieldPanel(
            [
                FieldPanel('event_format'),
                FieldPanel('event_type'),
                FieldPanel('event_access'),
                FieldPanel('invitation_type'),
                FieldPanel('website_url'),
                FieldPanel('website_button_text'),
                FieldPanel('registration_url'),
                FieldPanel('registration_text'),
            ],
            heading='Event Details',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                InlinePanel('authors'),
            ],
            heading='Speakers',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('location_name'),
                FieldPanel('location_address1'),
                FieldPanel('location_address2'),
                FieldPanel('location_city'),
                FieldPanel('location_province'),
                FieldPanel('location_postal_code'),
                FieldPanel('location_country'),
            ],
            heading='Location',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('embed_youtube'),
                FieldPanel('event_agenda'),
                FieldPanel('related_files'),
            ],
            heading='Media',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('twitter_hashtag'),
                FieldPanel('flickr_album_url'),
            ],
            heading='Event Social Media',
            classname='collapsible collapsed',
        ),
        ContentPage.recommended_panel,
        MultiFieldPanel(
            [
                FieldPanel('topics'),
                FieldPanel('projects'),
                PageChooserPanel(
                    'multimedia_page',
                    ['multimedia.MultimediaPage'],
                ),
            ],
            heading='Related',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('email_recipient'),
            ],
            heading='Submission Form',
            classname='collapsible collapsed',
        ),
        HeroContentTogglesAbstract.hero_options_panel,
    ]
    promote_panels = Page.promote_panels + [
        FeatureablePageAbstract.feature_panel,
        ShareablePageAbstract.social_panel,
        SearchablePageAbstract.search_panel,
    ]
    settings_panels = ContentPage.settings_panels + [
        ThemeablePageAbstract.theme_panel,
    ]
    edit_handler = TabbedInterface([
        ObjectList(content_panels, heading='Content'),
        ObjectList([
            MultiFieldPanel(
                [
                    FieldPanel('registration_open'),
                    FieldPanel('is_private_registration'),
                    MediaValetImageChooserPanel('registration_image_banner'),
                    FieldPanel('mailchimp_tag'),
                ],
                heading='General Settings',
                classname='collapsible collapsed',
            ),
            MultiFieldPanel(
                [
                    FieldPanel('registration_report_password'),
                    FieldPanel('clear_registration_report_password'),
                    HelpPanel(
                        template="events/includes/registration_report_url_help_panel.html",
                        heading="Report URL",
                    ),
                ],
                heading='Registration Report',
                classname='collapsible collapsed',
            ),
            MultiFieldPanel(
                [
                    FieldPanel('confirmation_template'),
                    FieldPanel('waitlist_template'),
                ],
                heading='Email Templates',
                classname='collapsible collapsed',
            ),
            MultiFieldPanel(
                [
                    InlinePanel('registration_types', label='Registration Types'),
                ],
                heading='Registration Types',
                classname='collapsible collapsed',
            ),
            MultiFieldPanel(
                [
                    FieldPanel("registration_form_template"),
                ],
                heading='Registration Form Template',
                classname='collapsible collapsed',
            ),
            MultiFieldPanel(
                [InlinePanel("invites", label="Invites")],
                heading="Invites",
                classname="collapsible collapsed",
            ),
        ], heading='Registration'),
        ObjectList(promote_panels, heading='Promote'),
        ObjectList(settings_panels, heading='Settings', classname='settings'),
    ])

    search_fields = BasicPageAbstract.search_fields \
        + ContentPage.search_fields \
        + [
            index.FilterField('publishing_date'),
            index.FilterField('event_access'),
        ]

    parent_page_types = ['events.EventListPage']
    subpage_types = ['events.EventRegistrationReportPage']
    templates = 'events/event_page.html'

    class Meta:
        verbose_name = 'Event'
        verbose_name_plural = 'Events'


class EventRegistrationReportPage(RoutablePageMixin, Page):
    """Public-facing registration capacity report for an event.

    Protect this page using Wagtail's built-in privacy / password restriction UI.
    """

    parent_page_types = ["events.EventPage"]
    subpage_types = []

    # Keep the edit UI minimal; password/privacy is managed via Wagtail Settings.
    content_panels = Page.content_panels

    def serve(self, request, *args, **kwargs):
        """Ensure routable subpaths (e.g. /type/<slug>/export.csv) resolve reliably.

        In some setups Wagtail can end up serving this page via the base Page
        implementation, which bypasses RoutablePageMixin's route resolution.
        Explicitly delegating here makes route handling unambiguous.
        """

        return RoutablePageMixin.serve(self, request, *args, **kwargs)

    def _get_event(self):
        return self.get_parent().specific

    @route(r"^$")
    def index(self, request, *args, **kwargs):
        """Landing page showing capacities per registration type."""

        return self.render(request)

    @route(r"^type/(?P<type_slug>[-\w]+)/$")
    def type_registrants(self, request, type_slug: str, *args, **kwargs):
        from django.shortcuts import get_object_or_404
        from django.template.response import TemplateResponse

        from .reporting import (
            attach_answer_cells,
            build_answer_columns,
            filter_registrants_queryset,
            paginate_queryset,
        )

        event = self._get_event()
        rtype = get_object_or_404(event.registration_types, slug=type_slug)

        q = (request.GET.get("q") or "").strip()
        status = (request.GET.get("status") or "").strip().lower()

        registrants = filter_registrants_queryset(event=event, rtype=rtype, q=q, status=status)
        columns = build_answer_columns(event)
        page_obj = paginate_queryset(registrants, request=request, per_page=50)
        attach_answer_cells(page_obj, columns=columns)

        return TemplateResponse(
            request,
            "events/registration_report_type_public.html",
            {
                "page": self,
                "report_page": self,
                "event": event,
                "rtype": rtype,
                "page_obj": page_obj,
                "q": q,
                "status": status,
                "columns": [c.__dict__ for c in columns],
                "report_base_url": self.url,
            },
        )

    @route(r"^type/(?P<type_slug>[-\w]+)/export/?$")
    def type_registrants_csv(self, request, type_slug: str, *args, **kwargs):
        from django.shortcuts import get_object_or_404

        from .reporting import registrants_csv_response
        from .models import Registrant

        event = self._get_event()
        rtype = get_object_or_404(event.registration_types, slug=type_slug)
        registrants = (
            Registrant.objects.filter(event=event, registration_type=rtype)
            .select_related("registration_type", "invite")
            .only(
                "id",
                "created_at",
                "status",
                "first_name",
                "last_name",
                "email",
                "registration_type__name",
                "registration_type__slug",
                "answers",
                "invite_id",
                "invite__email",
            )
            .order_by("created_at")
        )
        return registrants_csv_response(
            request=request,
            event=event,
            registrants_qs=registrants,
            filename_prefix=f"{event.title}-{rtype.slug}",
        )

    def get_context(self, request, *args, **kwargs):
        context = super().get_context(request, *args, **kwargs)

        from .reporting import build_choice_summary_rows, build_type_rows

        event = self._get_event()
        context["event"] = event
        context["type_rows"] = build_type_rows(event)
        context["choice_summary_rows"] = build_choice_summary_rows(event)
        context["report_base_url"] = self.url
        return context

    class Meta:
        verbose_name = "Event registration report"


class RegistrationType(Orderable):
    event = ParentalKey(
        "events.EventPage", related_name="registration_types", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140)
    capacity = models.PositiveIntegerField(null=True, blank=True)
    is_public = models.BooleanField(default=True)
    close_date = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "Overrides the event end as the deadline for this registration type. "
            "Leave blank to close registration when the event ends."
        ),
    )
    custom_confirmation_text = RichTextField(blank=True)

    allow_group_registrations = models.BooleanField(
        default=False,
        help_text="Allow one email to register multiple attendees (guests) for this registration type.",
    )
    max_guest_registrations = models.PositiveIntegerField(
        default=5,
        help_text="Maximum number of additional guests allowed for this registration type (default: 5).",
    )

    # Optional email template overrides for this type (leave blank to use Event defaults)
    confirmation_template_override = models.ForeignKey(
        'events.EmailTemplate',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        help_text='Overrides the event confirmation template for this registration type.',
    )
    waitlist_template_override = models.ForeignKey(
        'events.EmailTemplate',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        help_text='Overrides the event waitlist template for this registration type.',
    )
    reminder_template_override = models.ForeignKey(
        'events.EmailTemplate',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        help_text='Overrides the event reminder template for this registration type.',
    )

    panels = [
        FieldPanel("name"),
        FieldPanel("slug"),
        FieldPanel("capacity"),
        FieldPanel("is_public"),
        FieldPanel("close_date"),
        MultiFieldPanel(
            [
                FieldPanel("allow_group_registrations"),
                FieldPanel("max_guest_registrations"),
            ],
            heading="Group registrations",
            classname="collapsible collapsed",
        ),
        MultiFieldPanel(
            [
                FieldPanel("confirmation_template_override"),
                FieldPanel("waitlist_template_override"),
            ],
            heading="Email templates (optional overrides)",
            help_text="Leave blank to use the Event defaults.",
            classname="collapsible collapsed",
        ),
    ]

    def __str__(self) -> str:
        return f"{self.name}" + (f" (cap {self.capacity})" if self.capacity is not None else "")

    def is_open_for_registration(self, now=None) -> bool:
        return self.event.is_registration_type_open(self, now)


class RegistrationFormField(AbstractFormField):
    CHOICE_LIMIT_FIELD_TYPES = {
        "dropdown",
        "radio",
        "checkboxes",
        "multiselect",
        "conditional_dropdown_other",
        "conditional_multiselect_other",
    }

    FIELD_CHOICES = (
        ("singleline", _("Single line text")),
        ("multiline", _("Multi-line text")),
        ("email", _("Email")),
        ("number", _("Number")),
        ("url", _("URL")),
        ("checkbox", _("Checkbox")),
        ("checkboxes", _("Checkboxes")),
        ("dropdown", _("Drop down")),
        ("multiselect", _("Multiple select")),
        ("radio", _("Radio buttons")),
        ("date", _("Date")),
        ("datetime", _("Date/time")),
        ("hidden", _("Hidden field")),
        ("file", _("File upload")),
        ("conditional_text", _("Conditional text (checkbox + details)")),
        ("conditional_dropdown_other", _("Conditional dropdown (Other + textbox)")),
        ("conditional_multiselect_other", _("Conditional multiselect (Other + textbox)")),
        ("mailchimp_optin", _("Opt-in mailing list (Yes/No)")),
        ("rich_text", _("Rich text block")),
    )
    field_key = models.UUIDField(default=uuid.uuid4, editable=False, unique=True, db_index=True)
    template = ParentalKey(
        "events.RegistrationFormTemplate",
        related_name="fields",
        on_delete=models.CASCADE,
    )

    file_allowed_types = models.CharField(
        max_length=255, blank=True,
        help_text="Allowed extensions (comma-separated), e.g. pdf,docx,png"
    )
    file_max_mb = models.PositiveIntegerField(
        null=True, blank=True,
        help_text="Max file size (MB). Leave blank for no limit."
    )
    rich_text = RichTextField(blank=True)
    choice_limits = models.TextField(
        blank=True,
        help_text='Optional per-choice limits, one per line: "Choice label | 10".',
    )

    field_type = models.CharField(
        max_length=32,
        choices=FIELD_CHOICES,
        default="singleline",
    )

    def __str__(self):
        return self.label or "Untitled field"

    class Rule(models.TextChoices):
        ALL = "all", "All types"
        ONLY = "only", "Only these types"
        EXCEPT = "except", "All except these types"

    visible_rule = models.CharField(max_length=10, choices=Rule.choices, default=Rule.ALL)
    visible_type_slugs = models.TextField(blank=True, help_text="Comma-separated type slugs (e.g., vip,speaker)")

    required_rule = models.CharField(max_length=10, choices=Rule.choices, default=Rule.ALL)
    required_type_slugs = models.TextField(blank=True, help_text="Comma-separated type slugs")

    conditional_label = models.CharField(
        max_length=255,
        blank=True,
        help_text="Label shown for the checkbox. If blank, uses the field's main label.",
    )
    conditional_details_label = models.CharField(
        max_length=255,
        blank=True,
        help_text="Label for the details textbox (shown only when checked).",
    )
    conditional_details_help_text = models.TextField(
        blank=True,
        help_text="Help text shown under the details textbox.",
    )
    conditional_details_required = models.BooleanField(
        default=True,
        help_text="Require details textbox when checkbox is checked.",
    )
    conditional_other_value = models.CharField(
        max_length=120,
        blank=True,
        help_text='Which dropdown value triggers the textbox (default: "Other").',
    )
    conditional_other_label = models.CharField(
        max_length=255,
        blank=True,
        help_text="Label for the textbox shown when 'Other' is selected.",
    )
    conditional_other_help_text = models.TextField(
        blank=True,
        help_text="Help text for the 'Other' textbox.",
    )
    conditional_other_required = models.BooleanField(
        default=True,
        help_text="Require textbox when 'Other' is selected.",
    )
    conditional_parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="conditional_children",
        help_text="Show this field only when the selected question has one of the values below.",
    )
    conditional_parent_values = models.TextField(
        blank=True,
        help_text="Trigger values, one per line. Example: Yes",
    )

    exclude_from_guest_forms = models.BooleanField(
        default=False,
        help_text=(
            "Exclude this question from guest attendee forms when using "
            "multi-registrations (primary + guests)."
        ),
    )

    def clean(self):
        super().clean()
        if self.conditional_parent_id:
            if self.conditional_parent_id == self.id:
                raise ValidationError({"conditional_parent": "A field cannot depend on itself."})
            if self.conditional_parent and self.conditional_parent.template_id != self.template_id:
                raise ValidationError({"conditional_parent": "Choose a field from the same form template."})
            if not self.conditional_parent_values.strip():
                raise ValidationError({"conditional_parent_values": "Enter at least one trigger value."})

        if not self.choice_limits.strip():
            return

        if self.field_type not in self.CHOICE_LIMIT_FIELD_TYPES:
            raise ValidationError({"choice_limits": "Choice limits only apply to choice fields."})

        valid_choices = {x.strip() for x in self.choices.splitlines() if x.strip()}
        seen = set()
        errors = []
        for line in self.choice_limits.splitlines():
            line = line.strip()
            if not line:
                continue
            if "|" not in line:
                errors.append(f'"{line}" must use "Choice label | limit".')
                continue
            label, limit = [part.strip() for part in line.split("|", 1)]
            if label in seen:
                errors.append(f'"{label}" has more than one limit.')
            seen.add(label)
            if label not in valid_choices:
                errors.append(f'"{label}" is not one of this field\'s choices. the choices are: {", ".join(sorted(valid_choices))}')
            try:
                if int(limit) <= 0:
                    raise ValueError
            except ValueError:
                errors.append(f'"{label}" limit must be a positive whole number.')

        if errors:
            raise ValidationError({"choice_limits": errors})

    panels = AbstractFormField.panels + [
        FieldPanel("rich_text"),
        FieldPanel("choice_limits"),
        FieldPanel("exclude_from_guest_forms"),
        MultiFieldPanel(
            [
                FieldPanel("visible_rule"),
                FieldPanel("visible_type_slugs"),
            ],
            heading="Visibility rules",
            classname="collapsible collapsed",
        ),
        MultiFieldPanel(
            [
                FieldPanel("required_rule"),
                FieldPanel("required_type_slugs"),
            ],
            heading="Requiredness rules",
            classname="collapsible collapsed",
        ),
        MultiFieldPanel(
            [
                FieldPanel("conditional_label"),
                FieldPanel("conditional_details_label"),
                FieldPanel("conditional_details_help_text"),
                FieldPanel("conditional_details_required"),
            ],
            heading="Conditional form settings",
            classname="collapsible collapsed",
        ),
        MultiFieldPanel(
            [
                FieldPanel("conditional_other_value"),
                FieldPanel("conditional_other_label"),
                FieldPanel("conditional_other_help_text"),
                FieldPanel("conditional_other_required"),
            ],
            heading="Conditional 'Other' settings",
            classname="collapsible collapsed",
        ),
        MultiFieldPanel(
            [
                FieldPanel("conditional_parent"),
                FieldPanel("conditional_parent_values"),
            ],
            heading="Conditional visibility",
            classname="collapsible collapsed",
        )
    ]


class Invite(Orderable):
    event = ParentalKey("events.EventPage", related_name="invites", on_delete=models.CASCADE)

    email = models.EmailField(blank=True)
    max_uses = models.PositiveIntegerField(default=1)
    used_count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)

    # If filled in, this acts as an allowlist of RegistrationType.slug values (comma-separated).
    # If blank, the invite does not restrict which types are available.
    allowed_type_slugs = models.TextField(blank=True, help_text="Example: vip,speaker")

    token = models.CharField(max_length=64, unique=True, db_index=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    panels = [
        FieldPanel("email"),
        FieldPanel("allowed_type_slugs"),
        FieldPanel("max_uses"),
        FieldPanel("expires_at"),
        FieldPanel("used_count", read_only=True),
        FieldPanel("token", read_only=True),
        HelpPanel(template="events/includes/invite_link_help_panel.html", heading="Invite link"),
    ]

    def save(self, *args, **kwargs):
        if not self.token:
            import secrets
            self.token = secrets.token_urlsafe(24)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Invite for {self.event.title} ({self.email or self.token})"

    def is_valid(self) -> bool:
        """Still usable? (not expired, under max uses)"""
        if self.expires_at and timezone.now() >= self.expires_at:
            return False
        if self.max_uses is not None and self.used_count >= self.max_uses:
            return False
        return True

    def _allowed_set(self):
        # Always compare slugs case-insensitively; RegistrationType.slug is
        # generally lowercase but admin input might not be.
        return {s.strip().lower() for s in (self.allowed_type_slugs or "").split(",") if s.strip()}

    def allows_type_slug(self, slug: str) -> bool:
        s = (slug or "").strip().lower()
        allowed = self._allowed_set()
        if not allowed:
            return True
        return s in allowed


class RegistrationGroup(models.Model):
    """A group of one or more Registrants created by a single primary email.

    Used to support "register multiple guests" while still creating one
    Registrant row per attendee.
    """

    event = models.ForeignKey(
        "events.EventPage",
        on_delete=models.CASCADE,
        related_name="registration_groups",
    )
    registration_type = models.ForeignKey(
        "events.RegistrationType",
        on_delete=models.PROTECT,
        related_name="registration_groups",
    )
    primary_email = models.EmailField()

    # Self-service management token for group management.
    manage_token_hash = models.CharField(max_length=64, blank=True, editable=False, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True)

    def ensure_manage_token(self) -> str:
        """Generate and persist a new token if missing; returns the *raw* token."""

        if self.manage_token_hash:
            return ""

        import secrets
        import hashlib

        raw = secrets.token_urlsafe(32)
        self.manage_token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        self.save(update_fields=["manage_token_hash"])
        return raw

    @staticmethod
    def hash_manage_token(raw_token: str) -> str:
        import hashlib

        return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()

    def __str__(self) -> str:
        return f"Group {self.pk} for {self.event.title} ({self.primary_email})"


class Registrant(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CONFIRMED = "confirmed", "Confirmed"
        WAITLISTED = "waitlisted", "Waitlisted"
        CANCELLED = "cancelled", "Cancelled"

    event = models.ForeignKey("events.EventPage", on_delete=models.CASCADE, related_name="registrants")
    registration_type = models.ForeignKey(RegistrationType, on_delete=models.PROTECT, related_name="registrants")
    group = models.ForeignKey(
        "events.RegistrationGroup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="registrants",
    )
    email = models.EmailField()
    first_name = models.CharField(max_length=120, blank=True)
    last_name = models.CharField(max_length=120, blank=True)

    # Store dynamic answers + uploaded docs metadata
    answers = models.JSONField(default=dict, blank=True)
    uploaded_document_ids = models.JSONField(default=list, blank=True)

    invite = models.ForeignKey(Invite, null=True, blank=True, on_delete=models.SET_NULL, related_name="registrants")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    attended = models.BooleanField(default=False)

    # Self-service management token for a "manage your registration" link.
    # Stored hashed so leaked DB dumps don't expose usable tokens.
    manage_token_hash = models.CharField(max_length=64, blank=True, editable=False, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True)

    def ensure_manage_token(self) -> str:
        """Generate and persist a new token if missing; returns the *raw* token.

        Raw token is only returned at generation time and is intended to be
        embedded into the confirmation email.
        """

        if self.manage_token_hash:
            return ""

        import secrets
        import hashlib

        raw = secrets.token_urlsafe(32)
        self.manage_token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        self.save(update_fields=["manage_token_hash"])
        return raw

    @staticmethod
    def hash_manage_token(raw_token: str) -> str:
        import hashlib

        return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()

    def __str__(self) -> str:
        return f"{self.email} @ {self.event.title} ({self.registration_type.name})"

    def confirm_with_capacity(self) -> bool:
        """
        Try to confirm respecting capacity. If capacity is None, always confirm.
        Uses an atomic update on the type to avoid race conditions.
        """
        if self.registration_type.capacity is None:
            self.status = Registrant.Status.CONFIRMED
            self.save(update_fields=["status"])
            return True

        with transaction.atomic():
            rt = RegistrationType.objects.select_for_update().get(pk=self.registration_type_id)
            confirmed_count = Registrant.objects.filter(
                registration_type_id=self.registration_type_id,
                status=Registrant.Status.CONFIRMED
            ).count()

            if confirmed_count < (rt.capacity or 0):
                self.status = Registrant.Status.CONFIRMED
                self.save(update_fields=["status"])
                return True

            self.status = Registrant.Status.WAITLISTED
            self.save(update_fields=["status"])
            return False


@register_snippet
class EmailTemplate(PreviewableMixin, models.Model):
    title = models.CharField(max_length=120)
    subject = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    # Body supports rich content + optional placeholder merge fields
    body = StreamField(
        [
            ("heading", blocks.StructBlock(
                [
                    ("text", blocks.CharBlock(required=True, max_length=200)),
                    (
                        "level",
                        blocks.ChoiceBlock(
                            choices=[("h1", "H1"), ("h2", "H2"), ("h3", "H3")],
                            default="h2",
                            required=True,
                        ),
                    ),
                ],
                icon="title",
                label="Heading",
            )),
            (
                "paragraph",
                blocks.RichTextBlock(features=["bold", "italic", "link", "ul", "ol"]),
            ),
            (
                "button",
                blocks.StructBlock(
                    [
                        ("text", blocks.CharBlock(required=True, max_length=64)),
                        ("url", blocks.URLBlock(required=True)),
                    ],
                    icon="link",
                    label="Button",
                ),
            ),
            (
                "image",
                blocks.StructBlock(
                    [
                        ("image", ImageChooserBlock(required=False)),
                        ("image_url", blocks.URLBlock(required=False, help_text="Use if you can't choose an image.")),
                        ("alt", blocks.CharBlock(required=False, max_length=200)),
                        (
                            "alignment",
                            blocks.ChoiceBlock(
                                choices=[("left", "Left"), ("center", "Center"), ("right", "Right")],
                                default="center",
                                required=True,
                            ),
                        ),
                        ("max_width", blocks.IntegerBlock(required=False, help_text="In pixels (e.g., 560).")),
                        ("link", blocks.URLBlock(required=False)),
                    ],
                    icon="image",
                    label="Image",
                ),
            ),
            ("divider", blocks.StaticBlock(icon="horizontalrule", label="Divider")),
            (
                "answers",
                blocks.StaticBlock(icon="list-ul", label="Registrant Answers"),
            ),
            (
                "attachment_hint",
                blocks.StructBlock(
                    [
                        ("note", blocks.TextBlock(required=False)),
                    ],
                    icon="paperclip",
                    label="Attachment Hint (non‑rendered)",
                ),
            ),
        ],
        use_json_field=True,
    )

    panels = [
        FieldPanel('title'),
        FieldPanel('subject'),
        FieldPanel('body'),
        HelpPanel(template="events/admin/emailtemplate_mergevars_help.html", heading="Available merge variables"),
    ]

    def __str__(self):
        return self.title

    # Wagtail preview support (shows a Preview button in the snippet editor)
    preview_modes = [
        ("email", "Email"),
    ]

    def serve_preview(self, request, mode_name):
        """Render a realistic email preview in the admin.

        We reuse the exact same HTML renderer used for actual sends, but with
        sample context values (event/registrant/type) so merge vars resolve.
        """

        from .email_rendering import render_streamfield_email_html
        from django.utils import timezone

        class _DummySite:
            root_url = request.build_absolute_uri("/").rstrip("/")

        class _DummyEvent:
            title = "Sample Event"
            publishing_date = timezone.now()
            event_end = timezone.now()
            time_zone = "America/Toronto"

            @property
            def time_zone_label(self):
                return "EST (UTC–05:00)"

            event_format = "virtual"
            location_name = ""

            def location_string(self):
                return ""

            def location_map_url(self):
                return ""

            @property
            def event_start_time_utc(self):
                return self.publishing_date

            @property
            def event_end_time_utc(self):
                return self.event_end

            def get_site(self):
                return _DummySite()

        class _DummyRegistrant:
            first_name = "Jane"
            email = "jane@example.com"

        class _DummyType:
            name = "General"

        base = request.build_absolute_uri("/").rstrip("/")
        manage_url = f"{base}/events/sample-event/register/manage/?rid=123&t=sample"

        ctx = {
            "event": _DummyEvent(),
            "registrant": _DummyRegistrant(),
            "registration_type": _DummyType(),
            "confirmed": True,
            "status_label": "Confirmed",
            "manage_url": manage_url,
        }

        html, _text = render_streamfield_email_html(template_obj=self, ctx=ctx)
        return HttpResponse(html)


class EmailCampaign(models.Model):
    event = models.ForeignKey(EventPage, on_delete=models.CASCADE, related_name='email_campaigns')
    template = models.ForeignKey(EmailTemplate, on_delete=models.PROTECT)
    scheduled_for = models.DateTimeField()
    sent_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    # Audience filters
    include_statuses = models.TextField(
        blank=True,
        default="",
        help_text='Comma-separated registrant statuses (e.g. "confirmed,waitlisted"). Leave blank for all.',
    )
    include_type_slugs = models.TextField(
        blank=True,
        default="",
        help_text='Comma-separated registration type slugs (e.g. "general,student"). Leave blank for all.',
    )
    test_recipient_emails = models.TextField(
        blank=True,
        default="",
        help_text=(
            "Comma-, semicolon-, or newline-separated email addresses for test sends. "
            "These addresses are never included in scheduled campaign sends."
        ),
    )
    # Optional single attachment via Wagtail Documents
    attachment = models.ForeignKey('wagtaildocs.Document', null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    panels = [
        FieldPanel('event'),
        FieldPanel('template'),
        EmailCampaignPreviewPanel(),
        FieldPanel('scheduled_for'),
        FieldPanel('sent_at'),
        FieldPanel('completed_at'),
        FieldPanel('include_type_slugs'),
        FieldPanel('include_statuses'),
        FieldPanel('test_recipient_emails'),
        EmailCampaignTestSendPanel(),
        FieldPanel('attachment'),
    ]

    def get_include_statuses(self) -> list[str]:
        return _split_tokens(self.include_statuses)

    def get_include_type_slugs(self) -> list[str]:
        return _split_slugs(self.include_type_slugs)


class EmailCampaignSend(models.Model):
    """Tracks delivery of an EmailCampaign to a Registrant.

    This makes campaign execution idempotent: recurring jobs can safely run
    without re-sending to the same person.
    """

    campaign = models.ForeignKey(
        EmailCampaign, on_delete=models.CASCADE, related_name="sends"
    )
    registrant = models.ForeignKey(
        "events.Registrant", on_delete=models.CASCADE, related_name="campaign_sends"
    )
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["campaign", "registrant"],
                name="uniq_events_emailcampaignsend_campaign_registrant",
            )
        ]


@register_snippet
class RegistrationFormTemplate(PreviewableMixin, ClusterableModel):
    title = models.CharField(max_length=120, unique=True)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    panels = [
        FieldPanel("title"),
        FieldPanel("description"),
        MultiFieldPanel(
            [
                RegistrationFormFieldPanel("fields", label="Fields"),
            ],
            heading="Form Fields",
            classname="js-registration-fields-inline"
        ),
    ]

    def __str__(self):
        return self.title

    preview_modes = [
        ("form", "Form"),
    ]

    def serve_preview(self, request, mode_name):
        from django.template.response import TemplateResponse
        from types import SimpleNamespace
        from .forms import build_dynamic_form

        event = SimpleNamespace(
            pk=None,
            title=f"{self.title} Preview",
            registration_form_template=self,
        )
        reg_type = SimpleNamespace(name="Preview", slug="preview")
        form_class = build_dynamic_form(
            event,
            reg_type,
            include_honeypot=False,
            include_invisible_fields=True,
        )

        return TemplateResponse(
            request,
            "events/admin/registration_form_template_preview.html",
            {
                "template": self,
                "event": event,
                "reg_type": reg_type,
                "form": form_class(),
            },
        )
