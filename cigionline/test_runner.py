from django.conf import settings
from django.db import connection
from django.test.runner import DiscoverRunner


class FastTestRunner(DiscoverRunner):
    """Set up the database prerequisites normally created by migrations."""

    def setup_databases(self, **kwargs):
        old_config = super().setup_databases(**kwargs)
        if not any(test_connection.alias == connection.alias for test_connection, _, _ in old_config):
            return old_config

        from home.models import HomePage
        from wagtail.coreutils import get_supported_content_language_variant
        from wagtail.models import Collection, Locale, Page, Site

        if connection.vendor == 'postgresql':
            with connection.cursor() as cursor:
                cursor.execute('CREATE EXTENSION IF NOT EXISTS unaccent')

        Locale.objects.get_or_create(
            language_code=get_supported_content_language_variant(settings.LANGUAGE_CODE),
        )
        if Collection.get_first_root_node() is None:
            Collection.add_root(name='Root')

        homepage = HomePage.objects.first()
        if homepage is None:
            root = Page.get_first_root_node() or Page.add_root(
                instance=Page(title='Root', slug='root'),
            )
            homepage = root.add_child(
                instance=HomePage(title='Home', slug='home'),
            )

        if not Site.objects.filter(is_default_site=True).update(root_page=homepage):
            Site.objects.create(
                hostname='localhost', root_page=homepage, is_default_site=True,
            )

        return old_config
