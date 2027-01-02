# OEPL2 coordinator REST and event API (v1)

The web UI uses exactly this API, so everything the UI does can be scripted. It is meant to be stable enough for a
Home Assistant integration: fields are only added within API v1; anything incompatible bumps `api` in
`GET /api/version`.

- Base URL: `http://<coordinator>:8470`. JSON in and out (`Content-Type: application/json`), UTF-8.
- MACs are 16 lowercase hex digits, most significant byte first (`0000021c0a0b0c11`), as everywhere in the UI.
- Times are Unix seconds (float). Signal values are dBm.
- Errors: HTTP 4xx with `{"error": "human readable text"}`. 401 = not authenticated, 403 = CSRF check failed (or not
  allowed), 404 = no such tag/AP/item, 429 = too many failed logins (`retry_after` seconds).

## Authentication

Every `/api/...` route needs authentication, except `GET /api/auth/status`, `POST /api/auth/login` and
`POST /api/auth/setup`.

| method | how | for |
|---|---|---|
| API key | `Authorization: Bearer oepl2_...` | scripts, integrations. No CSRF header needed |
| session cookie | `oepl2_session` (HttpOnly, SameSite=Strict), set by login | the browser UI |

**CSRF rule:** requests authenticated by the cookie that change something (POST, PUT, PATCH, DELETE) must send an
`X-Requested-With` header (any value), and if the browser sends `Origin`, it must match `Host`. Login and setup need
the header too.

**API keys** are created under Settings → API keys (or `coordinator/users.py addkey NAME`), shown once, stored only as a
SHA-256 hash, and act as the user who created them. Deleting that user revokes them.

| route | body | answer |
|---|---|---|
| `GET /api/auth/status` | | `{setup_needed, user, via}` (`user` null when not logged in) |
| `POST /api/auth/setup` | `{user, password}` | only while there are no users: creates the first one and logs in |
| `POST /api/auth/login` | `{user, password}` | `{ok, user}` + cookie. 5 failures per client in 10 min → 60 s lockout (429) |
| `POST /api/auth/logout` | | ends the session |
| `GET /api/users` | | `[{name, created, created_by, password_changed, last_login, sessions, keys}]` |
| `POST /api/users` | `{name, password}` | any logged-in user may add users (names: 1-32 of `A-Za-z0-9_.@-`; passwords ≥ 8) |
| `DELETE /api/users/{name}` | | not the last user; ends their sessions, deletes their keys |
| `POST /api/users/me/password` | `{old, new}` | ends the user's other sessions |
| `GET /api/keys` | | `[{id, user, label, prefix, created, last_used, rights}]` (`rights` null: full access) |
| `GET /api/keys/rights` | | what a key can be allowed: `{rights: [{id, group, label}], presets: [{id, label, rights}]}` |
| `POST /api/keys` | `{label, rights?}` | `{ok, key, id, user, label, prefix, created, last_used, rights}`: `key` is shown only here. `rights`: a list of right ids (`tags.view`, `tags.images`, `tags.manage`, `tags.pair`, `aps.view`, `aps.manage`, `activity.view`, `settings.view`, `settings.manage`); left out or null = full access. A key with rights gets 403 (naming the right it needs) outside them; users, keys, passwords and backups always need full access; `/api/events` and `/api/state` carry only what its rights cover |
| `DELETE /api/keys/{id}` | | revoke |

## System

| route | answer |
|---|---|
| `GET /api/version` | `{name: "oepl2-coordinator", version, api: 1, protocol: 2, network, user}`. A cheap way to validate a key |
| `GET /api/state[?events=N]` | everything at once: `{coordinator, channel, tags: [Tag], aps: [AP], oepl1: [Legacy], quiet, pairing, summary, events: [Activity], now}` |
| `GET /api/activity[?mac=&kind=a,b&after=ID&limit=N]` | activity entries, oldest first (in memory, last 1000) |
| `GET /api/settings` / `PUT /api/settings` | `{quiet: {enabled, from: "HH:MM", to: "HH:MM", interval}}` (`POST /api/quiet` with the inner object still works); `{oepl1_compat: bool}`: OEPL1 compatibility (on by default; off: the APs don't answer OEPL1 tags, no OEPL1 AP search, OEPL1 moves refused) |
| `POST /api/backup/export` | `{password}` (8+ characters) | the backup file (`.oepl2backup`, encrypted: scrypt + AES-256-GCM): tags and keys, APs and link keys, users and API keys (not sign-in sessions), settings, the tags' pictures. Full access only |
| `POST /api/backup/inspect` | multipart `file`, `password` | `{backup: {created, coordinator, network, tags, aps, users, images}, current_network}` |
| `POST /api/backup/restore` | multipart `file`, `password` | replaces all of that (the previous files go to `data/pre-restore-<time>/`) and restarts the coordinator: `{backup, restarting: true}` |
| `GET /api/events` | server-sent events, see below |

## Tags

| route | body | notes |
|---|---|---|
| `GET /api/tags` | | `[Tag]` |
| `GET /api/tags/{mac}` | | `Tag` |
| `PATCH /api/tags/{mac}` | `{alias?, interval?, refresh?, clear_after?, clean_every_h?, battery_type?, battery_capacity_mah?}` | interval 5..1800 s (`POST .../settings` is the same). `alias` is also sent to a tag with `supports.name` as its own name (command NAME, spec/06: cut to the tag's `info.name_max`, other characters as `?`); a tag that has a name while `alias` is empty gives it its name at pairing or identify. The tag's view has `name_on_tag` (what the tag holds, from its identify). Refresh (tags with identify TLV 0F): `refresh` the default choice `auto`/`best`/`fastest`/`preview`/`mode:<id>`, `clear_after` a lower burn-in limit (0 = the tag's own, ..255), `clean_every_h` a cleaning REDRAW when the last clearing refresh is older (0 = never). Battery (tags with identify TLV 19): `battery_type` one of the types the tag lists (0 primary cells, 1 NiMH): queued as BATTERY (spec/06), then IDENTIFY, so the tag's new type shows at once; the tag keeps it and announces it at every identify (it is the setting, also after pairing again). `battery_capacity_mah` for the battery-life estimate only (0: the tag's own figure, if any) |
| `POST /api/tags/{mac}/code` | `{code, model?, type_name?}` | pairing code shown on the tag, `xxxx-xxxx-xxxx-xxxx` (the 16th letter is a check letter). An M3 with `supports.label` and no label info: `model` (the label's model code, e.g. `EL075H3BRA`) and `type_name` (≤ 16 plain characters) are written to it once paired |
| `POST /api/tags/{mac}/command` | `{cmd, ...}` | see commands; answers `{ok, item: {id, name, label}}` for queued ones |
| `GET /api/tags/{mac}/queue` | | `[QueueItem]` |
| `DELETE /api/tags/{mac}/queue/{id}` | | cancel an item (an active one may already have reached the tag) |
| `POST /api/uploads` | multipart `file`, or the raw image as body | `{token, width, height}`; kept 30 min in memory |
| `POST /api/tags/{mac}/preview` | `{token \| testcard: true, options: Options}` | `image/png` at the tag's resolution, exactly what it would show. Queues nothing |
| `POST /api/tags/{mac}/image` | `{token \| testcard, options, encrypt: "0"/"1", compress, nodraw, refresh?}` | renders and queues; `{ok, image_id, tag}`. Multipart with `file` + the same fields also works |
| `GET /api/images/{id}.png` | | the preview of a queued/sent image |
| `POST /api/tags/{mac}/firmware` | multipart `file`, `force=1`; or JSON `{id, force}` for a file in the tag firmware library | OTA update (OEPL2_Protocol spec/10), queued. A library file's manifest requirements (`requires`) are checked unless forced. The image is checked for the tag's chip (identify TLV 08) and must be for its build unless forced. Refused while the tag reports its battery too low for updates (CHECKIN TLV 08 state 1 or 2), forced or not. Identical files for several tags share one image id |
| `POST /api/tags/{mac}/nfc` | `{records: [Record]}` | NFC content (tags with an NFC chip that report NFC writing: feature bit 7, or ZBS243 fw ≥ 0012), queued; `{bytes, capacity, summary}` |
| `POST /api/tags/{mac}/led` | `{flashes: [{r, g, b, on_ms, pause_ms}], seconds: n \| null, until_press}` | an LED pattern (tags with identify TLV 11): levels 0..15, on 1..maxOn ms (a flash with all levels 0 is a pause), pause up to 31750 ms (rounded as the tag stores it), at most maxFlashes; `seconds` null = until stopped; `until_press` (default true) = a button or a phone ends it; `flashes: []` = off. Queued; the coordinator sends it again after the tag reboots while it should still run |
| `POST /api/tags/{mac}/segments` | `{groups: [text, ...] \| {large, small, smallest}, icons: [name], inverted}` | a segmented tag (`supports.segments`, the tag's `segments.layout` from identify TLV 17): one text per row of digits (digits; letters, upper and lower case each with its own shape where 7 segments can show the difference; space and `- _ = ° ' " [ ] ( ) ? / |`; a `.` or `,` is the row's decimal point; a leading `1` that doesn't fit uses the row's "1"), right-aligned or aligned on the point; icons by name; `inverted` = white on black. Queued (command SEGMENTS); newer content replaces content not yet sent. The tag keeps it in RAM only: the coordinator sends it again after the tag reboots. The tag view has `segments: {layout, content, pending}`, each content with its `digits` (bits a..g) and icon `mask` |
| `POST /api/tags/{mac}/segments/preview` | the same | `{digits, mask, label}`, or `{error}` while the text doesn't fit. Queues nothing |
| `GET /api/tags/{mac}/debug-bundle` | | a zip for a bug report: README, versions (coordinator, APs with counters), the tag view, its activity with check-in details, the coordinator log lines about it. Keys are removed (debugbundle.py) |
| `GET /api/debug-bundle` | | the same for the whole system: all APs and tags, the last 2000 activity entries and 5000 log lines |
| `POST /api/tags/{mac}/nfc/preview` | `{records}` | size check only: `{bytes, capacity, fits}`, or `{error}` while incomplete |
| `GET /api/pairing` / `POST /api/pairing` | `{open: bool, seconds?}` | the pairing window (default 300 s, then it closes by itself) |

**Commands** (`cmd`): `label` + `model` + optional `type_name` (the label block of an M3 with `supports.label`,
spec/14: write-once; `model` the code printed on the label, `type_name` ≤ 16 plain characters, both sent openly while the
tag looks for a coordinator), `diag` + optional `seconds` (0-3600, default about a minute: the tag shows its diagnostics
screen, then its picture again; tags with `supports.diag`, identify feature bit 11), `boot_update` (replace the
bootloader: tags with `supports.boot_update` whose `info.bootloader.state` is 1, or 3 "update unfinished" after a power
loss, which this finishes; firmware is refused for a tag in state 3; `test_halt` 1-3 is for BOOT_TEST test firmware
only), `use_ap` + `ap` (move the tag to that
AP without a scan), `storage` (storage mode, tags with `supports.storage`: the tag confirms, forgets its key, blanks its
screen and sleeps until its power is removed; the coordinator forgets it at the confirmation), `scan` (look for the strongest AP), `identify`, `reboot`, `unpair`, `measure` (battery now, at
rest and with the radio on; only for tags that report it: identify feature bit 8), `clean` (redraw the picture on
screen with the quickest clearing refresh; tags whose TLV 0F has flags bit0), `set_mac` + `mac`
(16 hex digits, not all 0/F, not in use; needs a tag that reports capabilities, fw ≥ 0010), `rf_wake` + `on`
(only when the tag's caps include RF wake), `redraw` + `icons` (a list of `no-signal`, `battery`; empty = as
normal; tags that report it (`supports.redraw`: feature bit 6, or ZBS243 fw ≥ 0017): the stored image again with those icons added, to check their placement), and the immediate `forget` (drop the record) and `cancel_image`. `unpair` takes `forget_after`: `"confirmed"` drops the record when the tag
confirms the unpair (or after 24 h without that), `"sent"` also after 3 check-in intervals without a confirmation; the Tag
then carries `forget_pending: {item, mode, queued, until}`, and cancelling that queue item keeps the tag.

**Record** (`ndef.py`): `{kind, ...}` with kind `url` {url}, `text` {text, lang}, `contact` {name, org, title, phone,
email, url, address, note}, `wifi` {ssid, password, auth: wpa2|wpa3|wpa|open}, `phone` {number}, `email` {to, subject,
body}, `sms` {number, body}, `geo` {lat, lon, label}, `app` {package} (Android application record). A phone acts on
the first record. The result arrives with the tag's next check-in (`nfc_info.result`, activity kind `nfc`).

**Options** (all optional): `fit` `cover`/`contain`/`stretch`; `scale` 0.1..8 (1 = fitted); `offset_x`, `offset_y`
-1..1 (-1 = left/top edge, 1 = right/bottom); `rotate` 0/90/180/270; `brightness`, `contrast`, `saturation`
-100..100; `dither` `fs` (default) / `atkinson` / `ordered` / `none`; `accents` false = black and white only.

### Tag

```jsonc
{
  "mac": "0000021c0a0b0c11", "alias": "kitchen", "name": "kitchen",     // name = alias or MAC
  "state": "paired",          // paired | pending (wants to join) | accepting (code entered)
  "status": "online",         // online | late | offline | unpaired | pairing | transferring | refreshing | updating | fault
  "late_s": null,             // seconds overdue (status late), "expected_interval": what the tag runs with
  "hw": 1, "hw_name": "2.9\" BWR (SSD1619)", "board": "M2_ZBS_29_SSDVAR_BWR", "type": "296×128 BWR",
  "width": 296, "height": 128, "colors": [[255,255,255],[0,0,0],[255,0,0]],
  "fw": 16, "fw_hex": "0010",
  "interval": 30, "effective_interval": 30, "reported_interval": 30,
  "image_id": 128,            // on screen
  "pending_image": {"id": 129, "active": true} | null,
  "pending_firmware": {"version": 17, "build": "..."} | null,
  "queue": [QueueItem], "progress": {"image_id", "blocks", "done", "requests", "retries", "started", "complete"} | null,
  "refreshing": {"image_id", "since", "kind"} | null,
  "first_seen": 0.0, "last_seen": 0.0, "paired_at": 0.0,
  "ap": "02aa00fffe000001", "ap_name": "c6", "channel": 20,
  "rssi": -45, "lqi": 10, "tag_rssi": -46, "tag_lqi": 64, "rssi_by_ap": {"02aa00fffe000001": -45},
  "signal": {"rssi_up": -45, "rssi_down": -46, "worst": -46, "bars": 4, "level": "good"},
  "battery": {"kind": "voltage", "mv": 2950, "low": false, "text": "2.95 V"},
  "battery_mv": 2950, "temp": 21,
  "caps": 37, "cap_names": ["battery_voltage", "rf_wake", "render_done"],   // null: tag doesn't send TLV 04
  "wake": "timer", "last_wake_reason": "timer", "last_reset_reason": "power-on", "last_boot": 0.0,
  "rf_wake": {"supported": true, "enabled": false}, "nfc": false,
  "nfc_info": {"addr": 85, "chip": "NTAG I2C 1k", "ndef_bytes": 864, "cc": "e1106d00", "writable": true,
               "last": {"summary", "bytes", "written", "ok"}, "result": {"status", "ok", "bytes", "text"}} | null,
  "supports": {"redraw": true, "nfc_write": false, "measure": false},   // from identify features (older ZBS243 fw: its version)
  "battery_loaded_mv": 2780,  // CHECKIN TLV 08: the supply with the radio on (null: the tag does not send it)
  "battery_at": 1798537275.1, // when the tag last sent a measurement (TLV 10)
  "power_state": {"code": 0, "text": "normal"},
  "led": {                    // identify TLV 11 (null without): an LED the coordinator can drive
    "info": {"mask": 7, "colours": ["red", "green", "blue"], "max_on": 15, "max_flashes": 7,
             "energy": {"wake_nC": 130, "lit_uA": 450, "red_uA": 4100, "green_uA": 2300, "blue_uA": 1700}},  // energy: optional
    "state": {"code": 1, "text": "running", "at": 1798537275.1},   // CHECKIN TLV 0A; 0 off, 2 ended by a button/phone, 3 low battery or no network
    "pattern": {"flashes": [...], "seconds": 300, "until_press": true, "set_at": ..., "until": ..., "active": true, "pending": false,
                "on_per_hour_ms": 16000,
                "cost": {"avg_uA": 1.39, "mah_per_year": 12.2, "percent_cr2450": 2.0}}},  // cost: only with the tag's energy model (info.energy)
  "power": {"sleep_uA": 1.9, "checkin_uC": 120.0,           // identify TLV 12 (null without): the tag's own energy use
            "baseline": {"avg_uA": 5.9, "mah_per_year": 51.7}},   // at its effective interval
  "battery_type": {"current": 1, "name": "NiMH", "pending": null,    // identify TLV 19 (null without); pending: a BATTERY queued
                   "types": [{"type": 0, "name": "primary cells", "text": "...", "capacity_mah": null, "low_mv": 2450,
                              "no_update_mv": 2200, "empty_mv": 2000}, ...],
                   "capacity_mah": 1900, "tag_capacity_mah": null},   // the user's figure; the tag's for its type
  "energy": {"avg_uA": 8.45, "mah_per_year": 74.1,       // battery-life estimate (led.estimate; null without TLV 12):
             "parts": {"checkins_uA": 5.73, "pictures_uA": 2.72},   // TLV 12 at the effective interval; pictures (TLV 1A)
             "pictures_per_day": 4.0, "picture_mC": 58.7,  // over the last 14 days (a segmented tag's content counts)
             "refresh_known": true, "energy": {...},      // false: the tag's TLV 1A has no refresh for the mode used
             "capacity_mah": 1900, "months": 307.8},      // months: null without a capacity. LED patterns not counted
  "buttons": [1, 2],          // identify TLV 10: the buttons the tag has (null: not reported)
  "fw_update": {"id": "3f2a…", "version": "0020", "name": "oepl2-zbs243-M2_ZBS_29_SSDVAR_BWR-0020.bin",
                "blocked": null},   // newer firmware in the library for this tag's build; blocked = why not yet (requires)
  "ota_url": null,            // identify TLV 09: the tag's own firmware URL
  "wake_button": 1,           // the last check-in was a wake by this button (CHECKIN TLV 05 third byte), else null
  "last_button": {"n": 1, "at": 1798537275.1},  // the last button wake seen
  "refresh": {                // identify TLV 0F (null without it): OEPL2_Protocol spec/09
    "modes": [{"id": 3, "caps": 0, "cap_names": [], "inks": 3, "time_s": 2.3, "max_row": 10, "t_min": 0, "t_max": 50}],
    "sequence": true, "redraw_opts": true, "choice": "auto", "clear_after": 0, "clean_every_h": 24,
    "last": {"mode": 3, "time_s": 2.3, "since_clear": 4, "at": 1798537275.1},  // CHECKIN TLV 09
    "last_clear_at": 1798530000.0},  // TLV 08 state: 1 too low for firmware updates, 2 battery empty, the tag switched itself off
  "epd_state": null, "note": null,
  "mac_change": {"to", "queued", "sent", "item"} | null, "previous_macs": [],
  "info": {...},              // the identify packet (OEPL2_Protocol spec/07)
  "last_checkin": {...}       // every field of the last CHECKIN, as in the activity details
}
```

- **status:** `late` (needs attention) = no check-in for 1.5 × the interval the tag runs + 15 s; it shows up as an
  alert. `offline` = no check-in for 3 × that interval + 30 s. `transferring` = the tag is fetching
  the head of its queue. `refreshing` = the transfer completed and the tag is drawing; it ends when the tag reports
  the image on screen (TLV 06 or the image id), or after 180 s.
- **battery.kind:** `voltage` (caps 0x01, SoC gauge), `level` (caps 0x02: only `OK`/`low`), `legacy` (no caps, old firmware: the
  voltage as reported, clipping at 2.6 V), `unknown`.
- **signal:** the round trip is the weaker direction. `good` ≥ -65 dBm (3 bars, 4 from -55), `fair` -65..-78
  (2 bars), `poor` < -78 (1 bar).

### QueueItem

`{id, kind: "command"|"image"|"firmware"|"nfc", name, label, queued, seq, active, active_since, image_id?, size?, args?, fw?}`.
The head is `active`: the APs hold it and hand it to the tag at its next check-in. It is removed when the tag
confirms it (commands: the acknowledged sequence number; reboot/unpair/set_mac: once sent; images: the image on
screen), and the next item becomes active. The queue is kept in `data/state.json`. A newer image replaces a queued
one (in place).

## M3 setup wizard (draft, OEPL2_Protocol spec/14)

For a Solum M3 whose infopage was erased: its firmware starts in setup mode (MAC `00005354xxxxxxxx`) and asks to join
with the JOIN_REQ flag SETUP. Such a tag never shows up as a normal new tag.

| method | path | what |
|---|---|---|
| GET | `/api/setup` | `{armed, remaining, pairing_open, next_accept_in, heard: [{mac, rssi, ap, ago, count}], sessions: [Session]}` |
| POST | `/api/setup/arm` | `{on}`: wait 10 minutes for one setup tag (opens the pairing window); `on: false` stops |
| POST | `/api/setup/pick` | `{mac}`: accept this setup tag (setup code, key id 3, check-ins every 3 s); one per 5 minutes |
| POST | `/api/setup/{mac}/label` | `{label, manual?}`: the 12 digits on the tag's label: checked, and the infopage templates of its type. A type nobody knows, a tag with a factory infopage (SETUP_REPORT), or `manual: true` goes to `describe` |
| POST | `/api/setup/{mac}/stage` | `{template}`: stage that template with the label's id bytes; the tag draws its test card |
| POST | `/api/setup/{mac}/commit` | the card was right: the tag writes the infopage, then reboots on it for a self-test |
| POST | `/api/setup/{mac}/finish` | after the self-test: the tag leaves setup mode and starts with its real MAC, unpaired |
| POST | `/api/setup/{mac}/abort` | leave setup mode without writing anything more |
| POST | `/api/setup/{mac}/buttons` | `{seconds?}` (3-30, default 10): the tag watches its button pins (WATCH_PINS) while the user presses the buttons; the pins come back as `pins_seen` |
| POST | `/api/setup/{mac}/blink` | three white flashes on the tag's LED pins (BLINK), for the user to confirm; `blinked` when done |
| POST | `/api/setup/{mac}/describe` | `{colours: BW/BWR/BWY/BWRY, width?, height?, mm_w?, mm_h?, buttons, led, model?, type_name?}`: what the user knows; the first try (driver, size) is drawn |
| POST | `/api/setup/{mac}/feedback` | `{seen: nothing/garbage/stripes/half/card}`: what the try showed; the next try, or the ruler card after `card` |
| POST | `/api/setup/{mac}/measure` | `{right, right_ticks, bottom, bottom_ticks, left, top, corner1: tl/tr/bl/br, mirrored}`: read off the ruler card |
| POST | `/api/setup/{mac}/confirm` | `{good}`: the test card with the measured settings is right (then identify and a picture), or measure again |
| POST | `/api/setup/{mac}/image` | `{corner: tl/tr/bl/br}`: where the coordinator's picture has its coloured block; then `confirm_card` and `commit` |

Session: `{mac, state, phase, step, status: {op, step, state, err}, label, templates: [{index, name, stype, type}],
template, infopage (hex, 128 bytes), error, started, last_heard, manual?: {desc, cfg, family, tries, resolutions,
history, pattern}, stock?: {controller, colours, width, height, buttons, stype, label_used}, probe?: "ssd"/"uc"/"none"
(PROBE, sent when the manual flow starts: which drivers come first; "none": the display's BUSY line floats),
pins_seen?, watching, blinked, share_url? (at the self-test of the manual flow: a prefilled GitHub issue with what was
found, without the MAC, for the user to open and send)}`. Phases: `joining`,
`label`, `template`, `card`, `confirm_card`, `commit`, `selftest`, `confirm_selftest`, `leaving` / `aborting`; the
manual flow `describe`, `attempt`, `feedback`, `measure`, `confirm_manual`, `identify`, `image`. A session not heard for 10 minutes is
forgotten.

## Access points

| route | body | notes |
|---|---|---|
| `GET /api/aps` | | `[AP]` |
| `GET /api/aps/candidates` | | USB-attached APs not registered yet |
| `POST /api/aps` | `{port, name}` | set up a USB AP from the candidates: new link key, free channel |
| `POST /api/aps/ip-probe` | `{ip}` | what answers at an IP address: `{probe: {kind: "oepl1" \| "bridge" \| "none", ip, ...}}`. An OEPL1 AP: `env, version, board, supported, reason, alias, radio, radio_fw, radio_mac, channel`; one running the OEPL2 S3 firmware (`bridge`): `device, marker, version, board, wifi, c6, link, target` (`socket://ip:6638`) |
| `POST /api/aps/oepl1-migrate` | `{ip, name?}` | move the OEPL1 AP there (ESP32-S3 with an ESP32-C6, a supported board) to OEPL2: it downloads the OEPL2 S3 firmware (a `bridge` file in the AP firmware library) from `/migrate/<token>.bin`, restarts, writes OEPL2 to its C6, and the coordinator claims the C6 over `socket://ip:6638`. `{job}`. It can only be undone by flashing OEPL1 by hand |
| `GET /api/aps/oepl1-found` | | the OEPL1 APs on the coordinator's own subnets (asked at startup and every 30 minutes, as OEPL1 APs find each other: UDP 16033, multicast 239.10.0.1 and broadcast): `{scanned_at, scanning, error, aps: [{ip, alias, channel, tags, radio_version, probe: (as ip-probe), job: (as oepl1-migrate) \| null}]}` |
| `POST /api/aps/oepl1-found/scan` | | look again now (about 3 s, then each AP found is probed): as `GET` |
| `GET /api/aps/oepl1-migrate` | | the moves: `[{ip, name, state, step, percent, firmware, error, mac, started, env}]`; state `starting, downloading, installing, restarting, radio, claiming, done, failed` |
| `POST /api/aps/probe` | `{target}` | what the AP at a path says before a session (CONFIG_GET): `{ap: {target, mac, has_psk, claimable, fw, chip}}`; `claimable` = no link key and within 10 minutes of power-on |
| `POST /api/aps` | `{target, psk?, name, claim?}` | add by path: `/dev/...` or `socket://host:port` (`tcp://` too). With `psk` (32 hex digits) the AP is only registered, its MAC read from its HELLO. With `claim: true` an AP without a key is claimed over that link: the link key by X25519 (OEPL2_Protocol spec/12 "Provisioning"); the web UI warns first. Without either, a serial AP is set up on USB |
| `GET /api/aps/{mac}/scan` | | the last channel measurement: `{ap, channel, choosable, other_aps: {channel: name}, fixed, groups, state (running/done/stopped/failed), started, channels, expected_s, auto, applied, recommendation: {channel, why, ranked}, results: [{channel, own, busy_share, share: {zigbee, thread, oepl2, other}, frames_per_s, avg_dbm, max_dbm, hist, listen_ms, samples, busy, zigbee/thread/oepl2: {frames, airtime_us, max_dbm}}]}` (OEPL2_Protocol spec/12 "Channel measurement") |
| `POST /api/aps/{mac}/scan` | `{channels?, per_channel_ms?, apply?}` | measure channels (default all 11..26; AP fw 030D+). With tags the AP keeps them served, so it takes minutes; `apply`: switch to the recommended channel afterwards, only while the AP has no tags and its channel isn't set by hand. A newly added AP measures and chooses by itself |
| `DELETE /api/aps/{mac}/scan` | | stop a running measurement |
| `PATCH /api/aps/{mac}` | `{alias?, rf_enabled?, target?, tx_power?, channel?, paused?}` | `paused: true` closes the link and makes no connection attempts until `false` (another program needs the AP's port, e.g. a bootloader recovery through a TCP bridge; the AP view says `paused`); `channel`: one of 15, 20, 25, 26 that no other AP uses, or another AP's with `share: true` (the AP gets it with a new session; its tags find it by scanning; a channel set here is "fixed": no automatic choice afterwards, the AP view says `channel_auto: false`), or `"auto"`: the coordinator chooses again after the next measurement; rename; switch its radio (`M_RF_ENABLE`, re-sent at every connect); move to another path (keeps the key); `tx_power` in dBm (-24..20, default 10): AP fw >= 0308 applies it at once (`M_TX_POWER`), older ones with a reconnect. The AP view has `tx_power`, `tx_power_applied` (what the radio reports) |
| `DELETE /api/aps/{mac}` | `?release=1` | remove the AP. With release (AP fw 0312+, connected): first RELEASE (spec/12): the AP erases its link key and restarts, claimable by another coordinator for 10 minutes; `{released: true}`. If the AP doesn't confirm, nothing is removed (an error says why) |
| `POST /api/aps/{mac}/pace` | `{gapq, ack}` | benchmark override (null = the tag's own) |
| `POST /api/aps/{mac}/update` | `{file}` | AP firmware update over its link (AP fw ≥ 0303); progress in the AP's `ota` |
| `GET /api/aps/{mac}/stats` | | cache and key counters (cumulative), OEPL2_Protocol spec/12, EV_STATS |
| `GET /api/aps/firmware` | | `{files: [FwFile], aps: {mac: {marker, fw, compatible: [file id]}}, sources, last_fetch}` |
| `PUT /api/aps/firmware/sources` | `{sources: [url]}` | release sources: GitHub repository, manifest `.json`, `.bin` URL (https) |
| `POST /api/aps/firmware/fetch` | | check the sources now, for AP and tag firmware: `{report: [{source, new, errors, kind?}]}` (tag entries have `kind: "tag"`) |
| `GET /api/firmware/tag` | | the tag firmware library: `{files: [{id, name, chip, build, version, version_hex, sha256, size, source, requires, blocked}], sources, tag_urls: [{url, domain, allowed, tags, in_sources}], domains, auto_check, last_check, last_fetch}` |
| `POST /api/firmware/tag` | multipart `file` | add a file to the tag firmware library (checked as OEPL2 tag firmware for one of the chips) |
| `DELETE /api/firmware/tag/{id}` | | remove a library file |
| `POST /api/firmware/tag/cleanup` | | keep the newest per build (and the newest from the release sources); remove the rest: `{removed: [name]}` |
| `DELETE /api/firmware` | | remove every downloaded and uploaded firmware file, AP and tag (local builds stay, and the tag files an OEPL1 migration in flight needs): `{removed, kept}` |
| `PUT /api/firmware/domains` | `{domain, allowed}` | allow (or stop allowing) firmware from tags' own URLs (identify TLV 09) on a domain. A tag's URL is only used for that tag's own build |
| `PUT /api/firmware/auto_check` | `{on}` | check the sources once a day (default on; the first check comes 10 minutes after start). Nothing installs by itself |
| `POST /api/aps/firmware/upload` | multipart `file` | add a file (must be OEPL2 AP firmware) |
| `DELETE /api/aps/firmware/{id}` | | a downloaded or uploaded file |
| `POST /api/aps/firmware/cleanup` | | keep the newest per chip, link and kind (update and full images apart); remove older downloads and uploads: `{removed: [file]}` |
| `GET /api/usb` | | Espressif USB serial/JTAG devices: `{port, usb_mac, state: registered\|oepl2\|unknown\|flashing, mac?, chip?, fw?, flash?}` |
| `POST /api/usb/flash` | `{port, file, name?}` | write a full image (esptool), then set the device up as an AP; progress in `flash` |

AP: `{mac, name, alias, provisioned_name, target, path, link: "serial"|"tcp", up, rtt_ms, error, chip, fw, channel,
rf_enabled, clients, tags, fw_num, max_tags, chunk_cache_kb, free_heap, keys, on_trial, ota_capable,
ota: {state: running|rebooting|done|failed|rolled back, sent, total, file, error, message}, stats, bridge}`.
`bridge`: for an AP behind TCP with a side channel on port 6639 (the OEPL2 S3 firmware of an S3+C6 AP;
OEPL2_AP_Firmware docs/side-channel.md), what it says of itself: `{connected, since, host, name, marker, mac, wifi, ip,
rssi, hotspot, radio: {state, version, percent}, link: {connected, peer}, uptime}`; else null. The coordinator sends
that AP's screen its name, status, channel and tags every 10 s.

FwFile: `{id, sha256, file, path, source: local build|download|upload, kind: app|full|bridge, chip, link, version,
size}`. `bridge`: the S3 firmware of an S3+C6 AP (chip `s3`, `link` its board), only used to move an OEPL1 AP to
OEPL2; never offered as AP radio firmware.

**OEPL1 bridge** (oepl1.py; OEPL2_Protocol spec/13):

| route | body | notes |
|---|---|---|
| `GET /api/oepl1` | | `{enabled, tags: [Legacy]}` (tags empty while off) |
| `PUT /api/oepl1` | `{enabled}` | "Show OEPL1 tags": on = the APs answer OEPL1 tags, they are listed and can be migrated |
| `POST /api/oepl1/{mac}/migrate` | `{build?}` | offer OEPL2 firmware to it (needs a build for its board; OEPL1's battery reading is not used, it isn't reliable). `build`: one of the entry's `choices` (boards whose variants OEPL1 doesn't tell apart, e.g. the 1.54" SSDVAR / SSDVAR2); default the first |
| `DELETE /api/oepl1/{mac}` | | remove it from the list (refused while it is being migrated); it comes back when it is heard again |
| `DELETE /api/oepl1` | | clear the list, except tags being migrated: `{removed}` |
| `DELETE /api/oepl1/{mac}/migrate` | | withdraw the offer |

Legacy (OEPL1 tags heard): `{mac, first_seen, last_seen, ap, channel, rssi, lqi, last_type, battery_mv?,
hw?, hw_name?, wake?, caps?, fw?, tag_channel?, oepl2_build, can_migrate, why_not, migration: {state: offered|transferring|
applying|refused|cancelled, build, fw, blocks, blocks_done, error?}}`. The snapshot carries `oepl1` (this list) and
`oepl1_enabled`; the event stream sends both when they change.

## Events (server-sent events)

`GET /api/events` streams `text/event-stream`. Authenticate with the cookie or a bearer key (EventSource in a
browser sends the cookie; other clients set the header). Options: `?kinds=tag,activity` to filter,
`?snapshot=0` to skip the initial state.

| event | data |
|---|---|
| `snapshot` | the same object as `GET /api/state` (first, unless `snapshot=0`) |
| `tag` | a complete `Tag` whenever anything in it changed (checked every second) |
| `tag_removed` | `{mac, moved_to?}` (forgotten, or its MAC changed) |
| `tag_new` | `{mac}`: a new tag asked to join (only while the pairing window is open) |
| `ap` / `ap_removed` | a complete `AP` / `{mac}` |
| `summary` | `{aps_total, aps_online, aps_rf_off, tags_total, tags_online, tags_unpaired, tags_waiting_outside, queued_items, alerts: [{level, text, mac?, ap?}]}` |
| `pairing` | `{open, until, remaining, opened_at, duration}` |
| `settings` | `{quiet}` |
| `oepl1` | the complete legacy list |
| `activity` | `{id, t, mac, name, kind, level, text, details?}`. kinds: `checkin`, `join`, `pair`, `image`, `queue`, `tag`, `ap`, `oepl1`, `settings`, `info`; levels `info`/`warn`/`error`. Check-ins carry every field in `details` |

Every event has an increasing `id:`. A `: keepalive` comment comes every 15 s; the stream ends when the session or
key is revoked, or when the client falls more than 1000 events behind (it should reconnect and take the new
snapshot).

## Notes for a Home Assistant integration

- Config flow: ask for the URL and an API key, validate with `GET /api/version`.
- Subscribe to `/api/events` (with `?kinds=tag,ap,summary,pairing`), seed from the `snapshot` event, and treat the
  `mac` as the unique id (follow `tag_removed.moved_to` for MAC changes).
- Entities per tag: status, battery (`battery.mv` when `battery.kind` is `voltage`, a binary "low" otherwise),
  signal (`signal.worst`), last seen, image on screen (`/api/images/{image_id}.png`, with the key), last wake/reset
  reason. Services: send an image (`/api/uploads` + `/image`), commands, pairing window.
