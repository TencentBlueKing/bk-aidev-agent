from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("aidev_bkplugin", "0003_output_stream_event")]

    operations = [
        migrations.CreateModel(
            name="PluginChatExecution",
            fields=[
                ("trace_id", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("status", models.CharField(max_length=16)),
                ("error", models.TextField(default="")),
                ("updated_at", models.DateTimeField(auto_now=True, db_index=True)),
            ],
        ),
    ]
