from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("nabsurprised", "0002_alter_config_id")]

    operations = [
        migrations.AddField(
            model_name="config",
            name="bilingual",
            field=models.BooleanField(default=False),
        ),
    ]
