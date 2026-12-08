"""Install the two read-only duty desk registers against the replicated landing table."""
import sqlite3
from collections import defaultdict

from fleet_oracle import read_gtfs


REVIEW_VIEW = """
CREATE VIEW desk_run_review AS
WITH observed AS (
    SELECT DISTINCT service_date AS day, trip_id AS code FROM legacy_lamp_event
), recorded AS (
    SELECT o.day, o.code FROM observed o
    JOIN desk_published p ON (p.day,p.trip)=(o.day,o.code)
), scores AS (
    SELECT l.service_date AS day, l.trip_id AS code, a.trip, count(DISTINCT l.stop_id) AS votes
    FROM legacy_lamp_event l JOIN desk_anchor a
      ON (a.day,a.platform,a.seconds)=(l.service_date,l.stop_id,l.scheduled_departure_time)
    WHERE NOT EXISTS (SELECT 1 FROM recorded r WHERE (r.day,r.code)=(l.service_date,l.trip_id))
    GROUP BY l.service_date,l.trip_id,a.trip
    HAVING count(DISTINCT l.stop_id)>=2
), candidates AS (
    SELECT scores.*,
           rank() OVER (PARTITION BY day,code ORDER BY votes DESC) AS place,
           count(*) OVER (PARTITION BY day,code,votes) AS ties FROM scores
), claims AS (
    SELECT day, code, trip, votes FROM candidates c
    WHERE place=1 AND ties=1
      AND NOT EXISTS (SELECT 1 FROM recorded r WHERE (r.day,r.code)=(c.day,c.trip))
), awards AS (
    SELECT claims.*,
           rank() OVER (PARTITION BY day,trip ORDER BY votes DESC) AS place,
           count(*) OVER (PARTITION BY day,trip,votes) AS ties FROM claims
)
SELECT substr(o.day,1,4)||'-'||substr(o.day,5,2)||'-'||substr(o.day,7,2) AS service_date,
       o.code AS observed_trip_code,
       CASE WHEN r.code IS NOT NULL THEN 'recorded'
            WHEN a.trip IS NOT NULL THEN 'supported' ELSE 'review' END AS status,
       coalesce(r.code,a.trip) AS published_trip_id
FROM observed o LEFT JOIN recorded r ON (r.day,r.code)=(o.day,o.code)
LEFT JOIN awards a ON (a.day,a.code)=(o.day,o.code) AND a.place=1 AND a.ties=1
"""

WITNESS_VIEW = """
CREATE VIEW desk_block_witness AS
WITH witnesses AS (
    SELECT service_date AS day, trip_id AS code, vehicle_id, count(DISTINCT stop_id) AS n
    FROM legacy_lamp_event WHERE trim(vehicle_id)<>''
    GROUP BY service_date,trip_id,vehicle_id HAVING count(DISTINCT stop_id)>=2
)
SELECT r.service_date, p.block_id, w.vehicle_id, r.observed_trip_code, r.published_trip_id,
       w.n AS platform_count
FROM desk_run_review r JOIN desk_published p
  ON (p.day,p.trip)=(replace(r.service_date,'-',''),r.published_trip_id)
JOIN witnesses w ON (w.day,w.code)=(p.day,r.observed_trip_code)
"""


def install(db):
    block, service, calendars = read_gtfs()
    times = defaultdict(list)
    for trip, stop, dep in db.execute("SELECT trip_id,stop_id,departure_time FROM legacy_schedule"):
        h, m, s = map(int, dep.split(":"))
        times[trip].append((stop, 3600*h+60*m+s))
    db.executescript("""
        BEGIN IMMEDIATE;
        DROP VIEW IF EXISTS desk_block_witness;
        DROP VIEW IF EXISTS desk_run_review;
        DROP TABLE IF EXISTS desk_anchor;
        DROP TABLE IF EXISTS desk_published;
        CREATE TABLE desk_published(day TEXT,trip TEXT,block_id TEXT,PRIMARY KEY(day,trip));
        CREATE TABLE desk_anchor(day TEXT,platform TEXT,seconds INTEGER,trip TEXT,
                                 PRIMARY KEY(day,platform,seconds,trip)) WITHOUT ROWID;
    """)
    for day, active in calendars.items():
        ds = day.strftime("%Y%m%d")
        for trip, sid in service.items():
            if sid in active:
                db.execute("INSERT INTO desk_published VALUES (?,?,?)", (ds,trip,block[trip]))
                db.executemany("INSERT OR IGNORE INTO desk_anchor VALUES (?,?,?,?)",
                               ((ds,stop,secs,trip) for stop,secs in times[trip]))
    db.execute(REVIEW_VIEW)
    db.execute(WITNESS_VIEW)
    # Full reports can read the complete archive. Date-bound reports must push
    # the requested service day down to the indexed landing-table scan.
    review = REVIEW_VIEW.split(" AS\n", 1)[1].strip()
    witness = WITNESS_VIEW.split(" AS\n", 1)[1].strip()
    feed = ("SELECT * FROM legacy_lamp_event "
            "WHERE service_date=replace(:service_date,'-','')")
    daily_review = review.replace("legacy_lamp_event", "(" + feed + ")")
    daily_witness = witness.replace("legacy_lamp_event", "(" + feed + ")")
    daily_witness = daily_witness.replace("FROM desk_run_review r", "FROM (" + daily_review + ") r")
    db.execute("CREATE TABLE IF NOT EXISTS desk_date_query(register TEXT PRIMARY KEY, statement TEXT NOT NULL)")
    db.executemany("INSERT OR REPLACE INTO desk_date_query VALUES (?,?)",
                   [("runs", daily_review), ("witnesses", daily_witness)])



if __name__ == "__main__":
    with sqlite3.connect("/app/db.sqlite3") as db:
        install(db)
