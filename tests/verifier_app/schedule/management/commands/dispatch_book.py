"""Prepare and read the dispatcher's advance book and recall rehearsals.

dispatch_book --prepare creates the empty registers and preserves existing rows.
dispatch_book NIGHT prints that night's advance instructions. Add --briefing HH:00
and --vehicle ID to show the repaired book and the regional figures. NIGHT is the
ISO local date on which the shift begins. Midnight and later belong to the next
calendar day. For handoff, populate these registers in the service database:

dispatch_base(night, station, departure, arrival)
dispatch_score(night, briefing, vehicle, spares, unconfirmed, changed)
dispatch_change(night, briefing, vehicle, station, departure, arrival)

Use the relief desk's GTFS station IDs and ISO service-day/observed-code run keys.
An arrival of NULL calls for a spare. The briefing uses the 24-hour clock (HH:00).
Keep one advance row per eligible departure and one score for each eligible
recall, including rehearsals that change nothing. Store just the changed
instructions for each rehearsal; the rest carry over from the advance book.
"""
import json
import sqlite3
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


SCHEMA = """
CREATE TABLE IF NOT EXISTS dispatch_base(
    night TEXT NOT NULL, station TEXT NOT NULL, departure TEXT NOT NULL, arrival TEXT,
    PRIMARY KEY(night,station,departure)
);
CREATE TABLE IF NOT EXISTS dispatch_score(
    night TEXT NOT NULL, briefing TEXT NOT NULL, vehicle TEXT NOT NULL,
    spares INTEGER NOT NULL, unconfirmed INTEGER NOT NULL, changed INTEGER NOT NULL,
    PRIMARY KEY(night,briefing,vehicle)
);
CREATE TABLE IF NOT EXISTS dispatch_change(
    night TEXT NOT NULL, briefing TEXT NOT NULL, vehicle TEXT NOT NULL,
    station TEXT NOT NULL, departure TEXT NOT NULL, arrival TEXT,
    PRIMARY KEY(night,briefing,vehicle,station,departure)
);
"""


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("night", nargs="?")
        parser.add_argument("--briefing")
        parser.add_argument("--vehicle")
        parser.add_argument("--prepare", action="store_true")

    def handle(self, night, briefing, vehicle, prepare, **options):
        path = Path(settings.DATABASES["default"]["NAME"]).resolve()
        if prepare:
            with sqlite3.connect(path) as db:
                db.executescript(SCHEMA)
            return
        if not night or bool(briefing) != bool(vehicle):
            raise CommandError("Supply a night and, for a recall, both the briefing and vehicle.")
        try:
            with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
                rows = {(s, d): a for s, d, a in db.execute(
                    "SELECT station,departure,arrival FROM dispatch_base WHERE night=?", (night,))}
                if not rows:
                    raise CommandError("No advance book for this night.")
                score = None
                if vehicle:
                    key = (night, briefing, vehicle)
                    score = db.execute("SELECT spares,unconfirmed,changed FROM dispatch_score "
                                       "WHERE night=? AND briefing=? AND vehicle=?", key).fetchone()
                    if score is None:
                        raise CommandError("No rehearsal for that briefing and vehicle.")
                    rows.update({(s, d): a for s, d, a in db.execute(
                        "SELECT station,departure,arrival FROM dispatch_change "
                        "WHERE night=? AND briefing=? AND vehicle=?", key)})
        except sqlite3.Error as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps({"score": score, "instructions": [
            [s, d, a] for (s, d), a in sorted(rows.items())]}))
