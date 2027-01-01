from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0071_alter_basicpage_body'),
        ('core', '0072_alter_basicpage_body'),
    ]

    # Keep legacy HAS in state until production 0073 has altered its body.
    # The state-only removal now runs in 0135 after both lineages.
    operations = []
