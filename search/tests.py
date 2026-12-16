from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from home.models import HomePage
from people.models import PeoplePage, PersonPage


class ArchivedPersonSearchTests(TestCase):
    def test_archived_people_show_their_former_position_instead_of_highlights(self):
        people = HomePage.objects.get().add_child(instance=PeoplePage(title='People', slug='people'))
        archived = people.add_child(instance=PersonPage(
            title='Archived Expert', slug='archived-expert', position='Former Senior Fellow',
            archive=PersonPage.ArchiveStatus.ARCHIVED,
        ))
        archived._highlights = ['An <em>archived biography</em> excerpt']
        without_position = people.add_child(instance=PersonPage(
            title='Archived Contributor', slug='archived-contributor',
            archive=PersonPage.ArchiveStatus.ARCHIVED,
        ))
        without_position._highlights = ['A <em>contributor biography</em> excerpt']
        active = people.add_child(instance=PersonPage(title='Active Expert', slug='active-expert'))
        active._highlights = ['An <em>active biography</em> excerpt']

        with patch('search.views.cigi_search', return_value=[archived, without_position, active]):
            for headers in ({}, {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}):
                with self.subTest(headers=headers):
                    response = self.client.get(reverse('search'), **headers)
                    self.assertContains(response, 'Archived Expert is a former Senior Fellow')
                    self.assertContains(response, 'Archived Contributor')
                    self.assertContains(response, 'An <em>active biography</em> excerpt')
                    self.assertNotContains(response, 'archived biography')
                    self.assertNotContains(response, 'contributor biography')
