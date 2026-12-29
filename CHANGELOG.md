# Changelog

The coordinator's versions (`VERSION` in `coordinator/version.py`). Each release's notes are its section here.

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
