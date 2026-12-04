import json
import tempfile
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from articles.models import ArticlePage
from research.management.commands.sync_topic_tags import SCHEMA, relation_fields, validate_snapshot
from research.models import TopicPage
from core.models import ContentPage
from people.models import PersonPage


def snapshot(topic_ids=None):
    return {
        "schema": SCHEMA,
        "topics": [{
            "id": 1, "title": "Human Rights", "url_path": "/home/topics/human-rights/",
            "site_root": "/home/", "drupal_taxonomy_id": 123,
        }],
        "pages": [{
            "id": 10, "kind": "content", "model": "articles.articlepage",
            "title": "Example article", "slug": "example",
            "url_path": "/home/articles/example/", "drupal_node_id": None,
            "site_root": "/home/",
            "topic_ids": [1] if topic_ids is None else topic_ids,
        }],
    }


class TopicSyncTests(SimpleTestCase):
    def test_relation_fields_use_the_correct_through_tables(self):
        content_through, content_source, content_target = relation_fields(ContentPage)
        people_through, people_source, people_target = relation_fields(PersonPage)
        self.assertEqual((content_source, content_target), ("contentpage_id", "topicpage_id"))
        self.assertEqual((people_source, people_target), ("personpage_id", "topicpage_id"))
        self.assertNotEqual(content_through, people_through)

    def test_export_includes_empty_pages_and_curated_people_tags(self):
        from research.management.commands.sync_topic_tags import export_snapshot

        content_rows = [{
            "pk": 10, "title": "Article", "slug": "article", "url_path": "/home/article/",
            "content_type__app_label": "articles", "content_type__model": "articlepage",
        }]
        people_rows = [{
            "pk": 11, "title": "Expert", "slug": "expert", "url_path": "/home/expert/",
            "content_type__app_label": "people", "content_type__model": "personpage",
        }]
        topic_rows = [{
            "id": 1, "title": "Human Rights", "slug": "human-rights",
            "url_path": "/home/topics/human-rights/", "drupal_taxonomy_id": 123,
            "archive": 0, "live": True,
        }]
        content_through, people_through = MagicMock(), MagicMock()
        content_through.objects.values_list.return_value = []
        people_through.objects.values_list.return_value = [(11, 1)]
        with (
            patch("research.management.commands.sync_topic_tags.site_roots", return_value=["/home/"]),
            patch.object(TopicPage.objects, "order_by") as topics,
            patch.object(ContentPage.objects, "order_by") as content,
            patch.object(PersonPage.objects, "order_by") as people,
            patch("research.management.commands.sync_topic_tags.legacy_ids", return_value={}),
            patch(
                "research.management.commands.sync_topic_tags.relation_fields",
                side_effect=[(content_through, "source", "target"), (people_through, "source", "target")],
            ),
        ):
            topics.return_value.values.return_value = topic_rows
            content.return_value.values.return_value = content_rows
            people.return_value.values.return_value = people_rows
            data = export_snapshot()
        self.assertEqual([page["topic_ids"] for page in data["pages"]], [[], [1]])
        self.assertEqual([page["kind"] for page in data["pages"]], ["content", "people"])
        self.assertEqual(data["topics"][0]["site_root"], "/home/")
        validate_snapshot(data)

    def run_import(self, data, *options, target=None, topic=None):
        page = target or MagicMock(pk=100)
        if target is None:
            page.topics.values_list.return_value = [(20, "Digital Economy")]
        if topic is None:
            topic = SimpleNamespace(
                pk=30, title="Human Rights", archive=0, live=True,
                url_path="/home/topics/human-rights/",
            )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            output, errors = StringIO(), StringIO()
            with (
                patch("research.management.commands.sync_topic_tags.resolve_page", return_value=page),
                patch("research.management.commands.sync_topic_tags.resolve_topic", return_value=topic),
                patch("research.management.commands.sync_topic_tags.site_roots", return_value=["/home/"]),
            ):
                call_command("sync_topic_tags", "--import", str(path), *options, stdout=output, stderr=errors)
            return output.getvalue(), errors.getvalue()

    def test_preview_names_added_and_removed_topics(self):
        output, _ = self.run_import(snapshot())
        self.assertIn("WOULD CHANGE Example article", output)
        self.assertIn("removed [Digital Economy]; added [Human Rights]", output)

    def test_empty_source_topics_remove_existing_tags(self):
        output, _ = self.run_import(snapshot([]))
        self.assertIn("removed [Digital Economy]; added []", output)

    def test_missing_topic_skips_whole_page(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps(snapshot()), encoding="utf-8")
            output, errors = StringIO(), StringIO()
            with (
                patch("research.management.commands.sync_topic_tags.resolve_page", return_value=MagicMock(pk=100)),
                patch("research.management.commands.sync_topic_tags.resolve_topic", return_value=None),
                patch("research.management.commands.sync_topic_tags.site_roots", return_value=["/home/"]),
            ):
                call_command("sync_topic_tags", "--import", str(path), stdout=output, stderr=errors)
            self.assertIn("SKIP Example article", errors.getvalue())
            self.assertIn("unresolved topics: Human Rights", errors.getvalue())
            self.assertIn("0 changed pages, 1 skipped pages", output.getvalue())

    def test_apply_requires_staging_confirmation_and_backup(self):
        with self.assertRaisesMessage(CommandError, "--apply requires --confirm-staging and --backup"):
            call_command("sync_topic_tags", "--import", "ignored.json", "--apply")

    def test_apply_saves_backup_and_replaces_topic_relations(self):
        page = MagicMock(pk=100)
        page.topics.values_list.return_value = [(20, "Digital Economy")]
        topic = SimpleNamespace(
            pk=30, title="Human Rights", archive=0, live=True,
            url_path="/home/topics/human-rights/",
        )
        through = MagicMock()
        through.objects.filter.return_value.values_list.return_value = [20]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            backup = Path(directory) / "backup.json"
            path.write_text(json.dumps(snapshot()), encoding="utf-8")
            output = StringIO()
            with (
                patch("research.management.commands.sync_topic_tags.site_roots", return_value=["/home/"]),
                patch("research.management.commands.sync_topic_tags.resolve_page", return_value=page),
                patch("research.management.commands.sync_topic_tags.resolve_topic", return_value=topic),
                patch("research.management.commands.sync_topic_tags.export_snapshot", return_value=snapshot([])),
                patch("research.management.commands.sync_topic_tags.transaction.atomic"),
                patch("research.management.commands.sync_topic_tags.Page.objects.select_for_update"),
                patch("research.management.commands.sync_topic_tags.relation_fields", return_value=(through, "contentpage_id", "topicpage_id")),
            ):
                call_command(
                    "sync_topic_tags", "--import", str(path), "--apply", "--confirm-staging",
                    "--backup", str(backup), stdout=output,
                )
            self.assertEqual(json.loads(backup.read_text(encoding="utf-8")), snapshot([]))
            through.objects.filter.return_value.delete.assert_called_once()
            through.assert_called_once_with(contentpage_id=100, topicpage_id=30)
            through.objects.bulk_create.assert_called_once()
            self.assertIn("CHANGED Example article", output.getvalue())

    def test_apply_refuses_to_overwrite_a_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            backup = Path(directory) / "backup.json"
            path.write_text(json.dumps(snapshot([])), encoding="utf-8")
            backup.write_text("existing", encoding="utf-8")
            with (
                patch("research.management.commands.sync_topic_tags.site_roots", return_value=["/home/"]),
                patch("research.management.commands.sync_topic_tags.resolve_page", return_value=MagicMock(pk=100)),
                patch("research.management.commands.sync_topic_tags.resolve_topic", return_value=None),
                patch("research.management.commands.sync_topic_tags.export_snapshot", return_value=snapshot([])),
                patch("research.management.commands.sync_topic_tags.transaction.atomic"),
            ):
                with self.assertRaisesMessage(CommandError, "Cannot write staging backup"):
                    call_command(
                        "sync_topic_tags", "--import", str(path), "--apply", "--confirm-staging",
                        "--backup", str(backup), stdout=StringIO(), stderr=StringIO(),
                    )
            self.assertEqual(backup.read_text(encoding="utf-8"), "existing")

    def test_rejects_invalid_or_duplicate_source_data(self):
        data = snapshot()
        data["pages"][0]["topic_ids"] = [999]
        with self.assertRaises(CommandError):
            validate_snapshot(data)
        data = snapshot()
        data["pages"].append(data["pages"][0])
        with self.assertRaises(CommandError):
            validate_snapshot(data)

    def test_matching_does_not_use_database_primary_key(self):
        from research.management.commands.sync_topic_tags import resolve_page, resolve_topic

        page_query = MagicMock()
        page_query.order_by.return_value = []
        with (
            patch("research.management.commands.sync_topic_tags.apps.get_model", return_value=ArticlePage),
            patch.object(ArticlePage.objects, "filter", return_value=page_query) as query,
        ):
            self.assertIsNone(resolve_page(snapshot()["pages"][0], ["/home/"]))
            self.assertEqual(query.call_args.kwargs, {"url_path": "/home/articles/example/"})
        topic_query = MagicMock()
        topic_query.exists.return_value = False
        topic_query.order_by.return_value = []
        with patch("research.management.commands.sync_topic_tags.TopicPage.objects.filter", return_value=topic_query) as query:
            self.assertIsNone(resolve_topic(snapshot()["topics"][0], ["/home/"]))
            self.assertEqual(query.call_args_list[0].kwargs, {"drupal_taxonomy_id": 123})
            self.assertEqual(query.call_args_list[1].kwargs, {"url_path": "/home/topics/human-rights/"})

    def test_ambiguous_or_wrong_site_topic_is_not_matched(self):
        from research.management.commands.sync_topic_tags import resolve_topic

        query = MagicMock()
        query.exists.return_value = True
        with patch("research.management.commands.sync_topic_tags.TopicPage.objects.filter", return_value=query):
            query.order_by.return_value = [
                SimpleNamespace(url_path="/home/topics/one/"),
                SimpleNamespace(url_path="/home/topics/two/"),
            ]
            self.assertIsNone(resolve_topic(snapshot()["topics"][0], ["/home/"]))
            query.order_by.return_value = [SimpleNamespace(url_path="/other/topics/one/")]
            self.assertIsNone(resolve_topic(snapshot()["topics"][0], ["/home/", "/other/"]))

    def test_reports_topic_record_differences_without_updating_them(self):
        topic = SimpleNamespace(
            pk=30, title="Rights", archive=1, live=False, url_path="/home/topics/rights/",
        )
        _, errors = self.run_import(snapshot(), topic=topic)
        self.assertIn("staging archive=1, live=False; topic record unchanged", errors)
        self.assertIn('maps to "Rights" (/home/topics/rights/); topic record unchanged', errors)
