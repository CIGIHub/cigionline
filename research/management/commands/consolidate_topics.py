from urllib.parse import urlparse

from django.core.management.base import BaseCommand, CommandError
from django.utils.text import slugify
from wagtail.contrib.redirects.models import Redirect
from wagtail.models import Page

from core.models import ContentPage
from people.models import PersonPage
from research.models import TopicPage

# Retained for reference only: these mappings do not match the production
# topic-update instructions.

RENAMES = [
    ('Artificial Intelligence', 'AI'),
    ('Intellectual Property', 'IP'),
    ('Quantum Technology', 'Quantum'),
    ('Transformative Technologies', 'Emerging Technologies'),
]

# (loser, survivor) — survivor titles are post-rename, so renames run first.
MERGES = [
    ('Competition', 'Digital Economy'),
    ('Digital Rights', 'Human Rights'),
    ('Foreign Interference', 'Democracy'),
    ('Freedom of Thought', 'Human Rights'),
    ('G20/G7', 'Multilateral Institutions'),
    ('Gender', 'Human Rights'),
    ('Global Cooperation', 'Multilateral Institutions'),
    ('Space Governance', 'Emerging Technologies'),
    ('Surveillance', 'Privacy'),
]

PROGRAM_TOPIC_BACKFILL = (
    'Next-Generation Economies: Middle Powers in a Changing World',
    'India, China and Africa',
)


class Command(BaseCommand):
    help = 'Disabled: these topic mappings do not match the production instructions.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Execute changes (default: dry-run, no writes).')

    def handle(self, *args, **options):
        raise CommandError(
            'consolidate_topics is disabled: its mappings do not match the '
            'production topic-update instructions. Do not use it to update topics.'
        )

    def add_redirect(self, old_path, target_page):
        if not old_path:
            self.stderr.write(f'  no URL for redirect to {target_page.title} — skipped')
            return
        # page.url is absolute in multi-site setups; redirects store paths
        old_path = Redirect.normalise_path(urlparse(old_path).path)
        Redirect.objects.update_or_create(
            old_path=old_path,
            site=None,
            defaults={'redirect_page': target_page, 'is_permanent': True},
        )

    def do_renames(self):
        for old_title, new_title in RENAMES:
            topic = TopicPage.objects.filter(title=old_title).first()
            if topic is None:
                done = TopicPage.objects.filter(title=new_title).exists()
                self.stdout.write(f"rename: {old_title} -> {new_title}: skip ({'already renamed' if done else 'NOT FOUND'})")
                continue

            new_slug = slugify(new_title)
            if TopicPage.objects.exclude(pk=topic.pk).filter(slug=new_slug).exists():
                self.stderr.write(f'rename: {old_title}: slug "{new_slug}" already taken — skipped, resolve manually')
                continue

            old_path = topic.url
            self.stdout.write(f'rename: {old_title} ({topic.slug}) -> {new_title} ({new_slug}); redirect {old_path}')
            if self.apply:
                topic.title = new_title
                topic.draft_title = new_title
                topic.slug = new_slug
                topic.save()
                self.add_redirect(old_path, topic)

    def remap(self, queryset, loser, survivor):
        count = 0
        for page in queryset:
            if survivor not in page.topics.all():
                page.topics.add(survivor)
            page.topics.remove(loser)
            page.save()
            count += 1
        return count

    def do_merges(self):
        for loser_title, survivor_title in MERGES:
            loser = TopicPage.objects.filter(title=loser_title).first()
            if loser is None:
                self.stdout.write(f'merge: {loser_title}: skip (not found / already merged)')
                continue
            survivor = TopicPage.objects.filter(title=survivor_title).first()
            if survivor is None:
                # survivor titles are post-rename; in dry-run the renames
                # haven't happened, so fall back to the pre-rename title
                pre_rename = {new: old for old, new in RENAMES}.get(survivor_title)
                if pre_rename:
                    survivor = TopicPage.objects.filter(title=pre_rename).first()
            if survivor is None:
                self.stderr.write(f'merge: {loser_title} -> {survivor_title}: SURVIVOR MISSING — skipped')
                continue

            content = ContentPage.objects.filter(topics=loser)
            people = PersonPage.objects.filter(topics=loser)
            self.stdout.write(
                f'merge: {loser_title} -> {survivor_title}: {content.count()} content pages, '
                f'{people.count()} people; archive + redirect {loser.url}'
            )
            if self.apply:
                old_path = loser.url
                self.remap(content, loser, survivor)
                self.remap(people, loser, survivor)
                self.add_redirect(old_path, survivor)
                loser.archive = 1
                loser.save()
                loser.unpublish()

    def backfill_program_topic(self):
        program_title, topic_title = PROGRAM_TOPIC_BACKFILL
        program_pk = (
            Page.objects.filter(
                title=program_title,
                content_type__app_label='research',
                content_type__model='projectpage',
            )
            .values_list('pk', flat=True)
            .first()
        )
        topic = TopicPage.objects.filter(title=topic_title).first()
        if not program_pk or not topic:
            self.stderr.write(
                f'program topic: skip ({program_title if not program_pk else topic_title} NOT FOUND)'
            )
            return

        pages = ContentPage.objects.filter(projects__pk=program_pk).exclude(topics=topic)
        self.stdout.write(
            f'program topic: {program_title} -> {topic_title}: {pages.count()} content pages'
        )
        if self.apply:
            for page in pages:
                page.topics.add(topic)
                page.save()
