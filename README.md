# localmized-core

Build recipe for the Chromium core of LocalMized on Windows x64.

The repository holds only build settings and scripts. Chromium itself is fetched from
https://chromium.googlesource.com at the commit in `version.json` and stays under its own license.

- `args.gn`: build settings
- `tools/core.py`: fetches the source, builds until the time limit and saves the state
- `base` workflow: builds unmodified Chromium in up to 8 stages; each stage continues the previous one
