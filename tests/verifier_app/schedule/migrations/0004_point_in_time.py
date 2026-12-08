from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("schedule", "0003_fleet_audit")]

    operations = [
        migrations.CreateModel(
            name="RunReviewTimeline",
            fields=[
                ("id", models.BigAutoField(primary_key=True)),
                ("service_date", models.DateField()),
                ("minute_epoch", models.BigIntegerField()),
                ("observed_trip_code", models.CharField(max_length=64)),
                ("status", models.CharField(max_length=16)),
                ("published_trip_id", models.CharField(
                    max_length=64, null=True, blank=True)),
            ],
            options={
                "db_table": "run_review_timeline",
                "unique_together": {
                    ("service_date", "minute_epoch", "observed_trip_code")
                },
            },
        ),
        migrations.CreateModel(
            name="FleetRosterTimeline",
            fields=[
                ("id", models.BigAutoField(primary_key=True)),
                ("service_date", models.DateField()),
                ("minute_epoch", models.BigIntegerField()),
                ("block_id", models.CharField(max_length=64)),
                ("vehicles", models.TextField()),
                ("vacancy_possible", models.BooleanField()),
            ],
            options={
                "db_table": "fleet_roster_timeline",
                "unique_together": {
                    ("service_date", "minute_epoch", "block_id")
                },
            },
        ),
    ]
