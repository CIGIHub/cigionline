from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0074_basicpage_related_file_images'),
        ('core', '0134_text_card_grid_intro_position'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.DeleteModel(name='HumanAnalysisStandardPage'),
            ],
        ),
    ]
