from core.models import BasicPage
from wagtail.models import Page
from articles.models import ArticlePage, ArticleTypePage
from django.contrib.auth.models import User
from home.models import HomePage, Think7HomePage
from django.template import Context, Template
from wagtail.test.utils import WagtailPageTestCase
from wagtail.test.utils.form_data import nested_form_data
from utils.helpers import CreatePage, CreateArticlePage
from datetime import date
import csv
from io import StringIO
import tempfile
from unittest.mock import MagicMock, patch
from django.core.management import call_command
from django.test import SimpleTestCase

from .models import (
    ProjectListPage,
    ProjectPage,
    ResearchLandingPage,
    TopicListPage,
    TopicPage,
)


class TopicsUpdateCommandTests(SimpleTestCase):
    def run_update(self, source, target, pages, *options):
        from .management.commands.topics_update import Command

        def find_topic(title):
            return {'Gender': source, 'Human Rights': target}.get(title)

        def filter_topic(*, title):
            query = MagicMock()
            query.first.return_value = find_topic(title)
            return query

        page_query = MagicMock()
        page_query.distinct.return_value.order_by.return_value = page_query
        page_query.exists.return_value = bool(pages)
        page_query.__iter__.return_value = iter(pages)
        with (
            patch.object(Command, 'TOPIC_REPLACEMENTS', {'Gender': 'Human Rights'}),
            patch.object(Command, 'TOPICS_TO_UNTAG_ARCHIVE_UNPUBLISH', []),
            patch('research.management.commands.topics_update.TopicPage.objects.filter', side_effect=filter_topic),
            patch('research.management.commands.topics_update.ContentPage.objects.filter', return_value=page_query),
            patch('research.management.commands.topics_update.Page.objects.filter') as page_filter,
        ):
            page_filter.return_value.first.return_value = None
            output = StringIO()
            call_command('topics_update', *options, stdout=output)
            return output.getvalue()

    def test_retags_and_archives_even_if_no_pages_remain(self):
        for has_page in (True, False):
            with self.subTest(has_page=has_page):
                source = MagicMock(archive=TopicPage.ArchiveStatus.UNARCHIVED)
                target = MagicMock(pk=10)
                page = MagicMock(title='Page')
                page.specific_class = ArticlePage
                page.topics.filter.return_value.exists.return_value = False
                self.run_update(source, target, [page] if has_page else [])
                self.assertEqual(source.archive, TopicPage.ArchiveStatus.ARCHIVED)
                source.save.assert_called_once()
                if has_page:
                    page.topics.add.assert_called_once_with(target)
                    page.topics.remove.assert_called_once_with(source)
                    page.save.assert_called_once()

    def test_dry_run_and_missing_replacement_do_not_archive(self):
        for dry_run, has_target in ((True, True), (False, False)):
            with self.subTest(dry_run=dry_run, has_target=has_target):
                source = MagicMock(archive=TopicPage.ArchiveStatus.UNARCHIVED)
                target = MagicMock(pk=10) if has_target else None
                page = MagicMock(title='Page')
                page.specific_class = ArticlePage
                page.topics.filter.return_value.exists.return_value = False
                self.run_update(source, target, [page], *(['--dry-run'] if dry_run else []))
                self.assertEqual(source.archive, TopicPage.ArchiveStatus.UNARCHIVED)
                source.save.assert_not_called()
                page.topics.add.assert_not_called()
                page.topics.remove.assert_not_called()
                page.save.assert_not_called()

    def test_existing_replacement_is_not_added_twice(self):
        source = MagicMock(archive=TopicPage.ArchiveStatus.UNARCHIVED)
        target = MagicMock(pk=10)
        page = MagicMock(title='Page')
        page.specific_class = ArticlePage
        page.topics.filter.return_value.exists.return_value = True
        self.run_update(source, target, [page])
        page.topics.add.assert_not_called()
        page.topics.remove.assert_called_once_with(source)
        self.assertEqual(source.archive, TopicPage.ArchiveStatus.ARCHIVED)

    def test_replacement_log_names_topics_in_console_and_csv(self):
        source = MagicMock(archive=TopicPage.ArchiveStatus.UNARCHIVED)
        target = MagicMock(pk=10)
        page = MagicMock(title='Page', full_url='https://example.com/page/')
        page.specific_class = ArticlePage
        for dry_run in (False, True):
            for already_tagged in (False, True):
                with self.subTest(dry_run=dry_run, already_tagged=already_tagged):
                    page.topics.filter.return_value.exists.return_value = already_tagged
                    removal = 'would remove' if dry_run else 'removed'
                    addition = 'would add' if dry_run else 'added'
                    action = (
                        f'{removal} "Gender"; already tagged with "Human Rights"'
                        if already_tagged else
                        f'{removal} "Gender"; {addition} "Human Rights"'
                    )
                    with tempfile.TemporaryDirectory() as directory:
                        csv_path = f'{directory}/changes.csv'
                        options = ['--write-change-log-csv', '--change-log-csv-path', csv_path]
                        if dry_run:
                            options.append('--dry-run')
                        output = self.run_update(source, target, [page], *options)
                        prefix = '[dry-run] ' if dry_run else ''
                        self.assertIn(f'{prefix}Page (https://example.com/page/): {action}', output)
                        with open(csv_path, encoding='utf-8-sig', newline='') as csvfile:
                            rows = list(csv.DictReader(csvfile))
                        self.assertEqual(rows[0]['action'], action)
                        self.assertEqual(rows[0]['dry_run'], str(dry_run))


class ProjectListPageTests(WagtailPageTestCase):
    def test_projectlistpage_parent_page_types(self):
        self.assertAllowedParentPageTypes(
            ProjectListPage,
            {HomePage, Think7HomePage},
        )

    def test_projectlistpage_child_page_types(self):
        self.assertAllowedSubpageTypes(
            ProjectListPage,
            {ProjectPage},
        )


class ProjectPageTests(WagtailPageTestCase):
    def test_projectpage_parent_page_types(self):
        self.assertAllowedParentPageTypes(
            ProjectPage,
            {BasicPage, ProjectListPage},
        )

    def test_projectpage_child_page_types(self):
        self.assertAllowedSubpageTypes(
            ProjectPage,
            {},
        )


class ResearchLandingPageTests(WagtailPageTestCase):
    def test_researchlandingpage_parent_page_types(self):
        self.assertAllowedParentPageTypes(
            ResearchLandingPage,
            {HomePage},
        )

    def test_researchlandingpage_child_page_types(self):
        self.assertAllowedSubpageTypes(
            ResearchLandingPage,
            {},
        )


class TopicListPageTests(WagtailPageTestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username='testsuperuser',
            email='testsuperuser@example.com',
            password='testpassword'
        )
        self.client.login(username='testsuperuser', password='testpassword')

    def test_topiclistpage_parent_page_types(self):
        """
        Verify allowed parent page types.
        """
        self.assertAllowedParentPageTypes(
            TopicListPage,
            {HomePage},
        )

    def test_topiclistpage_child_page_types(self):
        """
        Verify allowed child page types.
        """
        self.assertAllowedSubpageTypes(
            TopicListPage,
            {TopicPage},
        )

    def test_can_create_under_homepage(self):
        """
        Test that a TopicListPage can be created as a child of a HomePage.
        """
        home_page = HomePage.objects.get()
        self.assertCanCreate(home_page, TopicListPage, nested_form_data({
            'title': 'Topics',
        }))

    def test_cannot_create_second_topiclistpage(self):
        """
        Test that a TopicListPage cannot be created if a TopicListPage already
        exists.
        """
        home_page = HomePage.objects.get()
        # Create the first TopicListPage
        self.assertCanCreate(home_page, TopicListPage, nested_form_data({
            'title': 'Topics',
        }))
        try:
            self.assertCanCreate(home_page, TopicListPage, nested_form_data({
                'title': 'Topics 2',
            }))
            self.fail('Expected to error')
        except AssertionError as ae:
            if str(ae) == "Creating a page research.topiclistpage didn't redirect the user to the expected page /admin/pages/3/, but to [(\'/admin/\', 302)]":
                pass
            else:
                raise ae


class TopicPageTests(WagtailPageTestCase):
    def test_topicpage_parent_page_types(self):
        """
        Verify allowed parent page types.
        """
        self.assertAllowedParentPageTypes(
            TopicPage,
            {TopicListPage},
        )

    def test_topicpage_child_page_types(self):
        """
        Verify allowed child page types.
        """
        self.assertAllowedSubpageTypes(
            TopicPage,
            {},
        )


class HighlightedTopicsTests(WagtailPageTestCase):
    TEMPLATE = Template('{% load topic_tags %} {% highlighted_topics %}')

    def _tag_topic(self, topic_title, article_title):
        CreatePage(Page, 'Articles', 'Home').create_page()
        article_type_page = CreatePage(ArticleTypePage, 'Test', 'Articles').create_page()
        article_page = CreateArticlePage(ArticlePage, article_title, 'Articles', date.today(), article_type_page).create_article_page()
        article_page.topics.add(TopicPage.objects.get(title=topic_title))
        article_page.save()

    def test_if_no_topics_template_should_be_empty(self):
        rendered = self.TEMPLATE.render(Context({}))

        self.assertEqual(' \n\n\n<ul class="highlighted-topics-list">\n  \n</ul>\n', rendered)

    def test_correct_number_of_topics_render(self):
        for n in range(5):
            TopicPage.objects.create(path='/topic{0}'.format(n), depth=1, title='topic{0}'.format(n), slug='topic{0}'.format(n), archive=0, live=True)
            self._tag_topic('topic{0}'.format(n), 'article{0}'.format(n))
        rendered = self.TEMPLATE.render(Context({}))

        self.assertIn('topic0', rendered)
        self.assertIn('topic1', rendered)
        self.assertIn('topic2', rendered)
        self.assertIn('topic3', rendered)
        self.assertIn('topic4', rendered)
        self.assertNotIn('topic5', rendered)

    def test_topics_untagged_do_not_render(self):
        TopicPage.objects.create(path='/topic1', depth=1, title='topic1', slug='topic1', archive=0, live=True)
        rendered = self.TEMPLATE.render(Context({}))

        self.assertNotIn('topic1', rendered)

    def test_topics_not_live_do_not_render(self):
        TopicPage.objects.create(path='/topic1', depth=1, title='topic1', slug='topic1', archive=0, live=False)
        self._tag_topic('topic1', 'article1')
        rendered = self.TEMPLATE.render(Context({}))

        self.assertNotIn('topic1', rendered)

    def test_topics_archived_do_not_render(self):
        TopicPage.objects.create(path='/topic1', depth=1, title='topic1', slug='topic1', archive=1, live=True)
        self._tag_topic('topic1', 'article1')
        rendered = self.TEMPLATE.render(Context({}))

        self.assertNotIn('topic1', rendered)


class TopicsTagTests(WagtailPageTestCase):
    TEMPLATE = Template('{% load topic_tags %} {% topics test_topics %}')

    def test_if_no_topics_template_should_be_empty(self):
        test_topics = TopicPage.objects.all()
        rendered = self.TEMPLATE.render(Context({'test_topics': test_topics}))

        self.assertEqual(' \n\n<ul class="topics">\n  \n</ul>\n', rendered)

    def test_correct_number_of_topics_render(self):
        for n in range(5):
            TopicPage.objects.create(path='/topic{0}'.format(n), depth=1, title='topic{0}'.format(n), slug='topic{0}'.format(n), archive=0, live=True)
        test_topics = TopicPage.objects.all()
        rendered = self.TEMPLATE.render(Context({'test_topics': test_topics}))

        self.assertIn('topic4', rendered)
        self.assertNotIn('topic5', rendered)

    def test_topics_not_live_should_not_render(self):
        TopicPage.objects.create(path='/topic1', depth=1, title='topic1', slug='topic1', archive=1, live=False)
        test_topics = TopicPage.objects.all()

        rendered = self.TEMPLATE.render(Context({'test_topics': test_topics}))
        self.assertNotIn('topic1', rendered)

    def test_topics_archived_should_render(self):
        TopicPage.objects.create(path='/topic1', depth=1, title='topic1', slug='topic1', archive=1, live=True)
        test_topics = TopicPage.objects.all()

        rendered = self.TEMPLATE.render(Context({'test_topics': test_topics}))
        self.assertIn('topic1', rendered)


# class TopicPageViewSetTests(WagtailPageTestCase):
#     fixtures = ['topics.json']
#     limit = 40
#
#     def get_api_url(self):
#         return f'/api/topics/?limit={self.limit}&offset=0&fields=title,url'
#
#     def verify_res_items(self, responseItems, expectedItems):
#         for i in range(len(expectedItems)):
#             self.assertEqual(responseItems[i]['title'], expectedItems[i]['title'])
#             self.assertEqual(responseItems[i]['url'], expectedItems[i]['url'])
#
#     def test_query_returns_200(self):
#         res = self.client.get(self.get_api_url())
#         self.assertEqual(res.status_code, 200)
#         resJson = res.json()
#         self.assertEqual(resJson['meta']['total_count'], 31)
#         self.assertEqual(len(resJson['items']), 31)
#
#         self.verify_res_items(resJson['items'], [{
#             'title': 'Africa',
#             'url': '/topics/africa/'
#         }, {
#             'title': 'Artificial Intelligence',
#             'url': '/topics/artificial-intelligence/',
#         }, {
#             'title': 'Big Data',
#             'url': '/topics/big-data/',
#         }, {
#             'title': 'Central Banking',
#             'url': '/topics/central-banking/',
#         }, {
#             'title': 'China',
#             'url': '/topics/china/',
#         }, {
#             'title': 'Cybersecurity',
#             'url': '/topics/cybersecurity/',
#         }, {
#             'title': 'Democracy',
#             'url': '/topics/democracy/',
#         }, {
#             'title': 'Digital Currency',
#             'url': '/topics/digital-currency/',
#         }, {
#             'title': 'Emerging Technology',
#             'url': '/topics/emerging-technology/',
#         }, {
#             'title': 'Financial Systems',
#             'url': '/topics/financial-systems/',
#         }, {
#             'title': 'Future of Work',
#             'url': '/topics/future-of-work/',
#         }, {
#             'title': 'G20/G7',
#             'url': '/topics/g20-g7/',
#         }, {
#             'title': 'Gender',
#             'url': '/topics/gender/',
#         }, {
#             'title': 'IMF',
#             'url': '/topics/imf/',
#         }, {
#             'title': 'India',
#             'url': '/topics/india/',
#         }, {
#             'title': 'Innovation',
#             'url': '/topics/innovation/',
#         }, {
#             'title': 'Innovation Economy',
#             'url': '/topics/innovation-economy/',
#         }, {
#             'title': 'Intellectual Property',
#             'url': '/topics/intellectual-property/',
#         }, {
#             'title': 'Internet Governance',
#             'url': '/topics/internet-governance/',
#         }, {
#             'title': 'Investor State Arbitration',
#             'url': '/topics/investor-state-arbitration/',
#         }, {
#             'title': 'Monetary Policy',
#             'url': '/topics/monetary-policy/',
#         }, {
#             'title': 'NAFTA/CUSMA',
#             'url': '/topics/nafta-cusma/',
#         }, {
#             'title': 'Patents',
#             'url': '/topics/patents/',
#         }, {
#             'title': 'Platform Governance',
#             'url': '/topics/platform-governance/',
#         }, {
#             'title': 'Productivity',
#             'url': '/topics/productivity/',
#         }, {
#             'title': 'Sovereign Debt',
#             'url': '/topics/sovereign-debt/',
#         }, {
#             'title': 'Standards',
#             'url': '/topics/standards/',
#         }, {
#             'title': 'Surveillance & Privacy',
#             'url': '/topics/surveillance-privacy/',
#         }, {
#             'title': 'Systemic Risk',
#             'url': '/topics/systemic-risk/',
#         }, {
#             'title': 'Trade',
#             'url': '/topics/trade/',
#         }, {
#             'title': 'WTO',
#             'url': '/topics/wto/',
#         }])
