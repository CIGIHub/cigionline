import json
import re
from collections import Counter, defaultdict
from itertools import batched
from pathlib import Path
from time import sleep

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connections, models, transaction
from django.db.models.functions import Cast
from modelcluster.models import get_all_child_relations
from wagtail.contrib.settings.registry import registry
from wagtail.fields import StreamField
from wagtail.models import Page, Revision, WorkflowState
from wagtail.models.pages import get_page_models
from wagtail.snippets.models import get_snippet_models

from menus.models import Menu

OLD_DOMAIN = 'cigionline.org'
NEW_DOMAIN = 'cigiglobal.org'
EMAIL_PATTERN = re.compile(
    r"(?P<mailbox>[\w.!#$%'*+/^_`{|}~-]+)(?P<at>@|%40|&#0*64;|&#x0*40;|&commat;)"
    r"cigionline\.org(?![\w-]|\.[\w-])",
    re.IGNORECASE,
)
EXCLUDED_MODELS = {'events.invite', 'uploads.documentupload', 'wagtailcore.comment'}
LOCK_ERRORS = {'55P03', '57014', '40P01'}


def content_fields(model):
    return [
        field for field in model._meta.concrete_fields
        if field.editable and not isinstance(field, models.SlugField)
        and isinstance(field, (models.CharField, models.TextField, models.JSONField, StreamField))
    ]


def child_relations(model):
    return [
        relation for relation in get_all_child_relations(model)
        if relation.related_model._meta.label_lower not in EXCLUDED_MODELS
    ]


def string_values(value, path):
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from string_values(child, f'{path}.{key}')
    elif isinstance(value, list):
        for index, child in enumerate(value):
            if isinstance(child, dict) and {'type', 'value'} <= child.keys():
                yield from string_values(child['value'], f"{path}[{index}].{child['type']}")
            else:
                yield from string_values(child, f'{path}[{index}]')


def decode_value(field, value):
    if isinstance(field, (models.JSONField, StreamField)) and isinstance(value, str):
        try:
            return json.loads(value), True
        except json.JSONDecodeError:
            pass
    return value, False


def content_values(model, data, prefix=''):
    for field in content_fields(model):
        value, _ = decode_value(field, data.get(field.name))
        yield from string_values(value, f'{prefix}{field.name}')

    for relation in child_relations(model):
        name = relation.get_accessor_name()
        children = data.get(name)
        if isinstance(children, list):
            for index, child in enumerate(children):
                if isinstance(child, dict):
                    yield from content_values(relation.related_model, child, f'{prefix}{name}[{index}].')


def field_matches(values, record):
    for path, value in values:
        for match in EMAIL_PATTERN.finditer(value):
            domain_start = match.end('at') - match.start()
            yield {
                **record,
                'field': path,
                'old': match[0],
                'new': match[0][:domain_start] + NEW_DOMAIN,
            }


def replace_addresses(value):
    if isinstance(value, str):
        return EMAIL_PATTERN.sub(lambda match: match['mailbox'] + match['at'] + NEW_DOMAIN, value)
    if isinstance(value, list):
        return [replace_addresses(child) for child in value]
    if isinstance(value, dict):
        if {'type', 'value'} <= value.keys():
            return {**value, 'value': replace_addresses(value['value'])}
        return {key: replace_addresses(child) for key, child in value.items()}
    return value


def changed_fields(model, data, *, serialized):
    updates = {}
    for field in content_fields(model):
        value, decoded = decode_value(field, data.get(field.name))
        updated = replace_addresses(value)
        if updated != value:
            updates[field.name] = json.dumps(updated, ensure_ascii=False) if decoded and serialized else updated
    return updates


def update_revision_content(model, data):
    updates = changed_fields(model, data, serialized=True)
    for relation in child_relations(model):
        name = relation.get_accessor_name()
        if isinstance(children := data.get(name), list):
            updates[name] = [
                update_revision_content(relation.related_model, child) if isinstance(child, dict) else child
                for child in children
            ]
    return {**data, **updates}


def stored_matches(model, database, page_prefix=None, *, published_only=False):
    queryset = model._base_manager.using(database).order_by('pk')
    if issubclass(model, Page):
        page_prefix = ''
        if model is not Page:
            queryset = queryset.filter(
                content_type__app_label=model._meta.app_label,
                content_type__model=model._meta.model_name,
            )
    if published_only:
        queryset = queryset.filter(**{f'{page_prefix}live': True})

    fields = [field for field in content_fields(model) if model is Page or field.model is not Page]
    if fields:
        aliases = {
            f'audit_field_{index}': Cast(field.name, output_field=models.TextField())
            for index, field in enumerate(fields)
        }
        candidates = models.Q()
        for alias in aliases:
            candidates |= models.Q(**{f'{alias}__icontains': OLD_DOMAIN})
        page_columns = [] if page_prefix is None else [
            f'{page_prefix}pk', f'{page_prefix}url_path', f'{page_prefix}live',
        ]
        rows = queryset.annotate(**aliases).filter(candidates).values('pk', *page_columns, *aliases)
        for row in rows.iterator(chunk_size=500):
            record = {'model': model._meta.label_lower, 'id': row['pk'], 'state': 'record'}
            if page_columns:
                page_id, url_path, live = (row[column] for column in page_columns)
                record.update(
                    page_id=page_id, url_path=url_path, state='live' if live else 'unpublished',
                    page_relation=page_prefix,
                )
            data = {field.name: row[alias] for field, alias in zip(fields, aliases)}
            yield from field_matches(content_values(model, data), record)

    if model is not Page:
        for relation in child_relations(model):
            parent = None if page_prefix is None else f'{relation.field.name}__{page_prefix}'
            yield from stored_matches(relation.related_model, database, parent, published_only=published_only)


def active_reviews(database):
    return WorkflowState.objects.using(database).filter(
        status__in=(WorkflowState.STATUS_IN_PROGRESS, WorkflowState.STATUS_NEEDS_CHANGES),
    )


def revision_matches(database, *, include_live=False):
    pages = Page.objects.using(database)
    drafts = pages.filter(
        models.Q(live=False) | models.Q(has_unpublished_changes=True),
        latest_revision__isnull=False,
    ).exclude(latest_revision_id=models.F('live_revision_id'))
    revisions = (
        Revision.objects.using(database)
        .filter(base_content_type__app_label='wagtailcore', base_content_type__model='page')
    )
    review_ids = set(active_reviews(database).values_list('current_task_state__revision_id', flat=True))
    revision_ids = set(drafts.values_list('latest_revision_id', flat=True)) | review_ids
    revision_ids.update(revisions.filter(approved_go_live_at__isnull=False).values_list('pk', flat=True))
    if include_live:
        revision_ids.update(pages.live().values_list('live_revision_id', flat=True))
    revision_ids.discard(None)

    # Filter by active IDs before reading JSON so archived revision history stays off the read path.
    for ids in batched(sorted(revision_ids), 500):
        batch = list(
            revisions.filter(pk__in=ids, content__icontains=OLD_DOMAIN).select_related('content_type').order_by('pk')
        )
        if not batch:
            continue
        page_data = pages.only('pk', 'url_path', 'live', 'live_revision_id').in_bulk(
            [int(revision.object_id) for revision in batch]
        )
        for revision in batch:
            page = page_data.get(int(revision.object_id))
            if page is None:
                continue
            model = revision.content_type.model_class() or Page
            if revision.approved_go_live_at:
                state = 'scheduled'
            elif revision.pk in review_ids:
                state = 'in moderation'
            elif page.live and revision.pk == page.live_revision_id:
                state = 'live revision'
            else:
                state = 'draft'
            yield from field_matches(
                content_values(model, revision.content),
                {
                    'model': model._meta.label_lower,
                    'id': page.pk,
                    'page_id': page.pk,
                    'url_path': page.url_path,
                    'revision_id': revision.pk,
                    'state': state,
                },
            )


def update_live_record(database, page, model_label, record_id, page_relation, field_names):
    model = apps.get_model(model_label)
    queryset = model._base_manager.using(database).filter(pk=record_id).filter(**{f'{page_relation}pk': page.pk})
    # Reading the raw JSON keeps legacy blocks and chooser data intact.
    aliases = {
        f'email_cutover_{index}': Cast(name, output_field=models.TextField())
        for index, name in enumerate(field_names)
    }
    values = queryset.select_for_update(nowait=True, of=('self',)).annotate(**aliases).values_list(*aliases).first()
    if values is None:
        return 0
    updates = changed_fields(model, dict(zip(field_names, values)), serialized=False)
    return queryset.update(**updates) if updates else 0


def update_page(database, page_id, matches):
    live_records = defaultdict(set)
    revision_ids = set()
    for match in matches:
        if 'revision_id' in match:
            revision_ids.add(match['revision_id'])
        else:
            field = re.split(r'[.\[]', match['field'], maxsplit=1)[0]
            live_records[match['model'], match['id'], match['page_relation']].add(field)

    with transaction.atomic(using=database):
        with connections[database].cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '1s'")
            cursor.execute("SET LOCAL statement_timeout = '10s'")
        pages = Page.objects.using(database)
        page = pages.select_for_update(nowait=True).filter(pk=page_id).first()
        if page is None:
            return 0, 0

        live_count = 0
        if page.live:
            live_count = sum(
                update_live_record(database, page, model, pk, relation, sorted(fields))
                for (model, pk, relation), fields in live_records.items()
            )

        revision_count = 0
        if revision_ids:
            review_ids = active_reviews(database).values('current_task_state__revision_id')
            active = models.Q(approved_go_live_at__isnull=False) | models.Q(pk__in=review_ids)
            if page.live:
                active |= models.Q(pk=page.live_revision_id)
            if not page.live or page.has_unpublished_changes:
                active |= models.Q(pk=page.latest_revision_id)
            revisions = (
                Revision.objects.using(database).filter(pk__in=revision_ids, object_id=str(page.pk)).filter(active)
                .select_related('content_type').select_for_update(nowait=True, of=('self',)).order_by('pk')
            )
            for revision in revisions:
                model = revision.content_type.model_class() or Page
                updated = update_revision_content(model, revision.content)
                if updated != revision.content:
                    # Keep the revision ID so scheduled publication and workflow tasks keep their target.
                    Revision.objects.using(database).filter(pk=revision.pk).update(content=updated)
                    revision_count += 1

        if live_count or revision_count:
            draft_title = replace_addresses(page.draft_title)
            if draft_title != page.draft_title:
                pages.filter(pk=page.pk).update(draft_title=draft_title)
        return live_count, revision_count


class Command(BaseCommand):
    help = 'Audit old CIGI email addresses and optionally update live pages and active page revisions.'

    def add_arguments(self, parser):
        parser.add_argument('--database', default='default', choices=tuple(connections))
        parser.add_argument('--report', type=Path, help='Write the match details to a new JSON file.')
        parser.add_argument(
            '--published-pages-only', action='store_true', help='Limit the inventory to live page content.',
        )
        parser.add_argument('--page-content', action='store_true', help='Preview the exact scope of --apply.')
        parser.add_argument('--apply', action='store_true', help='Update live pages and active page revisions.')
        parser.add_argument('--batch-size', type=int, default=25, help='Number of pages between pauses (default 25).')
        parser.add_argument('--batch-pause', type=float, default=0.25, help='Seconds to pause between batches.')

    def handle(self, *args, **options):
        database = options['database']
        apply = options['apply']
        page_content = options['page_content'] or apply
        published_only = options['published_pages_only']
        if page_content and published_only:
            raise CommandError('Choose either --published-pages-only or --page-content/--apply.')
        if options['batch_size'] < 1 or not 0 <= options['batch_pause'] < float('inf'):
            raise CommandError('Use a positive batch size and a finite, nonnegative batch pause.')
        if apply and connections[database].vendor != 'postgresql':
            raise CommandError('Apply requires PostgreSQL for bounded lock waits.')

        mode = 'apply' if apply else 'dry run'
        self.stdout.write(f'Database: {connections[database].settings_dict["NAME"]} ({mode})')
        models_to_scan = set(get_page_models()) | {Page}
        if not (published_only or page_content):
            models_to_scan.update(get_snippet_models(), registry, (Menu,))
        matches = []
        for model in sorted(models_to_scan, key=lambda model: model._meta.label_lower):
            if model._meta.label_lower not in EXCLUDED_MODELS:
                matches.extend(stored_matches(model, database, published_only=published_only or page_content))
        if not published_only:
            matches.extend(revision_matches(database, include_live=page_content))

        if report := options['report']:
            with report.open('x', encoding='utf-8') as output:
                json.dump(matches, output, indent=2, ensure_ascii=False)
                output.write('\n')
            self.stdout.write(f'Report: {report}')

        counts = Counter((match['state'], match['model']) for match in matches)
        for (state, model), count in sorted(counts.items()):
            self.stdout.write(f'{state:14} {model:40} {count:5}')
        page_ids = {match['page_id'] for match in matches if 'page_id' in match}
        other_records = {(match['model'], match['id']) for match in matches if 'page_id' not in match}
        addresses = {
            EMAIL_PATTERN.fullmatch(match['old']).group('mailbox').casefold() for match in matches
        }
        self.stdout.write(
            f'{len(matches)} occurrences across {len(page_ids)} pages and {len(other_records)} other records '
            f'({len(addresses)} distinct addresses).'
        )
        if apply:
            self.apply_matches(database, matches, options['batch_size'], options['batch_pause'])

    def apply_matches(self, database, matches, batch_size, batch_pause):
        by_page = defaultdict(list)
        for match in matches:
            by_page[match['page_id']].append(match)

        failed = []
        page_count = record_count = revision_count = 0
        for index, page_id in enumerate(sorted(by_page), start=1):
            try:
                records, revisions = update_page(database, page_id, by_page[page_id])
            except DatabaseError as error:
                if getattr(error.__cause__, 'pgcode', None) not in LOCK_ERRORS:
                    raise
                failed.append(page_id)
                self.stderr.write(f'Page {page_id}: database busy. Retry this run.')
            else:
                page_count += bool(records or revisions)
                record_count += records
                revision_count += revisions
            if index % batch_size == 0:
                self.stdout.write(f'Processed {index}/{len(by_page)} pages.')
                if index < len(by_page):
                    sleep(batch_pause)

        self.stdout.write(f'Updated {record_count} live records and {revision_count} active revisions on {page_count} pages.')
        if failed:
            raise CommandError(f'Retry required for {len(failed)} page updates. Rerun --apply for remaining matches.')
