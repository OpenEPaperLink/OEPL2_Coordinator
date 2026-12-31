# Changelog

The coordinator's versions (`VERSION` in `coordinator/version.py`). Each release's notes are its section here.

## Unreleased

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
