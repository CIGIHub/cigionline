"""Export recently published Wagtail pages as a reviewable content overlay."""

import calendar
import hashlib
import json
from pathlib import Path, PurePosixPath

from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from modelcluster.models import get_all_child_relations
from wagtail.models import Collection, Page, ReferenceIndex, Site

from menus.models import Menu


SCHEMA = "cigionline.content-overlay/v1"
FILE_MODELS = {
    "images.cigionlineimage": "file",
    "wagtaildocs.document": "file",
    "wagtailmedia.media": "file",
}
CUTOVER_SETTINGS = {
    "core.headersettings": None,
    "core.footersettings": None,
    "core.archivesettings": ("archive_page",),
    "core.emailformsettings": ("venue_thanks_page", "general_thanks_page"),
}
OMIT_PAGE_COLUMNS = {"owner_id", "locked_by_id"}


def subtract_months(value, months):
    month = value.month - months - 1
    year = value.year + month // 12
    month = month % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def fetch_row(table, column, value):
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT * FROM {connection.ops.quote_name(table)} "
            f"WHERE {connection.ops.quote_name(column)} = %s",
            [value],
        )
        columns = [description.name for description in cursor.description]
        row = cursor.fetchone()
    return dict(zip(columns, row)) if row else None


def fetch_rows(table, column, value, order_by=()):
    order = ""
    if order_by:
        order = " ORDER BY " + ", ".join(connection.ops.quote_name(name) for name in order_by)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT * FROM {connection.ops.quote_name(table)} "
            f"WHERE {connection.ops.quote_name(column)} = %s{order}",
            [value],
        )
        columns = [description.name for description in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]


def table_columns(table):
    if table not in connection.introspection.table_names():
        return set()
    with connection.cursor() as cursor:
        return {column.name for column in connection.introspection.get_table_description(cursor, table)}


def model_rows(model, source_pk):
    rows = {}
    seen = set()
    for parent in [*reversed(model._meta.get_parent_list()), model]:
        table = parent._meta.db_table
        if table in seen:
            continue
        seen.add(table)
        row = fetch_row(table, parent._meta.pk.column, source_pk)
        if row is not None:
            if parent is Page:
                for name in OMIT_PAGE_COLUMNS:
                    row.pop(name, None)
            rows[table] = row
    return rows


def specific_page_data(source_pk):
    page_row = fetch_row(Page._meta.db_table, Page._meta.pk.column, source_pk)
    if page_row is None:
        raise CommandError(f"Referenced page {source_pk} does not exist")
    content_type = ContentType.objects.get_for_id(page_row["content_type_id"])
    model = content_type.model_class()
    if model is None:
        raise CommandError(f"Page {source_pk} uses unavailable model {content_type.app_label}.{content_type.model}")
    return model, page_row, model_rows(model, source_pk)


def page_key(model, page_row, rows):
    # url_path is stable across environments; parent path + slug is the approved fallback key.
    parent_url_path = page_row["url_path"].removesuffix(f"{page_row['slug']}/")
    key = {
        "model": model._meta.label_lower,
        "parent_url_path": parent_url_path,
        "slug": page_row["slug"],
    }
    for row in rows.values():
        if row.get("drupal_node_id") is not None:
            key["drupal_node_id"] = row["drupal_node_id"]
            break
    return key


def object_data(model, source_pk):
    if issubclass(model, Page):
        specific_model, page_row, rows = specific_page_data(source_pk)
        return specific_model, page_key(specific_model, page_row, rows), rows

    row = fetch_row(model._meta.db_table, model._meta.pk.column, source_pk)
    if row is None:
        raise CommandError(f"Referenced {model._meta.label_lower} {source_pk} does not exist")
    label = model._meta.label_lower
    key = {"model": label}
    if label in FILE_MODELS:
        key.update(
            file=row.get(FILE_MODELS[label]),
            wagtail_file_hash=row.get("file_hash"),
            title=row.get("title", ""),
        )
    else:
        for name in ("drupal_node_id", "drupal_taxonomy_id", "slug", "name", "title", "key"):
            if row.get(name) not in (None, ""):
                key[name] = row[name]
    return model, key, {model._meta.db_table: row}


def add_dependency(model, source_pk, dependencies):
    model, stable_key, rows = object_data(model, source_pk)
    dependency_id = f"{model._meta.label_lower}:{source_pk}"
    if dependency_id not in dependencies:
        dependency = {"source_pk": str(source_pk), "stable_key": stable_key, "rows": rows}
        if stable_key["model"] in FILE_MODELS:
            collection_id = rows[model._meta.db_table].get("collection_id")
            if collection_id is not None:
                collection = Collection.objects.get(pk=collection_id)
                dependency["collection_path"] = list(
                    collection.get_ancestors(inclusive=True).order_by("depth").values_list("name", flat=True)
                )
        dependencies[dependency_id] = dependency
    return dependency_id


def extract_references(obj, dependencies, fields=None):
    references = []
    for content_type, pk, model_path, content_path in ReferenceIndex._extract_references_from_object(obj):
        if fields is not None and model_path.split(".")[0] not in fields:
            continue
        model = ContentType.objects.get_for_id(content_type).model_class()
        references.append({
            "model_path": model_path,
            "content_path": content_path,
            "dependency": add_dependency(model, pk, dependencies),
        })
    return references


def export_site_settings(dependencies):
    entries = []
    for label, field_names in CUTOVER_SETTINGS.items():
        model = apps.get_model(label)
        fields = [
            field for field in model._meta.concrete_fields
            if not field.primary_key and field.name != "site"
            and (field_names is None or field.name in field_names)
        ]
        for obj in model.objects.order_by("pk"):
            site = getattr(obj, "site", None)
            entries.append({
                "stable_key": {"model": label},
                "title": label,
                "site": {
                    "hostname": site.hostname, "port": site.port,
                    "root_url_path": site.root_page.url_path,
                    "is_default_site": site.is_default_site,
                } if site else None,
                "model_rows": {
                    model._meta.db_table: {field.column: getattr(obj, field.attname) for field in fields}
                },
                "child_relations": {},
                "references": extract_references(obj, dependencies, {field.name for field in fields}),
            })
    return entries


def reference_rows(source_pk, model, dependencies, *, cutover=False):
    page_content_type = ContentType.objects.get_for_model(Page, for_concrete_model=False)
    rows = []
    references = ReferenceIndex.objects.filter(
        base_content_type=page_content_type,
        object_id=str(source_pk),
    ).select_related("to_content_type")
    if cutover:
        fields = {"body"} if model._meta.label_lower == "home.homepage" else {
            field.name for field in model._meta.concrete_fields if field.model is not Page
        } | {rel.get_accessor_name() for rel in get_all_child_relations(model)}
        rows = extract_references(model.objects.get(pk=source_pk), dependencies, fields)
    for reference in (references.iterator() if not cutover else ()):
        target_model = reference.to_content_type.model_class()
        dependency_id = add_dependency(target_model, reference.to_object_id, dependencies)
        rows.append(
            {
                "model_path": reference.model_path,
                "content_path": reference.content_path,
                "dependency": dependency_id,
            }
        )

    for field in model._meta.many_to_many:
        if field.auto_created:
            continue
        through = field.remote_field.through
        source_column = field.m2m_column_name()
        target_column = field.m2m_reverse_name()
        if source_column not in table_columns(through._meta.db_table):
            continue
        for relation in fetch_rows(through._meta.db_table, source_column, source_pk):
            target_pk = relation[target_column]
            dependency_id = add_dependency(field.related_model, target_pk, dependencies)
            rows.append(
                {
                    "model_path": field.name,
                    "content_path": field.name,
                    "dependency": dependency_id,
                }
            )
    return sorted(rows, key=lambda row: (row["content_path"], row["dependency"]))


def child_rows(model, source_pk):
    children = {}
    for relation in get_all_child_relations(model):
        child_model = relation.related_model
        table = child_model._meta.db_table
        columns = table_columns(table)
        if relation.field.column not in columns:
            continue
        order = [name for name in ("sort_order", child_model._meta.pk.column) if name in columns]
        rows = fetch_rows(table, relation.field.column, source_pk, order)
        for row in rows:
            row.pop(relation.field.column, None)
        if rows:
            children[relation.get_accessor_name()] = {"model": child_model._meta.label_lower, "rows": rows}
    return children


def many_to_many_rows(model, source_pk):
    relations = {}
    for field in model._meta.many_to_many:
        if field.auto_created:
            continue
        through = field.remote_field.through
        source_column = field.m2m_column_name()
        columns = table_columns(through._meta.db_table)
        if source_column not in columns:
            continue
        rows = fetch_rows(through._meta.db_table, source_column, source_pk)
        for row in rows:
            row.pop(source_column, None)
        if rows:
            relations[field.name] = {"model": through._meta.label_lower, "rows": rows}
    return relations


def export_menus(dependencies, *, cutover=False):
    menus = []
    for menu in Menu.objects.select_related("bottom_link_page").order_by("pk"):
        items = []
        for item in menu.menu_items.select_related("link_page", "submenu").order_by(
            "sort_order", "pk"
        ):
            link_page = item.link_page
            if cutover and link_page and not link_page.live:
                if menu.slug == "footer-experts-events" and link_page.url_path == "/home/about/cigi-campus/rental/":
                    link_page = Page.objects.live().get(url_path="/home/about/cigi-campus-rentals/")
                else:
                    raise CommandError(f"Menu {menu.slug!r} links to unpublished page {link_page.url_path}")
            items.append(
                {
                    "title": item.title,
                    "description": item.description,
                    "link_url": item.link_url,
                    "link_page": (
                        add_dependency(Page, link_page.pk, dependencies)
                        if link_page else None
                    ),
                    "submenu": item.submenu.slug if item.submenu_id else None,
                    "sort_order": item.sort_order,
                }
            )
        menus.append(
            {
                "name": menu.name,
                "slug": menu.slug,
                "bottom_link_label": menu.bottom_link_label,
                "bottom_link_url": menu.bottom_link_url,
                "bottom_link_page": (
                    add_dependency(Page, menu.bottom_link_page_id, dependencies)
                    if menu.bottom_link_page_id else None
                ),
                "items": items,
            }
        )
    return menus


def copy_files(dependencies, output_dir):
    files = []
    for dependency_id, dependency in sorted(dependencies.items()):
        label = dependency["stable_key"]["model"]
        field_name = FILE_MODELS.get(label)
        if field_name is None:
            continue
        model = apps.get_model(label)
        obj = model._base_manager.get(pk=dependency["source_pk"])
        source = getattr(obj, field_name)
        relative = PurePosixPath(source.name)
        if not source.name or relative.is_absolute() or ".." in relative.parts:
            raise CommandError(f"Unsafe storage path: {source.name}")
        destination = output_dir / "files" / Path(*relative.parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        try:
            with source.open("rb") as source_file, destination.open("wb") as output_file:
                while chunk := source_file.read(1024 * 1024):
                    output_file.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
        except OSError as exc:
            raise CommandError(f"Unable to bundle {dependency_id} at {source.name}: {exc}") from exc
        files.append(
            {
                "dependency": dependency_id,
                "storage_name": source.name,
                "bundle_path": destination.relative_to(output_dir).as_posix(),
                "size": size,
                "sha256": digest.hexdigest(),
            }
        )
    return files


class Command(BaseCommand):
    help = "Export live pages published since a date (default: three months ago)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--cutover", action="store_true",
            help="Export only explicitly selected live pages, menus and editorial settings.",
        )
        parser.add_argument("--page-list", type=Path, help="File containing one Wagtail url_path per line.")
        parser.add_argument("--output", required=True, help="Output JSON manifest path.")
        parser.add_argument("--since", help="Inclusive ISO-8601 publication timestamp.")
        parser.add_argument("--months", type=int, default=3, help="Months before now (default: 3).")
        parser.add_argument(
            "--include-files",
            action="store_true",
            help="Copy referenced image, document, and media originals beside the manifest.",
        )
        parser.add_argument(
            "--include-url-path",
            action="append",
            default=[],
            help="Also export this live Wagtail url_path; repeatable.",
        )

    def handle(self, *args, **options):
        if options["months"] < 1:
            raise CommandError("--months must be at least 1")
        now = timezone.now()
        cutoff = parse_datetime(options["since"]) if options["since"] else subtract_months(now, options["months"])
        if cutoff is None:
            raise CommandError("--since must be a valid ISO-8601 timestamp")
        if timezone.is_naive(cutoff):
            cutoff = timezone.make_aware(cutoff)

        included_paths = set(options["include_url_path"])
        if options["page_list"]:
            included_paths.update(
                line for raw in options["page_list"].read_text().splitlines()
                if (line := raw.strip()) and not line.startswith("#")
            )
        found_paths = set(
            Page.objects.live()
            .filter(url_path__in=included_paths)
            .values_list("url_path", flat=True)
        )
        missing_paths = sorted(included_paths - found_paths)
        if missing_paths:
            raise CommandError(
                "--include-url-path did not resolve to live pages: " + ", ".join(missing_paths)
            )
        selection = Q(url_path__in=included_paths)
        if options["cutover"]:
            if not included_paths or options["since"]:
                raise CommandError("--cutover requires --page-list or --include-url-path selections and no --since")
        else:
            selection |= Q(last_published_at__gte=cutoff)
        pages = list(
            Page.objects.live()
            .filter(selection)
            .order_by("last_published_at", "pk")
            .distinct()
        )
        sites = [
            {"hostname": site.hostname, "port": site.port, "root_url_path": site.root_page.url_path}
            for site in Site.objects.select_related("root_page").order_by("hostname", "port")
        ]
        dependencies = {}
        exported_pages = []
        for page in pages:
            model = page.content_type.model_class()
            if options["cutover"] and page.get_view_restrictions().exists():
                raise CommandError(f"Cutover page {page.url_path} is access restricted")
            rows = model_rows(model, page.pk)
            exported_pages.append(
                {
                    "source_pk": str(page.pk),
                    "stable_key": page_key(model, rows[Page._meta.db_table], rows),
                    "title": page.title,
                    "url_path": page.url_path,
                    "full_url": page.full_url,
                    "locale": page.locale.language_code,
                    "published_at": (
                        page.last_published_at.isoformat() if page.last_published_at else None
                    ),
                    "model_rows": rows,
                    "child_relations": child_rows(model, page.pk),
                    "many_to_many": many_to_many_rows(model, page.pk),
                    "references": reference_rows(page.pk, model, dependencies, cutover=options["cutover"]),
                }
            )

        menus = export_menus(dependencies, cutover=options["cutover"])
        settings = export_site_settings(dependencies) if options["cutover"] else []
        if options["cutover"]:
            for dependency in dependencies.values():
                rows = dependency["rows"]
                if "wagtailcore_page" in rows:
                    page = rows["wagtailcore_page"]
                    dependency["rows"] = {
                        "wagtailcore_page": {name: page[name] for name in ("title", "url_path", "live")}
                    }
                elif "menus_menu" in rows:
                    menu = rows["menus_menu"]
                    dependency["rows"] = {"menus_menu": {name: menu[name] for name in ("name", "slug")}}
                elif dependency["stable_key"]["model"] not in FILE_MODELS:
                    dependency["rows"] = {}
                else:
                    for row in rows.values():
                        row.pop("uploaded_by_user_id", None)

        output = Path(options["output"]).expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        files = copy_files(dependencies, output.parent) if options["include_files"] else []
        artifact = {
            "schema": SCHEMA,
            "generated_at": now.isoformat(),
            "selection": {
                "live": True,
                "last_published_at_gte": None if options["cutover"] else cutoff.isoformat(),
                "included_url_paths": sorted(included_paths),
            },
            "cutover": options["cutover"],
            "settings": settings,
            "sites": sites,
            "counts": {
                "pages": len(exported_pages),
                "dependencies": len(dependencies),
                "files": len(files),
                "settings": len(settings),
                "menus": len(menus),
                "menu_items": sum(len(menu["items"]) for menu in menus),
            },
            "pages": exported_pages,
            "menus": menus,
            "dependencies": dependencies,
            "files": files,
        }
        output.write_text(
            json.dumps(artifact, indent=2, sort_keys=True, cls=DjangoJSONEncoder) + "\n"
        )
        checked = json.loads(output.read_text())
        if checked["counts"]["pages"] != len(pages):
            raise CommandError("Export verification failed: page count changed")
        if checked["counts"]["menus"] != len(menus):
            raise CommandError("Export verification failed: menu count changed")
        self.stdout.write(
            self.style.SUCCESS(
                f"Exported {len(exported_pages)} pages, {len(dependencies)} dependencies, "
                f"{len(menus)} menus, and {len(files)} files to {output}"
            )
        )
