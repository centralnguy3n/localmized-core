# localmized-core

Build recipe for the Chromium core of LocalMized on Windows x64.

The repository holds only build settings and scripts. Chromium itself is fetched from
https://chromium.googlesource.com at the commit in `version.json` and stays under its own license.

To resume an interrupted build, open the earlier Actions run and find the latest
completed checkpoint under **Artifacts**. In the **core** workflow, set `run` to
the numeric ID after `/actions/runs/` in that run's URL and `source` to the exact
artifact name (for example, `state-6`). If the last stage failed before uploading
its checkpoint, choose the preceding stage's artifact.

- `args.gn`: build settings
- `patches`: the changes to Chromium
- `tools/core.py`: fetches the source, applies the patches, builds until the time limit and saves the state
- `core` workflow: builds in up to 12 stages of about two hours; each stage saves its own state and continues the previous one. `run` and `source` continue a saved state of an earlier run

Use `mode=check` for tests
and an offline page render with the runner's preinstalled Chrome.
Use `mode=build` for a new build or supply a run ID and state name to resume.
The workflow uploads the checkpoint before packaging. For a packaging or startup
failure after compilation, use `mode=package` with that run ID and completed
state name. This reuses the compiled binaries and does not apply source changes.
Only an archive that passes the startup test is uploaded as `chromium`.

## Identity of a profile

Start `chrome.exe` with `--localmized-identity=<Base64 of a JSON object>`. Without it every value stays real.

Required: `seed` (whole number), `canvas`, `webgl_image`, `battery` (true or false), `fonts` (names to hide), `address` (WebRTC IP, empty for none).

Optional; a value that is left out stays real:

| Name | Value |
|---|---|
| `card` | Graphics card, see `ReadCard` in `patches/0001-identity.patch` and `0003-media.patch` |
| `audio`, `rects` | true adds a fixed small change per `seed` |
| `cores` | Number of processors that pages see |
| `memory_gb` | 2, 4, 8, 16 or 32 |
| `display` | `width`, `height`, `available_width`, `available_height` |
| `timezone` | IANA name such as `America/New_York`; an unknown name stops the page process |
| `place` | `latitude`, `longitude`, `accuracy` in metres; the site still asks for permission |
| `devices` | `real`, `masked` (one microphone, camera and speaker until permission is given) or `hidden` |
| `bluetooth_off`, `webrtc_off` | true turns the feature off |
| `touch_off` | true shows a PC with a mouse and without a touch screen |
| `closed_ports` | Ports of this PC that web pages may not reach |
