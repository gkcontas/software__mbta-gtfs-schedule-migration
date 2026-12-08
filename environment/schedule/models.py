from django.db import models


class LegacyScheduleRow(models.Model):
    route_id = models.CharField(max_length=64)
    route_long_name = models.CharField(max_length=255)
    service_id = models.CharField(max_length=128)
    trip_id = models.CharField(max_length=64)
    trip_headsign = models.CharField(max_length=255)
    direction_id = models.CharField(max_length=4)
    stop_id = models.CharField(max_length=64)
    stop_name = models.CharField(max_length=255)
    arrival_time = models.CharField(max_length=16)
    departure_time = models.CharField(max_length=16)
    stop_sequence = models.IntegerField()

    class Meta:
        db_table = "legacy_schedule"


class LegacyCalendar(models.Model):
    service_id = models.CharField(max_length=128)
    monday = models.CharField(max_length=4)
    tuesday = models.CharField(max_length=4)
    wednesday = models.CharField(max_length=4)
    thursday = models.CharField(max_length=4)
    friday = models.CharField(max_length=4)
    saturday = models.CharField(max_length=4)
    sunday = models.CharField(max_length=4)
    start_date = models.CharField(max_length=16)
    end_date = models.CharField(max_length=16)

    class Meta:
        db_table = "legacy_calendar"


class LegacyCalendarDate(models.Model):
    service_id = models.CharField(max_length=128)
    date = models.CharField(max_length=16)
    exception_type = models.CharField(max_length=4)
    holiday_name = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        db_table = "legacy_calendar_date"


class LegacyLampEvent(models.Model):
    service_date = models.CharField(max_length=16)
    trip_id = models.CharField(max_length=64)
    stop_id = models.CharField(max_length=64)
    vehicle_id = models.CharField(max_length=64, blank=True, default="")
    move_timestamp = models.IntegerField(null=True, blank=True)
    stop_timestamp = models.IntegerField(null=True, blank=True)
    scheduled_departure_time = models.IntegerField(null=True, blank=True)

    class Meta:
        db_table = "legacy_lamp_event"
        unique_together = [("service_date", "trip_id", "stop_id")]


class Route(models.Model):
    route_id = models.CharField(max_length=64, primary_key=True)
    route_long_name = models.CharField(max_length=255)

    class Meta:
        db_table = "schedule_route"


class Stop(models.Model):
    stop_id = models.CharField(max_length=64, primary_key=True)
    stop_name = models.CharField(max_length=255)

    class Meta:
        db_table = "schedule_stop"


class Calendar(models.Model):
    service_id = models.CharField(max_length=128, primary_key=True)
    monday = models.BooleanField()
    tuesday = models.BooleanField()
    wednesday = models.BooleanField()
    thursday = models.BooleanField()
    friday = models.BooleanField()
    saturday = models.BooleanField()
    sunday = models.BooleanField()
    start_date = models.DateField()
    end_date = models.DateField()

    class Meta:
        db_table = "schedule_calendar"


class CalendarDate(models.Model):
    service_id = models.CharField(max_length=128)
    date = models.DateField()
    exception_type = models.IntegerField()
    holiday_name = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        db_table = "schedule_calendar_date"
        indexes = [models.Index(fields=["service_id", "date"])]


class Trip(models.Model):
    trip_id = models.CharField(max_length=64, primary_key=True)
    route = models.ForeignKey(Route, on_delete=models.CASCADE, db_column="route_id")
    service_id = models.CharField(max_length=128)
    trip_headsign = models.CharField(max_length=255)
    direction_id = models.CharField(max_length=4)

    class Meta:
        db_table = "schedule_trip"


class StopTime(models.Model):
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, db_column="trip_id")
    stop = models.ForeignKey(Stop, on_delete=models.CASCADE, db_column="stop_id")
    arrival_time = models.CharField(max_length=16)
    departure_time = models.CharField(max_length=16)
    stop_sequence = models.IntegerField()

    class Meta:
        db_table = "schedule_stop_time"
        unique_together = [("trip", "stop_sequence")]


class Vehicle(models.Model):
    vehicle_id = models.CharField(max_length=64, primary_key=True)

    class Meta:
        db_table = "schedule_vehicle"


class ArchiveRow(models.Model):
    service_date = models.DateField()
    trip_id = models.CharField(max_length=64)
    stop_id = models.CharField(max_length=64)
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, db_column="vehicle_id")
    move_timestamp = models.IntegerField(null=True, blank=True)
    stop_timestamp = models.IntegerField(null=True, blank=True)
    scheduled_departure_time = models.IntegerField(null=True, blank=True)
    stop_time = models.ForeignKey(StopTime, on_delete=models.SET_NULL, null=True, blank=True, db_column="stop_time_id")

    class Meta:
        db_table = "schedule_archive_row"
        unique_together = [("service_date", "trip_id", "stop_id")]


class ArchiveDepartureCacheV2(models.Model):
    stop_id = models.CharField(max_length=64)
    service_date = models.DateField()
    departure_time = models.CharField(max_length=16)
    trip_id = models.CharField(max_length=64)
    trip_headsign = models.CharField(max_length=255)
    service_id = models.CharField(max_length=128)

    class Meta:
        db_table = "archive_departure_cache_v2"
        unique_together = [("stop_id", "service_date", "trip_id", "departure_time")]


class ArchiveCivilCacheV2(models.Model):
    stop_id = models.CharField(max_length=64)
    civil_date = models.DateField()
    departure_time = models.CharField(max_length=16)
    trip_id = models.CharField(max_length=64)
    trip_headsign = models.CharField(max_length=255)
    service_id = models.CharField(max_length=128)
    service_date = models.DateField()

    class Meta:
        db_table = "archive_civil_cache_v2"
        unique_together = [("stop_id", "civil_date", "trip_id", "departure_time")]


class ArchiveSummaryCache(models.Model):
    stop_id = models.CharField(max_length=64)
    basis = models.CharField(max_length=16)
    query_date = models.DateField()
    raw_total = models.IntegerField()
    matched = models.IntegerField()
    unmatched = models.IntegerField()

    class Meta:
        db_table = "archive_summary_cache"
        unique_together = [("stop_id", "basis", "query_date")]


class MigrationState(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    value = models.CharField(max_length=255)

    class Meta:
        db_table = "migration_state"


class RunReview(models.Model):
    service_date = models.DateField()
    observed_trip_code = models.CharField(max_length=64)
    status = models.CharField(max_length=16)
    published_trip_id = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = "run_review"
        unique_together = [("service_date", "observed_trip_code")]


class BlockFleetRoster(models.Model):
    service_date = models.DateField()
    block_id = models.CharField(max_length=64)
    vehicles = models.TextField()
    vacancy_possible = models.BooleanField()

    class Meta:
        db_table = "block_fleet_roster"
        unique_together = [("service_date", "block_id")]


class FleetRosterException(models.Model):
    service_date = models.DateField()
    block_id = models.CharField(max_length=64)
    withdrawn_observed_code = models.CharField(max_length=64)
    alternative_vehicles = models.TextField()
    vacancy_possible = models.BooleanField()

    class Meta:
        db_table = "fleet_roster_exception"
        unique_together = [("service_date", "block_id",
                            "withdrawn_observed_code")]


class RunReviewTimeline(models.Model):
    service_date = models.DateField()
    minute_epoch = models.BigIntegerField()
    observed_trip_code = models.CharField(max_length=64)
    status = models.CharField(max_length=16)
    published_trip_id = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = "run_review_timeline"
        unique_together = [("service_date", "minute_epoch", "observed_trip_code")]


class FleetRosterTimeline(models.Model):
    service_date = models.DateField()
    minute_epoch = models.BigIntegerField()
    block_id = models.CharField(max_length=64)
    vehicles = models.TextField()
    vacancy_possible = models.BooleanField()

    class Meta:
        db_table = "fleet_roster_timeline"
        unique_together = [("service_date", "minute_epoch", "block_id")]
