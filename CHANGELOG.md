# Changelog

The coordinator's versions (`VERSION` in `coordinator/version.py`). Each release's notes are its section here.

## Unreleased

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
