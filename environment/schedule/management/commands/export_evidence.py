"""Export LAMP archive metadata from the legacy event table.

Provides a read-only view of raw LAMP event data (service_date, trip_id,
stop_id, vehicle_id, move_timestamp, stop_timestamp,
scheduled_departure_time) that the solver can use with read-only SQL
to cross-reference against legacy schedule rows.
"""

import json
import sys

from django.core.management.base import BaseCommand

from schedule.models import LegacyLampEvent


class Command(BaseCommand):
    help = "Export LAMP event metadata for read-only inspection"

    def add_arguments(self, parser):
        parser.add_argument("--counts-only", action="store_true",
                            help="Print per-date summary counts only")
        parser.add_argument("--json", action="store_true",
                            help="Output as JSON")

    def handle(self, counts_only=False, json_flag=False, **options):
        events = LegacyLampEvent.objects.all()

        if counts_only:
            from collections import Counter
            from datetime import date as date_cls

            counts = Counter()
            for e in events:
                sd = e.service_date
                if len(sd) == 8:
                    sd = f"{sd[:4]}-{sd[4:6]}-{sd[6:]}"
                counts[sd] += 1

            output = {
                "total": events.count(),
                "per_service_date": dict(
                    sorted(counts.items())),
            }
            if json_flag:
                self.stdout.write(json.dumps(output, indent=2))
            else:
                self.stdout.write(f"Total: {output['total']}")
                for sd, c in sorted(counts.items()):
                    self.stdout.write(f"  {sd}: {c}")
            return

        rows = []
        for e in events.select_related().order_by(
                "service_date", "trip_id", "stop_id"):
            sd = e.service_date
            if len(sd) == 8:
                sd = f"{sd[:4]}-{sd[4:6]}-{sd[6:]}"
            rows.append({
                "service_date": sd,
                "trip_id": e.trip_id,
                "stop_id": e.stop_id,
                "vehicle_id": e.vehicle_id,
                "move_timestamp": e.move_timestamp,
                "stop_timestamp": e.stop_timestamp,
                "scheduled_departure_time": e.scheduled_departure_time,
            })

        if json_flag:
            self.stdout.write(json.dumps(rows, indent=2))
        else:
            for r in rows[:20]:
                self.stdout.write(
                    f"{r['service_date']} {r['trip_id']} "
                    f"{r['stop_id']} vehicle={r['vehicle_id']}")
            if len(rows) > 20:
                self.stdout.write(f"... and {len(rows) - 20} more rows")
