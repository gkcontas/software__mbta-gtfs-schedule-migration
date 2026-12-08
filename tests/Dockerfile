# === BEGIN realm base (do not edit) ===
FROM --platform=linux/amd64 ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        ca-certificates curl git patch ripgrep fd-find jq \
        python3 python3-pytest \
 && rm -rf /var/lib/apt/lists/* \
 && ln -sf /usr/bin/fdfind /usr/local/bin/fd

RUN mkdir -p /app /logs/verifier
# === END realm base ===

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-pip python3-scipy \
 && rm -rf /var/lib/apt/lists/*

RUN pip3 install --break-system-packages 'django>=5.0,<5.1'

# Trusted verifier-owned files — NOT overlaid by candidate artifacts.
# The candidate only provides /app/db.sqlite3; the verifier brings its
# own trusted schedule app code, settings, and fixture.
COPY verifier_app/manage.py /app/manage.py
COPY verifier_app/schedule_service/ /app/schedule_service/
COPY verifier_app/schedule/ /app/schedule/
COPY verifier_app/mbta-redline-extract.zip /app/mbta-redline-extract.zip
COPY verifier_app/lamp_events.csv.gz /app/lamp_events.csv.gz
COPY test.sh /tests/test.sh
COPY test_outputs.py /tests/test_outputs.py
COPY timeline_reference.py /tests/timeline_reference.py
COPY night_reference.py /tests/night_reference.py
COPY dispatch_reference.py /tests/dispatch_reference.py
