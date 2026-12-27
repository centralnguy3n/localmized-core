# localmized-core

Build recipe for the Chromium core of LocalMized on Windows x64.

The repository holds only build settings and scripts. Chromium itself is fetched from
https://chromium.googlesource.com at the commit in `version.json` and stays under its own license.

- `args.gn`: build settings
- `patches`: the changes to Chromium
- `tools/core.py`: fetches the source, applies the patches, builds until the time limit and saves the state
- `core` workflow: builds in up to 12 stages of about two hours; each stage saves its own state and continues the previous one. `run` and `source` continue a saved state of an earlier run
