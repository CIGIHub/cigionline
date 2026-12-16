import csv
import io
import shutil
import tempfile

from core.models import BasicPage, ContentPageAuthor
from django.contrib.auth.models import User
from django.test import override_settings
from home.models import HomePage, Think7HomePage
from publications.models import PublicationListPage, PublicationPage, PublicationTypePage
from wagtail.images import get_image_model
from wagtail.images.tests.utils import get_test_image_file
from wagtail.rich_text import RichText
from wagtail.test.utils import WagtailPageTestCase
from wagtail.test.utils.form_data import nested_form_data

from .models import PeoplePage, PersonListPage, PersonPage, PersonType


class PeoplePageTests(WagtailPageTestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username='testsuperuser',
            email='testsuperuser@example.com',
            password='testpassword'
        )
        self.client.login(username='testsuperuser', password='testpassword')

    def test_peoplepage_parent_page_types(self):
        self.assertAllowedParentPageTypes(
            PeoplePage,
            {HomePage, Think7HomePage},
        )

    def test_people_page_child_page_types(self):
        self.assertAllowedSubpageTypes(
            PeoplePage,
            {PersonPage},
        )

    def test_can_create_under_homepage(self):
        home_page = HomePage.objects.get()
        self.assertCanCreate(home_page, PeoplePage, nested_form_data({
            'title': 'People',
        }))


class PersonListPageBasicTests(WagtailPageTestCase):
    fixtures = ["people.json"]

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username='testsuperuser',
            email='testsuperuser@example.com',
            password='testpassword'
        )
        self.client.login(username='testsuperuser', password='testpassword')

    def test_personlistpage_parent_page_types(self):
        self.assertAllowedParentPageTypes(
            PersonListPage,
            {BasicPage, HomePage, Think7HomePage},
        )

    def test_personlistpage_child_page_types(self):
        self.assertAllowedSubpageTypes(
            PersonListPage,
            {},
        )


class PersonListPageRequestTests(WagtailPageTestCase):
    fixtures = ["people.json"]

    def setUp(self):
        home_page = HomePage.objects.get()
        home_page.numchild = 4
        home_page.save()

    def test_experts_page_returns_200(self):
        response = self.client.get('/experts/')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'people/person_list_experts_page.html')

    def test_staff_page_returns_200(self):
        response = self.client.get('/staff/')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'people/person_list_staff_page.html')

    def test_leadership_page_returns_200(self):
        response = self.client.get('/leadership/')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'people/person_list_leadership_page.html')

    def test_leadership_page_board_members(self):
        response = self.client.get('/leadership/')
        board_member_live = PersonPage.objects.get(title='Board Member Live')
        self.assertEqual(list(response.context['board_members']), [board_member_live])

    def test_leadership_page_senior_management(self):
        response = self.client.get('/leadership/?show=senior-management')
        management_team_live = PersonPage.objects.get(title='Management Team Live')
        self.assertEqual(list(response.context['senior_management']), [management_team_live])


class PersonPageTests(WagtailPageTestCase):
    fixtures = ["people.json"]

    def test_personpage_parent_page_types(self):
        self.assertAllowedParentPageTypes(
            PersonPage,
            {PeoplePage},
        )

    def test_personpage_child_page_types(self):
        self.assertAllowedSubpageTypes(
            PersonPage,
            {},
        )


class PersonPageProfileRailTests(WagtailPageTestCase):
    """The profile rail follows its authorable fields, whatever the person's
    type. Builds its own pages — no people.json fixture."""

    @classmethod
    def setUpClass(cls):
        # Uploaded test images go to a throwaway media root, not staticmedia/.
        media_root = tempfile.mkdtemp(prefix='people-tests-')
        cls.addClassCleanup(shutil.rmtree, media_root, ignore_errors=True)
        cls.enterClassContext(override_settings(MEDIA_ROOT=media_root))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        home = HomePage.objects.get()
        cls.people = home.add_child(instance=PeoplePage(title='People', slug='people'))
        cls.image = get_image_model().objects.create(
            title='Media photo', file=get_test_image_file(filename='media.png'))
        cls.publications = home.add_child(instance=PublicationListPage(
            title='Publications', slug='publications'))
        cls.publication_type = cls.publications.add_child(instance=PublicationTypePage(
            title='Policy Brief', slug='policy-brief'))

    def make_person(self, slug, types, image_media=None, bio=True, **kwargs):
        person = PersonPage(
            title=slug.replace('-', ' ').title(), slug=slug,
            image_media=image_media,
            body=[('paragraph', RichText('<p>A short biography.</p>'))] if bio else [],
            **kwargs,
        )
        self.people.add_child(instance=person)
        person.person_types.set(
            [PersonType.objects.get_or_create(name=name)[0] for name in types])
        person.save_revision().publish()
        return person

    def get(self, person):
        response = self.client.get(person.url)
        self.assertEqual(response.status_code, 200)
        return response

    def test_management_staff_with_media_photo_shows_download(self):
        # Dianna English's case: no Expert / Board Member / Media Contact type.
        person = self.make_person(
            'management-staff', ['Management Team', 'Staff'], self.image)
        response = self.get(person)
        self.assertContains(response, 'High Resolution Photo')
        self.assertContains(response, '<h2 class="ds-reading__aside-heading">Downloads</h2>', html=False)

    def test_expert_with_media_photo_shows_download(self):
        person = self.make_person(
            'expert-person', ['Expert'], self.image, image_square=self.image)
        response = self.get(person)
        self.assertContains(response, 'ds-hero__headshot')
        self.assertContains(response, 'High Resolution Photo')

    def test_archived_profile_has_minimal_hero_and_filterable_authored_content(self):
        person = self.make_person(
            'archived-expert', ['Expert'], self.image,
            archive=PersonPage.ArchiveStatus.ARCHIVED,
            image_square=self.image, position='Senior Fellow',
            linkedin_url='https://www.linkedin.com/in/archived-expert/',
        )
        for year in (2024, 2025):
            publication = self.publications.add_child(instance=PublicationPage(
                title=f'An authored publication from {year}',
                slug=f'publication-{year}',
                publishing_date=f'{year}-10-01T12:00:00Z',
                publication_type=self.publication_type,
            ))
            ContentPageAuthor.objects.create(content_page=publication, author=person)

        response = self.get(person)
        hero = (
            response.content.decode().split('<header class="ds-hero', 1)[1]
            .split('</header>', 1)[0]
        )
        self.assertIn('<h1 class="ds-hero__title">Archived Expert</h1>', hero)
        self.assertIn('<p class="ds-hero__role">Former Senior Fellow</p>', hero)
        for element in ('headshot', 'breadcrumbs', 'ds-hero__bio', 'taglist', 'ds-hero__share'):
            self.assertNotIn(element, hero)
        self.assertNotContains(response, 'High Resolution Photo')
        self.assertContains(response, 'name="fte-year"')
        self.assertContains(response, 'An authored publication from 2024')
        self.assertContains(response, 'An authored publication from 2025')

        for headers in ({}, {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}):
            with self.subTest(headers=headers):
                filtered = self.client.get(person.url, {'router': 'fte', 'fte-year': '2024'}, **headers)
                self.assertContains(filtered, 'An authored publication from 2024')
                self.assertNotContains(filtered, 'An authored publication from 2025')

    def test_archived_profile_can_list_manually_associated_work_without_a_position(self):
        publication = self.publications.add_child(instance=PublicationPage(
            title='A manually associated publication', slug='associated-publication',
            publishing_date='2025-10-01T12:00:00Z',
            publication_type=self.publication_type,
        ))
        person = self.make_person(
            'archived-contributor', ['External profile'],
            archive=PersonPage.ArchiveStatus.ARCHIVED,
            additional_authored_pages=[('page', publication)],
        )

        response = self.get(person)

        self.assertNotContains(response, 'ds-hero__role')
        self.assertContains(response, 'A manually associated publication')
        self.assertContains(response, 'name="fte-year"')

    def test_no_media_photo_shows_no_download(self):
        person = self.make_person('no-photo', ['Expert'])
        response = self.get(person)
        self.assertNotContains(response, 'High Resolution Photo')
        self.assertNotContains(response, 'Downloads')
        # The bio still renders with its own column.
        self.assertContains(response, '<h2>Bio</h2>', html=False)

    def test_no_bio_staff_with_media_photo_shows_rail_alone(self):
        person = self.make_person('no-bio-staff', ['Staff'], self.image, bio=False)
        response = self.get(person)
        self.assertContains(response, 'High Resolution Photo')
        self.assertContains(response, 'ds-reading__aside')
        # No empty prose column, Bio heading or divider beside the rail.
        self.assertNotContains(response, '<h2>Bio</h2>', html=False)
        self.assertNotContains(response, 'ds-reading__main')
        self.assertNotContains(response, 'ds-reading__divider')

    def test_orcid_profile_shows_connect_rail(self):
        person = self.make_person(
            'orcid-person', ['Expert'], bio=False,
            orcid_id='0000-0002-1825-0097')

        response = self.get(person)

        self.assertContains(response, 'href="https://orcid.org/0000-0002-1825-0097"')
        self.assertContains(response, 'fa-brands fa-orcid')
        # No empty prose column, Bio heading or divider beside the rail.
        self.assertNotContains(response, '<h2>Bio</h2>', html=False)
        self.assertNotContains(response, 'ds-reading__main')
        self.assertNotContains(response, 'ds-reading__divider')

    def test_no_bio_no_media_photo_has_no_bio_band(self):
        person = self.make_person('no-bio-no-photo', ['Staff'], bio=False)
        response = self.get(person)
        self.assertNotContains(response, 'ds-reading--person')
        self.assertNotContains(response, 'High Resolution Photo')

    def test_no_bio_media_photo_keeps_dark_experts_rail(self):
        # The photo's light band now sits under the hero, so the tail rail
        # keeps its dark default instead of the no-sections light variant.
        person = self.make_person('no-bio-rail', ['Staff'], self.image, bio=False)
        self.assertEqual(self.get(person).context['experts_cfg']['surface'], 'dark')
        bare = self.make_person('no-bio-bare', ['Staff'], bio=False)
        self.assertEqual(self.get(bare).context['experts_cfg']['surface'], 'light')


class FellowsLatestOutputTests(WagtailPageTestCase):
    def test_csv_lists_fellows_and_their_latest_output(self):
        home = HomePage.objects.get()
        people = home.add_child(instance=PeoplePage(title='People', slug='people'))
        fellow = people.add_child(instance=PersonPage(
            title='Ada Fellow', slug='ada-fellow', position='Senior Fellow'))

        publications = home.add_child(instance=PublicationListPage(
            title='Publications', slug='publications'))
        publication_type = publications.add_child(instance=PublicationTypePage(
            title='Policy Brief', slug='policy-brief'))
        publication = publications.add_child(instance=PublicationPage(
            title='A Current Brief',
            slug='current-brief',
            publishing_date='2026-10-01T12:00:00Z',
            publication_type=publication_type,
        ))
        ContentPageAuthor.objects.create(content_page=publication, author=fellow)

        response = self.client.get('/api/fellows-latest-output')
        rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Disposition'], 'attachment; filename="fellows_latest.csv"')
        self.assertEqual(rows[1], [
            'Ada Fellow', '1', '2026-10-01', 'Publication', 'Policy Brief', 'Senior Fellow'])
