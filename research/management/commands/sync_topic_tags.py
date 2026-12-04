import json
import os
import sys
from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from core.models import ContentPage
from people.models import PersonPage
from research.models import TopicPage
from wagtail.models import Page, Site


SCHEMA = "cigionline.topic-tags/v1"
PAGE_MODELS = {"content": ContentPage, "people": PersonPage}


def site_roots():
    return sorted(
        set(Site.objects.values_list("root_page__url_path", flat=True)),
        key=len,
        reverse=True,
    )


def site_root(url_path, roots):
    return next((root for root in roots if url_path.startswith(root)), None)


def write_snapshot(path, snapshot):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        json.dump(snapshot, output, ensure_ascii=False)


def relation_fields(model):
    field = model._meta.get_field("topics")
    through = field.remote_field.through
    source = through._meta.get_field(field.m2m_field_name()).attname
    target = through._meta.get_field(field.m2m_reverse_field_name()).attname
    return through, source, target


def legacy_ids(model_label, page_ids):
    try:
        model = apps.get_model(model_label)
    except LookupError:
        return {}
    if model is None:
        return {}
    try:
        field = model._meta.get_field("drupal_node_id")
    except FieldDoesNotExist:
        return {}
    table = field.model._meta.db_table
    if table not in connection.introspection.table_names():
        return {}
    with connection.cursor() as cursor:
        columns = {
            column.name
            for column in connection.introspection.get_table_description(cursor, table)
        }
    if field.column not in columns:
        return {}
    return dict(
        model.objects.filter(pk__in=page_ids, drupal_node_id__isnull=False)
        .values_list("pk", "drupal_node_id")
    )


def export_snapshot():
    roots = site_roots()
    topics = list(
        TopicPage.objects.order_by("pk").values(
            "id", "title", "slug", "url_path", "drupal_taxonomy_id", "archive", "live"
        )
    )
    for topic in topics:
        topic["site_root"] = site_root(topic["url_path"], roots)
    pages = []
    for kind, model in PAGE_MODELS.items():
        records = list(
            model.objects.order_by("pk").values(
                "pk", "title", "slug", "url_path",
                "content_type__app_label", "content_type__model",
            )
        )
        ids_by_model = defaultdict(list)
        for row in records:
            label = f"{row['content_type__app_label']}.{row['content_type__model']}"
            ids_by_model[label].append(row["pk"])
        drupal_ids = {}
        for label, ids in ids_by_model.items():
            drupal_ids.update(legacy_ids(label, ids))

        through, source, target = relation_fields(model)
        tags = defaultdict(list)
        for page_id, topic_id in through.objects.values_list(source, target):
            tags[page_id].append(topic_id)
        for row in records:
            page_id = row["pk"]
            pages.append({
                "id": page_id,
                "kind": kind,
                "model": f"{row['content_type__app_label']}.{row['content_type__model']}",
                "title": row["title"],
                "slug": row["slug"],
                "url_path": row["url_path"],
                "site_root": site_root(row["url_path"], roots),
                "drupal_node_id": drupal_ids.get(page_id),
                "topic_ids": sorted(tags[page_id]),
            })
    return {
        "schema": SCHEMA,
        "exported_at": timezone.now().isoformat(),
        "topics": topics,
        "pages": pages,
    }


def validate_snapshot(data):
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise CommandError("Invalid topic snapshot schema.")
    if not isinstance(data.get("topics"), list) or not isinstance(data.get("pages"), list):
        raise CommandError("Snapshot must contain topic and page lists.")
    topic_ids = set()
    for topic in data["topics"]:
        if (
            not isinstance(topic, dict)
            or type(topic.get("id")) is not int
            or not isinstance(topic.get("title"), str)
            or not isinstance(topic.get("url_path"), str) or not topic["url_path"]
            or "site_root" not in topic
            or (topic["site_root"] is not None and not isinstance(topic["site_root"], str))
            or "drupal_taxonomy_id" not in topic
            or (topic["drupal_taxonomy_id"] is not None and type(topic["drupal_taxonomy_id"]) is not int)
            or topic["id"] in topic_ids
        ):
            raise CommandError("Invalid or duplicate topic in snapshot.")
        topic_ids.add(topic["id"])
    page_keys = set()
    for page in data["pages"]:
        if (
            not isinstance(page, dict)
            or type(page.get("id")) is not int
            or page.get("kind") not in PAGE_MODELS
            or not isinstance(page.get("model"), str)
            or not isinstance(page.get("title"), str)
            or not isinstance(page.get("url_path"), str) or not page["url_path"]
            or "site_root" not in page
            or (page["site_root"] is not None and not isinstance(page["site_root"], str))
            or "drupal_node_id" not in page
            or (page["drupal_node_id"] is not None and type(page["drupal_node_id"]) is not int)
            or not isinstance(page.get("topic_ids"), list)
            or any(type(pk) is not int or pk not in topic_ids for pk in page["topic_ids"])
            or len(set(page["topic_ids"])) != len(page["topic_ids"])
        ):
            raise CommandError("Invalid page or topic reference in snapshot.")
        key = (page["kind"], page["id"])
        if key in page_keys:
            raise CommandError(f"Duplicate source page: {key}.")
        page_keys.add(key)


def unique_match(queryset):
    matches = list(queryset.order_by("pk")[:2])
    return matches[0] if len(matches) == 1 else None


def resolve_topic(source, roots):
    taxonomy_id = source["drupal_taxonomy_id"]
    if taxonomy_id is not None:
        matches = TopicPage.objects.filter(drupal_taxonomy_id=taxonomy_id)
        if matches.exists():
            target = unique_match(matches)
            return target if target and site_root(target.url_path, roots) == source["site_root"] else None
    target = unique_match(TopicPage.objects.filter(url_path=source["url_path"]))
    return target if target and site_root(target.url_path, roots) == source["site_root"] else None


def resolve_page(source, roots):
    try:
        model = apps.get_model(source["model"])
    except (LookupError, ValueError):
        return None
    if model is None or not issubclass(model, PAGE_MODELS[source["kind"]]):
        return None
    drupal_id = source["drupal_node_id"]
    if drupal_id is not None:
        try:
            model._meta.get_field("drupal_node_id")
        except FieldDoesNotExist:
            pass
        else:
            matches = model.objects.filter(drupal_node_id=drupal_id)
            if matches.exists():
                target = unique_match(matches)
                return target if target and site_root(target.url_path, roots) == source["site_root"] else None
    target = unique_match(model.objects.filter(url_path=source["url_path"]))
    return target if target and site_root(target.url_path, roots) == source["site_root"] else None


class Command(BaseCommand):
    help = "Export topic tags or restore them to staging from a production snapshot."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--export", metavar="FILE", help="Write a new snapshot file.")
        mode.add_argument("--import", dest="import_file", metavar="FILE", help="Read a snapshot, or - for stdin.")
        parser.add_argument("--apply", action="store_true", help="Apply the import instead of previewing.")
        parser.add_argument("--confirm-staging", action="store_true", help="Confirm the connected database is staging.")
        parser.add_argument("--backup", metavar="FILE", help="New file for the pre-import staging topic snapshot.")

    def handle(self, *args, **options):
        if options["export"]:
            if options["apply"] or options["confirm_staging"] or options["backup"]:
                raise CommandError("Import options cannot be used with --export.")
            path = Path(options["export"])
            with transaction.atomic():
                if connection.vendor == "postgresql":
                    with connection.cursor() as cursor:
                        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                snapshot = export_snapshot()
            try:
                write_snapshot(path, snapshot)
            except OSError as exc:
                raise CommandError(f"Cannot write snapshot: {exc}") from exc
            self.stdout.write(f"Exported {len(snapshot['pages'])} pages and {len(snapshot['topics'])} topics to {path}.")
            return

        if options["apply"] and (not options["confirm_staging"] or not options["backup"]):
            raise CommandError("--apply requires --confirm-staging and --backup FILE.")
        if not options["apply"] and (options["confirm_staging"] or options["backup"]):
            raise CommandError("--confirm-staging and --backup require --apply.")
        try:
            if options["import_file"] == "-":
                snapshot = json.load(sys.stdin)
            else:
                with open(options["import_file"], encoding="utf-8") as source:
                    snapshot = json.load(source)
        except (OSError, ValueError) as exc:
            raise CommandError(f"Cannot read snapshot: {exc}") from exc
        validate_snapshot(snapshot)

        roots = site_roots()
        topic_map = {}
        for topic in snapshot["topics"]:
            target = resolve_topic(topic, roots)
            topic_map[topic["id"]] = target
            if target is None:
                self.stderr.write(f'SKIP topic "{topic["title"]}" ({topic["url_path"]}): missing or ambiguous.')
            elif target.archive or not target.live:
                self.stderr.write(
                    f'WARNING topic "{topic["title"]}" -> "{target.title}": '
                    f'staging archive={target.archive}, live={target.live}; topic record unchanged.'
                )
            if target and (target.title != topic["title"] or target.url_path != topic["url_path"]):
                self.stderr.write(
                    f'WARNING topic "{topic["title"]}" ({topic["url_path"]}) maps to '
                    f'"{target.title}" ({target.url_path}); topic record unchanged.'
                )

        plans = []
        seen_targets = set()
        skipped = 0
        for source in snapshot["pages"]:
            page = resolve_page(source, roots)
            label = f'{source["title"]} ({source["model"]}, {source["url_path"]}, source id {source["id"]})'
            if page is None:
                self.stderr.write(f"SKIP {label}: page missing or ambiguous.")
                skipped += 1
                continue
            key = (source["kind"], page.pk)
            if key in seen_targets:
                raise CommandError(f"Multiple source pages resolve to staging page {page.pk}; no changes applied.")
            seen_targets.add(key)
            missing = [pk for pk in source["topic_ids"] if topic_map[pk] is None]
            if missing:
                names = [topic["title"] for topic in snapshot["topics"] if topic["id"] in missing]
                self.stderr.write(f"SKIP {label}: unresolved topics: {', '.join(names)}.")
                skipped += 1
                continue
            desired = {topic_map[pk].pk: topic_map[pk].title for pk in source["topic_ids"]}
            if len(desired) != len(source["topic_ids"]):
                self.stderr.write(f"SKIP {label}: multiple source topics resolve to the same staging topic.")
                skipped += 1
                continue
            current = dict(page.topics.values_list("pk", "title"))
            added = [desired[pk] for pk in desired.keys() - current.keys()]
            removed = [current[pk] for pk in current.keys() - desired.keys()]
            if added or removed:
                plans.append((source["kind"], page.pk, label, current, desired, added, removed))

        if options["apply"]:
            with transaction.atomic():
                before = export_snapshot()
                try:
                    write_snapshot(options["backup"], before)
                except OSError as exc:
                    raise CommandError(f"Cannot write staging backup: {exc}") from exc
                for kind, page_id, label, current, desired, added, removed in plans:
                    Page.objects.select_for_update().get(pk=page_id)
                    through, source_field, target_field = relation_fields(PAGE_MODELS[kind])
                    current_ids = set(
                        through.objects.filter(**{source_field: page_id})
                        .values_list(target_field, flat=True)
                    )
                    if current_ids != set(current):
                        raise CommandError(f"Staging topics changed during import for {label}; rolled back.")
                    through.objects.filter(**{source_field: page_id}).delete()
                    through.objects.bulk_create([
                        through(**{source_field: page_id, target_field: topic_id})
                        for topic_id in desired
                    ])
        for kind, page_id, label, current, desired, added, removed in plans:
            verb = "CHANGED" if options["apply"] else "WOULD CHANGE"
            self.stdout.write(
                f'{verb} {label}: removed [{", ".join(sorted(removed))}]; '
                f'added [{", ".join(sorted(added))}].'
            )
        self.stdout.write(
            f'{"Applied" if options["apply"] else "Preview"}: '
            f'{len(plans)} changed pages, {skipped} skipped pages; '
            f'{len(snapshot["pages"]) - len(plans) - skipped} unchanged.'
        )
