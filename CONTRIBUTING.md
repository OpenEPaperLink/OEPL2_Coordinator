# Contributing

Thanks for helping. A few things to know first:

- **The protocol lives in [OEPL2_Protocol](https://github.com/OpenEPaperLink/OEPL2_Protocol).** A new command, TLV
  or feature bit starts there, so every tag, AP and coordinator stays in step. UI and API changes need nothing there.
- **Tests:** `python -m unittest discover -s coordinator/tests` must pass (no hardware needed). Add a test for what
  you change; `tests/fakes.py` has helpers for fake tags and APs.
- **No build step:** the web UI is plain ES modules, HTML and CSS, nothing loaded from outside. Keep it that way.
- **Style:** as the code around it; about 120 columns, comments that say why.
- **The API** is documented in [docs/api.md](docs/api.md): change it in the same pull request.
- **Never commit a data folder** or anything from one: it holds tag keys.

By contributing you agree that your contribution is licensed under the repository's license (AGPL-3.0-or-later).
