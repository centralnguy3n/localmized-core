You maintain the patches of a Chromium build. The folder `work` is a Git repository with the parts of the Chromium source that the patches touch. Every patch of the folder `patches` is one commit there, on top of the unchanged source. Nobody answers questions during this run.

The patches make each browser profile show its own values (canvas, WebGL card, fonts, audio, screen, time zone, WebRTC address, devices, ports). A page must never see the real value where a patch replaces it, so no hook may be lost.

Your task is the first case that applies:

1. **Conflicts.** `git rebase` stopped because Chromium changed the lines around a patch. `python3 tools/update.py continue` names the files with conflict markers. Read `work-changes.diff`, which shows what Chromium changed in the patched files. Edit each file so that it holds the new Chromium code and the full effect of the patch, and remove the markers. If Chromium moved the code to another place or file, put the hook there. Run `python3 tools/update.py continue` again until it prints `Every patch fits.`
2. **Failed build.** `work-errors.txt` holds the messages of the compiler or of the browser test. Correct the patched code in `work` so that it fits this Chromium version: look up the present declaration in the source and call it that way. When the browser test says that the identity was not applied to a value, find the new path that this value takes in Chromium and put the hook there.

Rules:

- Edit only files in `work`. Change only what the patches added and what they need; keep the style of Chromium and write no comments.
- Never drop, disable or weaken a hook to make an error disappear.
- If Chromium renamed or changed an interface, search `work` for every use of it in patched code and correct all of them, not only the first that failed.
- If a message has nothing to do with the patches, change nothing.
- End with one short line for each file you changed.
