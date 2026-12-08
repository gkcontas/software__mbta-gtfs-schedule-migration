from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("schedule", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="RunReview",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False,
                                          verbose_name="ID")),
                ("service_date", models.DateField()),
                ("observed_trip_code", models.CharField(max_length=64)),
                ("status", models.CharField(max_length=16)),
                ("published_trip_id", models.CharField(
                    max_length=64, null=True, blank=True)),
            ],
            options={
                "db_table": "run_review",
                "unique_together": {("service_date", "observed_trip_code")},
            },
        ),
    ]
