from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("aidev_bkplugin", "0002_event_delivery")]

    operations = [
        migrations.CreateModel(
            name="OutputStreamEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("trace_id", models.CharField(max_length=64)),
                ("sequence", models.PositiveIntegerField()),
                ("payload", models.JSONField()),
                ("expires_at", models.DateTimeField(db_index=True)),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("trace_id", "sequence"), name="unique_output_stream_event"),
                ],
            },
        ),
    ]
