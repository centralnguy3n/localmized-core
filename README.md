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

Choose the workflow branch containing these changes. Use `mode=check` for tests
and an offline page render with the runner's preinstalled Chrome.
Use `mode=build` for a new build or supply a run ID and state name to resume.
The workflow uploads the checkpoint before packaging. For a packaging or startup
failure after compilation, use `mode=package` with that run ID and completed
state name. This reuses the compiled binaries and does not apply source changes.
Only an archive that passes the startup test is uploaded as `chromium`.
