#!/usr/bin/env python3
"""Author-only: extract Red Line LAMP subway on-time performance data.

For each service date 2025-12-24 through 2025-12-28, fetches the
corresponding Parquet file from the MBTA LAMP public data endpoint and
filters to route_id='Red', projecting only the columns needed for the
operational cutover task.

Source: https://performancedata.mbta.com/lamp/subway-on-time-performance-v1/
Schema: https://github.com/mbta/lamp/blob/main/Data_Dictionary.md
Index: https://performancedata.mbta.com/lamp/subway-on-time-performance-v1/index.csv

Usage:
    uv run --no-project --with pyarrow python author/extract_lamp.py

Output: environment/lamp_events.csv.gz (gzip-compressed CSV, mtime=0,
stable canonical representation preserving raw types, nulls, and exact
epoch seconds). Also mirrors the exact bytes into tests/verifier_app/.

Each (service_date, trip_id, stop_id) key is unique in this subset.
Expected per-day counts: 7153, 5874, 7618, 5733, 5620 = 31998 total.
"""

import csv
import gzip
import hashlib
import io
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path
from urllib.request import urlretrieve


BASE_URL = "https://performancedata.mbta.com/lamp/subway-on-time-performance-v1"
DATES = [date(2025, 12, 24) + date.resolution * i for i in range(5)]
EXPECTED_COUNTS = [7153, 5874, 7618, 5733, 5620]

READ_COLUMNS = [
    "route_id",
    "service_date",
    "trip_id",
    "stop_id",
    "vehicle_id",
    "move_timestamp",
    "stop_timestamp",
    "scheduled_departure_time",
]

OUTPUT_COLUMNS = READ_COLUMNS[1:]  # everything except route_id

ROOT = Path(__file__).resolve().parent.parent
ENV_DIR = ROOT / "environment"
VERIFIER_DIR = ROOT / "tests" / "verifier_app"
PROVENANCE = ENV_DIR / "data_provenance.json"


def main():
    import pyarrow.parquet as pq

    per_date_hashes = {}
    per_date_counts = {}
    all_rows = []

    for i, d in enumerate(DATES):
        ds = d.isoformat()
        fname = f"{ds}-subway-on-time-performance-v1.parquet"
        url = f"{BASE_URL}/{fname}"

        print(f"Fetching {url} ...", file=sys.stderr)
        tmp = tempfile.NamedTemporaryFile(suffix=".parquet", delete=False)
        try:
            urlretrieve(url, tmp.name)
        except Exception:
            os.unlink(tmp.name)
            raise

        sha = hashlib.sha256()
        with open(tmp.name, "rb") as fh:
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                sha.update(chunk)
        per_date_hashes[ds] = sha.hexdigest()

        table = pq.read_table(tmp.name, columns=READ_COLUMNS)
        os.unlink(tmp.name)

        def _str_int(v):
            if v is None:
                return ""
            try:
                return str(int(v))
            except (TypeError, ValueError):
                raise AssertionError(
                    f"Unexpected non-integer value for timestamp column: "
                    f"{type(v).__name__} = {v!r}")

        route_id_arr = table.column("route_id").to_pylist()
        sd_arr = table.column("service_date").to_pylist()
        tid_arr = table.column("trip_id").to_pylist()
        sid_arr = table.column("stop_id").to_pylist()
        vid_arr = table.column("vehicle_id").to_pylist()
        move_arr = table.column("move_timestamp").to_pylist()
        stop_arr = table.column("stop_timestamp").to_pylist()
        sched_arr = table.column("scheduled_departure_time").to_pylist()

        indices = set()
        day_count = 0
        for j, route_val in enumerate(route_id_arr):
            if route_val != "Red":
                continue
            sd_val = str(sd_arr[j])
            tid_val = str(tid_arr[j])
            sid_val = str(sid_arr[j])
            key = (sd_val, tid_val, sid_val)
            if key in indices:
                raise AssertionError(
                    f"Duplicate (service_date,trip_id,stop_id) in {ds}: {key}")
            indices.add(key)

            vid_val = vid_arr[j]
            move_val = move_arr[j]
            stop_val = stop_arr[j]
            sched_val = sched_arr[j]

            all_rows.append([
                sd_val,
                tid_val,
                sid_val,
                str(vid_val) if vid_val is not None else "",
                _str_int(move_val) if move_val is not None else "",
                _str_int(stop_val) if stop_val is not None else "",
                _str_int(sched_val) if sched_val is not None else "",
            ])
            day_count += 1

        assert day_count == EXPECTED_COUNTS[i], \
            f"{ds}: got {day_count}, expected {EXPECTED_COUNTS[i]}"
        per_date_counts[ds] = day_count
        print(f"  {ds}: {day_count} Red Line rows", file=sys.stderr)

    total = sum(per_date_counts.values())
    assert total == 31998, f"Total {total} != 31998"
    assert len(all_rows) == total

    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf, lineterminator="\n")
    writer.writerow(OUTPUT_COLUMNS)
    for row in all_rows:
        writer.writerow(row)
    csv_bytes = csv_buf.getvalue().encode("utf-8")

    compressed = gzip.compress(csv_bytes, mtime=0)
    csv_sha = hashlib.sha256(compressed).hexdigest()

    for out_dir in (ENV_DIR, VERIFIER_DIR):
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "lamp_events.csv.gz"
        out_path.write_bytes(compressed)
        print(f"Wrote {out_path} ({len(all_rows)} rows, {len(compressed)} bytes)",
              file=sys.stderr)

    prev = json.loads(PROVENANCE.read_text())
    ls = prev.setdefault("lamp_source", {})
    ls["per_date_raw_parquet_sha256"] = per_date_hashes
    ls["extract_csv_sha256"] = csv_sha
    ls["per_date_parquet_urls"] = {
        d.isoformat(): f"{BASE_URL}/{d.isoformat()}-subway-on-time-performance-v1.parquet"
        for d in DATES
    }
    ls.pop("per_date_raw_parquet_sha256_placeholder", None)
    ls.pop("extract_csv_sha256_placeholder", None)
    PROVENANCE.write_text(json.dumps(prev, indent=2) + "\n")
    print(f"Updated {PROVENANCE}", file=sys.stderr)
    print(f"\nExtract complete. CSV SHA-256: {csv_sha}", file=sys.stderr)


if __name__ == "__main__":
    main()
