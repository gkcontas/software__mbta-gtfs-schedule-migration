from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="LegacyCalendar",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False,
                                          verbose_name="ID")),
                ("service_id", models.CharField(max_length=128)),
                ("monday", models.CharField(max_length=4)),
                ("tuesday", models.CharField(max_length=4)),
                ("wednesday", models.CharField(max_length=4)),
                ("thursday", models.CharField(max_length=4)),
                ("friday", models.CharField(max_length=4)),
                ("saturday", models.CharField(max_length=4)),
                ("sunday", models.CharField(max_length=4)),
                ("start_date", models.CharField(max_length=16)),
                ("end_date", models.CharField(max_length=16)),
            ],
            options={"db_table": "legacy_calendar"},
        ),
        migrations.CreateModel(
            name="LegacyCalendarDate",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False,
                                          verbose_name="ID")),
                ("service_id", models.CharField(max_length=128)),
                ("date", models.CharField(max_length=16)),
                ("exception_type", models.CharField(max_length=4)),
                ("holiday_name", models.CharField(
                    blank=True, default="", max_length=64)),
            ],
            options={"db_table": "legacy_calendar_date"},
        ),
        migrations.CreateModel(
            name="LegacyScheduleRow",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False,
                                          verbose_name="ID")),
                ("route_id", models.CharField(max_length=64)),
                ("route_long_name", models.CharField(max_length=255)),
                ("service_id", models.CharField(max_length=128)),
                ("trip_id", models.CharField(max_length=64)),
                ("trip_headsign", models.CharField(max_length=255)),
                ("direction_id", models.CharField(max_length=4)),
                ("stop_id", models.CharField(max_length=64)),
                ("stop_name", models.CharField(max_length=255)),
                ("arrival_time", models.CharField(max_length=16)),
                ("departure_time", models.CharField(max_length=16)),
                ("stop_sequence", models.IntegerField()),
            ],
            options={"db_table": "legacy_schedule"},
        ),
        migrations.CreateModel(
            name="LegacyLampEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False,
                                          verbose_name="ID")),
                ("service_date", models.CharField(max_length=16)),
                ("trip_id", models.CharField(max_length=64)),
                ("stop_id", models.CharField(max_length=64)),
                ("vehicle_id", models.CharField(
                    blank=True, default="", max_length=64)),
                ("move_timestamp", models.IntegerField(blank=True, null=True)),
                ("stop_timestamp", models.IntegerField(blank=True, null=True)),
                ("scheduled_departure_time", models.IntegerField(
                    blank=True, null=True)),
            ],
            options={
                "db_table": "legacy_lamp_event",
                "unique_together": {("service_date", "trip_id", "stop_id")},
            },
        ),

        migrations.CreateModel(
            name="Route",
            fields=[
                ("route_id", models.CharField(
                    max_length=64, primary_key=True, serialize=False)),
                ("route_long_name", models.CharField(max_length=255)),
            ],
            options={"db_table": "schedule_route"},
        ),
        migrations.CreateModel(
            name="Stop",
            fields=[
                ("stop_id", models.CharField(
                    max_length=64, primary_key=True, serialize=False)),
                ("stop_name", models.CharField(max_length=255)),
            ],
            options={"db_table": "schedule_stop"},
        ),
        migrations.CreateModel(
            name="Calendar",
            fields=[
                ("service_id", models.CharField(
                    max_length=128, primary_key=True, serialize=False)),
                ("monday", models.BooleanField()),
                ("tuesday", models.BooleanField()),
                ("wednesday", models.BooleanField()),
                ("thursday", models.BooleanField()),
                ("friday", models.BooleanField()),
                ("saturday", models.BooleanField()),
                ("sunday", models.BooleanField()),
                ("start_date", models.DateField()),
                ("end_date", models.DateField()),
            ],
            options={"db_table": "schedule_calendar"},
        ),
        migrations.CreateModel(
            name="CalendarDate",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False,
                                          verbose_name="ID")),
                ("service_id", models.CharField(max_length=128)),
                ("date", models.DateField()),
                ("exception_type", models.IntegerField()),
                ("holiday_name", models.CharField(
                    blank=True, default="", max_length=64)),
            ],
            options={"db_table": "schedule_calendar_date"},
        ),
        migrations.AddIndex(
            model_name="calendardate",
            index=models.Index(fields=["service_id", "date"],
                               name="schedule_cal_svc_date_idx"),
        ),
        migrations.CreateModel(
            name="Trip",
            fields=[
                ("trip_id", models.CharField(
                    max_length=64, primary_key=True, serialize=False)),
                ("service_id", models.CharField(max_length=128)),
                ("trip_headsign", models.CharField(max_length=255)),
                ("direction_id", models.CharField(max_length=4)),
                ("route", models.ForeignKey(
                    db_column="route_id",
                    on_delete=django.db.models.deletion.CASCADE,
                    to="schedule.route")),
            ],
            options={"db_table": "schedule_trip"},
        ),
        migrations.CreateModel(
            name="StopTime",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False,
                                          verbose_name="ID")),
                ("arrival_time", models.CharField(max_length=16)),
                ("departure_time", models.CharField(max_length=16)),
                ("stop_sequence", models.IntegerField()),
                ("stop", models.ForeignKey(
                    db_column="stop_id",
                    on_delete=django.db.models.deletion.CASCADE,
                    to="schedule.stop")),
                ("trip", models.ForeignKey(
                    db_column="trip_id",
                    on_delete=django.db.models.deletion.CASCADE,
                    to="schedule.trip")),
            ],
            options={
                "db_table": "schedule_stop_time",
                "unique_together": {("trip", "stop_sequence")},
            },
        ),

        migrations.CreateModel(
            name="Vehicle",
            fields=[
                ("vehicle_id", models.CharField(
                    max_length=64, primary_key=True, serialize=False)),
            ],
            options={"db_table": "schedule_vehicle"},
        ),
        migrations.CreateModel(
            name="ArchiveRow",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False,
                                          verbose_name="ID")),
                ("service_date", models.DateField()),
                ("trip_id", models.CharField(max_length=64)),
                ("stop_id", models.CharField(max_length=64)),
                ("move_timestamp", models.IntegerField(blank=True, null=True)),
                ("stop_timestamp", models.IntegerField(blank=True, null=True)),
                ("scheduled_departure_time", models.IntegerField(
                    blank=True, null=True)),
                ("stop_time", models.ForeignKey(
                    blank=True, null=True,
                    db_column="stop_time_id",
                    on_delete=django.db.models.deletion.SET_NULL,
                    to="schedule.stoptime")),
                ("vehicle", models.ForeignKey(
                    db_column="vehicle_id",
                    on_delete=django.db.models.deletion.CASCADE,
                    to="schedule.vehicle")),
            ],
            options={
                "db_table": "schedule_archive_row",
                "unique_together": {("service_date", "trip_id", "stop_id")},
            },
        ),

        migrations.CreateModel(
            name="ArchiveDepartureCacheV2",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False,
                                          verbose_name="ID")),
                ("stop_id", models.CharField(max_length=64)),
                ("service_date", models.DateField()),
                ("departure_time", models.CharField(max_length=16)),
                ("trip_id", models.CharField(max_length=64)),
                ("trip_headsign", models.CharField(max_length=255)),
                ("service_id", models.CharField(max_length=128)),
            ],
            options={
                "db_table": "archive_departure_cache_v2",
                "unique_together": {
                    ("stop_id", "service_date", "trip_id", "departure_time")},
            },
        ),
        migrations.CreateModel(
            name="ArchiveCivilCacheV2",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False,
                                          verbose_name="ID")),
                ("stop_id", models.CharField(max_length=64)),
                ("civil_date", models.DateField()),
                ("departure_time", models.CharField(max_length=16)),
                ("trip_id", models.CharField(max_length=64)),
                ("trip_headsign", models.CharField(max_length=255)),
                ("service_id", models.CharField(max_length=128)),
                ("service_date", models.DateField()),
            ],
            options={
                "db_table": "archive_civil_cache_v2",
                "unique_together": {
                    ("stop_id", "civil_date", "trip_id", "departure_time")},
            },
        ),

        migrations.CreateModel(
            name="ArchiveSummaryCache",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False,
                                          verbose_name="ID")),
                ("stop_id", models.CharField(max_length=64)),
                ("basis", models.CharField(max_length=16)),
                ("query_date", models.DateField()),
                ("raw_total", models.IntegerField()),
                ("matched", models.IntegerField()),
                ("unmatched", models.IntegerField()),
            ],
            options={
                "db_table": "archive_summary_cache",
                "unique_together": {("stop_id", "basis", "query_date")},
            },
        ),

        migrations.CreateModel(
            name="MigrationState",
            fields=[
                ("key", models.CharField(
                    max_length=64, primary_key=True, serialize=False)),
                ("value", models.CharField(max_length=255)),
            ],
            options={"db_table": "migration_state"},
        ),
    ]
