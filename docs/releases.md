# Releases

## Versions

`VERSION` in `coordinator/version.py` (for example `2.2.0`), with `API_VERSION` (the REST API, bumped on incompatible
changes) and `PROTOCOL` (the OEPL2 protocol version it speaks). `GET /api/version` returns all three.

Firmware releases can say which coordinator they need (`requires.coordinator` in their manifest): the coordinator
refuses a file that needs a newer version, and says so.

## Making a release

1. Set `VERSION` in `coordinator/version.py`.
2. Add a section for it to [CHANGELOG.md](../CHANGELOG.md): `## 2.3.0`, then what changed.
3. Commit, then tag and push: `git tag v2.3.0 && git push origin v2.3.0`.

The [workflow](../.github/workflows/tests.yml) runs the tests, checks that the tag matches `version.py`, and publishes
a release with the version's changelog section as its notes.

## Updating an installation

```sh
git pull
.venv/bin/pip install -r requirements.txt
```

then restart the coordinator. Or check out a release tag: `git checkout v2.2.0`.
