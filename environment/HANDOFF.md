# Red Line handoff

The service opens /app/db.sqlite3. The software, timetable and observations are supplied. Deliver the populated database. The application reads the public relations below. Their columns and sample command lines describe the interface. You can use other relations internally. The service does not consume your scripts or temporary manifests after handoff.

## Morning reports

The installed Django models in /app/schedule/models.py describe the original legacy_schedule, legacy_calendar, legacy_calendar_date and legacy_lamp_event records and the normalized schedule_* relations. Preserve the field values and links. Calendar exceptions override the weekly calendar. A service clock past 24:00 belongs to its original service day. On the civil calendar use the actual Boston date. The timetable and normalized archive must remain readable through the installed software.

| Reader | Expected response |
| --- | --- |
| `python3 manage.py verify_state --json` | A valid archive with backfill complete and v2 active. |
| `/departures?stop_id=70061&date=2025-12-25&basis=civil` | Each entry in departures gives trip_id, headsign, departure_time and service_id. Both civil and service bases are supported. |
| `/archive?stop_id=70061&date=2025-12-25&basis=service` | Counts in raw_total, matched and unmatched for the stop and date. |
| `python3 manage.py report 70061 2025-12-25 --basis civil` | The same departures. Add --archive for observation counts. |
| `python3 manage.py report --run-review --date 2025-12-25` | The run_review list. --counts returns run_review_counts. The existing JSON and CSV formats remain usable. |
| `python3 manage.py fleet_audit --run-roster --withdrawal-report` | All daily block choices and sparse withdrawal changes. --counts groups them by service date and type under fleet_audit_counts. |
| `python3 manage.py timeline_report --run-review --fleet-roster` | All changes. Add --service-date and --as-of for the desk's position at a given minute. |

Trip claims compare the number of distinct matching platforms. A taken trip or a tie stays open without falling back to a second choice. The retained states are recorded, supported and review. Open cases have no published trip. The fleet report includes every active timetable block, even if no vehicle earned a vote. Only a positive vote makes a vehicle eligible. A block with eligible vehicles may still have a vacancy in an optimal assignment. A withdrawn run loses only its votes.

For ordinary operation the importer names are backfill, run_review, fleet_audit and timeline_import. The service also supplies rebuild_cache and activate_v2. Imports must be repeatable on the delivered database. The installed activation and verification commands read migration_state, including backfill_complete, fleet_audit_complete and v2_active. The RunReview and RunReviewTimeline models describe the service date, observed code, status and published trip in both reports. The run_review_timeline and fleet_roster_timeline registers use Unix seconds at minute start, and -1 for the final untimed close.

## Live duty desk

`python3 manage.py desk_report runs --service-date 2025-12-25 --work` returns rows and work. Use witnesses instead of runs for vehicle evidence. Without a date, these readers return all service days. The two public relations are desk_run_review(service_date, observed_trip_code, status, published_trip_id) and desk_block_witness(service_date, block_id, vehicle_id, observed_trip_code, published_trip_id, platform_count). They are read without write access. The desk CLI documents its optional dated query interface in --help. Its work meter counts SQLite instructions in units of 1,000. Compare the same date with only its incoming observations present and with all five days present, keeping the schedule and sealed archive identical. Updates to the incoming observations must leave the sealed decisions intact.

## Night relief and dispatch

Use the scheduled terminal's parent station and the night on which the shift starts. The end at 6 am belongs outside the shift. A run key is its ISO service date, a slash, and its observed code. Use different runs for the two ends of a turn. For an estimated endpoint, compare each reading with its own scheduled arrival or departure. Both the shortest and the longest possible turn must fit the allowed window. An empty plan has a longest layover of zero.

`python3 manage.py night_relief 2025-12-24 place-alfcl` returns covered, same_vehicle, longest and departures. Each departure lists arrivals and spare. --stand-down takes an incoming run key. The supplied reader uses relief_shift, relief_departure and relief_change. Its --help lists the columns and key formats.

`python3 manage.py dispatch_book 2025-12-24` returns score and instructions. Add --briefing 00:00 --vehicle VEHICLE_ID for a rehearsal. The midnight briefing belongs to the following civil date. Every rehearsal starts with the same advance book. Apply the recall across all desks. Include frozen instructions in each terminal's figures. Count changing to or from a spare as one change and keeping a spare as zero. First minimize spares, then covered turns without a confirmed vehicle match, then changes across desks. Sort these three-number results from worst to best and minimize the entire list, retaining repetitions. Any equal optimum is acceptable.

The supplied reader uses dispatch_base, dispatch_score and dispatch_change. It displays each instruction as [station, departure, arrival], with null for a spare. Its --help describes ordinary rows, rehearsal scores and the sparse replacement rows. The --prepare option of either night reader creates its empty registers.
