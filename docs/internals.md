# Coordinator internals

How the coordinator is built, for people changing it. The REST/event API is in [API.md](api.md); the protocol in
[OEPL2_Protocol](https://github.com/OpenEPaperLink/OEPL2_Protocol/tree/main/spec).

## Running

```sh
.venv/bin/python coordinator/web.py [--host 0.0.0.0] [--port 8470] [--channel 20] [--data DIR]
```

On the first start there are no users: the login page offers **Create the first account**. Recovery from the command
line (works while the server runs; it re-reads the file):

```sh
.venv/bin/python coordinator/users.py add NAME        # asks for the password (or --password-stdin)
.venv/bin/python coordinator/users.py passwd NAME     # new password, ends NAME's sessions
.venv/bin/python coordinator/users.py addkey NAME --label ha   # prints an API key once
.venv/bin/python coordinator/users.py list | keys | del NAME | revoke KEYID
```

## Files

| file | what |
|---|---|
| `web.py` | entry point (CLI), builds the engine, users and the app |
| `webapp.py` | the aiohttp app: auth middleware (cookie or Bearer key), CSRF rule, security headers/CSP, static files |
| `routes_auth.py` | login, first-run setup, users, API keys |
| `routes_tags.py` | tags, commands, queue, pairing window, uploads, live preview, images, firmware |
| `routes_aps.py` | APs: list, USB candidates, add (USB or by path), rename/move/RF switch, remove, pacing |
| `routes_system.py` | version, state, activity, settings, `/api/events` (SSE) and the change publisher |
| `auth.py` | users (scrypt), sessions, API keys, CSRF rule, login throttle (`data/users.json`) |
| `users.py` | command-line user/key management |
| `coordinator.py` | the engine: AP links, tag records, events from the APs, pairing, queue handling |
| `cmdqueue.py` | per-tag command queue (pure functions) |
| `tagmodel.py` | MAC validation and record moves; battery/signal/status for the API |
| `pairing.py` | the pairing window |
| `events.py` | thread-safe event bus feeding the SSE streams |
| `store.py` | atomic JSON files, mode 0600 |
| `imaging.py` | picture → tag buffer: geometry, tone, buffer layout (rotations 0–3), payload (raw, G5 or zlib), test card |
| `dither.py` | dithering to any palette |
| `proto.py`, `aplink.py` | frames and crypto; the AP link |
| `refresh.py`, `led.py`, `ndef.py` | refresh-mode choice; LED patterns and their energy estimate; NFC records |
| `apfirmware.py`, `tagfirmware.py` | the AP and tag firmware libraries, release sources, USB flashing |
| `oepl1.py`, `routes_oepl1.py` | the OEPL1 bridge: OEPL1 tags heard, migration |
| `debugbundle.py` | the debug bundle (a zip for bug reports, keys removed) and its log ring |
| `../third_party/g5/g5.py` | the G5 encoder, under its own license and optional (images go as zlib or raw without it) |
| `version.py` | version numbers for `/api/version` |
| `tests/` | `python -m unittest discover -s coordinator/tests` (stdlib only); `tests/fakeap.py` is a fake AP |
| `static/index.html`, `static/css/app.css`, `static/img/*.svg`, `static/js/*.js` | the UI: ES modules, no build step, nothing external |

UI modules: `main.js` (login gate, navigation, router, search), `store.js` (state + event stream, polling
fallback), `api.js`, `util.js`, `dialogs.js`, `login.js`, `summary.js`, `pairing.js` (new-tag pop-up),
`tagdetail.js` (detail drawer), `upload.js` (preview dialog), `nfc.js`, `ledpattern.js` (LED editor), `apfw.js` (AP
firmware), `oepl1.js`, `view-*.js` (dashboard, tags, aps, activity, settings).

**Refresh modes** (tags with identify TLV 0F, `refresh.py`): the tag drawer's settings have the default choice and a
cleaning period, and *Clean display* among the commands; the upload dialog has a per-picture choice. Expert mode adds
the hand-picked modes, the burn-in limit and the table of modes (unbalanced ones marked "wears the display, use
sparingly"). The ink set of each recent image is kept per tag (`inks_by_image`), for modes that leave other inks alone.

**Expert mode** (`localStorage.expert`, this browser only; the switch is on the tag drawer and in Settings). Off by
default. It shows the diagnostic tag commands (identify, scan for the best AP, reboot, redraw, change MAC, RF wake, and
*Scan* on the tag cards), and on the drawer the raw *Last check-in* and *Identify packet* sections plus the heard-by,
wake-reason and capabilities rows. Always shown: upload, test card, measure battery (tags with feature bit 8),
firmware update, NFC content, unpair, forget. It hides UI only; the API offers every command either way.

## Data directory

| file | content |
|---|---|
| `state.json` | tags (keys!), queues, AP channels/sessions, quiet hours, OEPL1 tags heard, firmware sources |
| `aps.json` | `{mac: {name, target, psk, alias?, rf_enabled?}}`; target `serial:/dev/...` or `socket://host:port` |
| `users.json` | users (scrypt hashes), session hashes, API key hashes |
| `images/` | `N.bin` (what goes to the tag) and `N.png` (its preview) |
| `firmware/ap/`, `firmware/tag/` | the firmware libraries (downloads and uploads; `firmware/tag/index.json` keeps where each came from) |

All files are written atomically with mode 0600: `state.json` holds every tag's key, so treat the data directory like
a password file (back it up, don't share it). The debug bundle never contains keys.

## Behaviour

**Pairing window.** Off by default; the switch on the Tags page opens it for 5 minutes (countdown shown), then it
closes by itself. While it is closed, JOIN requests from tags the coordinator doesn't know are ignored: no record,
nothing listed (the Tags page says how many such tags asked recently). Known records keep working (a paired tag
that lost its key, a tag that asked during an open window, a tag changing its MAC). While it is open, a new tag
pops up in the middle of the screen for its code.

- The APs follow the window too (link record `M_JOIN_OPEN`, sent at every session start and when the window opens or
  closes): while it is closed they don't answer JOIN_REQ from unknown tags at all, so a tag that wants to pair keeps
  scanning instead of locking onto a channel.

**Command queue.** Per tag, ordered, persisted. Only the head is with the APs (one `CMD_SET` per tag, plus the image
data on the tag's AP). Confirmation: commands by `ackSeq`; reboot, unpair and set_mac once the AP sent them (the
tag resets right after); images when the tag reports the image on screen (TLV 06 or `imageId`); firmware by
`ackSeq` or the new version. Then the next item is pushed. With tag fw ≥ 0010 the tag checks in 5 s after a
command, so a queue drains quickly. A newer image replaces a queued one in place; cancelling the active item
withdraws it from the APs (it may have reached the tag already).

**Refreshing.** When the last block of an image is served (`EV_BLOCK` for the last block, all blocks seen) the tag
shows as *refreshing* until it reports the image on screen; also when it acknowledges the IMAGE command before the
new id shows up. Firmware shows *updating*. Both time out after 180 s.

**MAC change.** Queuing `set_mac` validates the MAC (16 hex digits, not all 0/F, not used by a tag or AP) and at once
registers the new MAC at every AP with the same key and counter 0 (`TAG_SET`); both MACs are valid. When the tag
checks in (or identifies) with the new MAC the record moves (key, name, image, settings, queue, history) and the old
MAC is deleted at the APs (`TAG_DEL`). If the old MAC checks in again more than 5 s after the command was sent, the
change is considered failed and the new MAC is withdrawn.

**Adding an AP by path.** Without a link key the UI first asks the AP (`POST /api/aps/probe`, CONFIG_GET over that
link). An AP without a key in its claim window (10 minutes after power-on) can be claimed: the UI shows its MAC and a
warning, then `aplink.claim()` does the X25519 exchange, and the AP stores the key at the first session that succeeds
with it. An ESP32 on USB is set up over USB directly, as before. `tests/fakeap.py` without `--psk` is an AP to claim.

**Channel measurement** (`chanscan.py`, AP fw 030D+). *Channels…* on an AP card: the AP measures energy and
802.15.4 traffic per channel (SCAN/EV_SCAN), the dialog shows a stacked bar per channel (busy share split into
Zigbee-like, Thread-like, other OEPL2 and "something else") with a table view and a recommendation. A new AP measures
all channels at its first connection and moves to the recommended one while it has no tags; a channel set by hand is
kept (`ap_channel_fixed` in state.json). Tags never move by themselves; nothing moves an AP that has tags.

**RF switch.** `rf_enabled` per AP in `aps.json`; `M_RF_ENABLE` is the first record after every session start and is
sent at once when switched.

**Battery** by the tag's caps (TLV 04): voltage when it has the SoC gauge (0x01), only *OK/low* when 0x02 (from flag
0x08); without TLV 04 (old firmware) the voltage as reported. Tags with identify feature bit 8 also report the supply with the radio on and a
power state (CHECKIN TLV 08): the drawer shows both voltages, state 1 or 2 marks the battery low and blocks firmware
uploads, and an offline tag in state 2 shows *Battery empty*. **Temperature** is only in the tag's detail drawer.

**Firmware.** AP and tag firmware come from the same release sources (Settings). Tag files are downloaded only for
the builds in use; a paired tag whose build has a newer file shows *Update to …*. A manifest's `requires` is checked
before sending. A tag's own URL (identify TLV 09) is used for its build only, after the user allowed its domain. An
optional daily check; nothing installs by itself. AP images are ESP32 images (app, or full from 0x0 for USB) or EFR32
update images (`OEPL2EFR` header with the application's SHA-256, sent whole over the link; never a USB/full offer).
Updates go over the link in 1 KB records, one at a time, which a TCP-to-UART bridge can take.

**Signal bars** use the weaker direction: ≥ -65 dBm green (4 bars from -55), -65..-78 yellow, < -78 amber.

**Activity** keeps the last 1000 entries in memory. Every check-in is an entry with all its fields (battery, both
RSSI/LQI, the AP's reading of the previous frame, flags decoded, image id, firmware, interval, ack/sent sequence
numbers, wake and reset reason, caps, render-done, display faults, AP, counter). The UI can hide check-ins.

## Images

`imaging.render()` is the only path from a picture to the tag: rotate, scale (fill/fit/stretch × zoom), position,
brightness/contrast/saturation, then `dither.dither()` to the palette the tag reported, in its index order. The
preview endpoint and the queued image use it, so the preview is the tag's buffer, dot for dot.

Dithering:
- **Gamut mapping:** each colour is moved to the nearest colour the inks can mix: the convex hull of the palette in
  linear RGB, measured in a luminance-weighted opponent space. Orange on BWY becomes dark yellow, blue on BWR dark
  grey. Unreachable colours otherwise feed error that never pays back and smears.
- **Error diffusion in linear light** (dot averages match brightness), errors clamped to 0.5 beyond the displayable
  range, serpentine Floyd–Steinberg with slight threshold jitter (breaks its regular textures), or Atkinson.
- **Nearest colour by CIELAB ΔE plus an accent penalty** based on the *original* pixel's chroma towards each ink:
  red/yellow dots only where the picture has that kind of colour. No yellow speckles in shadows or grey.
- Ordered (8×8 Bayer, chosen in linear RGB) and none are there too. 400×300 takes ~1 s in pure Python.
- **BWRY:** palette index bit 0 → first plane, bit 1 → second plane, so the 4th colour sets both. The firmware for a
  4-colour panel has to agree (no such tag yet).

The tag cards show one picture at a time with a *queued / sending / refreshing* ribbon; the detail drawer shows
*on screen* and *queued* side by side. `tests/test_imaging.py` checks that the buffer and the preview agree for every
buffer rotation.

## Testing without hardware

`tests/fakeap.py` is an AP on TCP with the real link handshake and records, plus simulated tags (check-ins with TLVs
02/04/05/06, image transfers, acks, reboots, MAC changes, a joining tag, an OEPL1 tag):

```sh
mkdir -p /tmp/x && echo '{}' > /tmp/x/aps.json             # a scratch data directory: never the live one
.venv/bin/python coordinator/web.py --host 127.0.0.1 --port 8471 --data /tmp/x &
.venv/bin/python coordinator/tests/fakeap.py --port 4790 --psk $(python3 -c 'import os;print(os.urandom(16).hex())') \
    --tags <mac>,<mac> --join 00000299aabbcc01 --oepl1 0000027700112233
# then Access points -> Add -> By path: socket://127.0.0.1:4790 with the same key
```
