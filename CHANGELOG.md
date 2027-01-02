# Changelog

The coordinator's versions (`VERSION` in `coordinator/version.py`). Each release's notes are its section here.

## 2.12.0

A reworked web UI, backups and API key rights.

- **A tag's panel** (click a tag): its pictures, when it was last seen and when its next check-in is due, and *Check in
  every* right below them; then its settings and commands, and sections for Display, Battery, LED, NFC, Radio,
  Firmware and About. Expert options only show in expert mode.
- **Battery life calculator:** how long the cells last with 12 pictures a day, for each check-in interval (tags that
  report their power figures; the capacity from the tag or what you enter).
- **The image dialog** opens with the picture the tag shows now.
- **Access points as cards or a list** (columns you choose and size, remembered by your browser), and **an AP's
  panel** (click the AP) with its radio, connection, firmware, tags and statistics.
- **Choosing an AP's channel yourself:** *Automatic*, or 15, 20, 25 or 26; sharing a channel with another AP after a
  confirmation.
- **Backups:** *Settings → Backup* downloads one file, encrypted with a password you choose, with the tags and APs and
  their keys, users, API keys, settings and the tags' pictures. *Restore…* shows what it holds, replaces everything,
  keeps the old files and restarts the coordinator.
- **API key rights:** a key can get full access, or only what you choose, grouped by page (for example *See tags and
  send images*). Existing keys keep full access.
- **OEPL1 compatibility** (*Settings*, on by default): off hides every OEPL1 option and stops the OEPL1 access point
  search.
- **Cleaning up firmware libraries:** a trash can on the tag firmware library, *Clean up* in the AP firmware library:
  the newest of each stays.
- **Moving an OEPL1 AP** that can't reach the coordinator (a firewall, client isolation on the WiFi) now stops within
  a minute and says why; the AP stays on OEPL1.
- *Add it* for an AP (By IP) whose radio is still starting stays clickable and asks the AP again.
- Fixed: in *Settings*, revoking an API key opened one confirmation per earlier visit to the page (the second said
  "no such key"); every page had this kind of leftover.
- Fixed: searching on the dashboard jumped to *Tags* at the first letter; it now waits for a pause and opens *Tags* or
  *Access points*, whichever has matches.
- Fixed: the OEPL1 access points panel was hidden until one had been found, and with it *Look again*.

## 2.11.0

- **OEPL1 access points are found on the network.** The coordinator looks for them the way they find each other
  (at startup, every 30 minutes, and on *Look again*), and lists them on the *Access points* page under **OEPL1
  access points on your network**: board, OEPL1 version, channel, tags. A supported one moves to OEPL2 with **Move
  to OEPL2…** and one confirmation (or all of them at once); the first time one is found there is an entry in
  *Activity*. It only finds APs on the coordinator's own subnets: one behind a router is still added *By IP*. In
  Docker it needs host networking (the default in `docker-compose.yml`).
- **Two more OEPL1 access points can move:** the Mini AP v4 and the C6 Nano AP, besides the yellow AP (their S3
  firmware comes with AP firmware 0313).
- Windows installer: the firewall option now also lets OEPL1 APs answer the search (UDP 16033).
- Fixed: during a move the *Access points* page could show an empty extra AP card until it was reloaded.
- Fixed: removing an AP while its channels were being measured made one housekeeping round fail.

## 2.10.0

- **Windows installer** (`OEPL2-Coordinator-Setup-2.10.0.exe`, attached to the release; not signed yet, so Windows
  warns: *More info*, *Run anyway*): the coordinator as a Windows service with its own Python, the data in
  `C:\ProgramData\OEPL2 Coordinator\data` (only SYSTEM and Administrators may read it), a Start menu link to the web
  UI, and optionally a firewall rule. Updating: run a newer installer; the data stays. Built, installed and checked by
  CI on Windows for every change; ready for code signing (SignPath) once that is set up.
- **Moving an AP to another coordinator:** *Remove* now offers **Release it**: the AP (firmware 0312 or later)
  erases its link key and restarts, and another coordinator can claim it within 10 minutes (*Add access point, By
  path*, no link key). Before, only a reflash or USB could do that. API: `DELETE /api/aps/{mac}?release=1`.
- The coordinator's tests also run on Windows.

## 2.9.1

- **Docker:** the coordinator as a container image, `ghcr.io/openepaperlink/oepl2-coordinator` (amd64 and arm64),
  with a `docker-compose.yml`: host networking, the data in a volume, the time zone for quiet hours, and the lines
  for access points on USB (Linux hosts). See the README and the user guide ("Installing with Docker").
- **Access points on USB are known by their serial number:** without `/dev/serial/by-id` (in a container, on
  Windows or macOS) the coordinator finds them through their USB id and keeps them as `usb:<serial number>`; an AP
  kept under a by-id path is found by its serial number where that path isn't there. `COMn` is accepted as a path.
- **Options from the environment:** `OEPL2_HOST`, `OEPL2_PORT`, `OEPL2_DATA`, `OEPL2_CHANNEL`, and the new
  `--public-url` / `OEPL2_PUBLIC_URL`: how the network reaches the coordinator (behind NAT or a port mapping), for
  the download an OEPL1 access point makes when it is moved to OEPL2.

## 2.9.0

- **Battery type** (expert settings, for tags whose firmware reports one: identify TLV 19): primary cells or NiMH.
  Any tag can be wired to NiMH cells; the setting gives the tag its own NiMH thresholds (the low-battery icon comes
  on later). The tag keeps the type itself and reports it at every identify, so after pairing again the coordinator
  knows it. A change shows within a minute: the coordinator asks for an identify after the tag acknowledged it.
  Firmware with it: ZBS243 002E, nRF52811 0249, 88MZ100 0122, EFR32xG22 0403 (branch `oepl2`).
- **Battery life** in the tag's details: the average current and mAh a year from what the tag says it uses
  (identify TLV 12; TLV 1A for pictures: per KB, per picture, the refresh) and the pictures of the last 14 days, and
  how long a battery lasts with the capacity given in the expert settings. An estimate from the maker's measurement
  at room temperature: LED patterns and the cold are not in it, and figures a tag doesn't report are left out (it
  says so).
- The channel scan stores its recommendation before it shows as done.
- API: `PATCH /api/tags/{mac}` `battery_type`, `battery_capacity_mah`; the tag view's `battery_type`, `energy`
  (docs/api.md).

## 2.8.0

- **Moving an OEPL1 access point to OEPL2** from the web UI: *Add access point → By IP*. Enter the AP's address and
  the coordinator shows what runs there. For a supported OEPL1 AP (an ESP32-S3 with an ESP32-C6 radio; for now the
  yellow AP, `ESP32_S3_16_8_YELLOW_AP`), it offers the move, with a warning first: the move can only be undone by
  flashing OEPL1 by hand. The AP downloads the OEPL2 S3 firmware from the coordinator through OEPL1's own
  update, restarts and rejoins the same WiFi, then writes OEPL2 to its C6. The coordinator then claims the C6 over
  TCP (`socket://<ip>:6638`). The progress shows step by step. The S3 firmware comes from the AP firmware library
  (kind `bridge`: `oepl2-bridge-s3-<board>-<version>.bin` from an AP firmware release, or uploaded); it is never
  offered as radio firmware. An AP that already runs the OEPL2 S3 firmware is added from the same dialog.
- **The AP's own screen:** an AP behind TCP that has a side channel (TCP port 6639, plain text; the OEPL2 S3
  firmware has one) gets its name, status, channel and tags from the coordinator every 10 s. Its WiFi, address and
  radio state show on its card.
- **S3 firmware updates** of such an AP from its card (*Update S3 to …*), when the library has a newer one for its
  board. The radio keeps its session while the S3 restarts.
- API: `POST /api/aps/ip-probe`, `POST`/`GET /api/aps/oepl1-migrate`, `POST /api/aps/{mac}/bridge-update`; the AP
  view has `bridge`, `bridge_update`, `bridge_job` (docs/api.md).

## 2.7.2

- **A LED pattern a tag refuses** (on a low battery it acknowledges the pattern and reports LED state 3 in the same
  check-in) no longer shows as running.
- **The Hardware column:** a tag whose hardware type the coordinator's table doesn't know is named by the firmware
  build it announces (identify TLV 0B), not "unknown". The EFR32xG22 build `OEPL_UNI` shows as "Universal SiLabs
  firmware".

## 2.7.1

- **A tag of a chip the coordinator doesn't know** needs nothing new in the coordinator: its firmware is checked by
  what every OEPL2 image carries (the marker and the build) and by the largest image the tag says it takes (identify
  TLV 18, FW_MAX). Without FW_MAX such a tag is offered no firmware. Its chip comes from its OTA type
  (`oepl2-<chip>-<build>`); it is no longer taken for a ZBS243. First used by the EFR32xG22 tag.
- **A tag that reports no image stored** (after unpairing and pairing again) no longer shows its old picture.

## 2.7.0

- **Typing a pairing code:** the dash appears as soon as a group of four is complete.
- **A tag's picture** (its card, its list thumbnail, the details drawer) opens what changes it: the image upload, or
  the Segments dialog for a segmented tag. Details are still a click on the rest of the card or row.
- **The segmented tag** (Solum SLT-EM007 UK, ZBS243 firmware 002C, build `SEG_UK`):
  - Pairing with its 16-digit code (15 digits and a check digit; the code field takes letters or digits).
  - Content as text per row plus icons, right-aligned or on the row's decimal point, black on white or white on
    black: `POST /api/tags/{mac}/segments` (and `/segments/preview`), and a *Segments…* dialog with a live preview in
    the web UI. The tag's card, its list row and the dialog show a picture of the display as it looks. Upper and
    lower case each get their own 7-segment shape where the segments allow it (H h, U u, O o, C c, N n, I i, A a, E e,
    L l...). A row takes no character it couldn't show. Content is sent again after the tag restarts.
  - Firmware updates only to a tag that reports how large an image it takes (identify TLV 18, FW_MAX), and never a
    bigger one. No pictures and no NFC (the tag has no flash for them).
  - See docs/api.md and OEPL2_Protocol spec/06 (command 19 SEGMENTS) and spec/07 (identify TLVs 17 and 18, feature
    bit 14).

## 2.6.1

- **A bootloader update cut short by a power loss** (nRF52811 0246 and later report it as bootloader state 3,
  "update unfinished"): no firmware is sent to such a tag, since nothing on it could install it, and the tag's
  Bootloader action finishes the update.
- `boot_update` takes an optional `test_halt` (1-3), only for test firmware built with BOOT_TEST: it stops the update
  at a chosen point for a power-cut test.

## 2.6.0

- **The M3 setup wizard measures the tag** (nRF52811 0245 and later):
  - When a type is set up by hand, the tag reads its display's BUSY line first, and the drivers of that kind
    (SSD16xx-style or UC-style) are tried first. A line that floats is reported: nothing answers, check the
    display's flex cable.
  - *Find the buttons:* the tag watches its button pins while you press each button; the ones it sees tick
    "has buttons". *Flash the LED:* three white flashes, for you to confirm.
- **Share what the wizard found:** at the end of a type set up by hand, a link opens a prefilled GitHub issue for the
  firmware with the model code, the settings, every try and what it showed, the factory infopage and the display
  block written (without the tag's MAC), and what the tag measured. You add photos and send it; the coordinator
  itself sends nothing.
- **More model codes:** the Silabs families F5 and F6, the ink digit 4 (four colours).

## 2.5.1

- **Fixed: no names to nRF52811 tags on 0241 to 0244.** Their firmware kept the tag's name in the record of image slot
  1, so a name they reported was that record's bytes, and a name sent to them overwrote it. A tag name that isn't
  printable ASCII now counts as no name. Update those tags to 0245; a garbage name taken over from one of them can be
  cleared in the tag's settings.

## 2.5.0

- **The tag's own name** (tags with feature bit 13: nRF52811 0243, 88MZ100 0119, ZBS243 002B and later): the name you
  give a tag is sent to it as well (cut to what the tag keeps: 20 characters, 19 on a ZBS243), and the tag shows it
  on its "AP Found" and diagnostics screens. A tag that already has a name, paired with a coordinator that has none
  for it, gives it its name. When both have one, the coordinator's wins. The tag drawer shows the name on the tag.
- **Model codes** from more Solum labels: the families H4 and F3 (the latter on a tag whose label says "Silabs"),
  the housing letter is the front bezel's colour (B black, W white), revision A or C.

## 2.4.0

- **M3 setup wizard** (Tags, *Set up an M3…*; nRF52811 firmware 0240 and later): a Solum M3 whose factory data
  (infopage) was erased, or of a type the firmware doesn't know, starts in setup mode and pairs with the wizard.
  - A known type: from the MAC on its label, the wizard offers the infopage templates of that type; the tag draws a
    test card with the one you pick, writes it once you confirm, restarts on it and draws the card again.
  - A type nobody knows (or *My tag's type isn't listed*): you give the colours and the resolution or the visible size
    in mm. The wizard tries the firmware's display drivers and sizes, and asks what the tag shows each time (nothing,
    noise, stripes, half the screen, the card). Then a ruler card for the size and offsets, a check of the
    orientation, and a check with a picture from the coordinator. It writes a *display block* the firmware reads in
    place of the factory fields, so the tag works with any coordinator.
  - A tag that still has its factory infopage keeps it: the wizard fills in its resolution, colours and buttons, tries
    its controller's driver first, adds only its own blocks, and refuses a label MAC that isn't this tag's.
  - At most one setup tag every 5 minutes, only while the wizard waits for one. API: `/api/setup/...` (docs/api.md).
- **Label info:** the model code printed on an M3's label (e.g. `EL075H3BRA`, decoded into size, housing and
  colours) and a short type name, kept on the tag itself (write-once). Enter it while pairing, or later with *Add
  label info…* in the tag drawer. A tag that has it reports it, also in its JOIN_REQ through AP 0310 and later.
- A tag that hasn't identified yet is named from its JOIN_REQ: every OEPL hw type, with its size and colours.
- Fixed (code review):
  - an AP that (re)connected while a pairing code waited for its tag never got the accept, so the pairing timed out
    (an older mistake of ours);
  - one error in the 5-second housekeeping stopped it for good; an `aps.json` entry that can't be used is now skipped
    with one message;
  - an open event stream kept running after a logout or a revoked API key while events kept coming;
  - *Unpair, then forget* could forget a tag before it had the unpair during quiet hours;
  - G5 images for a buffer width that isn't a multiple of 8; an OEPL1 migration cancelled by another tag of the same
    batch; a refresh choice that wasn't checked before the tag reported its modes; preview and upload for a tag
    without a layout TLV; two first-run setups could both create a user.

## 2.3.1

- **Update bootloader** (tags with feature bit 10 that report an update possible, nRF52811 022F and later): a button
  in the tag drawer, behind a warning and a confirm box. The tag replaces its bootloader only on this command.
- **Moving tags off a much weaker AP** (since 2.3.0) may happen again after the tag booted: its scan at boot can miss a
  busy AP. Also a tag command `use_ap {ap}` (API) to move a tag to a given AP without a scan.
- Groundwork for the M3 setup wizard: the M3 tag types and a check of the MAC on a tag's label.
- **Show diagnostics** (tags with feature bit 11): the tag shows its diagnostics screen for about a minute, then its
  picture again. API: command `diag` with optional `seconds`.
- **Firmware updates outside expert mode come from the release sources only:** the tag drawer and the AP cards offer
  *Update to …* for a newer release file; manual updates (any file, uploads), the AP *Firmware…* dialog and the
  firmware library are in expert mode.
- **Remove all firmware** (Settings, Firmware sources): deletes every downloaded and uploaded file; the next check
  downloads what the network needs again.
- **OEPL1 migrations:** a tag whose address changes on OEPL2 (an 11.6" M3: another type suffix) and an AP that restarts
  during a migration no longer leave the entry at "applying" for ever. An update that didn't take (the tag checked in
  on OEPL1 again) shows as such and can be migrated again; one not heard for a day after its update shows as "not heard
  since the update" and can be removed. OEPL1 tags not heard for a week leave the list.

## 2.3.0

- **Storage mode** (tags with feature bit 9: ZBS243 0022, 88MZ100 0113, nRF52811 0227 and later): *Storage mode…* in
  the tag drawer. The tag confirms, forgets its pairing, blanks its screen and sleeps until its battery is removed;
  the coordinator forgets it at the confirmation.
- **Forget** asks first whether to unpair: *Send unpair first* and *Only forget when the tag confirmed* (both on). The
  record then goes at the confirmation, or after a day; *Forget now* in the drawer meanwhile.
- **Tag list:** choose the columns (firmware, build, hardware, RSSI, voltage, interval, last boot and more), drag a
  column edge to resize; remembered in the browser.
- **OEPL1 list:** remove a tag, or *Clear list*; *Migrate to OEPL2* lets you choose the 1.54" variant (standard or
  SSDVAR2, the 8-pixel offset), with a warning that a wrong choice may need a programmer.
- **OEPL1 migration:** an offer survives a coordinator restart; the log says when an AP fetches blocks or refuses.
- **Send an image** (was *Send a picture*): paste an image with Ctrl+V while the dialog is open.
- The search box keeps a search per page; *Debug bundle* is a button; expert mode also hides an AP's TX power, radio
  switch and link pause; the settings panels flow in columns.
- **AP links:** no reconnect back-off for 3 minutes after an AP reboot (new AP firmware must see a session soon).
- An unanswered DISCOVER from a tag whose key the AP holds is not reported as "did not know this tag".

- **Channel measurement** (AP firmware 030D and later): *Channels…* on an AP card shows how busy every channel is,
  split into Zigbee-like and Thread-like 802.15.4 traffic, other OEPL2 networks and something else (Wi-Fi and the
  like), with a recommendation. A new AP measures all channels, then the usable ones three more times a minute
  apart, and takes the quietest free channel.
  - The advice uses the last day's measurements (the busier moments count), not one snapshot; a channel busy nearly
    all the time without 802.15.4 frames is marked "always busy" and never recommended; among about equally quiet
    channels the AP's current one wins, since a move costs its tags a search.
- **Pause link:** an AP card's *Pause link* closes the link to that AP and stops reconnecting until it is resumed, so
  another program can use the AP's port (for example a bootloader recovery through a TCP bridge). `PATCH
  /api/aps/{mac}` `{"paused": true}`.
- **OEPL1 migration:** the Solum M3 11.6" (type 37) moves to the M3 firmware too. Tag_FW_nRF52811 is among the default
  firmware sources.
- **Web UI:** Access points above Tags in the menu; lists update while a button has focus (the *Migrate to OEPL2*
  status showed only after a reload); an AP card shows its free memory from the AP's latest statistics.
- Channel measurements on an AP that serves tags (its slow pace) no longer time out.

## 2.2.1

- **AP claiming:** an AP without a link key can be set up over its UART or TCP link (*By path* with no key): the
  coordinator shows the AP's address and a warning, then sets the key by an X25519 key exchange. Needs AP firmware
  with claiming (OEPL2_Protocol spec/12).
- **Firmware:** a tag URL that is already a firmware source needs no approval; an update that didn't apply is flagged
  and sent once more.
- **AP channels:** a new AP prefers the network's channel (`--channel`); an AP's channel can be changed (`PATCH /api/aps/{mac}`).
- EFR32MG21/MG24: chip names, and their update images in the AP firmware library (sent over the link).

## 2.2.0

The first public release.

- **Tags:** pairing with the tag's code (pairing window), pictures with a live preview and dithering for any ink set,
  test card, refresh modes (auto, fastest, clean, by hand in expert mode) with a burn-in limit and periodic cleaning,
  NFC content, LED patterns with a battery estimate, buttons, battery under load, measure now, MAC change, RF wake.
- **Access points:** any number of ESP32-C6/H2 APs over USB, UART or TCP; set up and flash from the web UI; firmware
  updates over the link with rollback; TX power; statistics.
- **Firmware:** AP and tag firmware from release sources (GitHub releases, manifests) and uploads; tags' own firmware
  URLs (identify TLV 09) per allowed domain; manifest requirements checked; an optional daily check.
- **OEPL1:** see OEPL1 tags and move them to OEPL2 over the air.
- **Web UI and API:** accounts and API keys, an event stream, expert mode for diagnostics, debug bundles for bug
  reports (keys removed).
- **G5** is optional (third_party/g5, its own license).
