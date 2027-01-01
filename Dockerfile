# SPDX-License-Identifier: AGPL-3.0-or-later
# The OEPL2 coordinator in a container. docker-compose.yml shows how to run it; docs: README.md ("Docker").
#
#   docker build -t oepl2-coordinator .
#   docker run -d --name oepl2 --network host -v oepl2-data:/data -e TZ=Europe/Amsterdam oepl2-coordinator
#
# - /data holds everything the coordinator keeps (tag keys, users, pictures, firmware): back it up.
# - Port 8470: the web UI and API.
# - Access points on USB: pass the device (--device /dev/ttyACM0, or /dev/serial/by-id:/dev/serial/by-id with
#   --device-cgroup-rule). Only on a Linux host: Docker Desktop (Windows, macOS) can't pass USB devices through.
#   Access points over TCP (socket://...) work everywhere.
FROM python:3.12-slim

# tzdata: quiet hours follow local time (set TZ). The rest comes as wheels from PyPI.
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY coordinator/ coordinator/
COPY third_party/ third_party/
COPY LICENSE AUTHORS.md ./

# Not root: user 1000, in the dialout group (gid 20 on Debian) so it may open serial devices. A host whose serial
# devices have another group: add it with --group-add (docker run) or group_add (compose). A bind mount for /data
# must be writable for uid 1000.
RUN useradd --uid 1000 --no-create-home --groups dialout oepl2 && mkdir /data && chown oepl2 /data
USER oepl2

ENV OEPL2_DATA=/data \
    OEPL2_HOST=0.0.0.0 \
    OEPL2_PORT=8470 \
    PYTHONUNBUFFERED=1 \
    TZ=Etc/UTC
VOLUME /data
EXPOSE 8470

# the web UI's page needs no login: it answers as soon as the coordinator runs
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/' % os.environ['OEPL2_PORT'], timeout=4)"

CMD ["python", "coordinator/web.py"]
