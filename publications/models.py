from core.models import (
    BasicPageAbstract,
    ContentPage,
    FeatureablePageAbstract,
    FromTheArchivesPageAbstract,
    HeroContentTogglesAbstract,
    SearchablePageAbstract,
    ShareablePageAbstract,
    ThemeablePageAbstract,
)
from core.routers import RouterServeMixin
from django.apps import apps
from django.db import models
from django.http import Http404
from mediavalet.panels import MediaValetImageChooserPanel
from modelcluster.fields import ParentalKey
from streams.blocks import (
    BookPurchaseLinkBlock,
    PDFDownloadBlock,
    EPubDownloadBlock,
    CTABlock,
    T7CommuniqueBlock,
    ParagraphBlock,
)
from wagtail.admin.panels import (
    FieldPanel,
    InlinePanel,
    MultiFieldPanel,
    PageChooserPanel,
)
from wagtail.blocks import (
    RichTextBlock,
)
from wagtail.contrib.routable_page.models import RoutablePageMixin, route
from wagtail.fields import RichTextField, StreamField
from wagtail.models import Orderable, Page
from wagtail.search import index
from wagtail.documents.models import Document


class PublicationListPage(RouterServeMixin, RoutablePageMixin, BasicPageAbstract,
                          SearchablePageAbstract, ThemeablePageAbstract, Page):
    """Publication list page"""

    t7_communiques = StreamField(
        [
            ('t7_communique', T7CommuniqueBlock()),
        ],
        blank=True,
        null=True,
    )

    def featured_publications_list(self):
        featured_publications = []
        for item in self.featured_publications.prefetch_related(
            'publication_page',
            'publication_page__topics',
        ).all():
            featured_publications.append(item.publication_page)
        return featured_publications

    def featured_essay_series(self):
        from articles.models import ArticleSeriesPage
        return ArticleSeriesPage.objects.prefetch_related(
            'topics',
        ).live().public().order_by('-publishing_date')[:10]

    @route(r'^essays/$')
    def essays(self, request):
        try:
            from articles.models import ArticleTypePage
            article_type_essay_page = ArticleTypePage.objects.get(title='Essays')
            return article_type_essay_page.specific.serve(request)
        except ArticleTypePage.DoesNotExist:
            raise Http404

    def get_template(self, request, *args, **kwargs):
        site = self.get_site()
        if site.site_name == 'Think 7 Canada':
            return 'think7/publication_list_page.html'

        standard_template = super(PublicationListPage, self).get_template(request, *args, **kwargs)
        return standard_template

    def get_context(self, request):
        from core.heroes import _breadcrumb

        context = super().get_context(request)
        context['hero_crumbs'] = _breadcrumb(self)

        site = self.get_site()
        if site.site_name == 'Think 7 Canada':
            taskforce_slug = request.GET.get('taskforce')
            publications = T7PublicationPage.objects.filter(publication_type="policy_briefs").live().public().order_by('-publishing_date')
            if taskforce_slug:
                filtered_publications = publications.filter(taskforce__slug=taskforce_slug)
            ProjectPage = apps.get_model('research', 'ProjectPage')
            taskforces = ProjectPage.objects.filter(id__in=publications.values_list('taskforce__id', flat=True)).distinct()

            context['publications'] = filtered_publications if taskforce_slug else publications
            context['taskforces'] = taskforces
            context['selected_taskforce'] = taskforce_slug

        return context

    max_count = 2
    parent_page_types = ['home.HomePage', 'home.Think7HomePage']
    subpage_types = [
        'articles.ArticleSeriesListPage',
        'articles.ArticleTypePage',
        'publications.PublicationPage',
        'publications.T7PublicationPage',
        'publications.PublicationTypePage',
        'publications.PublicationSeriesListPage'
    ]
    templates = 'publications/publication_list_page.html'

    content_panels = [
        BasicPageAbstract.title_panel,
        BasicPageAbstract.hero_link_panel,
        BasicPageAbstract.body_panel,
        BasicPageAbstract.images_panel,
        MultiFieldPanel(
            [
                InlinePanel(
                    'featured_publications',
                    max_num=12,
                    min_num=0,
                    label='Publication',
                ),
            ],
            heading='Featured Publications',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('t7_communiques'),
            ],
            heading='Theme Fields',
            help_text='These are additional fields required for specific themed content, and are not needed for normal content.',
            classname='collapsible collapsed',
        ),
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.submenu_panel,
        ThemeablePageAbstract.surface_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields + SearchablePageAbstract.search_fields

    class Meta:
        verbose_name = 'Publication List Page'


class PublicationListPageFeaturedPublication(Orderable):
    publication_list_page = ParentalKey(
        'publications.PublicationListPage',
        related_name='featured_publications',
    )
    publication_page = models.ForeignKey(
        'publications.PublicationPage',
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name='+',
        verbose_name='Publication',
    )

    panels = [
        PageChooserPanel(
            'publication_page',
            ['publications.PublicationPage'],
        ),
    ]


class PublicationPage(
    BasicPageAbstract,
    HeroContentTogglesAbstract,
    ContentPage,
    FeatureablePageAbstract,
    FromTheArchivesPageAbstract,
    ShareablePageAbstract,
    ThemeablePageAbstract,
):
    """View publication page"""

    primary_theme = models.ForeignKey(
        'research.ThemePage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        help_text='Breadcrumb theme when the publication has no current program.',
    )

    # Publications default the hero banner OFF (override of HeroContentTogglesAbstract):
    # image_feature is authored as the card thumbnail, not a hero, so promoting it
    # to a full-bleed banner was never chosen per page (Tim, BugHerd #520 — Policy
    # Briefs especially). Authors flip it on per publication when it suits.
    show_hero_banner = models.BooleanField(
        default=False,
        verbose_name='Show image banner',
        help_text='Off by default for publications. Turn on to show the feature '
                  'image as a full-width banner (needs an image at least 1280px wide).',
    )

    class BookFormats(models.TextChoices):
        HARDCOVER = ('HC', 'Hardcover')
        PAPERBACK = ('PB', 'Paperback')
        TRADE_PB = ('TP', 'Trade PB')

    class PublicationTypes(models.TextChoices):
        BOOKS = ('books', 'Books')
        CIGI_COMMENTARIES = ('cigi_commentaries', 'CIGI Commentaries')
        CIGI_PAPERS = ('cigi_papers', 'CIGI Papers')
        COLLECTED_SERIES = ('collected_series', 'Collected Series')
        CONFERENCE_REPORTS = ('conference_reports', 'Conference Reports')
        ESSAY_SERIES = ('essay_series', 'Essay Series')
        POLICY_BRIEFS = ('policy_briefs', 'Policy Briefs')
        POLICY_MEMOS = ('policy_memos', 'Policy Memos')
        QUICK_INSIGHTS = ('quick_insights', 'Quick Insights')
        SPECIAL_REPORTS = ('special_reports', 'Special Reports')
        SPEECHES = ('speeches', 'Speeches')
        STUDENT_ESSAY = ('student_essay', 'Student Essay')
        T7COMMUNIQUE = ('t7_communique', 'T7 Communiqué')

    authors_intro = RichTextField(
        blank=True,
        features=['bold', 'italic', 'link'],
        verbose_name='About the Author intro',
        help_text='Optional short intro under the "About the Author(s)" '
                  'heading in the sidebar.',
    )
    body = StreamField(
        BasicPageAbstract.body_default_blocks + [
            BasicPageAbstract.body_chart_block,
        ],
        blank=True,
    )

    book_excerpt = RichTextField(
        blank=True,
        features=['bold', 'italic', 'link'],
        verbose_name='Excerpt',
    )
    book_excerpt_download = models.ForeignKey(
        'wagtaildocs.Document',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Excerpt Download',
    )
    book_format = models.CharField(
        blank=True,
        max_length=2,
        choices=BookFormats.choices,
        verbose_name='Format',
        help_text='Select the formation of this book/publication.',
    )
    book_pages = models.IntegerField(
        blank=True,
        null=True,
        verbose_name='Pages',
        help_text='Enter the number of pages in the book.',
    )
    book_publisher = models.CharField(blank=True, max_length=255)
    book_publisher_url = models.URLField(blank=True)
    book_purchase_links = StreamField(
        [
            ('purchase_link', BookPurchaseLinkBlock())
        ],
        blank=True,
        use_json_field=True,
    )
    book_epub_downloads = StreamField(
        [
            ('epub_download', EPubDownloadBlock())
        ],
        blank=True,
        verbose_name='ePub Downloads',
        use_json_field=True,
    )
    ctas = StreamField(
        [
            ('ctas', CTABlock())
        ],
        blank=True,
        verbose_name='Call to Action Buttons',
        use_json_field=True,
    )
    editorial_reviews = StreamField(
        [
            ('editorial_review', RichTextBlock(
                features=['bold', 'italic', 'link'],
            )),
        ],
        blank=True,
        use_json_field=True,
    )
    embed_issuu = models.URLField(
        blank=True,
        verbose_name='Issuu Embed',
        help_text='Enter the Issuu URL (https://issuu.com/cigi/docs/modern_conflict_and_ai_web) to add an embedded Issuu document.',
    )
    embed_youtube = models.URLField(
        blank=True,
        verbose_name='YouTube Embed',
        help_text='Enter the YouTube URL (https://www.youtube.com/watch?v=4-Xkn1U1DkA) or short URL (https://youtu.be/o5acQ2GxKbQ) to add an embedded video.',
    )
    # Footnotes / Works Cited, ported from ArticlePage (Tim + Tia, BugHerd
    # #472): new publications had no end-matter fields, so editors typed
    # footnotes into the body as plain paragraphs. Same features as the
    # article fields; the reading shell already renders both sections.
    footnotes = RichTextField(
        blank=True,
        features=[
            'bold',
            'endofarticle',
            'h3',
            'h4',
            'italic',
            'link',
            'ol',
            'ul',
            'subscript',
            'superscript',
            'anchor',
        ],
    )
    works_cited = RichTextField(
        blank=True,
        features=[
            'bold',
            'endofarticle',
            'h3',
            'h4',
            'italic',
            'link',
            'ol',
            'ul',
            'subscript',
            'superscript',
        ],
    )
    image_cover = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Cover image',
        help_text='An image of the cover of the publication.',
    )
    image_poster = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Poster image',
        help_text='A poster image which will be used in the highlights section of the homepage.',
    )
    isbn = models.CharField(
        blank=True,
        max_length=32,
        verbose_name='ISBN',
        help_text='Enter the print ISBN for this book.',
    )
    isbn_ebook = models.CharField(
        blank=True,
        max_length=32,
        verbose_name='eBook ISBN',
        help_text='Enter the ISBN for the eBook version of this publication.',
    )
    isbn_hardcover = models.CharField(
        blank=True,
        max_length=32,
        verbose_name='Hardcover ISBN',
        help_text='Enter the ISBN for the hardcover version of this publication.',
    )
    pdf_downloads = StreamField(
        [
            ('pdf_download', PDFDownloadBlock())
        ],
        blank=True,
        verbose_name='PDF Downloads',
        use_json_field=True,
    )
    publication_series = models.ForeignKey(
        'publications.PublicationSeriesPage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    publication_type = models.ForeignKey(
        'publications.PublicationTypePage',
        null=True,
        blank=False,
        on_delete=models.SET_NULL,
        related_name='publications',
    )
    short_description = RichTextField(
        blank=True,
        null=False,
        features=['bold', 'italic', 'link'],
    )
    dph_term = models.CharField(
        blank=True,
        max_length=255,
        verbose_name='DPH Working Paper Term',
        help_text='Override field for DPH Working Paper term. Ex. "Summer 2024"',
    )

    # Reference field for the Drupal-Wagtail migrator. Can be removed after.
    drupal_node_id = models.IntegerField(blank=True, null=True)

    def featured_person_list(self):
        """
        For featured publications, only display the first 3 authors/editors.
        """

        # @todo test
        person_list = list(self.authors.all()) + list(self.editors.all())
        del person_list[3:]
        result = []
        for person in person_list:
            if person.author:
                result.append(person.author)
            elif person.editor:
                result.append(person.editor)
        return result

    def featured_person_list_has_more(self):
        """
        If there are more than 3 authors/editors for featured publications,
        display "and more".
        """

        # @todo test
        return (self.author_count + self.editor_count) > 3

    def has_book_metadata(self):
        return (
            self.publication_type and
            self.publication_type.title == 'Books' and
            (self.book_format or self.book_pages or self.book_publisher or self.isbn or self.isbn_ebook or self.isbn_hardcover)
        )

    def disclaimer(self):
        if self.publication_type and self.publication_type.title == 'DigiFin Policy Brief':
            return 'Disclaimer: This policy brief has been reviewed by the Future of Digital Finance conference organizers but has not been through CIGI’s formal editing process.'
        return False

    def display_authors(self):
        return self.publication_type.title != 'DigiFin Policy Brief' if self.publication_type else True

    # Theme dirs that still keep a legacy publication fork (retiring per
    # legacy-page-conversion-plan §7a — DPH publications are being cleared to the
    # DS single via clear_dph_publication_themes). Any other theme renders the DS
    # template.
    THEMED_FORK_DIRS = {'dph'}

    def get_template(self, request, *args, **kwargs):
        standard_template = super(PublicationPage, self).get_template(request, *args, **kwargs)
        if self.publication_type:
            if self.publication_type.title == 'Quick Insights':
                return 'publications/publication_quick_insights_page.html'
        if self.theme and self.get_theme_dir() in self.THEMED_FORK_DIRS:
            return f'themes/{self.get_theme_dir()}/publication_page.html'
        return standard_template

    def get_context(self, request, *args, **kwargs):
        context = super().get_context(request, *args, **kwargs)
        # DPH Working Paper single = Publication single + the DPH brand chrome
        # (charcoal header/main + green accent + green subscribe band, per the
        # 1595 hub frames); body modules inherit it. The publication hero keeps
        # its own (light) surface per its template. Working Paper is the DPH
        # publication subtype (the resource hub excludes it as DPH content).
        if self.publication_type and self.publication_type.slug == 'working-paper':
            context['header_surface'] = 'charcoal'
            context['main_surface'] = 'charcoal'
            context['main_accent_scheme'] = 'green'
            context['subscribe_scheme'] = 'green'
        return context

    content_panels = [
        BasicPageAbstract.title_panel,
        MultiFieldPanel(
            [
                FieldPanel('short_description'),
                FieldPanel('body'),
                FieldPanel('footnotes'),
                FieldPanel('works_cited'),
            ],
            heading='Body',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                PageChooserPanel(
                    'publication_type',
                    ['publications.PublicationTypePage'],
                ),
                FieldPanel('publishing_date'),
                FieldPanel('dph_term'),
            ],
            heading='General Information',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                InlinePanel('authors'),
                FieldPanel('authors_intro'),
            ],
            heading='Authors',
            classname='collapsible collapsed',
        ),
        ContentPage.editors_panel,
        MultiFieldPanel(
            [
                FieldPanel('book_publisher'),
                FieldPanel('book_publisher_url'),
                FieldPanel('book_format'),
                FieldPanel('isbn'),
                FieldPanel('isbn_hardcover'),
                FieldPanel('isbn_ebook'),
                FieldPanel('book_pages'),
                FieldPanel('book_purchase_links'),
                FieldPanel('book_epub_downloads'),
                FieldPanel('book_excerpt_download'),
                FieldPanel('book_excerpt'),
            ],
            heading='Book Info',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('editorial_reviews'),
            ],
            heading='Editorial Reviews',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                MediaValetImageChooserPanel('image_cover'),
                MediaValetImageChooserPanel('image_poster'),
            ],
            heading='Images',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('embed_issuu'),
                FieldPanel('pdf_downloads'),
                FieldPanel('ctas'),
                FieldPanel('embed_youtube'),
            ],
            heading='Media',
            classname='collapsible collapsed',
        ),
        ContentPage.recommended_panel,
        MultiFieldPanel(
            [
                FieldPanel('topics'),
                FieldPanel('projects'),
                PageChooserPanel('primary_theme', ['research.ThemePage']),
                PageChooserPanel(
                    'publication_series',
                    ['publications.PublicationSeriesPage'],
                ),
            ],
            heading='Related',
            classname='collapsible collapsed',
        ),
        FromTheArchivesPageAbstract.from_the_archives_panel,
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

    search_fields = BasicPageAbstract.search_fields \
        + ContentPage.search_fields \
        + [
            index.FilterField('publication_series'),
            index.FilterField('publication_type'),
            index.FilterField('publishing_date'),
        ]

    parent_page_types = ['publications.PublicationListPage']
    subpage_types = []
    templates = 'publications/publication_page.html'

    class Meta:
        verbose_name = 'Publication'
        verbose_name_plural = 'Publications'


class PublicationTypePage(BasicPageAbstract, Page):
    # Reference field for the Drupal-Wagtail migrator. Can be removed after.
    drupal_taxonomy_id = models.IntegerField(blank=True, null=True)

    content_panels = [
        BasicPageAbstract.title_panel,
        BasicPageAbstract.body_panel,
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.submenu_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields

    parent_page_types = ['publications.PublicationListPage']
    subpage_types = []
    templates = 'publications/publication_type_page.html'

    class Meta:
        verbose_name = 'Publication Type'
        verbose_name_plural = 'Publication Types'


class PublicationSeriesListPage(BasicPageAbstract, Page):
    max_count = 1
    parent_page_types = ['home.HomePage', 'publications.PublicationListPage']
    subpage_types = ['publications.PublicationSeriesPage']
    templates = 'publications/publication_series_list_page.html'

    content_panels = [
        BasicPageAbstract.title_panel,
        BasicPageAbstract.body_panel,
        BasicPageAbstract.images_panel,
    ]
    settings_panels = Page.settings_panels + [
        BasicPageAbstract.submenu_panel,
    ]

    search_fields = Page.search_fields + BasicPageAbstract.search_fields
    templates = 'publications/publication_series_list_page.html'

    class Meta:
        verbose_name = 'Publication Series List Page'


class PublicationSeriesPage(
    BasicPageAbstract,
    ContentPage,
    FeatureablePageAbstract,
):
    # Reference field for Drupal-Wagtail migrator. Can be removed after.
    drupal_node_id = models.IntegerField(blank=True, null=True)

    image_poster = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Poster image',
        help_text='A poster image which will be used in the highlights section of the homepage.',
    )

    @property
    def series_authors(self):
        authors = set()
        publications = PublicationPage.objects.live().public().filter(publication_series=self)
        for publication in publications:
            for author in publication.authors.all():
                authors.add(author.author)
        authors_list = list(authors)
        authors_list.sort(key=lambda x: x.last_name)
        return authors_list

    content_panels = [
        BasicPageAbstract.title_panel,
        BasicPageAbstract.body_panel,
        MultiFieldPanel(
            [
                FieldPanel('publishing_date'),
            ],
            heading='General Information',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                MediaValetImageChooserPanel('image_hero'),
                MediaValetImageChooserPanel('image_poster'),
            ],
            heading='Images',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('topics'),
                FieldPanel('projects'),
            ],
            heading='Related',
            classname='collapsible collapsed',
        ),
    ]
    promote_panels = Page.promote_panels + [
        FeatureablePageAbstract.feature_panel,
        SearchablePageAbstract.search_panel,
    ]

    search_fields = ContentPage.search_fields + BasicPageAbstract.search_fields + [
        index.FilterField('series_authors'),
        index.FilterField('publishing_date'),
    ]

    parent_page_types = ['publications.PublicationSeriesListPage']
    subpage_types = []
    templates = 'publications/publication_series_page.html'

    class Meta:
        verbose_name = 'Publication Series'
        verbose_name_plural = 'Publication Series'


class T7PublicationPage(Page):
    """View T7 publication page"""

    class PublicationTypes(models.TextChoices):
        POLICY_BRIEFS = ('policy_briefs', 'Policy Briefs')
        COMMUNIQUE = ('communique', 'Communiqué')

    class ArchiveStatus(models.IntegerChoices):
        UNARCHIVED = (0, 'No')
        ARCHIVED = (1, 'Yes')

    abstract = RichTextField(
        features=[
            'bold',
            'dropcap',
            'endofarticle',
            'paragraph_heading',
            'h2',
            'h3',
            'h4',
            'hr',
            'image',
            'italic',
            'link',
            'ol',
            'subscript',
            'superscript',
            'ul',
            'anchor',
        ],
        null=True,
        blank=True,
    )
    body = StreamField(
        [
            ('paragraph', ParagraphBlock()),
        ],
        blank=True,
        null=True,
        use_json_field=True,
    )
    publishing_date = models.DateTimeField(blank=False, null=True)
    publication_type = models.CharField(
        max_length=64,
        choices=PublicationTypes.choices,
    )
    taskforce = models.ForeignKey(
        'research.ProjectPage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    archive = models.IntegerField(
        choices=ArchiveStatus.choices,
        default=ArchiveStatus.UNARCHIVED,
        help_text='Whether this publication was from a previous G7 summit.',
    )
    authors = models.CharField(max_length=255, blank=True)
    special_focus_authors = models.CharField(max_length=255, blank=True)
    co_authors = models.CharField(max_length=255, blank=True)
    team_fao_italy = models.CharField(max_length=255, blank=True)
    united_states = models.CharField(max_length=255, blank=True)
    image_feature = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Feature image',
        help_text='A landscape image used in featuring the publication on the landing page',
    )
    image_poster = models.ForeignKey(
        'images.CigionlineImage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Poster image',
        help_text='A portrait image displayed on the publication page',
    )
    pdf_attachment = models.ForeignKey(
        Document,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+"
    )
    pdf_attachment_fr = models.ForeignKey(
        Document,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+"
    )
    subtitle = RichTextField(blank=True, null=False, features=['bold', 'italic', 'link'])

    @property
    def t7_authors(self):
        if self.authors:
            return self.authors.split(', ')

    content_panels = Page.content_panels + [
        MultiFieldPanel(
            [
                FieldPanel('subtitle'),
                FieldPanel('body'),
                FieldPanel('abstract'),
            ],
            heading='Body',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('publishing_date'),
                FieldPanel('publication_type'),
                FieldPanel('taskforce'),
                FieldPanel('archive'),
            ],
            heading='General Information',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                FieldPanel('authors'),
            ],
            heading='Authors',
            classname='collapsible collapsed',
        ),
        MultiFieldPanel(
            [
                MediaValetImageChooserPanel('image_feature'),
                MediaValetImageChooserPanel('image_poster'),
                FieldPanel('pdf_attachment'),
                FieldPanel('pdf_attachment_fr'),
            ],
            heading='Assets',
            classname='collapsible collapsed',
        ),
    ]

    parent_page_types = ['publications.PublicationListPage']
    subpage_types = []
    templates = 'think7/publication_page.html'

    def get_template(self, request, *args, **kwargs):
        return 'think7/publication_page.html'

    class Meta:
        verbose_name = 'T7 Publication'
        verbose_name_plural = 'T7 Publications'
