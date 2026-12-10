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

RUN useradd -m -s /bin/bash agent

COPY HANDOFF.md /app/HANDOFF.md
COPY --chown=agent:agent manage.py /app/manage.py
COPY --chown=agent:agent requirements.txt /app/requirements.txt
COPY --chown=agent:agent schedule_service/ /app/schedule_service/
COPY --chown=agent:agent schedule/ /app/schedule/
COPY --chown=agent:agent mbta-redline-extract.zip /app/mbta-redline-extract.zip
COPY --chown=agent:agent data_provenance.json /app/data_provenance.json
COPY --chown=agent:agent lamp_events.csv.gz /app/lamp_events.csv.gz

RUN python3 manage.py migrate
RUN python3 manage.py seed_data

RUN chown agent:agent /app /app/db.sqlite3
