# OEPL2 coordinator

The heart of an [OEPL2](https://github.com/OpenEPaperLink/OEPL2_Protocol) e-paper network: a small Python web service
that pairs tags and keeps their keys, drives the access points, turns pictures into what each tag can show, and offers
a web UI and a REST API.

Designed by **Jelmer Bruijn ([jjwbruijn](https://github.com/jjwbruijn))** and **Claude** (Anthropic).

- **Web UI:** tags with live previews, drag-and-drop pictures (dithered for the tag's inks), pairing with the code the
  tag shows, refresh modes, NFC content, LED patterns, battery and signal with a battery-life calculator, access points
  (channels, statistics), firmware updates for tags and APs, OEPL1 tags and access points moved to OEPL2 over the air,
  encrypted backups.
- **API:** everything the UI does, with API keys (full access, or only the rights you give a key), plus a server-sent
  event stream ([docs/api.md](docs/api.md)).
- **Security:** each tag has its own key; images and commands are authenticated (and encrypted where the tag supports
  it). The web UI needs a login.

## Install (Linux)

```sh
git clone https://github.com/OpenEPaperLink/OEPL2_Coordinator.git
cd OEPL2_Coordinator
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python coordinator/web.py
```

Open `http://<computer>:8470` and create the first account. Then add an access point and pair a tag:
**[Getting started](https://github.com/OpenEPaperLink/OEPL2_Protocol/blob/main/docs/getting-started.md)**.

## Windows

Download `OEPL2-Coordinator-Setup-<version>.exe` from the [releases](https://github.com/OpenEPaperLink/OEPL2_Coordinator/releases)
and run it. It installs the coordinator as a Windows service (it starts with Windows), with its own Python; the data
goes to `C:\ProgramData\OEPL2 Coordinator\data`. Then open `http://localhost:8470` (Start menu: *OEPL2
Coordinator*). The installer isn't signed yet, so Windows warns about it (*More info*, *Run anyway*). Details:
[Installing on Windows](https://github.com/OpenEPaperLink/OEPL2_Protocol/blob/main/docs/coordinator.md#installing-on-windows).

## Docker

```sh
curl -O https://raw.githubusercontent.com/OpenEPaperLink/OEPL2_Coordinator/main/docker-compose.yml
docker compose up -d
```

The image is `ghcr.io/openepaperlink/oepl2-coordinator` (amd64, arm64). Set your time zone in `docker-compose.yml`;
access points on USB need a Linux host and the USB lines in it. Details, backups and updating:
[Installing with Docker](https://github.com/OpenEPaperLink/OEPL2_Protocol/blob/main/docs/coordinator.md#installing-with-docker).

Running it as a service, the data folder, backups and updating:
[The coordinator](https://github.com/OpenEPaperLink/OEPL2_Protocol/blob/main/docs/coordinator.md) in the user guide.

## Documentation

| | |
|---|---|
| [User guide](https://github.com/OpenEPaperLink/OEPL2_Protocol/tree/main/docs) | install, access points, pairing, pictures, OEPL1 migration, troubleshooting |
| [docs/api.md](docs/api.md) | the REST API and the event stream |
| [docs/internals.md](docs/internals.md) | how the coordinator is built: modules, data folder, behaviour, testing without hardware |
| [docs/releases.md](docs/releases.md) | versions and releases |
| [Protocol](https://github.com/OpenEPaperLink/OEPL2_Protocol/tree/main/spec) | what goes over the air and over the AP link |

Related: [AP firmware](https://github.com/OpenEPaperLink/OEPL2_AP_Firmware), tag firmware for
[ZBS243](https://github.com/OpenEPaperLink/Tag_FW_ZBS243), [88MZ100](https://github.com/OpenEPaperLink/Tag_FW_88MZ100) and [nRF52811 (Solum M3)](https://github.com/OpenEPaperLink/Tag_FW_nRF52811)
tags.

## Tests

```sh
.venv/bin/python -m unittest discover -s coordinator/tests
```

No hardware needed; `coordinator/tests/fakeap.py` is a fake AP with simulated tags for trying the UI
([docs/internals.md](docs/internals.md#testing-without-hardware)).

## Bugs

Open an [issue](https://github.com/OpenEPaperLink/OEPL2_Coordinator/issues/new/choose) and attach the **debug bundle**
(*Settings → About → Debug bundle*): versions, APs, tags and the recent log, with every key removed. Never attach the
data folder: it holds your tags' keys.

## License

The coordinator is free software under the **GNU Affero General Public License v3.0 or later** ([LICENSE](LICENSE)):
commercial use is allowed, and if you change it and offer it to others (also as a service over a network), you share
your changes under the same license.

One part has its own license: the **G5 image encoder** in [third_party/g5](third_party/g5) (Larry Bank, BitBank
Software) is under the Business Source License 1.1, no commercial use, becoming Apache 2.0 on 2028-10-01. It is
optional: remove that folder and the coordinator sends images as zlib or raw instead.

See [AUTHORS.md](AUTHORS.md).
