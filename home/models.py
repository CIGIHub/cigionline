import logging
from core.models import BasicPageAbstract
from django.db import models
from modelcluster.fields import ParentalKey
from publications.models import PublicationPage, PublicationListPage
from research.models import ProjectPage, ProjectListPage
from events.models import EventPage, EventListPage
from features.models import (
    HomePageFeaturedPromotionsList,
    HomePageFeaturedContentList,
    HomePageFeaturedPublicationsList,
    HomePageFeaturedExpertsList,
    HomePageFeaturedMultimediaList,
    HomePageFeaturedHighlightsList,
    HomePageFeaturedEventsList,
)
from streams.blocks import (
    ParagraphBlock,
    PersonsListBlock,
    T7CommuniqueBlock,
    PrimaryHeroBlock,
    AltHeroBlock,
    SplitHeroBlock,
    BannerBlock,
    NewsCarouselBlock,
    NewsGridBlock,
    ExpertsGridBlock,
    ExpertsCarouselBlock,
    ProgramSpotlightBlock,
    ProgramGridBlock,
    ProgramsCarouselBlock,
    EventsCarouselBlock,
    ResourceCarouselBlock,
    ResourceBentoBlock,
    CTAImageBlock,
    ImageTextBlock,
    TextCardGridBlock,
    StatsBlock,
    VideoTextBlock,
    GalleryTextBlock,
    TrendingIssuesBlock,
    JobsListBlock,
    AccordionModuleBlock,
    ComposableTabsBlock,
    NewsletterSubscriptionBlock,
    NewsletterSignupCTABlock,
    SupportingMaterialsBlock,
    VideoCarouselBlock,
)
from wagtail.admin.panels import (
    InlinePanel,
    MultiFieldPanel,
    PageChooserPanel,
    FieldPanel
)
from wagtail.fields import RichTextField, StreamField
from wagtail.models import Orderable, Page
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from people.models import PersonPage
from multimedia.models import MultimediaPage
import random

logger = logging.getLogger(__name__)


class HomePage(Page):
    """Singleton model for the home page."""

    banner_text = RichTextField(
        blank=True,
        null=True,
        verbose_name='Banner Text',
    )

    # Design-system homepage body. Composed of DS modules; the dynamic modules
    # (Program Spotlight, Experts Grid, Events Carousel, News Grid) auto-query, so
    # a seeded default renders populated without hand-entry. The legacy panels
    # below are retained for backwards compatibility but are no longer rendered.
    body = StreamField(
        [
            ('primary_hero', PrimaryHeroBlock()),
            ('alt_hero', AltHeroBlock()),
            ('split_hero', SplitHeroBlock()),
            ('banner', BannerBlock()),
            ('news_grid', NewsGridBlock()),
            ('news_carousel', NewsCarouselBlock()),
            ('experts_grid', ExpertsGridBlock()),
            ('experts_carousel', ExpertsCarouselBlock()),
            ('program_spotlight', ProgramSpotlightBlock()),
            ('program_grid', ProgramGridBlock()),
            ('programs_carousel', ProgramsCarouselBlock()),
            ('events_carousel', EventsCarouselBlock()),
            ('resource_carousel', ResourceCarouselBlock()),
            ('resource_bento', ResourceBentoBlock()),
            ('cta_image', CTAImageBlock()),
            ('image_text', ImageTextBlock()),
            ('text_card_grid', TextCardGridBlock()),
            ('stats', StatsBlock()),
            ('video_text', VideoTextBlock()),
            ('gallery_text', GalleryTextBlock()),
            ('trending_issues', TrendingIssuesBlock()),
            ('jobs_list', JobsListBlock()),
            ('accordion_module', AccordionModuleBlock()),
            ('composable_tabs', ComposableTabsBlock()),
            ('supporting_materials', SupportingMaterialsBlock()),
            ('video_carousel', VideoCarouselBlock()),
            ('newsletter_subscription', NewsletterSubscriptionBlock()),
            ('newsletter_signup_cta', NewsletterSignupCTABlock()),
        ],
        blank=True,
        use_json_field=True,
    )

    # Legacy panels removed from the editor (Tim + Tia, BugHerd #448): the DS
    # homepage renders `body` only, so Banner, Featured Content, Highlights,
    # Featured Multimedia, Featured Experts and Promotion Blocks fed nothing
    # and confused editors. The relations and their data stay untouched —
    # only the admin panels are gone.
    content_panels = Page.content_panels + [
        FieldPanel('body'),
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.qr_code_panel,
    ]

    def get_featured_pages(self):
        try:
            featured_pages_list = HomePageFeaturedContentList.objects.first().featured_pages
            featured_page_ids = [page.value['page'].id for page in featured_pages_list]
            hide_flags = [bool(item.value.get("hide_publication_date")) for item in featured_pages_list]
            featured_items = [{"page_id": pid, "hide_publication_date": hide} for pid, hide in zip(featured_page_ids, hide_flags)]
        except Exception:
            logger.exception("Failed to build featured experts")
            featured_page_ids = self.featured_pages.order_by('sort_order').values_list('featured_page', flat=True)
        pages = Page.objects.specific().in_bulk(featured_page_ids)
        return [{"page": pages[x["page_id"]], "hide_publication_date": x["hide_publication_date"]} for x in featured_items]

    def get_featured_experts(self):
        try:
            featured_experts = HomePageFeaturedExpertsList.objects.first().featured_experts
            featured_expert_ids = [expert.value['page'].id for expert in featured_experts]
        except Exception:
            logger.exception("Failed to build featured highlights")
            featured_expert_ids = self.featured_experts.values_list('featured_expert', flat=True)

        experts = PersonPage.objects.in_bulk(featured_expert_ids)
        return [experts[x] for x in featured_expert_ids]

    def get_featured_experts_list(self):
        from core.queries import discoverable_pages

        featured_experts = self.get_featured_experts()
        exclude_ids = [expert.id for expert in featured_experts]

        available_experts = discoverable_pages(PersonPage.objects.live().public())
        additional_experts_id_list = list(available_experts.filter(
            person_types__name='Expert',
            archive=0
        ).exclude(id__in=exclude_ids).distinct().values_list('id', flat=True))
        random_additional_experts_id_list = random.sample(additional_experts_id_list, min(len(additional_experts_id_list), 3))
        featured_experts = list(featured_experts) + list(available_experts.filter(
            id__in=random_additional_experts_id_list))[:3 - len(featured_experts)]

        return featured_experts

    def get_highlight_pages(self):
        try:
            highlight_pages = HomePageFeaturedHighlightsList.objects.first().featured_highlights
            highlight_page_ids = [page.value['page'].id for page in highlight_pages]
        except Exception:
            logger.exception("Failed to build featured publications")
            highlight_page_ids = self.highlight_pages.values_list('highlight_page', flat=True)

        pages = Page.objects.specific().prefetch_related(
            'authors__author',
            'topics',
        ).in_bulk(highlight_page_ids)
        return [pages[x] for x in highlight_page_ids]

    def get_featured_multimedia(self):
        try:
            featured_multimedia = HomePageFeaturedMultimediaList.objects.first().featured_multimedia
            featured_multimedia_ids = [multimedia.value['page'].id for multimedia in featured_multimedia]
        except Exception:
            logger.exception("Failed to build featured publications (fallback)")
            featured_multimedia_ids = self.featured_multimedia.values_list('featured_multimedia', flat=True)

        multimedia = MultimediaPage.objects.prefetch_related(
            'authors__author',
            'topics',
        ).in_bulk(featured_multimedia_ids)
        return [multimedia[x] for x in featured_multimedia_ids]

    def get_featured_publications(self):
        featured_publications = []
        try:
            featured_publications_list = HomePageFeaturedPublicationsList.objects.first().featured_publications
            featured_publication_ids = [publication.value['page'].id for publication in featured_publications_list]
            featured_publications_query_set = PublicationPage.objects.prefetch_related(
                'authors__author',
                'topics',
            ).in_bulk(featured_publication_ids)
            featured_publications = [featured_publications_query_set[x] for x in featured_publication_ids]
        except Exception:
            logger.exception("Failed to build featured events")

        if len(featured_publications) == 0:
            featured_page_ids = []
            try:
                featured_pages_list = HomePageFeaturedContentList.objects.first().featured_pages
                featured_page_ids = [page.value['page'].id for page in featured_pages_list]
            except Exception:
                logger.exception("Failed to build featured events (fallback)")
                featured_page_ids = self.featured_pages.values_list('featured_page', flat=True)
            featured_publications = PublicationPage.objects.prefetch_related(
                'authors__author',
                'topics',
            ).live().public().exclude(id__in=featured_page_ids).exclude(publication_type__title__in=['Working Paper', 'DigiFin Policy Brief', 'Unofficial Publications']).order_by('-publishing_date')[:4]

        return featured_publications

    def get_featured_events(self):
        featured_events = []
        try:
            featured_events_query_set = HomePageFeaturedEventsList.objects.first().featured_events
            featured_event_ids = [event.value['page'].id for event in featured_events_query_set]
            featured_events = EventPage.objects.prefetch_related(
                'authors__author',
                'topics',
            ).in_bulk(featured_event_ids)
            featured_events = [featured_events[x] for x in featured_events]
        except Exception:
            logger.exception("Failed to build featured multimedia")

        if len(featured_events) == 0:
            featured_events = EventListPage.objects.first().get_featured_events()[:3]
            if not featured_events:
                now = timezone.now()
                from core.queries import discoverable_pages
                available_events = discoverable_pages(EventPage.objects.prefetch_related(
                    'multimedia_page',
                    'topics',
                ).live().public())
                future_events = available_events.filter(
                    publishing_date__gt=now).order_by('publishing_date')[:3]
                if len(future_events) < 3:
                    Q = models.Q
                    past_events = available_events.filter(
                        Q(event_end__isnull=True, publishing_date__lt=now)
                        | Q(event_end__lt=now)
                    ).order_by('-publishing_date')[:3]
                    featured_events = (list(future_events) + list(past_events))[:3]
                else:
                    featured_events = future_events

            # Ensure we never auto-pick events that are excluded from search.
            # (Editors can still feature them explicitly via the featured list.)
            featured_events = [e for e in featured_events if not getattr(e, 'exclude_from_search', False)]

        return featured_events

    def get_promotion_blocks(self):
        promotion_blocks = [block.value['block'] for block in HomePageFeaturedPromotionsList.objects.first().featured_promotions]

        return promotion_blocks

    def featured_content_revision_created_at(self):
        try:
            return HomePageFeaturedContentList.objects.first().last_published_at
        except Exception:
            return ''

    def featured_publications_revision_created_at(self):
        try:
            return f'{HomePageFeaturedPublicationsList.objects.first().last_published_at}{HomePageFeaturedContentList.objects.first().last_published_at}'
        except Exception:
            return ''

    def featured_events_revision_created_at(self):
        try:
            return HomePageFeaturedEventsList.objects.first().last_published_at
        except Exception:
            return ''

    def featured_promotions_revision_created_at(self):
        try:
            return HomePageFeaturedPromotionsList.objects.first().last_published_at
        except Exception:
            return ''

    def featured_highlights_revision_created_at(self):
        try:
            return HomePageFeaturedHighlightsList.objects.first().last_published_at
        except Exception:
            return ''

    def featured_multimedia_revision_created_at(self):
        try:
            return HomePageFeaturedMultimediaList.objects.first().last_published_at
        except Exception:
            return ''

    def featured_experts_revision_created_at(self):
        try:
            return HomePageFeaturedExpertsList.objects.first().last_published_at
        except Exception:
            return ''

    def get_context(self, request):
        context = super().get_context(request)
        context['featured_pages'] = self.get_featured_pages()
        context['featured_experts'] = self.get_featured_experts_list()
        context['highlight_pages'] = self.get_highlight_pages()
        context['featured_multimedia'] = self.get_featured_multimedia()
        context['featured_publications'] = self.get_featured_publications()
        context['featured_events'] = self.get_featured_events()
        context['promotion_blocks'] = self.get_promotion_blocks()
        # DS homepage leads with the dark primary hero, so the nav is dark too.
        context['header_surface'] = 'dark'
        return context

    def serve(self, request, *args, **kwargs):
        response = super().serve(request, *args, **kwargs)
        add_never_cache_headers(response)
        return response

    max_count = 1
    subpage_types = [
        'annual_reports.StrategicPlanSPAPage',
        'articles.ArticleLandingPage',
        'articles.ArticleListPage',
        'articles.ArticleSeriesListPage',
        'articles.ArticleSeriesPage',
        'articles.MediaLandingPage',
        'careers.JobPostingListPage',
        'contact.ContactPage',
        'core.BasicPage',
        'core.PrivacyNoticePage',
        'core.TwentyFifthPageSingleton',
        'events.EventListPage',
        'features.FeaturesListPage',
        'multimedia.MultimediaListPage',
        'multimedia.MultimediaSeriesListPage',
        'multimedia.MultimediaSeriesPage',
        'newsletters.NewsletterListPage',
        'people.PeoplePage',
        'people.PersonListPage',
        'publications.PublicationListPage',
        'publications.PublicationSeriesListPage',
        'research.ProjectListPage',
        'research.ResearchLandingPage',
        'policy_popup.PolicyPopupGroupPage',
        'research.TopicListPage',
        'subscribe.SubscribePage',
    ]
    templates = 'core/home_page.html'

    class Meta:
        verbose_name = 'Home Page'


class Think7HomePage(Page):
    """Singleton model for the Think 7 Canada home page."""

    body = StreamField(
        [
            ('paragraph', ParagraphBlock()),
        ],
        blank=True,
    )
    board_members = StreamField(
        [
            ('board_members', PersonsListBlock()),
        ],
        blank=True,
    )
    release_stage = models.CharField(
        max_length=255,
        blank=True,
        null=True,
    )
    communiques = StreamField(
        [
            ('communique', T7CommuniqueBlock()),
        ],
        blank=True,
    )

    content_panels = Page.content_panels + [
        MultiFieldPanel(
            [
                FieldPanel('communiques'),
                FieldPanel('body'),
            ],
            heading='Body',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('board_members'),
            ],
            heading='Board Members',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('release_stage'),
            ],
            heading='Release Stage',
            classname='collapsible collapsed',
        ),
    ]

    def get_task_forces(self):
        return self.get_children().type(ProjectListPage).first().get_children().type(ProjectPage).live().specific().annotate(publishing_date=models.F('contentpage__publishing_date')).order_by('publishing_date')

    def get_latest_publication(self):
        return self.get_children().type(PublicationListPage).first().get_children().type(PublicationPage).live().public().first()

    def get_latest_event(self):
        return self.get_children().type(EventListPage).first().get_children().type(EventPage).live().public().first()

    max_count = 1
    subpage_types = [
        'articles.ArticleListPage',
        'contact.ContactPage',
        'core.BasicPage',
        'core.Think7AbstractPage',
        'events.EventListPage',
        'people.PersonListPage',
        'people.PeoplePage',
        'publications.PublicationListPage',
        'research.ProjectListPage',
    ]

    def get_template(self, request, *args, **kwargs):
        return 'think7/home_page.html'

    class Meta:
        verbose_name = 'Think 7 Home Page'


class HomePageFeaturedPage(Orderable):
    home_page = ParentalKey(
        'home.HomePage',
        related_name='featured_pages',
    )
    featured_page = models.ForeignKey(
        'core.ContentPage',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='+',
        verbose_name='Content Page',
    )

    panels = [
        PageChooserPanel(
            'featured_page',
            ['core.ContentPage'],
        ),
    ]


class HomePageHighlightPage(Orderable):
    home_page = ParentalKey(
        'home.HomePage',
        related_name='highlight_pages',
    )
    highlight_page = models.ForeignKey(
        'wagtailcore.Page',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='+',
        verbose_name='Highlight',
    )

    panels = [
        PageChooserPanel(
            'highlight_page',
            ['articles.ArticleSeriesPage', 'publications.PublicationPage'],
        ),
    ]


class HomePageFeaturedExperts(Orderable):
    home_page = ParentalKey(
        'home.HomePage',
        related_name='featured_experts',
    )
    featured_expert = models.ForeignKey(
        'people.PersonPage',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='+',
        verbose_name='Expert',
    )

    panels = [
        PageChooserPanel(
            'featured_expert',
            ['people.PersonPage'],
        ),
    ]


class HomePageFeaturedMultimedia(Orderable):
    home_page = ParentalKey(
        'home.HomePage',
        related_name='featured_multimedia',
    )
    featured_multimedia = models.ForeignKey(
        'multimedia.MultimediaPage',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='+',
        verbose_name='Multimedia',
    )

    panels = [
        PageChooserPanel(
            'featured_multimedia',
            ['multimedia.MultimediaPage'],
        ),
    ]


class HomePagePromotionBlocks(Orderable):
    home_page = ParentalKey(
        'home.HomePage',
        related_name='promotion_blocks',
    )
    promotion_block = models.ForeignKey(
        'promotions.PromotionBlock',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='+',
        verbose_name='Promotion Block',
    )

    panels = [
        FieldPanel(
            'promotion_block',
        ),
    ]
