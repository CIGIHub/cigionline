from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.utils import timezone
from wagtail.models import Revision, Site

from core.management.commands.audit_email_domain import Command
from core.models import BasicPage
from core.models_settings import EmailFormSettings
from home.models import HomePage


class AuditEmailDomainTests(TestCase):
    def test_busy_page_is_reported_for_retry(self):
        page_id = HomePage.objects.get().pk
        other_connection = connection.copy()
        try:
            other_connection.set_autocommit(False)
            with other_connection.cursor() as cursor:
                cursor.execute('SELECT id FROM wagtailcore_page WHERE id = %s FOR UPDATE', [page_id])
            stderr = StringIO()
            command = Command(stdout=StringIO(), stderr=stderr)
            with self.assertRaisesMessage(CommandError, 'Retry required for 1 page updates'):
                command.apply_matches('default', [{'page_id': page_id, 'revision_id': 0}], 25, 0)
            self.assertIn(f'Page {page_id}: database busy', stderr.getvalue())
        finally:
            other_connection.close()

    def test_apply_preserves_the_live_and_draft_versions_and_skips_history(self):
        user = get_user_model().objects.create_superuser('cutover')
        page = HomePage.objects.get().add_child(instance=BasicPage(
            title='Published example',
            body=[('text_background_block', (
                '<p><a href="mailto:Help@CIGIONLINE.ORG?subject=Hello">'
                'Help&#64;cigionline.org</a> https://www.cigionline.org/</p>'
            ))],
        ))
        history = page.save_revision(user=user)
        live = page.save_revision(user=user)
        live.publish(user=user)
        page.refresh_from_db()
        published_at = page.last_published_at

        page.title = 'Draft example'
        page.body = [('text_background_block', '<p>draft-only@cigionline.org</p>')]
        draft = page.save_revision(user=user)
        scheduled_at = timezone.now() + timedelta(days=1)
        Revision.objects.filter(pk=draft.pk).update(approved_go_live_at=scheduled_at)

        draft_only = HomePage.objects.get().add_child(instance=BasicPage(
            title='Unpublished example',
            live=False,
            body=[('text_background_block', '<p>unpublished@cigionline.org</p>')],
        ))
        unpublished_revision = draft_only.save_revision(user=user)
        settings, _ = EmailFormSettings.objects.update_or_create(
            site=Site.objects.get(is_default_site=True),
            defaults={'recipients_raw': 'forms@cigionline.org'},
        )

        call_command('audit_email_domain', '--page-content', stdout=StringIO())
        page.refresh_from_db()
        self.assertIn('Help@CIGIONLINE.ORG', str(page.body[0].value))

        call_command('audit_email_domain', '--apply', stdout=StringIO())
        page.refresh_from_db()
        draft_only.refresh_from_db()
        draft.refresh_from_db()
        live.refresh_from_db()
        history.refresh_from_db()
        unpublished_revision.refresh_from_db()
        settings.refresh_from_db()

        self.assertTrue(page.live)
        self.assertTrue(page.has_unpublished_changes)
        self.assertEqual(page.title, 'Published example')
        self.assertEqual(page.last_published_at, published_at)
        self.assertEqual(page.live_revision_id, live.pk)
        self.assertEqual(page.latest_revision_id, draft.pk)
        self.assertIn('Help@cigiglobal.org?subject=Hello', str(page.body[0].value))
        self.assertIn('Help&#64;cigiglobal.org', str(page.body[0].value))
        self.assertIn('https://www.cigionline.org/', str(page.body[0].value))
        self.assertIn('Help@cigiglobal.org', str(live.as_object().body[0].value))
        self.assertIn('Help@CIGIONLINE.ORG', str(history.as_object().body[0].value))
        self.assertEqual(draft.approved_go_live_at, scheduled_at)
        self.assertEqual(draft.as_object().title, 'Draft example')
        self.assertIn('draft-only@cigiglobal.org', str(draft.as_object().body[0].value))
        self.assertFalse(draft_only.live)
        self.assertIn('unpublished@cigionline.org', str(draft_only.body[0].value))
        self.assertIn('unpublished@cigiglobal.org', str(unpublished_revision.as_object().body[0].value))
        self.assertEqual(settings.recipients_raw, 'forms@cigionline.org')

        retry = StringIO()
        call_command('audit_email_domain', '--apply', stdout=retry)
        self.assertIn('Updated 0 live records and 0 active revisions', retry.getvalue())
