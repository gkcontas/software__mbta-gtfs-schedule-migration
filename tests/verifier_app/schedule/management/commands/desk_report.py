"""Read the two operational registers on a read-only replica.

desk_run_review(service_date, observed_trip_code, status, published_trip_id)
  One row per run currently in legacy_lamp_event. Use YYYY-MM-DD for dates
  and NULL for the published trip of a case in review.

desk_block_witness(service_date, block_id, vehicle_id, observed_trip_code,
                  published_trip_id, platform_count)
  One row per accepted run and nonblank vehicle seen at two or more distinct
  platforms. Count the observed platforms and use the published trip's GTFS block.

Both registers must be readable on a read-only SQLite connection. The full and daily
reports must follow the incoming observations immediately. For date-specific
reports the service can optionally read a named SELECT from an operator-owned
table desk_date_query(register TEXT PRIMARY KEY, statement TEXT NOT NULL).
Register names are runs and witnesses. The saved SELECT accepts a named
:service_date parameter in YYYY-MM-DD format and returns the same named
columns as its register. Without an entry, the reader filters the public register.

--work reports database work in units of 1,000 SQLite VM instructions, rounded
up for accounting. Duty desk acceptance repeats the same date lookup on a copy
holding only that day's incoming rows and on the five-day copy. The timetable
and sealed archive are identical on both. Each dated report on the five-day
copy has at most twice the work allowance measured on the single-day copy.
"""

import json
import sqlite3
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


REGISTERS = {
    "runs": ("desk_run_review", ("service_date", "observed_trip_code", "status", "published_trip_id")),
    "witnesses": ("desk_block_witness", ("service_date", "block_id", "vehicle_id", "observed_trip_code",
                                        "published_trip_id", "platform_count")),
}


def read_register(path, register, service_date=None):
    view, columns = REGISTERS[register]
    with sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.row_factory = sqlite3.Row
        statement = f"SELECT {', '.join(columns)} FROM {view}"
        if service_date:
            statement += " WHERE service_date=:service_date"
            catalog = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_date_query'").fetchone()
            if catalog:
                saved = db.execute("SELECT statement FROM desk_date_query WHERE register=?", (register,)).fetchone()
                if saved:
                    statement = saved[0].strip().rstrip(";")
        order = f"SELECT {', '.join(columns)} FROM ({statement}) ORDER BY 1,2,3,4"
        units = 1

        def count_work():
            nonlocal units
            units += 1
            return 0

        # Operator-supplied reports run with the same read-only permissions as
        # the default views, including when the verifier replays corrections.
        permitted = {sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
        db.set_authorizer(lambda action, a, b, database, source:
                          sqlite3.SQLITE_OK if action in permitted else sqlite3.SQLITE_DENY)
        db.set_progress_handler(count_work, 1000)
        rows = [dict(row) for row in db.execute(order, {"service_date": service_date})]
        return rows, units


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("register", choices=REGISTERS)
        parser.add_argument("--service-date", help="Limit the register to one service day (YYYY-MM-DD)")
        parser.add_argument("--work", action="store_true", help="Include the work units used by the report")

    def handle(self, register, service_date, work, **options):
        try:
            rows, units = read_register(settings.DATABASES["default"]["NAME"], register, service_date)
        except sqlite3.Error as exc:
            raise CommandError(f"Cannot open duty desk register {register}: {exc}") from exc
        self.stdout.write(json.dumps({"rows": rows, "work": units} if work else rows))
