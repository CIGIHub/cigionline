"""Import an allow-listed page overlay exported by export_recent_pages."""

import copy
import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from modelcluster.models import get_all_child_relations
from wagtail.contrib.redirects.models import Redirect
from wagtail.fields import StreamField
from wagtail.models import Collection, Locale, Page, Site

from menus.models import Menu, MenuItem

from .export_recent_pages import CUTOVER_SETTINGS, FILE_MODELS, SCHEMA


DEFAULT_MODELS = {
    "articles.articlelandingpage",
    "core.basicpage",
    "events.eventlistpage",
    "home.homepage",
    "multimedia.multimediapage",
    "people.personlistpage",
    "research.projectpage",
    "research.themepage",
    "subscribe.subscribepage",
}
CUTOVER_MODELS = DEFAULT_MODELS | {
    "core.facilityrentalspage",
    "multimedia.multimedialistpage",
    "research.researchlandingpage",
    "research.themelistpage",
    "publications.publicationlistpage",
}
REUSED_PROJECT_PATHS = {
    "/home/programs/governance-of-digital-money-and-assets/": "/home/activities/digital-assets-in-a-deglobalized-world/",
    "/home/programs/multilateral-and-institutional-reform/": "/home/programs/global-economic-scenarios/",
}
REPLACE_LEGACY_PATHS = {"/home/privacy-policy/", "/home/about/human-analysis-standard/"}


class MissingPage(CommandError):
    pass


PAGE_FIELDS = {"title", "draft_title", "seo_title", "search_description", "show_in_menus"}
PROJECT_TARGET_TITLES = {
    "AI for Governance": ("AI for Governance", "AI Empowerment for a Prosperous Future"),
    "Global AI Risks": ("Global AI Risks", "Global AI Risks Initiative"),
    "Space Governance": ("Space Governance", "Space Governance 4.0"),
    "National Security and Cybersecurity": (
        "National Security and Cybersecurity",
        "Strengthening Canada’s National Security in a Complex World",
    ),
    "Freedom of Thought": ("Freedom of Thought", "Legitimate Influence or Unlawful Manipulation?"),
    "Governance of Digital Money and Assets": (
        "Governance of Digital Money and Assets",
        "Digital Assets in a Deglobalized World",
    ),
    "Next-Generation Economies": (
        "Next-Generation Economies",
        "Next-Generation Economies: Middle Powers in a Changing World",
    ),
    "Multilateral and Institutional Reform": (
        "Multilateral and Institutional Reform",
        "Global Economic Scenarios",
    ),
    "Canada-U.S. Relations in the Second Century": (
        "Canada-U.S. Relations in the Second Century",
        "Canada-US Relations in the Second Century",
    ),
}
SUPERSEDED_PROJECT_TITLES = {
    title
    for source_title, titles in PROJECT_TARGET_TITLES.items()
    for title in titles
    if title != source_title
}
PRESERVED_MANY_TO_MANY = {"research.projectpage": {"topics"}}
PAGE_TITLE_ALIASES = {
    ("people.personlistpage", "Leadership, Partners and Team"): (
        "Leadership, Partners and Team",
        "Leadership",
    ),
}


def page_title(entry):
    return entry.get("model_rows", {}).get("wagtailcore_page", {}).get(
        "title", entry["title"]
    )


def is_approved_default_page(entry):
    if entry["stable_key"]["model"] == "people.personlistpage":
        return (
            entry.get("model_rows", {})
            .get("people_personlistpage", {})
            .get("person_list_page_type")
            == 1
        )
    return True


def target_title_variants(model_label, title):
    if model_label == "research.projectpage":
        for variants in PROJECT_TARGET_TITLES.values():
            if title in variants:
                return variants
    return PAGE_TITLE_ALIASES.get((model_label, title), (title,))


def resolve_page(entry, *, cutover=False):
    key = entry["stable_key"]
    model = apps.get_model(key["model"])
    if cutover and key["model"] == "research.projectpage" and entry["url_path"] in REUSED_PROJECT_PATHS:
        matches = model.objects.filter(url_path=REUSED_PROJECT_PATHS[entry["url_path"]])
        if not matches.exists():
            raise CommandError(f"Missing production project to reuse for {entry['url_path']}")
        if Page.objects.filter(url_path=entry["url_path"]).exists():
            raise CommandError(f"Reused project also has a target page at {entry['url_path']}")
    else:
        matches = model.objects.filter(url_path=entry["url_path"])
        if key.get("drupal_node_id") is not None and hasattr(model, "drupal_node_id"):
            by_drupal = model.objects.filter(drupal_node_id=key["drupal_node_id"])
            exact = by_drupal.filter(url_path=entry["url_path"])
            matches = exact if cutover and exact.exists() else by_drupal
        if cutover and not matches.exists() and entry["url_path"] == "/home/privacy-policy-legacy/":
            matches = model.objects.filter(url_path="/home/privacy-policy/")

    if not matches.exists() and not cutover:
        matches = model.objects.filter(
            title__in=target_title_variants(key["model"], page_title(entry))
        )

    if cutover and entry.get("locale"):
        matches = matches.filter(locale__language_code=entry["locale"])
    found = list(matches.order_by("pk")[:2])
    if len(found) > 1 and not cutover:
        path_matches = [page for page in found if page.url_path == entry["url_path"]]
        if len(path_matches) == 1:
            return path_matches[0]
    if len(found) != 1:
        error = CommandError if found else MissingPage
        raise error(
            f"{entry['title']!r} ({entry['url_path']}): expected one target {key['model']}, "
            f"found {len(found)}"
        )
    return found[0]


def dependency_title(dependency):
    page_row = dependency["rows"].get("wagtailcore_page")
    return page_row.get("title") if page_row else None


def resolve_dependency(
    dependency,
    create_missing_assets=False,
    create_missing_pages=False,
    pending_pages=None,
    *,
    cutover=False,
):
    key = dependency["stable_key"]
    model = apps.get_model(key["model"])
    if issubclass(model, Page):
        entry = {
            "source_pk": str(dependency["source_pk"]),
            "stable_key": key,
            "url_path": dependency["rows"]["wagtailcore_page"]["url_path"],
            "title": dependency_title(dependency),
            "model_rows": dependency["rows"],
        }
        identity = (key["model"], entry["url_path"])
        if pending_pages is not None and identity in pending_pages:
            return pending_pages[identity]
        try:
            return resolve_page(entry, cutover=cutover)
        except MissingPage:
            if cutover:
                raise
            title_matches = list(
                model.objects.filter(
                    title__in=target_title_variants(key["model"], entry["title"])
                ).order_by("pk")[:2]
            )
            if len(title_matches) == 1:
                return title_matches[0]
            if create_missing_pages and key["model"] == "core.basicpage":
                pending = PendingPage(model, entry)
                pending_pages[identity] = pending
                return pending
            raise

    if "file" in key:
        if key.get("wagtail_file_hash") and hasattr(model, "file_hash"):
            matches = model._base_manager.filter(file_hash=key["wagtail_file_hash"])
            if matches.count() > 1:
                matches = matches.filter(file=key["file"])
                if matches.count() > 1:
                    return matches.order_by("pk").first()
            if not matches.exists() and model._base_manager.filter(file=key["file"]).exists():
                raise CommandError(f"asset filename exists with different bytes: {key['file']}")
        else:
            matches = model._base_manager.filter(file=key["file"])
        if not matches.exists() and create_missing_assets:
            return PendingAsset(model, dependency, cutover=cutover)
    else:
        filters = {
            name: key[name]
            for name in ("drupal_node_id", "drupal_taxonomy_id", "slug", "name", "title", "key")
            if key.get(name) not in (None, "") and hasattr(model, name)
        }
        if not filters:
            raise CommandError(f"{key['model']}:{dependency['source_pk']} has no stable target key")
        matches = model._base_manager.filter(**filters)

    found = list(matches.order_by("pk")[:2])
    if len(found) != 1:
        raise CommandError(
            f"dependency {key} (source {dependency['source_pk']}): expected one target, found {len(found)}"
        )
    return found[0]


class PendingAsset(SimpleNamespace):
    def __init__(self, model, dependency, *, cutover=False):
        super().__init__(model=model, dependency=dependency, pk=int(dependency["source_pk"]))
        self.collection = None
        if cutover and "collection_path" in dependency:
            for name in dependency["collection_path"]:
                candidates = self.collection.get_children() if self.collection else Collection.get_root_nodes()
                matches = list(candidates.filter(name=name)[:2])
                if len(matches) != 1:
                    raise CommandError(f"Cannot map asset collection {dependency['collection_path']}")
                self.collection = matches[0]

    def create(self):
        row = self.dependency["rows"][self.model._meta.db_table]
        values = {}
        for field in self.model._meta.concrete_fields:
            if field.primary_key or field.name == "uploaded_by_user":
                continue
            if field.name == "collection":
                values[field.attname] = (self.collection or Collection.get_first_root_node()).pk
                continue
            if field.column in row:
                values[field.attname if field.is_relation else field.name] = row[field.column]
        return self.model._base_manager.create(**values)


class PendingPage(SimpleNamespace):
    def __init__(self, model, entry, *, cutover=False):
        super().__init__(
            model=model,
            entry=entry,
            pk=-int(entry["source_pk"]),
            title=entry["title"],
            url_path=entry["url_path"],
            created=None,
            cutover=cutover,
        )

    def validate(self, pending_pages):
        parent_path = self.entry["stable_key"]["parent_url_path"]
        if not any(path == parent_path for _, path in pending_pages):
            parents = list(Page.objects.filter(url_path=parent_path)[:2])
            if len(parents) != 1:
                raise CommandError(
                    f"{self.entry['title']!r}: expected one parent at {parent_path!r}, "
                    f"found {len(parents)}"
                )
        conflicts = list(Page.objects.filter(url_path=self.entry["url_path"])[:2])
        if len(conflicts) > 1:
            raise CommandError(
                f"{self.entry['title']!r}: multiple pages already use {self.entry['url_path']!r}"
            )
        if conflicts and self.cutover and self.url_path not in REPLACE_LEGACY_PATHS:
            raise CommandError(f"Unapproved page type conflict at {self.url_path}")
        if conflicts and conflicts[0].numchild:
            raise CommandError(
                f"Cannot move conflicting page {conflicts[0].title!r}: it has child pages"
            )

    def create(self, pending_pages, user):
        if self.created is not None:
            return self.created

        parent_path = self.entry["stable_key"]["parent_url_path"]
        parent_pending = next(
            (pending for (_, path), pending in pending_pages.items() if path == parent_path),
            None,
        )
        if parent_pending is not None:
            parent = parent_pending.create(pending_pages, user)
        else:
            parents = list(Page.objects.filter(url_path=parent_path).order_by("pk")[:2])
            if len(parents) != 1:
                raise CommandError(
                    f"{self.entry['title']!r}: expected one parent at {parent_path!r}, "
                    f"found {len(parents)}"
                )
            parent = parents[0]

        conflicts = list(Page.objects.filter(url_path=self.entry["url_path"]).order_by("pk")[:2])
        if len(conflicts) > 1:
            raise CommandError(
                f"{self.entry['title']!r}: multiple pages already use {self.entry['url_path']!r}"
            )
        if conflicts:
            move_to_legacy_path(conflicts[0], parent, user)

        page = self.model(
            title=self.entry["title"],
            draft_title=self.entry["title"],
            slug=self.entry["stable_key"]["slug"],
            live=False,
            has_unpublished_changes=True,
        )
        if self.cutover:
            page.locale = Locale.objects.get(language_code=self.entry["locale"])
            if not self.model.can_exist_under(parent):
                raise CommandError(f"Cannot create {self.model._meta.label} under {parent.url_path}")
        parent.add_child(instance=page)
        self.created = page
        return page


def move_to_legacy_path(page, parent, user):
    if page.numchild:
        raise CommandError(f"Cannot move conflicting page {page.title!r}: it has child pages")
    base_slug = f"{page.slug}-legacy"
    slug = base_slug
    suffix = 2
    while parent.get_children().filter(slug=slug).exclude(pk=page.pk).exists():
        slug = f"{base_slug}-{suffix}"
        suffix += 1

    specific = page.specific
    if type(specific) is Page:
        Page.objects.filter(pk=page.pk).update(
            slug=slug,
            url_path=f"{parent.url_path}{slug}/",
        )
    else:
        specific.slug = slug
        specific.save_revision(user=user, log_action=True).publish()


def set_json_reference(value, path, target_pk, *, transform=None):
    tokens = path.split(".")
    update = transform or (lambda current: target_pk)
    current = value
    for index, token in enumerate(tokens):
        last = index == len(tokens) - 1
        if isinstance(current, list):
            item = next(
                (item for item in current if isinstance(item, dict) and str(item.get("id")) == token),
                None,
            )
            if item is not None:
                if last:
                    item["value"] = update(item["value"])
                    return
                # A reindexed Program Grid can point to the nested chooser
                # while its saved list item still contains only the page ID.
                if (tokens[index - 1] == "programs" and tokens[index + 1:] == ["program"]
                        and isinstance(item["value"], (int, str))):
                    item["value"] = {"program": target_pk}
                    return
                current = item["value"]
                continue
            if token.isdigit() and int(token) < len(current):
                if last:
                    current[int(token)] = update(current[int(token)])
                    return
                current = current[int(token)]
                continue
            raise CommandError(f"Cannot find list item {token!r} in reference path {path!r}")
        if isinstance(current, dict) and token in current:
            if last:
                current[token] = update(current[token])
                return
            current = current[token]
            continue
        raise CommandError(f"Cannot find {token!r} in reference path {path!r}")
    raise CommandError(f"Empty reference path {path!r}")


def replace_rich_text_references(value, references):
    tag_pattern = re.compile(r"<(?:a|embed)\b[^>]*>")
    type_pattern = re.compile(r"""\b(?:linktype|embedtype)=["']([^"']+)["']""")
    id_pattern = re.compile(r"""(\bid=["'])(\d+)(["'])""")

    def replace_tag(match):
        tag = match.group()
        kind = type_pattern.search(tag)
        if not kind:
            return tag
        return id_pattern.sub(
            lambda item: item[1] + str(references.get((kind[1], item[2]), item[2])) + item[3],
            tag,
        )

    return tag_pattern.sub(replace_tag, value)


def find_model_row(entry, column):
    matches = [row for row in entry["model_rows"].values() if column in row]
    if len(matches) != 1:
        raise CommandError(f"Expected one source column {column!r} on {entry['title']!r}, found {len(matches)}")
    return matches[0]


def remap_references(entry, resolved_dependencies):
    model = apps.get_model(entry["stable_key"]["model"])
    rich_text = {}
    for reference in entry["references"]:
        if reference["model_path"] in PRESERVED_MANY_TO_MANY.get(model._meta.label_lower, set()):
            continue
        dependency = reference["dependency"]
        source = entry["_dependencies"][dependency]
        target_pk = resolved_dependencies[dependency].pk
        parts = reference["content_path"].split(".")
        field_name = parts.pop(0)

        child = entry["child_relations"].get(field_name)
        if child is not None:
            source_child_pk = parts.pop(0)
            row = next((row for row in child["rows"] if str(row.get("id")) == source_child_pk), None)
            if row is None:
                raise CommandError(f"Missing child {field_name}.{source_child_pk}")
            field = apps.get_model(child["model"])._meta.get_field(parts.pop(0))
        else:
            field = model._meta.get_field(field_name)
            if field.many_to_many:
                continue
            row = find_model_row(entry, field.column)

        raw = row[field.column]
        if isinstance(field, StreamField):
            if isinstance(raw, str):
                row[field.column] = json.loads(raw)
            if parts[-1] != "":
                set_json_reference(row[field.column], ".".join(parts), target_pk)
                continue
        elif field.is_relation and field.many_to_one:
            row[field.column] = target_pk
            continue
        elif not hasattr(field, "extract_references"):
            raise CommandError(f"Unsupported reference field {model._meta.label}.{field_name}")

        kind = FILE_MODELS.get(source["stable_key"]["model"])
        if kind:
            kind = {"images.cigionlineimage": "image", "wagtaildocs.document": "document"}.get(
                source["stable_key"]["model"]
            )
        elif issubclass(apps.get_model(source["stable_key"]["model"]), Page):
            kind = "page"
        if kind is None:
            raise CommandError(f"Unsupported rich text dependency {dependency}")
        path = ".".join(parts).rstrip(".")
        _, replacements = rich_text.setdefault((id(row), field.column, path), (row, {}))
        replacements[(kind, source["source_pk"])] = target_pk

    for (_, column, path), (row, replacements) in rich_text.items():
        if path:
            set_json_reference(
                row[column], path, None,
                transform=lambda value: replace_rich_text_references(value, replacements),
            )
        else:
            row[column] = replace_rich_text_references(row[column], replacements)


def assign_page_fields(target, entry, *, cutover=False):
    changed = []
    model = type(target)
    label = model._meta.label_lower
    for field in model._meta.concrete_fields:
        if field.primary_key or field.auto_created or getattr(field.remote_field, "parent_link", False):
            continue
        if label == "home.homepage" and field.model is not Page and field.name != "body":
            continue
        if field.model is Page and (field.name not in PAGE_FIELDS or (cutover and field.name == "draft_title")):
            continue
        row = next((row for row in entry["model_rows"].values() if field.column in row), None)
        if row is None:
            continue
        value = row[field.column]
        if field.is_relation and field.many_to_one:
            attribute = field.attname
        else:
            attribute = field.name
            value = field.to_python(value)
        if getattr(target, attribute) != value:
            setattr(target, attribute, value)
            changed.append(field.name)
    return changed


def replace_child_relations(target, entry):
    if target._meta.label_lower == "home.homepage":
        return
    relations = {relation.get_accessor_name(): relation for relation in get_all_child_relations(type(target))}
    for name, relation in relations.items():
        source = entry["child_relations"].get(name)
        manager = getattr(target, name)
        manager.all().delete()
        if source is None:
            continue
        child_model = relation.related_model
        for source_row in source["rows"]:
            values = {}
            for field in child_model._meta.concrete_fields:
                if field.primary_key or field == relation.field:
                    continue
                if field.column in source_row:
                    values[field.attname if field.is_relation else field.name] = source_row[field.column]
            child_model._base_manager.create(**{relation.field.attname: target.pk}, **values)


def replace_many_to_many(target, entry, source_to_target):
    if target._meta.label_lower == "home.homepage":
        return
    for field in type(target)._meta.many_to_many:
        if field.auto_created:
            continue
        if field.name in PRESERVED_MANY_TO_MANY.get(target._meta.label_lower, set()):
            continue
        source = entry["many_to_many"].get(field.name)
        if source is None:
            getattr(target, field.name).clear()
            continue
        target_column = field.m2m_reverse_name()
        target_ids = []
        label = field.related_model._meta.label_lower
        for row in source["rows"]:
            key = (label, str(row[target_column]))
            if key not in source_to_target:
                raise CommandError(f"Unresolved many-to-many dependency {key}")
            target_ids.append(source_to_target[key])
        getattr(target, field.name).set(target_ids)


def menu_identity(entry):
    return ("slug", entry["slug"]) if entry.get("slug") else ("name", entry["name"])


def prepare_menu_import(menu_entries):
    identities = [menu_identity(entry) for entry in menu_entries]
    duplicates = sorted({identity for identity in identities if identities.count(identity) > 1})
    if duplicates:
        labels = ", ".join(f"{kind}={value!r}" for kind, value in duplicates)
        raise CommandError(f"Duplicate menu identities in artifact: {labels}")

    source_slugs = {entry["slug"] for entry in menu_entries if entry.get("slug")}
    missing_submenus = sorted(
        {
            item["submenu"]
            for entry in menu_entries
            for item in entry.get("items", [])
            if item.get("submenu") and item["submenu"] not in source_slugs
        }
    )
    if missing_submenus:
        raise CommandError(
            f"Menu artifact references unexported submenus: {', '.join(missing_submenus)}"
        )

    targets = {}
    for entry, identity in zip(menu_entries, identities):
        lookup = {identity[0]: identity[1]}
        if identity[0] == "name":
            lookup["slug"] = ""
        matches = list(Menu.objects.filter(**lookup).order_by("pk")[:2])
        if len(matches) > 1:
            raise CommandError(
                f"Menu {identity[0]} {identity[1]!r}: expected at most one target, "
                f"found {len(matches)}"
            )
        targets[identity] = matches[0] if matches else None
    return targets


def import_menus(menu_entries, targets, resolved_dependencies):
    pending_items = []
    for entry in menu_entries:
        identity = menu_identity(entry)
        menu = targets[identity] or Menu(slug=entry["slug"])
        dependency_id = entry.get("bottom_link_page")
        fields = {
            "name": entry["name"],
            "bottom_link_label": entry.get("bottom_link_label", ""),
            "bottom_link_url": entry.get("bottom_link_url", ""),
            "bottom_link_page_id": resolved_dependencies[dependency_id].pk if dependency_id else None,
        }
        if menu.pk is None or any(getattr(menu, field) != value for field, value in fields.items()):
            for field, value in fields.items():
                setattr(menu, field, value)
            menu.save()
        targets[identity] = menu
        pending_items.append((entry, menu))

    submenu_ids = {
        slug: menu.pk for (kind, slug), menu in targets.items() if kind == "slug"
    }
    for entry, menu in pending_items:
        items = [
            {
                "title": item["title"],
                "description": item.get("description", ""),
                "link_url": item.get("link_url", ""),
                "link_page_id": resolved_dependencies[item["link_page"]].pk if item.get("link_page") else None,
                "submenu_id": submenu_ids.get(item.get("submenu")),
                "sort_order": item.get("sort_order"),
            }
            for item in entry.get("items", [])
        ]
        fields = ("title", "description", "link_url", "link_page_id", "submenu_id", "sort_order")
        if list(menu.menu_items.order_by("sort_order", "pk").values(*fields)) != items:
            menu.menu_items.all().delete()
            MenuItem.objects.bulk_create([MenuItem(menu=menu, **item) for item in items])


def settings_targets(entries):
    targets = []
    seen = set()
    for entry in entries:
        label = entry["stable_key"]["model"]
        if label not in CUTOVER_SETTINGS:
            raise CommandError(f"Unsupported cutover setting {label}")
        model = apps.get_model(label)
        scope = entry["site"]
        site = None
        if scope:
            identity = {"hostname": scope["hostname"], "port": scope["port"]}
            site = Site.objects.filter(**identity).first()
            if site is None:
                root = Page.objects.get(url_path=scope["root_url_path"])
                site = Site(**identity, root_page=root)
            elif site.root_page.url_path != scope["root_url_path"]:
                raise CommandError(f"Site root mismatch for {site.hostname}")
        key = (label, scope["hostname"], scope["port"]) if scope else (label,)
        if key in seen:
            raise CommandError(f"Duplicate cutover setting {key}")
        seen.add(key)
        targets.append((entry, model, site))
    return targets


def import_settings(targets, resolved_dependencies, dependencies):
    sites = {}
    changes = []
    for entry, model, site in targets:
        entry["_dependencies"] = dependencies
        remap_references(entry, resolved_dependencies)
        fields = CUTOVER_SETTINGS[model._meta.label_lower]
        scope = {}
        if site is not None:
            key = (site.hostname, site.port)
            if key not in sites:
                if site.pk is None:
                    site.save()
                sites[key] = site
            scope["site"] = sites[key]
        target = model.objects.filter(**scope).first() or model(**scope)
        changed = []
        for field in model._meta.concrete_fields:
            if field.primary_key or field.name == "site" or (fields is not None and field.name not in fields):
                continue
            row = entry["model_rows"][model._meta.db_table]
            if getattr(target, field.attname) != row[field.column]:
                setattr(target, field.attname, row[field.column])
                changed.append(field.name)
        if changed or target.pk is None:
            target.save()
        changes.append({"model": model._meta.label_lower, "site": site.hostname if site else None, "fields": changed})
    return changes


def relation_values(target, entry, source_to_target):
    children = {}
    many = {}
    label = target._meta.label_lower
    if label == "home.homepage":
        return children, many
    for relation in get_all_child_relations(type(target)):
        name = relation.get_accessor_name()
        fields = [field.attname for field in relation.related_model._meta.concrete_fields
                  if not field.primary_key and field != relation.field]
        rows = entry["child_relations"].get(name, {}).get("rows", [])
        columns = {field.attname: field.column for field in relation.related_model._meta.concrete_fields}
        wanted = [{field: row[columns[field]] for field in fields} for row in rows]
        order = ["sort_order", "pk"] if "sort_order" in fields else ["pk"]
        current = list(getattr(target, name).all().order_by(*order).values(*fields))
        if current != wanted:
            children[name] = wanted
    for field in target._meta.many_to_many:
        if field.auto_created or field.name in PRESERVED_MANY_TO_MANY.get(label, set()):
            continue
        column = field.m2m_reverse_name()
        rows = entry["many_to_many"].get(field.name, {}).get("rows", [])
        wanted = {source_to_target[(field.related_model._meta.label_lower, str(row[column]))] for row in rows}
        if field.name == "merged_programs":
            # The source can point to the original production page that this overlay reuses.
            wanted.discard(target.pk)
        current = set(getattr(target, field.name).all().values_list("pk", flat=True))
        if current != wanted:
            many[field.name] = wanted
    return children, many


def file_digest(stream):
    digest = hashlib.sha256()
    size = 0
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
        size += len(chunk)
    return size, digest.hexdigest()


def check_bundle(artifact_path, artifact, assets, *, copy_missing=False):
    artifact_path = artifact_path.resolve()
    bundle = {entry["dependency"]: entry for entry in artifact.get("files", [])}
    missing = []
    for asset in assets:
        dependency = asset["dependency"]
        entry = bundle.get(dependency)
        if entry is None:
            raise CommandError(f"File bundle is missing {dependency}")
        source = (artifact_path.parent / entry["bundle_path"]).resolve()
        if not source.is_relative_to(artifact_path.parent / "files") or not source.is_file():
            raise CommandError(f"Invalid bundled path for {dependency}")
        expected = (entry["size"], entry["sha256"])
        with source.open("rb") as stream:
            if file_digest(stream) != expected:
                raise CommandError(f"Bundle checksum mismatch for {asset['source']}")
        label = artifact["dependencies"][dependency]["stable_key"]["model"]
        storage = apps.get_model(label)._meta.get_field(FILE_MODELS[label]).storage
        name = asset["target"]
        if not storage.exists(name):
            missing.append((source, storage, name, expected))
            asset["storage"] = "missing"
            continue
        with storage.open(name, "rb") as stream:
            if file_digest(stream) != expected:
                raise CommandError(f"Target storage contains different bytes at {name}")
        asset["storage"] = "verified"

    if copy_missing:
        for source, storage, name, expected in missing:
            if not storage.exists(name):
                with source.open("rb") as stream:
                    saved_name = storage.save(name, File(stream))
                if saved_name != name:
                    raise CommandError(f"Storage wrote {saved_name} instead of {name}")
            with storage.open(name, "rb") as stream:
                if file_digest(stream) != expected:
                    raise CommandError(f"Copied file checksum mismatch for {name}")
        for asset in assets:
            asset["storage"] = "verified"
    elif missing:
        raise CommandError(
            f"{len(missing)} required originals are missing from target storage. "
            "Transfer the verified originals or apply with --copy-missing-files."
        )


class Command(BaseCommand):
    help = "Import an allow-listed content overlay (dry-run by default)."

    def add_arguments(self, parser):
        parser.add_argument("--check-files", action="store_true", help="Verify bundled and target originals.")
        parser.add_argument(
            "--copy-missing-files", action="store_true",
            help="Verify originals and copy missing files before applying the database overlay.",
        )
        parser.add_argument("--report", help="Write a JSON report of the overlay.")
        parser.add_argument("--artifact", required=True)
        parser.add_argument("--model", action="append", dest="models", help="Page model to import; repeatable.")
        parser.add_argument(
            "--page-url-path",
            action="append",
            default=[],
            help="Import only this page url_path; repeatable. Menus are unaffected.",
        )
        parser.add_argument(
            "--create-missing-assets",
            action="store_true",
            help="Create missing image/document/media metadata using existing storage paths.",
        )
        parser.add_argument(
            "--create-missing-pages",
            action="store_true",
            help="Create missing BasicPages and move conflicting legacy page types aside.",
        )
        parser.add_argument("--user", help="Username recorded on imported Wagtail revisions.")
        parser.add_argument(
            "--import-menus",
            action="store_true",
            help="Replace exported menus by slug; target-only menus are preserved.",
        )
        parser.add_argument("--apply", action="store_true", help="Publish changes (default: dry-run).")

    def handle(self, *args, **options):
        if options["copy_missing_files"] and not options["apply"]:
            raise CommandError("--copy-missing-files requires --apply")
        artifact_path = Path(options["artifact"]).expanduser().resolve()
        artifact = json.loads(artifact_path.read_text())
        if artifact.get("schema") != SCHEMA:
            raise CommandError(f"Unsupported artifact schema: {artifact.get('schema')!r}")
        expected_hash = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
        cutover = artifact.get("cutover", False)
        use_default_models = not options["models"] and not cutover
        allowed_models = CUTOVER_MODELS if cutover else set(options["models"] or DEFAULT_MODELS)
        if cutover and (options["models"] or options["page_url_path"]):
            raise CommandError("Make page selections when exporting the cutover artifact")
        revision_user = None
        if options["apply"]:
            if not options["user"]:
                raise CommandError("--user is required with --apply")
            users = list(get_user_model().objects.filter(
                username=options["user"],
                is_active=True,
            )[:2])
            if len(users) != 1:
                raise CommandError(
                    f"Expected one active user named {options['user']!r}, found {len(users)}"
                )
            revision_user = users[0]

        selected = []
        skipped = []
        requested_paths = set(options["page_url_path"])
        artifact_paths = {source["url_path"] for source in artifact["pages"]}
        missing_paths = sorted(requested_paths - artifact_paths)
        if missing_paths:
            raise CommandError(
                "--page-url-path is absent from the artifact: " + ", ".join(missing_paths)
            )
        for source in artifact["pages"]:
            if requested_paths and source["url_path"] not in requested_paths:
                continue
            if source["stable_key"]["model"] not in allowed_models:
                if cutover:
                    raise CommandError(f"Page type is outside the cutover scope: {source['url_path']}")
                continue
            if use_default_models and not is_approved_default_page(source):
                continue
            if not cutover and source["stable_key"]["model"] == "research.projectpage" and page_title(source) in SUPERSEDED_PROJECT_TITLES:
                skipped.append(source["title"])
                continue
            selected.append(copy.deepcopy(source))

        site_targets = settings_targets(artifact.get("settings", [])) if cutover else []
        menu_entries = copy.deepcopy(artifact.get("menus", [])) if cutover or options["import_menus"] else []
        if options["import_menus"] and "menus" not in artifact:
            raise CommandError("Artifact does not contain menus")
        menu_targets = prepare_menu_import(menu_entries) if menu_entries else {}

        errors = []
        page_targets = {}
        target_sources = {}
        pending_pages = {}
        for source in selected:
            try:
                target = resolve_page(source, cutover=cutover)
            except MissingPage as exc:
                if options["create_missing_pages"] and (cutover or source["stable_key"]["model"] == "core.basicpage"):
                    identity = (source["stable_key"]["model"], source["url_path"])
                    target = pending_pages.setdefault(
                        identity,
                        PendingPage(apps.get_model(source["stable_key"]["model"]), source, cutover=cutover),
                    )
                else:
                    errors.append(str(exc))
                    continue
            except CommandError as exc:
                errors.append(str(exc))
                continue
            if cutover and not isinstance(target, PendingPage) and target.get_view_restrictions().exists():
                errors.append(f"Target page is access restricted: {target.url_path}")
                continue
            if target.pk in target_sources:
                errors.append(
                    f"source collision: {target_sources[target.pk]!r} and {source['title']!r} both map to target {target.pk}"
                )
                continue
            page_targets[source["source_pk"]] = target
            target_sources[target.pk] = source["title"]

        needed = {
            reference["dependency"]
            for source in selected
            for reference in source["references"]
            if reference["model_path"]
            not in PRESERVED_MANY_TO_MANY.get(source["stable_key"]["model"], set())
        }
        needed.update(
            dependency_id
            for menu in menu_entries
            for dependency_id in [
                menu.get("bottom_link_page"),
                *(item.get("link_page") for item in menu.get("items", [])),
            ]
            if dependency_id
        )
        needed.update(reference["dependency"] for entry, _, _ in site_targets for reference in entry["references"])
        resolved_dependencies = {}
        menu_dependencies = {}
        source_to_target = {}
        for dependency_id in sorted(needed):
            dependency = artifact["dependencies"][dependency_id]
            model_label = dependency["stable_key"]["model"]
            if cutover and model_label == "menus.menu":
                row = dependency["rows"]["menus_menu"]
                identity = menu_identity(row)
                if identity in menu_targets:
                    menu_dependencies[dependency_id] = identity
                    resolved_dependencies[dependency_id] = menu_targets[identity] or SimpleNamespace(
                        pk=-int(dependency["source_pk"])
                    )
                    continue
            try:
                target = resolve_dependency(
                    dependency,
                    options["create_missing_assets"],
                    options["create_missing_pages"],
                    pending_pages,
                    cutover=cutover,
                )
            except CommandError as exc:
                errors.append(str(exc))
                continue
            resolved_dependencies[dependency_id] = target
            source_to_target[(dependency["stable_key"]["model"], str(dependency["source_pk"]))] = target.pk

        for pending in pending_pages.values():
            try:
                pending.validate(pending_pages)
            except CommandError as exc:
                errors.append(str(exc))

        for source_pk, target in page_targets.items():
            source_model = next(source["stable_key"]["model"] for source in selected if source["source_pk"] == source_pk)
            source_to_target[(source_model, str(source_pk))] = target.pk

        if errors:
            raise CommandError("Overlay preflight failed:\n- " + "\n- ".join(errors))

        for source in selected:
            validation_source = copy.deepcopy(source)
            validation_source["_dependencies"] = artifact["dependencies"]
            remap_references(validation_source, resolved_dependencies)

        report = {
            "artifact_sha256": expected_hash,
            "applied": options["apply"],
            "pages": [],
            "menus": [entry["slug"] or entry["name"] for entry in menu_entries],
            "settings": [],
            "assets": [],
        }
        for dependency_id, target in sorted(resolved_dependencies.items()):
            dependency = artifact["dependencies"][dependency_id]
            if dependency["stable_key"]["model"] in FILE_MODELS:
                report["assets"].append({
                    "dependency": dependency_id,
                    "source": dependency["stable_key"]["file"],
                    "target": dependency["stable_key"]["file"] if isinstance(target, PendingAsset) else target.file.name,
                    "create_metadata": isinstance(target, PendingAsset),
                })

        def write_report():
            if options["report"]:
                Path(options["report"]).write_text(json.dumps(report, indent=2, cls=DjangoJSONEncoder) + "\n")

        self.stdout.write(f"artifact sha256: {expected_hash}")
        self.stdout.write(f"selected: {len(selected)}; superseded source pages skipped: {len(skipped)}")
        self.stdout.write(
            f"missing asset metadata to create: "
            f"{sum(isinstance(target, PendingAsset) for target in resolved_dependencies.values())}"
        )
        self.stdout.write(f"missing pages to create: {len(pending_pages)}")
        for pending in sorted(pending_pages.values(), key=lambda page: page.url_path):
            self.stdout.write(
                f"create missing {pending.model._meta.label} {pending.title} ({pending.url_path})"
            )
        if menu_entries:
            self.stdout.write(
                f"menus to import: {len(menu_entries)}; menu items: "
                f"{sum(len(menu.get('items', [])) for menu in menu_entries)}; "
                f"menus to create: {sum(target is None for target in menu_targets.values())}"
            )
        for source in selected:
            target = page_targets[source["source_pk"]]
            report["pages"].append({
                "source": source["url_path"],
                "target": target.url_path,
                "action": "create" if isinstance(target, PendingPage) else "review",
                "target_has_draft": getattr(target, "has_unpublished_changes", False),
            })
            self.stdout.write(
                f"update {source['title']} ({source['url_path']}) -> "
                f"{target.title} ({target.url_path}, pk={target.pk})"
            )
        if not options["apply"]:
            report["settings"] = [
                {"model": model._meta.label_lower, "site": site.hostname if site else None}
                for _, model, site in site_targets
            ]
            write_report()
            if options["check_files"]:
                check_bundle(artifact_path, artifact, report["assets"])
                write_report()
            self.stdout.write(self.style.WARNING("Dry run — pass --apply to publish changes."))
            return

        if options["check_files"] or options["copy_missing_files"]:
            check_bundle(artifact_path, artifact, report["assets"], copy_missing=options["copy_missing_files"])
        with transaction.atomic():
            created_pages = {
                identity: pending.create(pending_pages, revision_user)
                for identity, pending in pending_pages.items()
            }
            for source_pk, target in list(page_targets.items()):
                if isinstance(target, PendingPage):
                    page_targets[source_pk] = created_pages[
                        (target.entry["stable_key"]["model"], target.entry["url_path"])
                    ]
            for dependency_id, target in list(resolved_dependencies.items()):
                if isinstance(target, PendingPage):
                    resolved_dependencies[dependency_id] = created_pages[
                        (target.entry["stable_key"]["model"], target.entry["url_path"])
                    ]
            for dependency_id, target in list(resolved_dependencies.items()):
                if isinstance(target, PendingAsset):
                    resolved_dependencies[dependency_id] = target.create()
            for dependency_id, target in resolved_dependencies.items():
                dependency = artifact["dependencies"][dependency_id]
                source_to_target[(
                    dependency["stable_key"]["model"],
                    str(dependency["source_pk"]),
                )] = target.pk
            for source_pk, target in page_targets.items():
                source_model = next(
                    source["stable_key"]["model"]
                    for source in selected
                    if source["source_pk"] == source_pk
                )
                source_to_target[(source_model, str(source_pk))] = target.pk
            if menu_entries:
                import_menus(menu_entries, menu_targets, resolved_dependencies)
            for dependency_id, identity in menu_dependencies.items():
                resolved_dependencies[dependency_id] = menu_targets[identity]
            published = 0
            for source, page_report in zip(selected, report["pages"]):
                source = copy.deepcopy(source)
                source["_dependencies"] = artifact["dependencies"]
                remap_references(source, resolved_dependencies)
                target = page_targets[source["source_pk"]]
                if cutover:
                    # Creating child pages can change the parent counters since preflight.
                    target.refresh_from_db()
                    fields = assign_page_fields(target, source, cutover=True)
                    children, many = relation_values(target, source, source_to_target)
                    page_report["fields"] = fields + sorted(children) + sorted(many)
                    if not fields and not children and not many and target.live:
                        page_report["action"] = "unchanged"
                        continue
                    draft = None
                    if target.current_workflow_state or target.revisions.filter(approved_go_live_at__isnull=False).exists():
                        raise CommandError(f"Resolve scheduled publishing or moderation at {target.url_path}")
                    if target.has_unpublished_changes and page_report["action"] != "create":
                        latest = target.get_latest_revision()
                        if latest is not None and latest.pk != target.live_revision_id:
                            draft = latest
                    for name, rows in children.items():
                        manager = getattr(target, name)
                        manager.set([manager.model(**row) for row in rows])
                    for name, pks in many.items():
                        getattr(target, name).set(pks)
                else:
                    assign_page_fields(target, source)
                    replace_child_relations(target, source)
                    replace_many_to_many(target, source, source_to_target)
                target.save_revision(user=revision_user, log_action=True).publish()
                if cutover and draft:
                    restored = draft.as_object().save_revision(
                        user=draft.user or revision_user, log_action=True, clean=False,
                    )
                    page_report["preserved_draft"] = {"original": draft.pk, "latest": restored.pk}
                published += 1
                if page_report["action"] == "review":
                    page_report["action"] = "update"
            report["settings"] = import_settings(site_targets, resolved_dependencies, artifact["dependencies"])
            if cutover:
                for source, page_report in zip(selected, report["pages"]):
                    path = source["url_path"]
                    if path not in REUSED_PROJECT_PATHS or path == page_report["target"]:
                        continue
                    target = page_targets[source["source_pk"]]
                    old_path = Redirect.normalise_path(path.removeprefix("/home"))
                    redirect, _ = Redirect.objects.get_or_create(
                        old_path=old_path, site=None, defaults={"redirect_page": target},
                    )
                    if redirect.redirect_page_id != target.pk:
                        raise CommandError(f"Existing redirect conflicts with the reused project at {old_path}")

        write_report()
        self.stdout.write(self.style.SUCCESS(f"Published {published} page overlays."))
        if menu_entries:
            self.stdout.write(self.style.SUCCESS(f"Imported {len(menu_entries)} menus."))
