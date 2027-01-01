import csv
import importlib
import tempfile
from io import StringIO
from unittest.mock import MagicMock, patch

from core.models import BasicPage, Theme
from wagtail.models import Collection, Page, Site
from articles.models import ArticlePage, ArticleTypePage
from django.contrib.auth.models import User
from django.core.management import call_command, CommandError
from django.utils import timezone
from django.utils.text import slugify
from home.models import HomePage, Think7HomePage
from people.models import PersonPage
from publications.models import PublicationListPage, PublicationPage, PublicationTypePage
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings
from wagtail.documents import get_document_model
from wagtail.images import get_image_model
from wagtail.images.tests.utils import get_test_image_file
from wagtail.test.utils import WagtailPageTestCase
from wagtail.test.utils.form_data import nested_form_data
from utils.helpers import CreatePage, CreateArticlePage
from datetime import date
from subscribe.models import TFGBVSubscribePage

from .models import (
    ProjectListPage,
    ProjectPage,
    ProjectPageFeaturedPage,
    ProjectPageMember,
    ResearchLandingPage,
    ThemePage,
    ThemePageMember,
    ThemeProgram,
    TopicListPage,
    TopicPage,
)


class TopicsUpdateCommandTests(SimpleTestCase):
    def run_update(self, source, target, pages, *options, project_title=None):
        from .management.commands.topics_update import Command

        def find_topic(title):
            return {'Gender': source, 'Human Rights': target}.get(title)

        def filter_topic(*, title):
            query = MagicMock()
            query.first.return_value = find_topic(title)
            return query

        def filter_project(*, title):
            query = MagicMock()
            query.first.return_value = MagicMock(title=title) if title == project_title else None
            return query

        page_query = MagicMock()
        page_query.distinct.return_value.order_by.return_value = page_query
        page_query.exists.return_value = bool(pages)
        page_query.__iter__.return_value = iter(pages)
        with (
            patch.object(Command, 'TOPIC_REPLACEMENTS', {'Gender': 'Human Rights'}),
            patch.object(Command, 'TOPICS_TO_UNTAG_ARCHIVE_UNPUBLISH', []),
            patch('research.management.commands.topics_update.TopicPage.objects.filter', side_effect=filter_topic),
            patch('research.management.commands.topics_update.ProjectPage.objects.filter', side_effect=filter_project),
            patch('research.management.commands.topics_update.ContentPage.objects.filter', return_value=page_query),
            patch('research.management.commands.topics_update.Page.objects.filter') as page_filter,
        ):
            page_filter.return_value.first.return_value = None
            output = StringIO()
            call_command('topics_update', *options, stdout=output)
            return output.getvalue()

    def test_program_lookup_supports_both_cutover_titles(self):
        for title in (
            'Next-Generation Economies',
            'Next-Generation Economies: Middle Powers in a Changing World',
        ):
            with self.subTest(title=title):
                output = self.run_update(None, None, [], project_title=title)
                self.assertIn(f'Subtotal for "{title}"', output)

    def test_retags_and_archives_even_if_no_pages_remain(self):
        for has_page in (True, False):
            with self.subTest(has_page=has_page):
                source = MagicMock(archive=TopicPage.ArchiveStatus.UNARCHIVED)
                target = MagicMock(pk=10)
                page = MagicMock(title='Page')
                page.specific_class = ArticlePage
                page.topics.filter.return_value.exists.return_value = False
                self.run_update(source, target, [page] if has_page else [], '--apply')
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
                self.run_update(source, target, [page], *([] if dry_run else ['--apply']))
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
        self.run_update(source, target, [page], '--apply')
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
                        if not dry_run:
                            options.append('--apply')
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

    def test_ges_featured_pages_use_medium_cards_when_selected(self):
        home = HomePage.objects.get()
        Site.objects.update_or_create(
            hostname='localhost', port=80,
            defaults={'root_page': home, 'is_default_site': True},
        )
        program = home.add_child(instance=ProjectPage(
            title='GES program', theme=Theme.objects.create(name='GES'),
            publishing_date=timezone.now(), featured_pages_format='medium_only',
            subtitle='<p>GES program subtitle</p>',
        ))
        article_type = home.add_child(instance=ArticleTypePage(title='Featured articles'))
        for index in range(4):
            featured = article_type.add_child(instance=ArticlePage(
                title=f'Featured page {index}', publishing_date=timezone.now(),
                article_type=article_type,
            ))
            ProjectPageFeaturedPage.objects.create(
                project_page=program, featured_page=featured, sort_order=index,
            )

        response = self.client.get(program.url)
        self.assertContains(response, '<h2><p>GES program subtitle</p></h2>', html=True)
        self.assertContains(response, 'class="row featured-medium"')
        self.assertContains(response, 'class="feature-content feature-content-medium"', count=3)
        self.assertNotContains(response, 'Featured page 3')

        program.featured_pages_format = 'standard'
        program.save(update_fields=['featured_pages_format'])
        response = self.client.get(program.url)
        self.assertContains(response, 'class="col-12 col-md-8 feature-border-right"')
        self.assertContains(response, 'Featured page 3')


class ProgramCollaborationTests(WagtailPageTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.home = HomePage.objects.get()
        Site.objects.update_or_create(
            hostname='localhost', port=80,
            defaults={'root_page': cls.home, 'is_default_site': True},
        )
        cls.theme = cls.home.add_child(instance=ThemePage(title='Program theme'))
        cls.program = cls.home.add_child(instance=ProjectPage(
            title='Test program', publishing_date=timezone.now(),
        ))

    def test_program_uses_its_theme_alias(self):
        form_class = ThemePage.get_edit_handler().get_form_class()
        self.assertFalse(form_class.base_fields['program_contact_email'].required)

        self.assertNotContains(self.client.get(self.program.url), 'Collaborate with Us')
        ThemeProgram.objects.create(theme=self.theme, program=self.program)
        self.assertNotContains(self.client.get(self.program.url), 'Collaborate with Us')

        self.theme.program_contact_email = 'program+team@example.com'
        self.theme.save(update_fields=['program_contact_email'])
        response = self.client.get(self.program.url)
        self.assertContains(response, 'Collaborate with Us')
        self.assertContains(response, 'We invite organizations, researchers and policy makers to collaborate with us. '
                            'Reach out to the program team to start a conversation:')
        self.assertContains(response, 'Email the Program Team', count=1)
        self.assertContains(response, 'href="mailto:program+team@example.com"', count=1)

    def test_program_members_override_published_theme_members(self):
        program_form = ProjectPage.get_edit_handler().get_form_class()
        theme_form = ThemePage.get_edit_handler().get_form_class()
        self.assertIn('members', program_form.formsets)
        self.assertIn('team_members', theme_form.formsets)

        local_member = self.home.add_child(instance=PersonPage(title='Program-only person'))
        ProjectPageMember.objects.create(project_page=self.program, member=local_member)
        self.assertContains(self.client.get(self.program.url), 'Program-only person')

        second_program = self.home.add_child(instance=ProjectPage(
            title='Second program', publishing_date=timezone.now(),
        ))
        for program in (self.program, second_program):
            ThemeProgram.objects.create(theme=self.theme, program=program)

        first_member = self.home.add_child(instance=PersonPage(title='First theme person'))
        second_member = self.home.add_child(instance=PersonPage(title='Second theme person'))
        draft_member = self.home.add_child(instance=PersonPage(title='Draft theme person', live=False))
        self.theme.team_members = [
            ThemePageMember(member=second_member, sort_order=1),
            ThemePageMember(member=first_member, sort_order=0),
            ThemePageMember(member=draft_member, sort_order=2),
        ]
        revision = self.theme.save_revision()
        self.assertNotContains(self.client.get(second_program.url), 'Collaborate with Us')
        revision.publish()

        response = self.client.get(self.program.url)
        self.assertContains(response, 'Collaborate with Us')
        self.assertContains(response, 'Program-only person')
        self.assertNotContains(response, 'First theme person')
        self.assertNotContains(response, 'Second theme person')
        self.assertNotContains(response, 'Draft theme person')

        response = self.client.get(second_program.url)
        self.assertContains(response, 'Collaborate with Us')
        self.assertContains(response, 'First theme person')
        self.assertContains(response, 'Second theme person')
        self.assertLess(response.content.index(b'First theme person'),
                        response.content.index(b'Second theme person'))
        self.assertNotContains(response, 'Program-only person')
        self.assertNotContains(response, 'Draft theme person')
        self.assertNotContains(response, 'Email the Program Team')

    def test_legacy_forks_render_program_members_only(self):
        local_member = self.home.add_child(instance=PersonPage(title='Legacy program member'))
        theme_member = self.home.add_child(instance=PersonPage(title='Theme collaborator'))
        ThemePageMember.objects.create(theme=self.theme, member=theme_member)
        self.theme.program_contact_email = 'program@example.com'
        self.theme.save(update_fields=['program_contact_email'])

        for theme_dir in sorted(ProjectPage.THEMED_FORK_DIRS):
            with self.subTest(theme=theme_dir):
                program = self.home.add_child(instance=ProjectPage(
                    title=f'{theme_dir} legacy program',
                    theme=Theme.objects.create(name=theme_dir),
                    publishing_date=timezone.now(),
                ))
                ThemeProgram.objects.create(theme=self.theme, program=program)
                self.assertNotContains(self.client.get(program.url), 'Team Members')

                ProjectPageMember.objects.create(project_page=program, member=local_member)
                response = self.client.get(program.url)
                self.assertContains(response, 'Team Members')
                self.assertContains(response, 'Legacy program member')
                self.assertNotContains(response, 'Theme collaborator')
                self.assertNotContains(response, 'Collaborate with Us')
                self.assertNotContains(response, 'mailto:program@example.com')


class OGBVProjectPageTests(WagtailPageTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.home = HomePage.objects.get()
        Site.objects.update_or_create(
            hostname='localhost',
            port=80,
            defaults={'root_page': cls.home, 'is_default_site': True},
        )
        cls.theme = Theme.objects.create(name='OGBV')
        Collection.get_first_root_node() or Collection.add_root(name='Root')
        cls.document = get_document_model().objects.create(
            title='Project report', file='documents/project-report.pdf')
        cls.person = cls.home.add_child(instance=PersonPage(
            title='Project expert', slug='project-expert'))
        cls.project = cls.home.add_child(instance=ProjectPage(
            title='OGBV project',
            slug='ogbv-project',
            theme=cls.theme,
            surface='dark',
            publishing_date=timezone.now(),
            subtitle='<p>Project subtitle</p>',
            hero_link=[('hero_document', {
                'hero_link_text': 'Read our report',
                'hero_link_document': cls.document,
                'hero_link_icon_style': 'fa-solid',
                'hero_link_icon': 'fa-download',
            })],
            body=[
                ('paragraph', '<p>About the project</p>'),
                ('additional_file', {
                    'file': cls.document,
                    'title': 'Additional report',
                }),
            ],
            additional_members=[('additional_members', {
                'title': 'Advisors',
                'bio_source_field': 'short_bio',
                'persons': [('person', cls.person)],
            })],
        ))
        ProjectPageMember.objects.create(project_page=cls.project, member=cls.person)

    def test_theme_routing_and_content_without_featured_pages(self):
        request = RequestFactory().get('/')
        self.assertEqual(self.project.get_template(request), 'themes/ogbv/project_page.html')
        response = self.client.get(self.project.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<body class=" legacy-theme-fork">')
        self.assertContains(response, 'ogbv-page ds-surface ds-surface--light')
        self.assertContains(response, 'Project subtitle')
        self.assertContains(response, 'Read our report')
        self.assertContains(response, 'New report: The second instalment of the project is out now.')
        self.assertContains(response, 'About the project')
        self.assertContains(response, 'Additional report')
        self.assertContains(response, f'href="{self.person.url}" class="person-photo"', count=2)
        self.assertContains(response, 'id="project-search-table"')
        self.assertNotContains(response, 'background-image:url')

    def test_multiple_report_buttons_keep_authored_labels_and_generic_links(self):
        self.project.hero_link.append(('hero_document', {
            'hero_link_text': 'Download the French report',
            'hero_link_document': self.document,
        }))
        self.project.hero_link.append(('hero_link', {
            'hero_link_text': 'Project website',
            'hero_link_url': 'https://example.org/project/',
        }))
        self.project.save()

        response = self.client.get(self.project.url)

        self.assertContains(response, 'New report: The second instalment of the project is out now.', count=1)
        self.assertContains(response, 'data-cta="tfgbv-hero-download"', count=2)
        self.assertContains(response, 'Read our report')
        self.assertContains(response, 'Download the French report')
        self.assertContains(response, 'href="https://example.org/project/"')

    def test_featured_pages_without_images_render(self):
        featured = self.home.add_child(instance=ProjectPage(
            title='Featured project', slug='featured-project', publishing_date=timezone.now()))
        second = self.home.add_child(instance=ProjectPage(
            title='Second project', slug='second-project', publishing_date=timezone.now()))
        ProjectPageFeaturedPage.objects.create(project_page=self.project, featured_page=featured)
        ProjectPageFeaturedPage.objects.create(project_page=self.project, featured_page=second)
        response = self.client.get(self.project.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Featured project')
        self.assertContains(response, 'Second project')
        self.assertContains(response, 'CIGI-default-recommended-thumb')

    def test_survey_findings_and_composable_body(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(
            MEDIA_ROOT=media_root,
            STORAGES={
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
            },
        ):
            image = get_image_model().objects.create(
                title='Survey image', file=get_test_image_file())
            self.project.survey_findings = [('country', {
                'country': 'Canada',
                'image': image,
                'file': self.document,
            })]
            self.project.body.append(('composable_tabs', {
                'heading': 'Project tabs',
                'tabs': [{'label': 'Overview', 'content': []}],
            }))
            self.project.save()
            response = self.client.get(self.project.url)
            self.assertContains(response, 'PHASE I SURVEY FINDINGS')
            self.assertContains(response, 'Download Canada survey findings')
            self.assertContains(response, 'Previous survey findings')
            self.assertContains(response, 'ds-composable-tabs')
            self.assertContains(response, 'Overview')

    def test_image_only_additional_file_links_to_the_image(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(
            MEDIA_ROOT=media_root,
            STORAGES={
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
            },
        ):
            image = get_image_model().objects.create(
                title='Feature image', file=get_test_image_file())
            self.project.body = [('additional_file', {
                'title': 'Download the image',
                'image': image,
            })]
            self.project.save()

            response = self.client.get(self.project.url)

            self.assertContains(response, f'href="{image.file.url}"', count=3)
            self.assertContains(response, 'aria-label="Download image"')

    def test_subscribe_templates_use_the_specific_parent(self):
        subscribe = self.project.add_child(instance=TFGBVSubscribePage(
            title='Subscribe', slug='subscribe'))
        response = self.client.get(subscribe.url)
        self.assertContains(response, 'Project subtitle')
        self.assertContains(response, 'ogbv-page ds-surface ds-surface--light')
        self.assertNotContains(response, 'background-image:url')
        html = render_to_string(
            subscribe.landing_page_template,
            {'self': subscribe, 'page': subscribe},
            request=RequestFactory().get('/'),
        )
        self.assertIn('Project subtitle', html)
        self.assertIn('ogbv-page ds-surface ds-surface--light', html)

    def test_unthemed_project_keeps_standard_template(self):
        self.project.theme = None
        self.assertEqual(
            self.project.get_template(RequestFactory().get('/')),
            'research/project_page.html',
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


class ConsolidateTopicsTests(SimpleTestCase):
    def test_command_is_disabled_with_and_without_apply(self):
        for options in ([], ['--apply']):
            with self.subTest(options=options):
                with self.assertRaisesMessage(CommandError, 'consolidate_topics is disabled'):
                    call_command('consolidate_topics', *options)


class RenameProjectPagesTests(WagtailPageTestCase):
    RENAMES = [
        ('Space Governance 4.0', 'Space Governance'),
        (
            'Strengthening Canada’s National Security in a Complex World',
            'National Security and Cybersecurity',
        ),
        ('Legitimate Influence or Unlawful Manipulation?', 'Freedom of Thought'),
        ('Digital Assets in a Deglobalized World', 'Governance of Digital Money and Assets'),
        (
            'Next-Generation Economies: Middle Powers in a Changing World',
            'Next-Generation Economies',
        ),
        ('Global AI Risks Initiative', 'Global AI Risks'),
        ('AI for Governance', 'AI Governance'),
        ('Global Economic Scenarios', 'Multilateral and Institutional Reform'),
    ]

    MERGES = {
        'National Security and Cybersecurity': [
            'Waterloo Security Dialogue',
            'Canada at Economic War',
        ],
        'Responsible Technology': [
            'The Impact of Artificial Intelligence on Military Defence and Security',
        ],
    }

    def setUp(self):
        home = HomePage.objects.get()
        self.pages = []
        for index, (old_title, _) in enumerate(self.RENAMES):
            self.pages.append(home.add_child(instance=ProjectPage(
                title=old_title,
                slug=f'legacy-program-{index}',
                publishing_date=timezone.now(),
            )))
        self.merge_pages = {}
        for title in [
            'Supporting Safer Digital Spaces',
            'Responsible Technology',
            'Africa’s Digital Transformation',
            *[title for titles in self.MERGES.values() for title in titles],
        ]:
            self.merge_pages[title] = home.add_child(instance=ProjectPage(
                title=title,
                slug=slugify(title),
                publishing_date=timezone.now(),
            ))

    def test_command_is_dry_run_then_idempotent(self):
        call_command('rename_project_pages')
        self.assertEqual(
            set(ProjectPage.objects.filter(pk__in=[page.pk for page in self.pages])
                .values_list('title', flat=True)),
            {old_title for old_title, _ in self.RENAMES},
        )
        self.assertFalse(any(
            page.merged_programs.exists()
            for page in [self.pages[1], self.merge_pages['Responsible Technology']]
        ))

        call_command('rename_project_pages', '--apply')
        revision_counts = {}
        for index, (page, (_, new_title)) in enumerate(zip(self.pages, self.RENAMES)):
            page.refresh_from_db()
            self.assertEqual(page.title, new_title)
            self.assertEqual(page.slug, f'legacy-program-{index}')
            revision_counts[page.pk] = page.revisions.count()
        national_security = self.pages[1]
        responsible_technology = self.merge_pages['Responsible Technology']
        self.assertSetEqual(
            set(national_security.merged_programs.values_list('title', flat=True)),
            set(self.MERGES['National Security and Cybersecurity']),
        )
        self.assertSetEqual(
            set(responsible_technology.merged_programs.values_list('title', flat=True)),
            {'The Impact of Artificial Intelligence on Military Defence and Security'},
        )
        revision_counts[responsible_technology.pk] = responsible_technology.revisions.count()

        call_command('rename_project_pages', '--apply')
        for page in self.pages:
            self.assertEqual(page.revisions.count(), revision_counts[page.pk])
        self.assertEqual(
            responsible_technology.revisions.count(),
            revision_counts[responsible_technology.pk],
        )

    def test_command_refuses_a_destination_collision_before_writing(self):
        home = HomePage.objects.get()
        home.add_child(instance=ProjectPage(
            title='Space Governance',
            slug='space-governance',
            publishing_date=timezone.now(),
        ))

        with self.assertRaisesMessage(CommandError, 'destination page already exists'):
            call_command('rename_project_pages', '--apply')

        self.assertEqual(
            set(ProjectPage.objects.filter(pk__in=[page.pk for page in self.pages])
                .values_list('title', flat=True)),
            {old_title for old_title, _ in self.RENAMES},
        )

    def test_command_preserves_the_superseded_multilateral_seed(self):
        home = HomePage.objects.get()
        seeded = home.add_child(instance=ProjectPage(
            title='Multilateral and Institutional Reform',
            slug='multilateral-and-institutional-reform',
            publishing_date=timezone.now(),
        ))

        call_command('rename_project_pages', '--apply')

        source = ProjectPage.objects.get(pk=self.pages[-1].pk)
        seeded.refresh_from_db()
        self.assertEqual(source.title, 'Multilateral and Institutional Reform')
        self.assertEqual(source.slug, 'legacy-program-7')
        self.assertEqual(
            seeded.title,
            'Multilateral and Institutional Reform (superseded seed)',
        )
        self.assertEqual(seeded.slug, 'multilateral-and-institutional-reform-superseded')
        self.assertTrue(seeded.url_path.endswith(
            '/multilateral-and-institutional-reform-superseded/'
        ))
        self.assertFalse(seeded.live)


class SeedThemeProgramsMigrationTests(WagtailPageTestCase):
    def test_reuses_legacy_page_as_freedom_of_thought(self):
        from django.apps import apps

        home = HomePage.objects.get()
        theme = home.add_child(instance=ThemePage(
            title='Digitalization, Security and Democracy',
            slug='digitalization-security-democracy',
        ))
        titles = [
            'Supporting Safer Digital Spaces',
            'Space Governance 4.0',
            'Legitimate Influence or Unlawful Manipulation?',
            'Strengthening Canada’s National Security in a Complex World',
        ]
        pages = [
            home.add_child(instance=ProjectPage(
                title=title,
                slug=f'migration-program-{index}',
                publishing_date=timezone.now(),
            ))
            for index, title in enumerate(titles)
        ]

        importlib.import_module('research.migrations.0066_seed_theme_programs').seed(apps, None)
        importlib.import_module('research.migrations.0067_seed_net_new_programs').seed(apps, None)

        rows = list(theme.theme_programs.order_by('sort_order'))
        self.assertEqual([row.program_id for row in rows], [page.pk for page in pages])
        self.assertEqual([row.sort_order for row in rows], [0, 1, 2, 3])
        self.assertEqual(rows[2].label, 'Freedom of Thought')


class WireProgramPagesTests(WagtailPageTestCase):
    def setUp(self):
        home = HomePage.objects.get()
        self.cooperation = home.add_child(instance=ThemePage(
            title='Global Cooperation and Governance',
            slug='global-cooperation-governance',
        ))
        self.programs = []
        for index, title in enumerate([
            'Multilateral and Institutional Reform',
            'Canada-U.S. Relations in the Second Century',
        ]):
            self.programs.append(home.add_child(instance=ProjectPage(
                title=title,
                slug=f'existing-program-{index}',
                publishing_date=timezone.now(),
            )))

    def test_command_only_wires_existing_pages_and_is_idempotent(self):
        page_ids = set(ProjectPage.objects.values_list('pk', flat=True))

        call_command('wire_program_pages')
        call_command('wire_program_pages')

        self.assertEqual(set(ProjectPage.objects.values_list('pk', flat=True)), page_ids)
        self.assertEqual(ThemeProgram.objects.filter(
            program__in=self.programs,
        ).count(), 2)
        self.assertEqual(
            list(ThemeProgram.objects.filter(program__in=self.programs)
                 .order_by('sort_order').values_list('sort_order', flat=True)),
            [1, 2],
        )

    def test_command_fails_before_writing_when_a_page_is_missing(self):
        Page.objects.filter(pk=self.programs[-1].pk).update(
            title='Not the expected program',
            draft_title='Not the expected program',
        )

        with self.assertRaisesMessage(CommandError, 'expected one ProjectPage, found 0'):
            call_command('wire_program_pages')

        self.assertFalse(ThemeProgram.objects.filter(program__in=self.programs[:-1]).exists())


class SeedGlobalCooperationProgramsTests(WagtailPageTestCase):
    def setUp(self):
        self.parent = HomePage.objects.get().add_child(instance=BasicPage(
            title='Programs',
            slug='programs',
        ))

    def test_command_is_dry_run_then_creates_one_draft_idempotently(self):
        call_command('seed_global_cooperation_programs')
        self.assertFalse(ProjectPage.objects.exists())

        call_command('seed_global_cooperation_programs', '--apply')
        call_command('seed_global_cooperation_programs', '--apply')

        pages = ProjectPage.objects.order_by('slug')
        self.assertEqual(pages.count(), 1)
        self.assertEqual(
            set(pages.values_list('title', 'slug')),
            {
                (
                    'Canada-U.S. Relations in the Second Century',
                    'canada-us-relations-in-the-second-century',
                ),
            },
        )
        self.assertFalse(pages.filter(live=True).exists())
        self.assertEqual(
            set(page.get_parent().pk for page in pages),
            {self.parent.pk},
        )

    def test_command_fails_before_writing_on_slug_conflict(self):
        self.parent.add_child(instance=ProjectPage(
            title='Conflicting page',
            slug='canada-us-relations-in-the-second-century',
            publishing_date=timezone.now(),
        ))

        with self.assertRaisesMessage(CommandError, 'sibling slug'):
            call_command('seed_global_cooperation_programs', '--apply')

        self.assertFalse(ProjectPage.objects.filter(
            title='Multilateral and Institutional Reform',
        ).exists())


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
