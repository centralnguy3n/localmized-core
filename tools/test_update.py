import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import update

CURRENT = {"version": "159.0.1.2", "commit": "old"}


class NextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        version = Path(temp.name) / "version.json"
        version.write_text(json.dumps(CURRENT))
        self.enterContext(patch.object(update, "VERSION", version))

    def step(self, branches=(), runs=(), states=(), steps=(), stable="159.0.9.9"):
        def github(path):
            if path.startswith("branches"):
                return [{"name": name} for name in ("main", *branches)]
            if path.startswith("actions/workflows/core.yml/runs?branch=chromium-160&"):
                return {"workflow_runs": list(runs)}
            if path.endswith("/jobs?per_page=100"):
                return {"jobs": [{"id": 7, "steps": [{"name": name, "conclusion": "failure"} for name in steps]}]}
            run = int(path.split("/")[2])
            return {"artifacts": [{"name": name, "expired": False} for owner, name in states if owner == run]}

        with patch.object(update, "github", github), patch.object(update, "newest_stable", return_value=(stable, "new")):
            return update.next_step()

    def test_same_major_version(self):
        self.assertEqual(self.step(), {"action": "none"})

    def test_new_major_version(self):
        self.assertEqual(
            self.step(stable="160.0.1.1"),
            {"action": "port", "branch": "chromium-160", "version": "160.0.1.1", "commit": "new"},
        )

    def test_old_branch_is_not_continued(self):
        self.assertEqual(self.step(branches=["chromium-159"]), {"action": "none"})

    def test_saved_patches_without_a_build(self):
        self.assertEqual(
            self.step(branches=["chromium-160"]),
            {"action": "build", "branch": "chromium-160", "run": "", "state": "", "failed": ""},
        )

    def test_running_build(self):
        self.assertEqual(self.step(["chromium-160"], [{"id": 1, "status": "in_progress"}]), {"action": "none"})

    def test_finished_build(self):
        runs = [{"id": 1, "status": "completed", "conclusion": "success"}]
        self.assertEqual(self.step(["chromium-160"], runs), {"action": "finish", "branch": "chromium-160"})

    def test_failures_go_on_from_the_newest_state(self):
        runs = [{"id": number, "status": "completed", "conclusion": "failure"} for number in (3, 2, 1)]
        states = [(2, "state-2"), (2, "state-10"), (1, "state-11")]
        wanted = {"branch": "chromium-160", "run": "2", "state": "state-10"}
        self.assertEqual(
            self.step(["chromium-160"], runs, states, ["Compile and save checkpoint"]),
            wanted | {"action": "build", "failed": ""},
        )
        for name in update.REPAIRED_STEPS:
            self.assertEqual(
                self.step(["chromium-160"], runs, states, [name]), wanted | {"action": "repair", "failed": "3"}
            )

    def test_limit_of_builds(self):
        run = {"id": 1, "status": "completed", "conclusion": "failure", "html_url": "address"}
        self.assertEqual(self.step(["chromium-160"], [run] * (update.MOST_BUILDS - 1))["action"], "build")
        with self.assertRaisesRegex(RuntimeError, "address"):
            self.step(["chromium-160"], [run] * update.MOST_BUILDS)

    def test_repaired_steps_exist(self):
        workflow = (update.HERE / ".github" / "workflows" / "stage.yml").read_text(encoding="utf-8")
        for name in update.REPAIRED_STEPS:
            self.assertIn(f"- name: {name}\n", workflow)


class CatalogTests(unittest.TestCase):
    def test_early_versions_wait(self):
        builds = [
            {"version": version, "milestone": int(version[:3]), "hashes": {"chromium": version}}
            for version in ("161.0.1.1", "160.0.1.9", "160.0.1.10", "159.0.1.1")
        ]
        dates = {"161": "2999-01-01T00:00:00", "160": "2026-01-01T00:00:00"}

        def read(address):
            if "fetch_releases" in address:
                return builds
            return {"mstones": [{"stable_date": dates[address[-3:]]}]}

        with patch.object(update, "read_json", read):
            self.assertEqual(update.newest_stable(), ("160.0.1.10", "160.0.1.10"))


class PatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, value in {
            "WORK": "work", "VERSION": "version.json", "PATCHES": "patches", "CHANGES": "changes", "ERRORS": "errors",
        }.items():
            self.enterContext(patch.object(update, name, self.root / value))
        self.enterContext(patch.object(update, "unpack", self.unpack))
        self.enterContext(patch.object(update, "CONTEXT", ["base"]))
        self.enterContext(patch("sys.stdout", io.StringIO()))
        update.VERSION.write_text(json.dumps(CURRENT))
        update.PATCHES.mkdir()
        middle = "".join(f"line {number}\n" for number in range(9))
        self.sources = {"old": f"first\n{middle}last\n", "new": f"zero\nfirst\n{middle}last\n", "other": f"changed\n{middle}last\n"}
        self.add_patch("0001-a.patch", "first", "first\nhook a")
        self.add_patch("0002-b.patch", "last", "last\nhook b")

    def unpack(self, commit, folder):
        (update.WORK / folder).mkdir(parents=True, exist_ok=True)
        (update.WORK / folder / "a.cc").write_text(self.sources[commit], encoding="utf-8", newline="\n")

    def add_patch(self, name, line, changed):
        folder = self.root / name.removesuffix(".patch")
        (folder / "base").mkdir(parents=True)
        file = folder / "base" / "a.cc"
        file.write_text(self.sources["old"], encoding="utf-8", newline="\n")
        for command in (["init", "--quiet"], ["config", "core.autocrlf", "false"], ["add", "."]):
            subprocess.run(["git", *command], cwd=folder, check=True, capture_output=True)
        file.write_text(self.sources["old"].replace(line, changed), encoding="utf-8", newline="\n")
        text = subprocess.run(["git", "diff"], cwd=folder, check=True, capture_output=True).stdout
        (update.PATCHES / name).write_bytes(text)

    def applied(self):
        self.assertFalse((update.WORK / ".git" / "rebase-merge").exists())
        return (update.WORK / "base" / "a.cc").read_text(encoding="utf-8")

    def test_patches_that_fit(self):
        self.assertFalse(update.port("160.0.1.1", "new"))
        update.collect()
        self.assertTrue(self.applied().startswith("zero\nfirst\nhook a\nline 0\n"))
        self.assertTrue(self.applied().endswith("last\nhook b\n"))
        self.assertEqual(json.loads(update.VERSION.read_text()), {"version": "160.0.1.1", "commit": "new"})
        self.assertIn(" zero\n", (update.PATCHES / "0001-a.patch").read_text())
        self.assertNotIn("hook b", (update.PATCHES / "0001-a.patch").read_text())

    def test_conflict_is_resolved_and_continued(self):
        self.assertTrue(update.port("160.0.1.1", "other"))
        with self.assertRaisesRegex(RuntimeError, "a.cc"):
            update.collect()
        with self.assertRaisesRegex(SystemExit, "a.cc"):
            update.proceed()
        file = update.WORK / "base" / "a.cc"
        file.write_text(self.sources["other"].replace("changed", "changed\nhook a"), encoding="utf-8", newline="\n")
        update.proceed()
        update.collect()
        self.assertTrue(self.applied().startswith("changed\nhook a\n"))
        self.assertTrue(self.applied().endswith("last\nhook b\n"))
        self.assertIn("+hook a", (update.PATCHES / "0001-a.patch").read_text())

    def test_repair_goes_to_the_last_patch_of_the_file(self):
        log = "\n".join(f"2026-01-01T00:00:00.1Z {line}" for line in (
            "Real: from the unit tests", "##[group]Run python tools/core.py build --minutes 120",
            "[1/2 1.0s] CXX b.obj", "FAILED: a.obj", "a.cc(1): error: bad", "[2/2 1.0s] CXX c.obj",
        ))
        jobs = {"jobs": [{"id": 7, "steps": [{"name": "Report compilation failure", "conclusion": "failure"}]}]}
        with patch.object(update, "github", return_value=jobs), patch.object(update, "github_text", return_value=log):
            update.prepare_repair("5")
        self.assertEqual(update.ERRORS.read_text(), "FAILED: a.obj\na.cc(1): error: bad\n")
        file = update.WORK / "base" / "a.cc"
        file.write_text(self.applied().replace("hook b", "hook c"), encoding="utf-8", newline="\n")
        (update.WORK / "base" / "b.h").write_text("new\n", encoding="utf-8", newline="\n")
        before = (update.PATCHES / "0001-a.patch").read_bytes()
        update.collect()
        self.assertEqual(before.count(b"hook"), (update.PATCHES / "0001-a.patch").read_bytes().count(b"hook"))
        self.assertIn("+hook c", (update.PATCHES / "0002-b.patch").read_text())
        self.assertIn("b/base/b.h", (update.PATCHES / "0002-b.patch").read_text())


if __name__ == "__main__":
    unittest.main()
