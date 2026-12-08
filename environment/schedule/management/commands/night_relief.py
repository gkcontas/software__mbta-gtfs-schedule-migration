"""Read or prepare the overnight terminal relief registers.

Run night_relief --prepare to create empty operator tables. Repeated preparation
preserves entries. Populate the three tables in the active archive:

relief_shift(night, station, withdrawn, covered, same_vehicle, longest)
relief_departure(night, station, departure, arrivals, spare)
relief_change(night, station, withdrawn, departure, arrivals, spare)

night is the local ISO date on which the shift starts. station is the GTFS
parent_station identifier. Each incoming or outgoing run key is its ISO
service date, a slash, and its observed code. In relief_shift, use '' for
the ordinary plan. Keep one additional summary per eligible arrival,
including stand-downs with no effect. arrivals is a JSON list of distinct
run keys. spare is 0 or 1. The ordinary list includes every eligible
departure, even one with no suitable incoming train. A stand-down keeps
the ordinary entry for any departure with no relief_change entry.
"""

import json
import sqlite3
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


SCHEMA = """
CREATE TABLE IF NOT EXISTS relief_shift (
    night TEXT, station TEXT, withdrawn TEXT, covered INTEGER NOT NULL,
    same_vehicle INTEGER NOT NULL, longest INTEGER NOT NULL,
    PRIMARY KEY (night, station, withdrawn)
);
CREATE TABLE IF NOT EXISTS relief_departure (
    night TEXT, station TEXT, departure TEXT, arrivals TEXT NOT NULL,
    spare INTEGER NOT NULL, PRIMARY KEY (night, station, departure)
);
CREATE TABLE IF NOT EXISTS relief_change (
    night TEXT, station TEXT, withdrawn TEXT, departure TEXT,
    arrivals TEXT NOT NULL, spare INTEGER NOT NULL,
    PRIMARY KEY (night, station, withdrawn, departure)
);
"""


def read_plan(db, night, station, withdrawn=""):
    group = (night, station)
    row = db.execute("SELECT covered,same_vehicle,longest FROM relief_shift "
                     "WHERE night=? AND station=? AND withdrawn=?", (*group, withdrawn)).fetchone()
    if row is None:
        raise ValueError("No relief plan for that shift and stand-down")
    entries = dict((code, (json.loads(options), bool(spare))) for code, options, spare
                   in db.execute("SELECT departure,arrivals,spare FROM relief_departure "
                                 "WHERE night=? AND station=?", group))
    if withdrawn:
        for code, options, spare in db.execute("SELECT departure,arrivals,spare FROM relief_change "
                                              "WHERE night=? AND station=? AND withdrawn=?",
                                              (*group, withdrawn)):
            entries[code] = (json.loads(options), bool(spare))
    return {"covered": row[0], "same_vehicle": row[1], "longest": row[2],
            "departures": {key: {"arrivals": sorted(options), "spare": spare}
                           for key, (options, spare) in sorted(entries.items())}}


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("night", nargs="?")
        parser.add_argument("station", nargs="?")
        parser.add_argument("--stand-down", default="")
        parser.add_argument("--prepare", action="store_true")

    def handle(self, night, station, stand_down, prepare, **options):
        path = Path(settings.DATABASES["default"]["NAME"]).resolve()
        if prepare:
            with sqlite3.connect(path) as db:
                db.executescript(SCHEMA)
            return
        if not night or not station:
            raise CommandError("Supply the shift night and station, or use --prepare")
        try:
            with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
                plan = read_plan(db, night, station, stand_down)
        except (sqlite3.Error, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(plan))
