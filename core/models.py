from bs4 import BeautifulSoup
from django.conf import settings
from django.contrib import messages
from django.db import models
from django.db.models.fields import CharField
from django.http import JsonResponse, HttpResponseForbidden
from django.http.response import Http404
from django.utils.functional import cached_property
from django.shortcuts import render, redirect
from mediavalet.panels import MediaValetImageChooserPanel
from modelcluster.fields import ParentalKey, ParentalManyToManyField
from core.routers import RouterServeMixin
from search.filters import (
    # AuthorFilterField,
    ParentalManyToManyFilterField,
)
from streams.blocks import (
    AccordionBlock,
    AccordionModuleBlock,
    AdditionalDisclaimerBlock,
    AdditionalImageBlock,
    AddtionalPagesBlock,
    ExtractBlock,
    ParagraphBlock,
    ReadMoreBlock,
    BlockQuoteBlock,
    EmbeddedMultimediaBlock,
    EmbeddedVideoBlock,
    ExternalQuoteBlock,
    ExternalVideoBlock,
    FounderLetterBlock,
    HeroLinkBlock,
    HeroDocumentBlock,
    ImageBlock,
    ImageScrollBlock,
    AutoPlayVideoBlock,
    ButtonBlock,
    ImageFullBleedBlock,
    InteractiveChartBlock,
    ChartBlock,
    PersonsListBlock,
    PublicationsListBlock,
    PosterBlock,
    PullQuoteLeftBlock,
    PullQuoteRightBlock,
    RecommendedBlock,
    SliderGalleryBlock,
    TableStreamBlockV2,
    TextBackgroundBlock,
    TextBorderBlock,
    TimelineGalleryBlock,
    TooltipBlock,
    TweetBlock,
    AnniversaryVideoTextBlock,
    InlineVideoBlock,
    HighlightTitleBlock,
    LineBreakBlock,
    FilesBlock,
    SovereignCanadaRationaleBlock,
    SovereignCanadaDashboardBlock,
    CollapsibleParagraphBlock,
    NewsletterSubscriptionBlock,
    NewsletterSignupCTABlock,
    AnniversarySubscribeBlock,
    PromotionBlockStreamBlock,
    TextColumnsBlock,
    StatsBlock,
    ImageTextBlock,
    CTAImageBlock,
    AltHeroBlock,
    SplitHeroBlock,
    PrimaryHeroBlock,
    HorizontalTabsBlock,
    TextCardGridBlock,
    VideoCarouselBlock,
    FormSectionBlock,
    GeneralInquiryBlock,
    ProgramSpotlightBlock,
    ProgramGridBlock,
    ProgramsCarouselBlock,
    ExpertsGridBlock,
    ExpertsCarouselBlock,
    ResourceCarouselBlock,
    ResourceBentoBlock,
    EventsCarouselBlock,
    NewsCarouselBlock,
    NewsGridBlock,
    TrendingIssuesBlock,
    JobsListBlock,
    VideoTextBlock,
    BannerBlock,
    GalleryTextBlock,
    SupportingMaterialsBlock,
    ComposableTabsBlock,
    FacetedListingBlock,
)
from uploads.models import DocumentUpload
from utils.email_utils import send_email, extract_errors_as_string
from utils.auth_utils import build_auth0_authorization_url, decode_and_verify
from wagtail.admin.panels import (
    FieldPanel,
    InlinePanel,
    MultiFieldPanel,
    PageChooserPanel,
    TitleFieldPanel,
)
from wagtail.admin.widgets import AdminPageChooser
from wagtailmedia.edit_handlers import MediaChooserPanel
from .panels import QRCodePanel
from wagtail import blocks
from wagtail.fields import RichTextField, StreamField
from wagtail.models import Orderable, Page, Collection
from wagtail.url_routing import RouteResult
from wagtail.contrib.routable_page.models import RoutablePageMixin, route
from wagtail.documents.blocks import DocumentChooserBlock
from wagtail.documents.models import Document
from wagtail.images.blocks import ImageChooserBlock
from wagtail.search import index
from wagtail.admin.forms import WagtailAdminPageForm
from wagtail.snippets.models import register_snippet
from .forms import Think7AbstractUploadForm, FacilityRentalInquiryForm
from .emailing import send_facility_rental_confirmation_email, send_facility_rental_email
from .models_settings import EmailFormSettings
import math


def _extract_person_ids_from_persons_list_block(block_value):
    ids = []
    for child in block_value.get("persons", []):
        if child.block_type == "person" and child.value:
            ids.append(child.value.id)
    return sorted(set(ids))


def get_cohort_person_ids_from_body(body, cohort_label):
    target = (cohort_label or "").strip().lower()
    ids = []

    for block in body:
        if block.block_type != "persons_list_block":
            continue

        v = block.value
        cohort = (v.get("cohort") or "").strip().lower()
        title = (v.get("title") or "").strip().lower()

        if cohort == target or title == target:
            ids = ids + _extract_person_ids_from_persons_list_block(v)

    return ids


@staticmethod
def build_alumni_theme_people_map(alumni_person_ids):
    from collections import defaultdict
    from people.models import PersonPage
    from publications.models import PublicationPage
    if not alumni_person_ids:
        return {"themes": [], "theme_to_person_ids": {}}

    # Live, public pages only — a draft person must never surface (BugHerd #444).
    alumni_qs = PersonPage.objects.live().public().filter(id__in=alumni_person_ids)
    person_map = {p.id: p for p in alumni_qs}

    papers_qs = (
        PublicationPage.objects.public()
        .filter(publication_type__title="Working Paper")
        .filter(authors__author__in=alumni_qs)
        .distinct()
        .prefetch_related(
            models.Prefetch(
                "authors",
                queryset=ContentPageAuthor.objects.select_related("author").order_by("sort_order"),
            ),
            "topics",
            "topics__program_theme",
        )
    )

    theme_to_people = defaultdict(set)
    themes = {}

    for paper in papers_qs:
        paper_author_ids = {rel.author_id for rel in paper.authors.all() if rel.author_id in alumni_person_ids}

        for topic in paper.topics.all():
            theme = getattr(topic, "program_theme", None)
            if not theme:
                continue

            themes[theme.id] = {"id": theme.id, "title": theme.title, "slug": theme.slug}
            for pid in paper_author_ids:
                theme_to_people[theme.id].add(pid)

    # finalize
    themes_list = sorted(themes.values(), key=lambda t: (t["title"] or "").lower())
    theme_to_person_ids = {str(tid): sorted(pids) for tid, pids in theme_to_people.items()}

    def last_name_key(pid):
        p = person_map.get(pid)
        if not p:
            return ''
        last = getattr(p, 'last_name', None)
        if last:
            return last.strip().lower()
        parts = (p.title or '').strip().split()
        return parts[-1].lower() if parts else ''

    themes_list = sorted(themes.values(), key=lambda t: (t["title"] or "").lower())
    theme_to_person_ids = {str(tid): sorted(list(pids), key=last_name_key) for tid, pids in theme_to_people.items()}
    return {"themes": themes_list, "theme_to_person_ids": theme_to_person_ids}


@staticmethod
def build_theme_topic_papers_dataset(papers_qs):
    from django.utils.text import slugify

    themes = {}

    for paper in papers_qs:
        author_names = [rel.author.title for rel in paper.authors.all() if rel.author]

        year = None
        if getattr(paper, "publication_date", None):
            year = paper.publication_date.year
        elif getattr(paper, "first_published_at", None):
            year = paper.first_published_at.year

        paper_payload = {
            "id": paper.id,
            "title": paper.title,
            "url": paper.url,
            "year": year,
            "authors": author_names,
        }

        for topic in paper.topics.all():
            theme = getattr(topic, "program_theme", None)
            if not theme:
                continue

            theme_entry = themes.get(theme.id)
            if not theme_entry:
                theme_entry = {
                    "id": theme.id,
                    "title": theme.title,
                    "slug": getattr(theme, "slug", None) or slugify(theme.title),
                    "topics": {},
                }
                themes[theme.id] = theme_entry

            topics_map = theme_entry["topics"]
            topic_entry = topics_map.get(topic.id)
            if not topic_entry:
                topic_entry = {
                    "id": topic.id,
                    "title": topic.title,
                    "slug": getattr(topic, "slug", None) or slugify(topic.title),
                    "papers": [],
                    "_paper_ids": set(),  # internal dedupe per topic
                }
                topics_map[topic.id] = topic_entry

            if paper.id not in topic_entry["_paper_ids"]:
                topic_entry["_paper_ids"].add(paper.id)
                topic_entry["papers"].append(paper_payload)

    theme_list = list(themes.values())
    theme_list.sort(key=lambda t: t["title"].lower())

    for t in theme_list:
        topic_list = list(t["topics"].values())
        topic_list.sort(key=lambda x: x["title"].lower())

        for tp in topic_list:
            tp.pop("_paper_ids", None)
            tp["papers"].sort(
                key=lambda p: ((p["year"] or 0), p["title"].lower()),
                reverse=True,
            )

        t["topics"] = topic_list

    return {"themes": theme_list}


class BasicPageAbstract(models.Model):
    """Page with subtitle."""

    # Body StreamField blocks
    body_default_blocks = [
        ('block_quote', BlockQuoteBlock()),
        ('button', ButtonBlock()),
        ('embedded_multimedia', EmbeddedMultimediaBlock()),
        ('embedded_video', EmbeddedVideoBlock()),
        ('image', ImageBlock()),
        ('inline_video', InlineVideoBlock(page_type='multimedia.MultimediaPage')),
        ('paragraph', ParagraphBlock()),
        ('slider_gallery', SliderGalleryBlock()),
        ('table_v2', TableStreamBlockV2()),
        ('text_background_block', TextBackgroundBlock(
            features=['bold', 'italic', 'link'],
        )),
        ('persons_list_block', PersonsListBlock()),
        ('publications_list_block', PublicationsListBlock()),
        ('additional_pages_block', AddtionalPagesBlock()),
        ('files_block', FilesBlock()),
        ('collapsible_paragraph_block', CollapsibleParagraphBlock()),
        ('promotion_block_stream_block', PromotionBlockStreamBlock()),
        # Newsletter blocks are placeable on EVERY body, not just tab panels
        # (BugHerd #93) — pages with standalone body lists (Home, Theme) carry
        # them separately.
        ('newsletter_subscription', NewsletterSubscriptionBlock()),
        ('newsletter_signup_cta', NewsletterSignupCTABlock()),
        ('interactive_chart', InteractiveChartBlock()),
    ]

    body_accordion_block = ('accordion', AccordionBlock())
    body_accordion_module_block = ('accordion_module', AccordionModuleBlock())
    body_text_columns_block = ('text_columns', TextColumnsBlock())
    body_stats_block = ('stats', StatsBlock())
    body_image_text_block = ('image_text', ImageTextBlock())
    body_cta_image_block = ('cta_image', CTAImageBlock())
    body_alt_hero_block = ('alt_hero', AltHeroBlock())
    body_split_hero_block = ('split_hero', SplitHeroBlock())
    body_primary_hero_block = ('primary_hero', PrimaryHeroBlock())
    body_horizontal_tabs_block = ('horizontal_tabs', HorizontalTabsBlock())
    body_text_card_grid_block = ('text_card_grid', TextCardGridBlock())
    body_video_carousel_block = ('video_carousel', VideoCarouselBlock())
    body_program_spotlight_block = ('program_spotlight', ProgramSpotlightBlock())
    body_program_grid_block = ('program_grid', ProgramGridBlock())
    body_programs_carousel_block = ('programs_carousel', ProgramsCarouselBlock())
    body_experts_grid_block = ('experts_grid', ExpertsGridBlock())
    body_experts_carousel_block = ('experts_carousel', ExpertsCarouselBlock())
    body_resource_carousel_block = ('resource_carousel', ResourceCarouselBlock())
    body_resource_bento_block = ('resource_bento', ResourceBentoBlock())
    body_events_carousel_block = ('events_carousel', EventsCarouselBlock())
    body_trending_issues_block = ('trending_issues', TrendingIssuesBlock())
    body_jobs_list_block = ('jobs_list', JobsListBlock())
    body_news_grid_block = ('news_grid', NewsGridBlock())
    body_news_carousel_block = ('news_carousel', NewsCarouselBlock())
    body_composable_tabs_block = ('composable_tabs', ComposableTabsBlock())
    body_faceted_listing_block = ('faceted_listing', FacetedListingBlock())
    body_form_block = ('form', FormSectionBlock())
    body_general_inquiry_block = ('general_inquiry_form', GeneralInquiryBlock())
    body_video_text_block = ('video_text', VideoTextBlock())
    body_banner_block = ('banner', BannerBlock())
    body_gallery_text_block = ('gallery_text', GalleryTextBlock())
    body_supporting_materials_block = ('supporting_materials', SupportingMaterialsBlock())
    body_autoplay_video_block = ('autoplay_video', AutoPlayVideoBlock())
    body_chart_block = ('chart', ChartBlock())
    body_embedded_tiktok_block = ('embedded_tiktok', blocks.URLBlock(
        help_text='Paste the link to the video here. It should look like this: https://www.tiktok.com/@who/video/6805515697175792901',
        required=True,
    ))
    body_external_quote_block = ('external_quote', ExternalQuoteBlock())
    body_external_video_block = ('external_video', ExternalVideoBlock())
    body_extract_block = ('extract', ExtractBlock())
    body_highlight_title_block = ('highlight_title', HighlightTitleBlock())
    body_image_full_bleed_block = ('image_full_bleed', ImageFullBleedBlock())
    body_image_scroll_block = ('image_scroll', ImageScrollBlock())
    body_poster_block = ('poster_block', PosterBlock(required=True, page_type='publications.PublicationPage'))
    body_pull_quote_left_block = ('pull_quote_left', PullQuoteLeftBlock())
    body_pull_quote_right_block = ('pull_quote_right', PullQuoteRightBlock())
    body_read_more_block = ('read_more', ReadMoreBlock())
    body_recommended_block = ('recommended', RecommendedBlock())
    body_text_border_block = ('text_border_block', TextBorderBlock())
    body_tool_tip_block = ('tool_tip', TooltipBlock())
    body_tweet_block = ('tweet', TweetBlock())
    additional_image_block = ('additional_image', AdditionalImageBlock())
    additional_disclaimer_block = ('additional_disclaimer', AdditionalDisclaimerBlock())
    line_break_block = ('linebreak', LineBreakBlock())
    newsletter_subscription_block = ('newsletter_subscription', NewsletterSubscriptionBlock())
    newsletter_signup_cta_block = ('newsletter_signup_cta', NewsletterSignupCTABlock())

    # The full DS module library, available on EVERY body (BugHerd #116
    # follow-ups) — content entry composes any page type with any module.
    # Pages that override `body` and restate one of these tuples are fine:
    # StreamBlock collapses duplicate names to one child.
    body_module_blocks = [
        body_composable_tabs_block,
        body_faceted_listing_block,
        body_alt_hero_block,
        body_split_hero_block,
        body_primary_hero_block,
        body_accordion_module_block,
        body_text_columns_block,
        body_stats_block,
        body_image_text_block,
        body_cta_image_block,
        body_banner_block,
        body_text_card_grid_block,
        body_video_carousel_block,
        body_video_text_block,
        body_gallery_text_block,
        body_supporting_materials_block,
        body_horizontal_tabs_block,
        body_program_spotlight_block,
        body_program_grid_block,
        body_programs_carousel_block,
        body_experts_grid_block,
        body_experts_carousel_block,
        body_resource_carousel_block,
        body_resource_bento_block,
        body_events_carousel_block,
        body_news_carousel_block,
        body_news_grid_block,
        body_trending_issues_block,
        body_jobs_list_block,
        body_form_block,
        body_general_inquiry_block,
    ]

    body = StreamField(
        # Defaults + the DS module library — modules are placeable on every
        # page type's body (BugHerd #116 follow-up: events/experts and the
        # other archive pages previously offered the content blocks only).
        body_default_blocks + body_module_blocks,
        blank=True,
        use_json_field=True,
    )
    hero_link = StreamField(
        [
            ('hero_link', HeroLinkBlock()),
            ('hero_document', HeroDocumentBlock()),
        ],
        blank=True,
        help_text='Text with link to url, email or document and optional icon that appears below the page title in the hero section.',
        use_json_field=True,
    )
    image_hero = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Hero Image',
        help_text='A large image to be displayed prominently on the page.',
    )
    image_banner = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Banner Image',
        help_text='A banner image to be displayed as background of the hero section.',
    )
    submenu = models.ForeignKey(
        'menus.Menu',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Submenu',
        help_text='Select a submenu to appear in the right section of the hero.',
    )
    subtitle = RichTextField(blank=True, null=False, features=['bold', 'italic', 'link'])

    @property
    def body_snippet(self):
        snippet = ''
        for i in range(5):
            try:
                snippet = BeautifulSoup(self.body[i].value.source, "html.parser").get_text()
                break
            except AttributeError:
                continue
            except IndexError:
                break
        if self.body:
            return snippet[:350] if len(snippet) > 350 else snippet
        else:
            return snippet

    @property
    def image_hero_url(self):
        if self.specific.image_feature:
            return self.specific.image_feature.get_rendition('fill-520x390').url
        if self.image_hero:
            return self.image_hero.get_rendition('fill-520x390').url
        return ''

    @property
    def word_count(self):
        count = 0
        for block in self.body:
            if block.block_type == 'paragraph':
                count += len(str(block.value).split())
        return count

    @property
    def read_time(self):
        read_time = 1
        if self.word_count > 0:
            read_time = int(math.ceil(self.word_count / 325))
        return read_time

    @property
    def has_publications_list_block(self):
        for block in self.body:
            if block.block_type == 'publications_list_block':
                return True
        return False

    # Override content_panels to put the title panel within a MultiFieldPanel
    title_panel = MultiFieldPanel(
        [
            TitleFieldPanel('title'),
            FieldPanel('subtitle'),
        ],
        heading='Title',
        classname='collapsible'
    )
    hero_link_panel = MultiFieldPanel(
        [
            FieldPanel('hero_link'),
        ],
        heading='Hero Link',
        classname='collapsible collapsed'
    )
    body_panel = MultiFieldPanel(
        [
            FieldPanel('body'),
        ],
        heading='Body',
        classname='collapsible collapsed'
    )
    images_panel = MultiFieldPanel(
        [
            MediaValetImageChooserPanel('image_hero'),
            MediaValetImageChooserPanel('image_banner'),
        ],
        heading='Images',
        classname='collapsible collapsed',
    )
    submenu_panel = MultiFieldPanel(
        [
            FieldPanel('submenu'),
        ],
        heading='Submenu',
        classname='collapsible collapsed',
    )
    qr_code_panel = QRCodePanel(heading='QR Code')

    search_fields = [
        index.SearchField('body'),
        index.SearchField('subtitle'),
    ]

    class Meta:
        abstract = True


class FeatureablePageAbstract(models.Model):
    feature_subtitle = models.CharField(blank=True, max_length=500)
    feature_title = models.CharField(blank=True, max_length=255)
    image_feature = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Feature image',
        help_text='Image used when featuring on landing pages such as the home page',
    )
    feature_url = models.URLField(blank=True)

    feature_panel = MultiFieldPanel(
        [
            FieldPanel('feature_title'),
            FieldPanel('feature_subtitle'),
            MediaValetImageChooserPanel('image_feature'),
            FieldPanel('feature_url'),
        ],
        heading='Feature Information',
        classname='collapsible collapsed',
    )

    class Meta:
        abstract = True


class SearchablePageAbstract(models.Model):
    search_terms = StreamField(
        [
            ('search_term', blocks.CharBlock()),
        ],
        blank=True,
        help_text='A list of search terms for which this page will be elevated in the search results.',
        use_json_field=True,
    )
    search_result_description = models.CharField(
        blank=True,
        null=True,
        max_length=1024,
        help_text='Text that is displayed when this page appears in search results')
    exclude_from_search = models.BooleanField(default=False)

    search_panel = MultiFieldPanel(
        [
            FieldPanel('search_terms'),
            FieldPanel('search_result_description'),
            FieldPanel('exclude_from_search'),
        ],
        heading='Search',
        classname='collapsible collapsed',
    )

    search_fields = [
        index.SearchField('search_terms'),
        index.FilterField('exclude_from_search'),
    ]

    class Meta:
        abstract = True


class ShareablePageAbstract(models.Model):
    social_title = models.CharField(blank=True, max_length=255)
    social_description = models.CharField(blank=True, max_length=255)
    image_social = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Social image',
        help_text='An image that is used when sharing on social media.',
    )

    social_panel = MultiFieldPanel(
        [
            FieldPanel('social_title'),
            FieldPanel('social_description'),
            MediaValetImageChooserPanel('image_social'),
        ],
        heading='Social Media',
        classname='collapsible collapsed',
    )

    class Meta:
        abstract = True


def _template_ancestors(name):
    """The templates ``name`` extends, nearest first (stops at a dynamic
    ``{% extends %}``)."""
    from django.template.loader import get_template
    from django.template.loader_tags import ExtendsNode
    ancestors = []
    while True:
        nodes = get_template(name).template.nodelist.get_nodes_by_type(ExtendsNode)
        parent = nodes[0].parent_name.var if nodes else None
        if not isinstance(parent, str):
            return ancestors
        ancestors.append(parent)
        name = parent


class ThemeablePageAbstract(models.Model):
    class Surface(models.TextChoices):
        LIGHT = ('light', 'Light')
        DARK = ('dark', 'Dark')

    theme = models.ForeignKey(
        'core.Theme',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    surface = models.CharField(
        max_length=8,
        choices=Surface.choices,
        default=Surface.LIGHT,
        help_text="Default light/dark surface for this page. Modules inherit it "
                  "unless they set their own surface. (Brand surfaces like the "
                  "podcast/DPH tints are applied automatically by page type.)",
    )

    theme_panel = MultiFieldPanel(
        [
            FieldPanel('theme'),
        ],
        heading='Theme',
        classname='collapsible collapsed',
    )

    # Separate panel so the author light/dark control is exposed only on pages
    # where it's a real choice (authored/composed bodies, e.g. BasicPage,
    # ProjectPage). Fixed-design CPT singles/archives keep the `surface` field
    # (defaults light) but DON'T include this panel — their templates set each
    # section's surface, which overrides the page default locally.
    surface_panel = MultiFieldPanel(
        [
            FieldPanel('surface'),
        ],
        heading='Surface (light / dark)',
        classname='collapsible collapsed',
    )

    def get_theme_dir(self):
        if self.theme:
            return self.theme.name.lower().replace(' ', '_').replace("-", '_')
        return ''

    def themed_template(self, name, standard):
        """The page's legacy theme fork ``themes/<dir>/<name>`` when the page
        carries a theme AND that template exists, else ``standard``.

        CIGI asked for the converted special-design content pages to go back
        to their pre-redesign designs (sync 2026-09-21; the set is the themed
        articles, episodes, series homes and the one themed event). The
        existence check keeps a theme with no fork for this page type on the
        DS template instead of raising TemplateDoesNotExist — Responsible
        Technology and the Indigenous Lands person page never had one.
        """
        if not self.theme:
            return standard
        from django.template import TemplateDoesNotExist
        from django.template.loader import get_template
        fork = f'themes/{self.get_theme_dir()}/{name}'
        try:
            get_template(fork)
        except TemplateDoesNotExist:
            return standard
        return fork

    # The fork name a page type routes through themed_template() in its
    # get_template (ArticlePage, MultimediaPage, EventPage); None = no fork.
    legacy_fork_template = None

    def theme_fork_template(self):
        """The theme fork get_template routes this page to, or None. A page
        type that picks its fork another way (ProjectPage) overrides this
        and calls it from its own get_template."""
        if not self.legacy_fork_template:
            return None
        return self.themed_template(self.legacy_fork_template, None)

    @property
    def renders_legacy_fork(self):
        """True when this page renders a pre-redesign theme fork, so its
        StreamField blocks pick their streams/legacy/ templates (John,
        BugHerd #522: a Data Value Series chart came out as a bare DS figure
        with no fixed-width container). Asks theme_fork_template() — the
        same routing get_template uses — so Responsible Technology (theme,
        no fork) and unthemed pages stay DS. A fork that extends the page
        type's own DS single (the DPH event) is a DS hybrid, not a legacy
        design. The Think 7 site's event/project templates, which
        get_template checks first, aren't considered: no themed Think 7
        event or project exists.
        """
        fork = self.theme_fork_template()
        return bool(fork) and self.template not in _template_ancestors(fork)

    class Meta:
        abstract = True


class HeroContentTogglesAbstract(models.Model):
    """Author on/off toggles for the content-hero sections (Article/Opinion,
    Event, Publication, Video). Default ON, except the banner on Events and
    Publications (opt-in; BugHerd #520) — turning one off makes the presenter
    drop that section (templates render each section only when its data is
    present, so no template branching is needed). Breadcrumb + title are always on.
    """
    show_hero_banner = models.BooleanField(default=True, verbose_name='Show image banner')
    show_hero_topics = models.BooleanField(default=True, verbose_name='Show topic pills')
    show_hero_excerpt = models.BooleanField(default=True, verbose_name='Show excerpt')
    show_hero_byline = models.BooleanField(default=True, verbose_name='Show byline (authors)')
    show_hero_date = models.BooleanField(default=True, verbose_name='Show date')
    show_hero_share = models.BooleanField(default=True, verbose_name='Show share links')
    show_hero_action = models.BooleanField(default=True, verbose_name='Show action (audio / download / register / location / link)')

    hero_options_panel = MultiFieldPanel(
        [
            FieldPanel('show_hero_banner'),
            FieldPanel('show_hero_topics'),
            FieldPanel('show_hero_excerpt'),
            FieldPanel('show_hero_byline'),
            FieldPanel('show_hero_date'),
            FieldPanel('show_hero_share'),
            FieldPanel('show_hero_action'),
        ],
        heading='Hero sections',
        classname='collapsible collapsed',
    )

    class Meta:
        abstract = True


class HeroExpertTogglesAbstract(models.Model):
    """Author on/off toggles for the Expert Bio hero sections. Headshot + name
    always on."""
    show_hero_breadcrumb = models.BooleanField(default=True, verbose_name='Show breadcrumb')
    show_hero_role = models.BooleanField(default=True, verbose_name='Show role/position')
    show_hero_bio = models.BooleanField(default=True, verbose_name='Show bio')
    show_hero_expertise = models.BooleanField(default=True, verbose_name='Show Expertise pills')
    show_hero_programs = models.BooleanField(default=True, verbose_name='Show Programs pills')
    show_hero_social = models.BooleanField(default=True, verbose_name='Show social links')

    hero_options_panel = MultiFieldPanel(
        [
            FieldPanel('show_hero_breadcrumb'),
            FieldPanel('show_hero_role'),
            FieldPanel('show_hero_bio'),
            FieldPanel('show_hero_expertise'),
            FieldPanel('show_hero_programs'),
            FieldPanel('show_hero_social'),
        ],
        heading='Hero sections',
        classname='collapsible collapsed',
    )

    class Meta:
        abstract = True


class HeroPodcastTogglesAbstract(HeroContentTogglesAbstract):
    """Podcast hero = the content toggles PLUS podcast-only sections (logo, cover,
    season/episode meta, Subscribe, Follow). For the audio (podcast) variant of
    MultimediaPage; the content toggles cover the shared sections."""
    show_hero_logo = models.BooleanField(default=True, verbose_name='Show series logo')
    show_hero_cover = models.BooleanField(default=True, verbose_name='Show cover art')
    show_hero_meta = models.BooleanField(default=True, verbose_name='Show #/season meta')
    show_hero_subscribe = models.BooleanField(default=True, verbose_name='Show Subscribe links')
    show_hero_follow = models.BooleanField(default=True, verbose_name='Show Follow links')

    hero_options_panel = MultiFieldPanel(
        [
            FieldPanel('show_hero_banner'),
            FieldPanel('show_hero_topics'),
            FieldPanel('show_hero_excerpt'),
            FieldPanel('show_hero_action'),
            FieldPanel('show_hero_logo'),
            FieldPanel('show_hero_cover'),
            FieldPanel('show_hero_meta'),
            FieldPanel('show_hero_byline'),
            FieldPanel('show_hero_date'),
            FieldPanel('show_hero_share'),
            FieldPanel('show_hero_subscribe'),
            FieldPanel('show_hero_follow'),
        ],
        heading='Hero sections',
        classname='collapsible collapsed',
    )

    class Meta:
        abstract = True


class FromTheArchivesPageAbstract(models.Model):
    from_the_archives = models.BooleanField(
        default=False,
        verbose_name='From the Archives',
        help_text='When enabled, show the "From the Archives" label if content is featured on front page.',
    )
    from_the_archives_blurb = RichTextField(
        blank=True,
        null=False,
        features=['bold', 'italic', 'link'],
        verbose_name='From the Archives Blurb',
        help_text='Block displayed on page.',
    )

    from_the_archives_panel = MultiFieldPanel(
        [
            FieldPanel('from_the_archives'),
            FieldPanel('from_the_archives_blurb'),
        ],
        heading='From the Archives',
        classname='collapsible collapsed',
    )

    class Meta:
        abstract = True


class ArchiveablePageAbstract(models.Model):
    class ArchiveStatus(models.IntegerChoices):
        UNARCHIVED = (0, 'No')
        ARCHIVED = (1, 'Yes')

    archive = models.IntegerField(choices=ArchiveStatus.choices, default=ArchiveStatus.UNARCHIVED)

    archive_panel = MultiFieldPanel(
        [
            FieldPanel('archive'),
        ],
        heading='Archive',
        classname='collapsible collapsed',
    )

    search_fields = [
        index.FilterField('archive'),
    ]

    class Meta:
        abstract = True


class ContentPageForm(WagtailAdminPageForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from research.models import TopicPage

        # filter out archived topics — some ContentPage subtypes (e.g. the
        # Opinion Series list) don't expose topics in their panels, so the
        # field may be absent from the form (500 on edit otherwise)
        if 'topics' in self.fields:
            self.fields['topics'].queryset = TopicPage.objects.filter(archive=0)

        # # order commonly used country tags first
        # common_countries = [
        #     'Canada',
        #     'United States of America',
        #     'Russian Federation',
        #     'China',
        #     'India',
        #     'Brazil',
        # ]

        # _whens = []
        # for sort_index, value in enumerate(common_countries):
        #     _whens.append(models.When(title=value, then=sort_index))

        # self.fields['countries'].queryset = CountryPage.objects.filter(archive=0).annotate(
        #     _sort_index=models.Case(
        #         *_whens,
        #         output_field=models.IntegerField()
        #     )
        # ).order_by('_sort_index', 'title')


class ContentPage(Page, SearchablePageAbstract):
    projects = ParentalManyToManyField('research.ProjectPage', blank=True, related_name='content_pages')
    publishing_date = models.DateTimeField(blank=False, null=True)
    topics = ParentalManyToManyField('research.TopicPage', blank=True, related_name='content_pages')
    countries = ParentalManyToManyField('research.CountryPage', blank=True, related_name='content_pages')

    @property
    def topics_sorted(self):
        return self.topics.order_by('title')

    @property
    def topic_names(self):
        return [item.title for item in self.topics.all()]

    @property
    def country_names(self):
        return [item.title for item in self.countries.all()]

    @property
    def author_ids(self):
        return [item.author.id for item in self.authors.all()]

    @property
    def author_names(self):
        return [item.author.title for item in self.authors.all()]

    @property
    def related_people_ids(self):
        people_ids = []
        for author in self.authors.all():
            people_ids.append(author.author.id)
        for editor in self.editors.all():
            people_ids.append(editor.editor.id)
        if self.specific and hasattr(self.specific, 'cigi_people_mentioned'):
            for person in self.cigi_people_mentioned.all():
                people_ids.append(person.person.id)
        return people_ids

    @property
    def contenttype(self):
        if self.specific and hasattr(self.specific, '_meta') and hasattr(self.specific._meta, 'verbose_name'):
            contenttype = self.specific._meta.verbose_name
            return contenttype
        return ''

    @property
    def contentsubtype(self):
        if self.specific and hasattr(self.specific, '_meta') and hasattr(self.specific._meta, 'verbose_name'):
            contenttype = self.specific._meta.verbose_name
            if contenttype == 'Opinion':
                return self.specific.article_type.title
            if contenttype == 'Publication':
                return self.specific.publication_type.title
            if contenttype == 'Multimedia':
                return self.specific.get_multimedia_type_display()
            if contenttype == 'Event':
                return self.specific.get_event_type_display()
            return contenttype
        return ''

    @property
    def pdf_download(self):
        if self.specific and hasattr(self.specific, '_meta') and self.specific._meta.verbose_name == 'Publication' and len(self.specific.pdf_downloads) > 0:
            return self.specific.pdf_downloads[0].value['file'].url
        return ''

    @cached_property
    def author_count(self):
        # @todo test this
        return self.authors.count()

    @cached_property
    def editor_count(self):
        return self.editors.count()

    def get_recommended(self):
        recommended_page_ids = self.recommended.values_list('recommended_content_page_id', flat=True)[:3]
        pages = Page.objects.specific().select_related(
            'authors__author',
            'topics',
        ).in_bulk(recommended_page_ids)

        return [pages[x] for x in recommended_page_ids]

    def get_body_recommended(self):
        """Pages picked via in-body ``recommended`` blocks, in document order.
        The reading shell suppresses the blocks themselves (the design has no
        in-body recommended element); their picks surface in the page's
        recommended carousel instead."""
        if not self.body:
            return []
        pages = []
        for block in self.body:
            if block.block_type == 'recommended' and block.value and block.value.live:
                pages.append(block.value.specific)
        return pages

    @staticmethod
    def _dedup_pages(pages):
        seen = set()
        unique = []
        for page in pages:
            if page.id not in seen:
                seen.add(page.id)
                unique.append(page)
        return unique

    @cached_property
    def recommended_content(self):
        return self._build_recommendations(self.get_recommended())

    @cached_property
    def recommended_content_preview(self):
        picks = [page.recommended_content_page.specific for page in self.recommended.all()[:3]]
        return self._build_recommendations(picks, is_preview=True)

    def _build_recommendations(self, picks, *, is_preview=False):
        from core.faceted_listing import OPINION_TYPE_SLUGS

        picks = picks + self.get_body_recommended()
        article_type = getattr(self.specific, 'article_type', None)
        opinions_only = article_type and article_type.slug in OPINION_TYPE_SLUGS
        if opinions_only:
            picks = [
                page for page in picks
                if page.id != self.id
                and getattr(getattr(page, 'article_type', None), 'slug', None) in OPINION_TYPE_SLUGS
            ]

        recommended_pages = self._dedup_pages(picks)
        additional_content = ContentPage.objects.specific().live().public().filter(
            exclude_from_search=False,
            topics__in=self.topics.values_list('id', flat=True),
            publishing_date__isnull=False,
            eventpage__isnull=True
        ).exclude(
            id__in=[self.id] + [page.id for page in recommended_pages]
        ).exclude(
            articlepage__article_type__title='CIGI in the News'
        )
        if opinions_only:
            additional_content = additional_content.filter(articlepage__article_type__slug__in=OPINION_TYPE_SLUGS)
        if not is_preview:
            additional_content = additional_content.exclude(
                publicationpage__publication_type__title__in=['Working Paper', 'DigiFin Policy Brief']
            ).exclude(path__startswith='00010002')

        remaining = max(0, 12 - len(recommended_pages))
        additional_content = additional_content.prefetch_related(
            'authors__author', 'topics'
        ).distinct().order_by('-publishing_date')[:remaining]
        return recommended_pages + list(additional_content)

    def page_cache_key(self):
        series = f'S:{self.specific.article_series.id}' if self.specific and self.specific.article_series else ''
        return f'v2:Ct:{self.specific.contenttype}Cst:{self.specific.contentsubtype}Id:{self.id}{series}'

    authors_panel = MultiFieldPanel(
        [
            InlinePanel('authors'),
        ],
        heading='Authors',
        classname='collapsible collapsed',
    )
    editors_panel = MultiFieldPanel(
        [
            InlinePanel('editors'),
        ],
        heading='Editors',
        classname='collapsible collapsed',
    )
    recommended_panel = MultiFieldPanel(
        [
            InlinePanel('recommended'),
        ],
        heading='Recommended',
        classname='collapsible collapsed',
    )

    content_panels = [
        FieldPanel('publishing_date'),
        FieldPanel('topics'),
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.qr_code_panel,
    ]

    base_form_class = ContentPageForm

    search_fields = Page.search_fields + SearchablePageAbstract.search_fields + [
        index.FilterField('author_ids'),
        index.SearchField('author_names', boost=2),
        index.FilterField('author_names'),
        index.FilterField('contenttype'),
        index.FilterField('contentsubtype'),
        ParentalManyToManyFilterField('projects'),
        index.FilterField('publishing_date'),
        index.SearchField('topic_names'),
        index.FilterField('related_people_ids'),
        ParentalManyToManyFilterField('topics'),
        index.SearchField('country_names'),
        ParentalManyToManyFilterField('countries'),
    ]

    def on_form_bound(self):
        self.bound_field = self.form[self.field_name]
        heading = self.heading or self.bound_field.label
        help_text = self.help_text or self.bound_field.help_text

        self.heading = heading
        self.bound_field.label = heading
        self.help_text = help_text
        self.bound_field.help_text = help_text

    class Meta:
        indexes = [
            models.Index(fields=['publishing_date'])
        ]


class ContentPageAuthor(Orderable):
    content_page = ParentalKey(
        'core.ContentPage',
        related_name='authors',
    )
    author = models.ForeignKey(
        'people.PersonPage',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='content_pages_as_author',
        verbose_name='Author',
    )
    hide_link = models.BooleanField(default=False)

    panels = [
        PageChooserPanel(
            'author',
            ['people.PersonPage'],
        ),
        FieldPanel('hide_link'),
    ]


class ContentPageEditor(Orderable):
    content_page = ParentalKey(
        'core.ContentPage',
        related_name='editors',
    )
    editor = models.ForeignKey(
        'people.PersonPage',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='content_pages_as_editor',
        verbose_name='Editor',
    )
    hide_link = models.BooleanField(default=False)

    panels = [
        PageChooserPanel(
            'editor',
            ['people.PersonPage'],
        ),
        FieldPanel('hide_link'),
    ]


class ContentPageRecommendedContent(Orderable):
    content_page = ParentalKey(
        'core.ContentPage',
        related_name='recommended',
    )
    recommended_content_page = models.ForeignKey(
        'wagtailcore.Page',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='+',
        verbose_name='Recommended Content',
    )

    panels = [
        PageChooserPanel(
            'recommended_content_page',
            ['wagtailcore.Page'],
        )
    ]


class BasicPage(
    RouterServeMixin,
    Page,
    BasicPageAbstract,
    FeatureablePageAbstract,
    SearchablePageAbstract,
    ShareablePageAbstract,
    ThemeablePageAbstract,
):
    """Page with StreamField body"""

    # The abstract body already carries the defaults + the full DS module
    # library (BugHerd #116 follow-up) — no override needed.

    related_files = StreamField(
        [
            ('file', DocumentChooserBlock()),
            ('image', ImageChooserBlock()),
        ],
        blank=True,
        use_json_field=True,
    )

    themed_content = StreamField(
        [
            ('sovereign_canada_rationale', SovereignCanadaRationaleBlock()),
            ('sovereign_canada_dashboard', SovereignCanadaDashboardBlock()),
        ],
        blank=True,
    )

    content_panels = [
        BasicPageAbstract.title_panel,
        BasicPageAbstract.body_panel,
        BasicPageAbstract.images_panel,
        MultiFieldPanel(
            [
                InlinePanel(
                    'featured_pages',
                    max_num=9,
                    min_num=0,
                    label='Page',
                ),
            ],
            heading='Featured Content',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('related_files'),
            ],
            heading='Related Files',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('themed_content'),
            ],
            heading='Themed content',
            classname='collapsible collapsed',
            help_text='These fields are used only for specific themes.',
        ),
    ]
    promote_panels = Page.promote_panels + [
        FeatureablePageAbstract.feature_panel,
        ShareablePageAbstract.social_panel,
        SearchablePageAbstract.search_panel,
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.submenu_panel,
        ThemeablePageAbstract.theme_panel,
        ThemeablePageAbstract.surface_panel,
        BasicPageAbstract.qr_code_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields + SearchablePageAbstract.search_fields

    parent_page_types = ['careers.JobPostingListPage', 'core.BasicPage', 'home.HomePage', 'home.Think7HomePage']
    subpage_types = [
        'annual_reports.AnnualReportListPage',
        'core.BasicPage',
        'core.FundingPage',
        'core.TwentiethPage',
        'core.TwentiethPageSingleton',
        'core.TwentyFifthPageSingleton',
        'core.FacilityRentalsPage',
        'people.PersonListPage',
        'research.ProjectPage',
    ]
    template = 'core/basic_page.html'

    def get_featured_pages(self):
        featured_page_ids = self.featured_pages.order_by('sort_order').values_list('featured_page', flat=True)
        pages = Page.objects.specific().in_bulk(featured_page_ids)
        return [pages[x] for x in featured_page_ids]

    def get_cohort_data(self):
        current_ids = get_cohort_person_ids_from_body(self.body, "current")
        alumni_ids = get_cohort_person_ids_from_body(self.body, "alumni")
        alumni_people = Page.objects.filter(id__in=alumni_ids).specific()
        alumni_theme_data = build_alumni_theme_people_map(alumni_ids)

        return {
            "current_person_ids": current_ids,
            "alumni_person_ids": alumni_ids,
            "alumni_people": alumni_people,
            "alumni_theme_data": alumni_theme_data,
        }

    # Theme dirs that still keep a legacy basic-page fork (retiring per
    # legacy-page-conversion-plan §7a). Any other theme renders the DS template.
    THEMED_FORK_DIRS = {'brandless', 'igc'}

    def get_template(self, request, *args, **kwargs):
        standard_template = super(BasicPage, self).get_template(request, *args, **kwargs)
        if self.theme and self.get_theme_dir() in self.THEMED_FORK_DIRS:
            return f'themes/{self.get_theme_dir()}/basic_page.html'
        return standard_template

    def get_context(self, request):
        from core.heroes import _breadcrumb

        context = super().get_context(request)

        context['featured_pages'] = self.get_featured_pages()
        # For the image-banner alt hero (BugHerd #125): an authored image_banner
        # switches the page header to the full-bleed alt hero, which renders
        # these linked crumbs. The plain content hero builds its own trail.
        context['hero_crumbs'] = _breadcrumb(self)

        # Digital Policy Hub subtree → charcoal surface with the green accent
        # (BugHerd #166/#168; KP 1595:93724 — charcoal header, charcoal tab band
        # with a bright-green underline). This is the treatment the `dph-test`
        # approximation below was built to; the live hub was still on green.
        from core.heroes import is_dph_subtree
        if is_dph_subtree(self):
            context['show_dph_application_notice'] = True
            context['header_surface'] = 'charcoal'
            # Header accents (nav underline, panel-label hover) go green too —
            # nothing on the hub hovers red (BugHerd #200).
            context['header_accent_scheme'] = 'green'
            context['main_surface'] = 'charcoal'
            context['main_accent_scheme'] = 'green'
        elif self.slug == 'dph-test':
            # The composed hub approximation: charcoal site header + green page
            # accent (tab underline etc.); module surfaces stay authored
            # (DPH About 1595:93724 — charcoal/green bands, white sections).
            context['header_surface'] = 'charcoal'
            context['main_accent_scheme'] = 'green'
        return context

    class Meta:
        verbose_name = 'Page'
        verbose_name_plural = 'Pages'


class BasicPageFeaturedPage(Orderable):
    basic_page = ParentalKey(
        'core.BasicPage',
        related_name='featured_pages',
    )
    featured_page = models.ForeignKey(
        'wagtailcore.Page',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='+',
        verbose_name='Page',
    )

    panels = [
        PageChooserPanel(
            'featured_page',
            ['wagtailcore.Page'],
        ),
    ]


class FundingPage(BasicPageAbstract, Page):
    """
    A special singleton page for /about/funding that contains a hardcoded
    table with the funding details.
    """

    max_count = 1
    parent_page_types = ['core.BasicPage']
    subpage_types = []
    templates = 'core/funding_page.html'

    content_panels = [
        BasicPageAbstract.title_panel,
        BasicPageAbstract.body_panel,
        BasicPageAbstract.images_panel,
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.submenu_panel,
        BasicPageAbstract.qr_code_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields

    class Meta:
        verbose_name = 'Funding Page'


class PrivacyNoticePage(
    Page,
    BasicPageAbstract,
    SearchablePageAbstract,
):
    content_panels = [
        BasicPageAbstract.title_panel,
        BasicPageAbstract.body_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields + SearchablePageAbstract.search_fields

    max_count = 1
    parent_page_types = ['home.HomePage']
    subpage_types = []
    template = 'core/privacy_notice_page.html'

    class Meta:
        verbose_name = 'Privacy Notice'


class FacilityRentalsPage(
    RoutablePageMixin,
    Page,
    BasicPageAbstract,
    FeatureablePageAbstract,
    SearchablePageAbstract,
    ShareablePageAbstract,
):
    """
    A special singleton page for /about/facility-rentals that contains
    an email form for contacting about rental details.
    """

    body = StreamField(
        BasicPageAbstract.body_default_blocks + [

        ],
        blank=True,
    )
    related_files = StreamField(
        [
            ('file', DocumentChooserBlock()),
        ],
        blank=True,
        use_json_field=True,
    )

    content_panels = [
        BasicPageAbstract.title_panel,
        BasicPageAbstract.body_panel,
        MultiFieldPanel(
            [
                FieldPanel('related_files'),
            ],
            heading='Related Files',
            classname='collapsible collapsed',
        ),
    ]
    promote_panels = Page.promote_panels + [
        FeatureablePageAbstract.feature_panel,
        ShareablePageAbstract.social_panel,
        SearchablePageAbstract.search_panel,
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.submenu_panel,
        BasicPageAbstract.qr_code_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields + SearchablePageAbstract.search_fields

    def get_context(self, request, *args, **kwargs):
        ctx = super().get_context(request, *args, **kwargs)
        ctx["form"] = FacilityRentalInquiryForm()
        ctx["turnstile_site_key"] = getattr(settings, "CLOUDFLARE_TURNSTILE_SITE_KEY", "")
        return ctx

    def serve(self, request, *args, **kwargs):
        if request.method == "POST":
            from utils.security import verify_turnstile_token
            turnstile_token = request.POST.get("cf-turnstile-response", "")
            if not verify_turnstile_token(turnstile_token, request.META.get("REMOTE_ADDR")):
                logger.warning("Turnstile verification failed for facility rentals form")
                messages.error(request, "Security verification failed. Please try again.")
                context = self.get_context(request)
                context["form"] = FacilityRentalInquiryForm(request.POST)
                return render(request, self.template, context)

            form = FacilityRentalInquiryForm(request.POST)
            if form.is_valid():
                recipients = EmailFormSettings.for_request(request).recipients
                if not recipients:
                    form.add_error(None, "No recipients are configured. Please contact the site administrator.")
                else:
                    try:
                        send_facility_rental_email(request, recipients, form.cleaned_data)
                        send_facility_rental_confirmation_email(form.cleaned_data)
                    except Exception as e:
                        print(f"Error sending facility rental inquiry email: {e}")
                        form.add_error(None, "There was an error sending your request. Please try again later.")
                    else:
                        messages.success(request, "Thanks! Your facility rental inquiry has been sent.")
                        return redirect(self.url + "thank-you/")

            # Render with bound form (errors or success)
            context = self.get_context(request)
            context["form"] = form
            return render(request, self.template, context)
        return super().serve(request, *args, **kwargs)

    @route(r"^thank-you/$")
    def thank_you(self, request, *args, **kwargs):
        return render(request, "core/facility_rentals_thanks.html", {"self": self})

    max_count = 1
    parent_page_types = ['core.BasicPage']
    subpage_types = []
    template = 'core/facility_rentals_page.html'

    class Meta:
        verbose_name = 'Facility Rentals Page'


class TwentiethPage(
    Page,
    BasicPageAbstract,
    FeatureablePageAbstract,
    SearchablePageAbstract,
    ShareablePageAbstract,
):

    def slides_json(self):
        slides = []
        counter = 1
        for item in self.slides.all():
            body = []
            slide = item.slide
            for block in slide.body:
                if block.block_type == 'text':
                    body.append({'type': 'text', 'value': block.value.source})
                elif block.block_type == 'separator':
                    body.append({'type': 'separator', 'value': None})
                elif block.block_type == 'video':
                    body.append({
                        'type': 'video',
                        'value': {
                            'video_url': block.value['video_url'],
                            'video_image': block.value['video_image'].get_rendition('original').url if block.value['video_image'] else '',
                        }})
                else:
                    body.append({'type': block.block_type, 'value': block.value})
            slide_data = {
                'title': slide.title_override if slide.title_override else slide.title,
                'body': body,
                'background': slide.image_background.get_rendition('original').url if slide.image_background else '',
                'background_colour': slide.background_colour,
                'timeline': [{
                    'year': year.value['year'],
                    'body': year.value['text'].source,
                    'image': year.value['image'].get_rendition('original').url if year.value['image'] else '',
                    'video': {
                        'video_url': year.value['video_url'] if year.value['video_url'] else '',
                        'video_image': year.value['video_image'].get_rendition('original').url if year.value['video_image'] else '',
                    }
                } for year in slide.timeline],
                'theme': slide.theme,
                'slug': slide.slug,
                'slide_number': counter,
                'walls_embed': slide.walls_embed,
            }
            slide_data['prev_slide'] = counter - 1 if counter > 1 else None
            slide_data['next_slide'] = counter + 1 if counter < len(self.slides.all()) else None
            slides.append(slide_data)
            counter = counter + 1

        return slides

    def route(self, request, path_components):
        if path_components:
            # request is for a child of this page
            child_slug = path_components[0]

            # find a matching child or 404
            try:
                self.get_children().get(slug=child_slug)
            except Page.DoesNotExist:
                raise Http404

        if self.live:
            # Return a RouteResult that will tell Wagtail to call
            # this page's serve() method
            return RouteResult(self, kwargs={'path_components': path_components})
        else:
            # the page matches the request, but isn't published, so 404
            raise Http404

    def get_context(self, request, *args, **kwargs):
        context = super().get_context(request, *args, **kwargs)
        if kwargs.get('path_components'):
            context['initial_slide'] = kwargs.get('path_components')[0]

        return context

    content_panels = [
        BasicPageAbstract.title_panel,
        MultiFieldPanel(
            [
                InlinePanel('slides'),
            ],
            heading='slides',
            classname='collapsible',
        )
    ]

    promote_panels = Page.promote_panels + [
        FeatureablePageAbstract.feature_panel,
        ShareablePageAbstract.social_panel,
        SearchablePageAbstract.search_panel,
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.submenu_panel,
        BasicPageAbstract.qr_code_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields + SearchablePageAbstract.search_fields

    max_count = 1
    parent_page_types = ['core.BasicPage']
    subpage_types = ['core.SlidePage']
    templates = 'core/twentieth_page.html'

    class Meta:
        verbose_name = 'Twentieth Page'


class TwentiethPageSlide(Orderable):
    twentieth_page = ParentalKey(
        'core.TwentiethPage',
        related_name='slides',
    )
    slide = models.ForeignKey(
        'core.SlidePage',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='+',
        verbose_name='Slide',
    )

    panels = [
        PageChooserPanel(
            'slide',
            ['core.SlidePage'],
        ),
    ]


class SlidePage(Page):
    BACKGROUND_COLOUR_CHOICES = [('WHITE', 'WHITE'), ('BLACK', 'BLACK'), ('RED', 'RED')]
    THEME_CHOICES = [('SLIDE-1', 'SLIDE-1'), ('SLIDE-2', 'SLIDE-2'), ('SLIDE-3', 'SLIDE-3'), ('SLIDE-4', 'SLIDE-4'), ('SLIDE-5', 'SLIDE-5')]
    image_background = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Background Image',
        help_text='Background image',
    )
    background_colour = CharField(blank=True, max_length=16, choices=BACKGROUND_COLOUR_CHOICES)
    body = StreamField(
        [
            ('video', blocks.StructBlock([
                ('video_url', blocks.CharBlock()),
                ('video_image', ImageChooserBlock()),
            ])),
            ('text', blocks.RichTextBlock()),
            ('separator', blocks.StructBlock()),
        ],
        blank=True,
        use_json_field=True,
    )
    timeline = StreamField(
        [
            ('slide', blocks.StructBlock(
                [
                    ('year', blocks.CharBlock()),
                    ('text', blocks.RichTextBlock()),
                    ('image', ImageChooserBlock(required=False)),
                    ('video_url', blocks.CharBlock(required=False)),
                    ('video_image', ImageChooserBlock(required=False)),
                ]
            ))
        ],
        blank=True,
        help_text='Only for timeline slide.',
        use_json_field=True,
    )
    theme = CharField(blank=False, null=True, max_length=16, choices=THEME_CHOICES)
    title_override = RichTextField(
        blank=True,
        null=False,
        features=['bold', 'italic', 'underline'],
        help_text=('The title will be replaced by this field. Leave empty to use title field.')
    )
    walls_embed = CharField(blank=True, null=True, max_length=16, help_text='Only for social slide.')

    content_panels = Page.content_panels + [
        FieldPanel('title_override'),
        FieldPanel('theme'),
        MediaValetImageChooserPanel('image_background'),
        FieldPanel('background_colour'),
        FieldPanel('body'),
        FieldPanel('timeline'),
        FieldPanel('walls_embed'),
    ]

    parent_page_types = ['core.TwentiethPage']
    subpage_types = []
    templates = 'core/slide_page.html'

    class Meta:
        verbose_name = 'Twentieth Page Slide'


class TwentiethPageSingleton(
    ContentPage,
    BasicPageAbstract,
    FeatureablePageAbstract,
    SearchablePageAbstract,
    ShareablePageAbstract,
    ThemeablePageAbstract,
):
    body = StreamField(BasicPageAbstract.body_default_blocks + [
        ('gallery', TimelineGalleryBlock())
    ], use_json_field=True)

    content_panels = [
        BasicPageAbstract.title_panel,
        MultiFieldPanel(
            [
                FieldPanel('body'),
            ]
        ),
        MultiFieldPanel(
            [
                FieldPanel('publishing_date'),
            ],
            heading='General Information',
            classname='collapsible collapsed'
        ),
        MultiFieldPanel(
            [
                FieldPanel('topics'),
            ],
            heading='Related',
            classname='collapsible collapsed',
        )
    ]

    promote_panels = Page.promote_panels + [
        FeatureablePageAbstract.feature_panel,
        ShareablePageAbstract.social_panel,
        SearchablePageAbstract.search_panel,
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.submenu_panel,
        BasicPageAbstract.qr_code_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields + SearchablePageAbstract.search_fields

    max_count = 1
    parent_page_types = ['core.BasicPage']
    templates = 'core/twentieth_page_singleton.html'

    class Meta:
        verbose_name = 'Twentieth Page Singleton'


class TwentyFifthPageSingleton(
    ContentPage,
    BasicPageAbstract,
    FeatureablePageAbstract,
    SearchablePageAbstract,
    ShareablePageAbstract,
    ThemeablePageAbstract,
):
    body = StreamField(
        BasicPageAbstract.body_default_blocks + [
            ('founder_letter', FounderLetterBlock()),
            ('video_text', AnniversaryVideoTextBlock()),
            ('anniversary_subscribe', AnniversarySubscribeBlock()),
        ],
        use_json_field=True,
    )
    history_timeline = StreamField(
        [
            ('gallery', TimelineGalleryBlock()),
        ],
        blank=True,
        help_text='Timeline gallery shown in the History section.',
        use_json_field=True,
    )
    splash_video = models.ForeignKey(
        'wagtailmedia.Media',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Splash Video',
        help_text='Full-screen background video shown before the page content.',
    )
    splash_image = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Splash Still Image',
        help_text='Still image shown before the splash video loads, and used instead of video on mobile.',
    )

    content_panels = [
        BasicPageAbstract.title_panel,
        MultiFieldPanel(
            [
                FieldPanel('splash_image'),
                MediaChooserPanel('splash_video', media_type='video'),
            ],
            heading='Splash',
            classname='collapsible',
        ),
        MultiFieldPanel(
            [
                FieldPanel('body'),
            ]
        ),
        MultiFieldPanel(
            [
                InlinePanel('anniversary_events', label='Event'),
            ],
            heading='Events',
            classname='collapsible',
        ),
        MultiFieldPanel(
            [
                FieldPanel('history_timeline'),
            ],
            heading='History',
            classname='collapsible',
        ),
        BasicPageAbstract.images_panel,
        BasicPageAbstract.hero_link_panel,
        MultiFieldPanel(
            [
                FieldPanel('publishing_date'),
            ],
            heading='General Information',
            classname='collapsible collapsed'
        ),
        MultiFieldPanel(
            [
                FieldPanel('topics'),
            ],
            heading='Related',
            classname='collapsible collapsed',
        )
    ]

    promote_panels = Page.promote_panels + [
        FeatureablePageAbstract.feature_panel,
        ShareablePageAbstract.social_panel,
        SearchablePageAbstract.search_panel,
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.submenu_panel,
        BasicPageAbstract.qr_code_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields + SearchablePageAbstract.search_fields

    max_count = 1
    parent_page_types = ['home.HomePage']
    subpage_types = ['core.TwentyFifthFeatureLandingPage']
    template = 'core/twenty_fifth_page_singleton.html'
    anniversary_mailchimp_tag = '25 Anniversary'

    def get_subscribe_page(self):
        from subscribe.models import SubscribePage

        subscribe_page = SubscribePage.objects.live().first()

        if subscribe_page:
            return subscribe_page

        subscribe_page = object.__new__(SubscribePage)
        subscribe_page.consent_text = SubscribePage._meta.get_field('consent_text').default
        return subscribe_page

    def get_anniversary_subscribe_form(self, data=None):
        from subscribe.models import SubscribeForm

        return SubscribeForm(
            data,
            consent_text=self.get_subscribe_page().consent_text,
        )

    def get_context(self, request, *args, **kwargs):
        context = super().get_context(request, *args, **kwargs)
        context.setdefault(
            'anniversary_subscribe_form',
            self.get_anniversary_subscribe_form(),
        )
        context['turnstile_site_key'] = getattr(settings, 'CLOUDFLARE_TURNSTILE_SITE_KEY', '')
        return context

    def serve(self, request, *args, **kwargs):
        if request.method == 'POST' and request.POST.get('anniversary_newsletter_form'):
            from mailchimp_marketing.api_client import ApiClientError
            from subscribe.models import MailchimpSubscriptionError
            from utils.security import verify_turnstile_token

            is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'
            context = self.get_context(request, *args, **kwargs)
            form = self.get_anniversary_subscribe_form(request.POST)
            context['anniversary_subscribe_form'] = form
            context['anniversary_subscribe_modal_open'] = True

            turnstile_token = request.POST.get('cf-turnstile-response', '')
            if not settings.DEBUG and not verify_turnstile_token(turnstile_token, request.META.get('REMOTE_ADDR')):
                if is_ajax:
                    return JsonResponse(
                        {
                            'success': False,
                            'message': 'Security verification failed. Please try again.',
                        },
                        status=400,
                    )

                messages.error(request, 'Security verification failed. Please try again.')
                return render(request, self.template, context)

            if form.is_valid():
                try:
                    self.get_subscribe_page().subscribe_to_mailchimp(
                        form,
                        extra_tags=[self.anniversary_mailchimp_tag],
                    )
                except (ApiClientError, MailchimpSubscriptionError) as error:
                    import logging

                    error_text = getattr(error, 'text', str(error))
                    logging.getLogger('cigionline').error(f'An error occurred with Mailchimp: {error_text}')
                    if is_ajax:
                        return JsonResponse(
                            {
                                'success': False,
                                'message': 'There was a problem subscribing you. Please try again.',
                            },
                            status=502,
                        )

                    messages.error(request, 'There was a problem subscribing you. Please try again.')
                else:
                    if is_ajax:
                        return JsonResponse(
                            {
                                'success': True,
                                'message': 'Thanks for subscribing.',
                            }
                        )

                    messages.success(request, 'Thanks for subscribing.')
                    context['anniversary_subscribe_form'] = self.get_anniversary_subscribe_form()
                    context['anniversary_subscribe_modal_open'] = True
            elif is_ajax:
                return JsonResponse(
                    {
                        'success': False,
                        'message': 'Please correct the highlighted fields and try again.',
                        'errors': form.errors.get_json_data(),
                    },
                    status=400,
                )

            return render(request, self.template, context)

        return super().serve(request, *args, **kwargs)

    class Meta:
        verbose_name = 'Twenty-Fifth Anniversary Page'


class EventPageAdminChooser(AdminPageChooser):
    def __init__(self, **kwargs):
        super().__init__(target_models=['events.EventPage'], **kwargs)

    def get_js_init_options(self, id_, name, value_data):
        opts = super().get_js_init_options(id_, name, value_data)

        if 'parentId' not in opts:
            from events.models import EventListPage

            event_list_page = EventListPage.objects.order_by('path').first()

            if event_list_page:
                opts['parentId'] = event_list_page.pk

        return opts


class EventPageChooserPanel(FieldPanel):
    def get_form_options(self):
        opts = super().get_form_options()
        opts.setdefault('widgets', {})[self.field_name] = EventPageAdminChooser()
        return opts


class TwentyFifthPageEvent(Orderable):
    page = ParentalKey(
        'core.TwentyFifthPageSingleton',
        related_name='anniversary_events',
    )
    event_page = models.ForeignKey(
        'events.EventPage',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='+',
        verbose_name='Event',
    )

    panels = [
        FieldPanel('event_page'),
    ]


class Theme(models.Model):
    name = models.CharField(max_length=255)

    # Reference field for the Drupal-Wagtail migrator. Can be removed after.
    drupal_taxonomy_id = models.IntegerField(blank=True, null=True)

    def __str__(self):
        return self.name


class Think7AbstractPage(BasicPageAbstract, Page):
    """Singleton page for Think 7 abstract submission"""

    def serve(self, request):
        form = Think7AbstractUploadForm()
        email_recipient = settings.THINK7_SENDGRID_EMAIL_RECIPIENT

        if request.method == 'POST':
            form = Think7AbstractUploadForm(request.POST, request.FILES)
            if form.is_valid():
                uploaded_file = form.cleaned_data['file']
                email = form.cleaned_data['email']
                valid_extensions = ['.pdf', '.doc', '.docx']
                file_extension = uploaded_file.name.lower().split('.')[-1]

                if f'.{file_extension}' in valid_extensions:
                    collection, created = Collection.objects.get_or_create(
                        name='Think7 Abstracts'
                    )

                    try:
                        document = Document.objects.create(
                            title=uploaded_file.name,
                            file=uploaded_file,
                            collection=collection,
                        )
                        DocumentUpload.objects.create(
                            document=document, email=email
                        )
                        if email_recipient:
                            try:
                                send_email(
                                    recipient=email_recipient,
                                    subject='New File Uploaded Successfully',
                                    body=f'File "{uploaded_file.name}" was uploaded by {email}.',
                                )
                                send_email(
                                    recipient=email,
                                    subject='Think 7 Abstract Upload Successful',
                                    body=f'Your file "{uploaded_file.name}" was uploaded successfully. Thank you for your submission to Think 7 Canada.',
                                )
                            except Exception as e:
                                print(str(e))
                        return JsonResponse(
                            {
                                'status': 'success',
                                'message': 'File uploaded successfully!',
                            }
                        )

                    except Exception as e:
                        if email_recipient:
                            send_email(
                                recipient=email_recipient,
                                subject='File Upload Failed',
                                body=f'File upload failed for {email}. Error: {str(e)}',
                            )
                        return JsonResponse(
                            {
                                'status': 'error',
                                'message': f'Failed to save file: {str(e)}',
                            }
                        )
                else:
                    if email_recipient:
                        send_email(
                            recipient=email_recipient,
                            subject='File Upload Failed',
                            body=f'File upload failed for {email}. Invalid file type.',
                        )
                return JsonResponse(
                    {
                        'status': 'error',
                        'message': 'Invalid file type. Only .pdf, .doc, and .docx files are allowed.',
                    }
                )
            else:
                error_message = " ".join(extract_errors_as_string(form.errors))

                if email_recipient:
                    send_email(
                        recipient=email_recipient,
                        subject='Form Submission Failed',
                        body=f'Form submission failed for {form.cleaned_data.get('email', 'Unknown email')}. Invalid data. {error_message}',
                    )

                return JsonResponse(
                    {'status': 'error', 'message': f'Invalid form submission. {error_message}'}
                )

        return render(request, 'think7/think7_abstract_page.html', {
            'page': self,
            'form': form,
            'self': self,
        })

    content_panels = [
        BasicPageAbstract.title_panel,
        BasicPageAbstract.body_panel,
        BasicPageAbstract.images_panel,
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.submenu_panel,
        BasicPageAbstract.qr_code_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields

    max_count = 1
    parent_page_types = ['home.Think7HomePage']
    subpage_types = []
    template = 'think7/think7_abstract_page.html'

    class Meta:
        verbose_name = 'Think7 Abstract Page'
        verbose_name_plural = 'Think7 Abstract Pages'


@register_snippet
class Auth0AccessRole(models.Model):
    """
    Mirrors an Auth0 Role by name (slug optional).
    """
    name = models.CharField(max_length=128, unique=True)

    panels = [FieldPanel('name')]

    def __str__(self):
        return self.name


class Auth0ProtectedPageAbstract(models.Model):
    """
    Abstract model for pages that require Auth0 authentication.
    This model can be inherited by any page that needs to be protected.
    """
    auth0_protected = models.BooleanField(
        default=False,
        verbose_name='Auth0 Protected',
        help_text='When enabled, this page requires Auth0 authentication to access.'
    )
    allowed_roles = ParentalManyToManyField(Auth0AccessRole, blank=True)

    auth0_protected_panel = MultiFieldPanel(
        [
            FieldPanel('auth0_protected'),
            FieldPanel('allowed_roles'),
        ],
        heading='Auth0 Protection',
        classname='collapsible collapsed',
    )

    def serve(self, request):
        if request.user.is_authenticated:
            return super().serve(request)

        if self.auth0_protected:
            token = request.session.get('auth0_access_token')
            if not token:
                return redirect(build_auth0_authorization_url(request))

            try:
                claims = decode_and_verify(token)
            except Exception:
                # Token invalid/expired → re-auth
                return redirect(build_auth0_authorization_url(request))

            token_roles = set(claims.get(f'{settings.WAGTAILADMIN_BASE_URL}/oauth/roles', []))
            required = set(self.allowed_roles.values_list('name', flat=True))

            # If page lists roles and user doesn't have any -> 403
            if required and token_roles.isdisjoint(required):
                return HttpResponseForbidden('You don’t have access to this page.')

        return super().serve(request)

    class Meta:
        abstract = True


class QRCodeScan(models.Model):
    page = models.OneToOneField(
        'wagtailcore.Page',
        on_delete=models.CASCADE,
        related_name='qr_code_scan',
    )
    scan_count = models.PositiveIntegerField(default=0)
    last_scanned = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f'QR scans for "{self.page.title}": {self.scan_count}'


class QRCodeDocumentScan(models.Model):
    document = models.OneToOneField(
        'wagtaildocs.Document',
        on_delete=models.CASCADE,
        related_name='qr_code_scan',
    )
    scan_count = models.PositiveIntegerField(default=0)
    last_scanned = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f'QR scans for document "{self.document.title}": {self.scan_count}'


class TwentyFifthFeatureLandingPage(Page):
    pages = StreamField(
        [
            (
                "featured_page", blocks.PageChooserBlock(),
            ),
        ],
        blank=True,
        use_json_field=True,
        verbose_name="Featured Pages",
    )

    max_count = 1
    parent_page_types = ['core.TwentyFifthPageSingleton']
    subpage_types = []
    template = 'core/twenty_fifth_feature_landing_page.html'

    content_panels = Page.content_panels + [
        FieldPanel("pages"),
    ]
