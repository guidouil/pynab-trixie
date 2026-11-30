from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("nab8balld", "0002_alter_config_id"),
    ]

    operations = [
        migrations.AddField(
            model_name="config",
            name="bilingual",
            field=models.BooleanField(default=False),
        ),
    ]
