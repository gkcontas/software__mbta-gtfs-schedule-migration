from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0002_run_review"),
    ]

    operations = [
        migrations.CreateModel(
            name="BlockFleetRoster",
            fields=[
                ("id", models.BigAutoField(primary_key=True)),
                ("service_date", models.DateField()),
                ("block_id", models.CharField(max_length=64)),
                ("vehicles", models.TextField()),
                ("vacancy_possible", models.BooleanField()),
            ],
            options={
                "db_table": "block_fleet_roster",
                "unique_together": {("service_date", "block_id")},
            },
        ),
        migrations.CreateModel(
            name="FleetRosterException",
            fields=[
                ("id", models.BigAutoField(primary_key=True)),
                ("service_date", models.DateField()),
                ("block_id", models.CharField(max_length=64)),
                ("withdrawn_observed_code", models.CharField(max_length=64)),
                ("alternative_vehicles", models.TextField()),
                ("vacancy_possible", models.BooleanField()),
            ],
            options={
                "db_table": "fleet_roster_exception",
                "unique_together": {
                    ("service_date", "block_id", "withdrawn_observed_code")
                },
            },
        ),
    ]
