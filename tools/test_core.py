import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import core


class BuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.multiple(
            core, ROOT=self.root, SOURCE=self.root / "src", STATE=self.root / "state.zip",
            PACKAGE=self.root / "chromium.zip", OUTPUT=self.root / "out",
        ))
        core.OUTPUT.mkdir()

    def test_low_space(self):
        with patch.object(core.shutil, "disk_usage") as usage:
            usage.return_value.free = 999
            with self.assertRaisesRegex(RuntimeError, "Insufficient"):
                core.free(1000)

    def test_invalid_checkpoint(self):
        core.STATE.write_bytes(b"broken")
        with patch.object(core, "run") as run:
            with self.assertRaises(zipfile.BadZipFile):
                core.restore()
            run.assert_not_called()
            self.assertTrue(core.STATE.exists())

    def test_restore_space(self):
        with zipfile.ZipFile(core.STATE, "w") as archive:
            archive.writestr("large", b"12345")
        self.write_version(json.loads((core.HERE / "version.json").read_text())["version"])
        with patch.object(core, "free") as free, patch.object(core, "run"):
            core.restore()
            free.assert_called_once_with(core.GIB + 5)

    def write_version(self, version):
        file = core.SOURCE / "chrome" / "VERSION"
        file.parent.mkdir(parents=True)
        names = ("MAJOR", "MINOR", "BUILD", "PATCH")
        file.write_text("".join(f"{name}={part}\n" for name, part in zip(names, version.split("."), strict=True)))

    def test_restore_other_version(self):
        with zipfile.ZipFile(core.STATE, "w"):
            pass
        self.write_version("1.2.3.4")
        with patch.object(core, "free"), patch.object(core, "run"):
            with self.assertRaisesRegex(RuntimeError, "1.2.3.4"):
                core.restore()

    def test_retries(self):
        error = subprocess.CalledProcessError(1, "tool")
        with patch.object(core.time, "sleep"), patch.object(core, "run") as run:
            run.side_effect = [error, error, None]
            core.run_with_retries("tool")
            self.assertEqual(run.call_count, 3)
            run.side_effect = [error] * 3
            with self.assertRaises(subprocess.CalledProcessError):
                core.run_with_retries("tool")

    def test_package(self):
        names = ["chrome.exe", "chrome.dll", "angledata/VkICD_mock_icd.json", "a b.dat"]
        for name in names:
            file = core.OUTPUT / name
            file.parent.mkdir(exist_ok=True)
            file.write_bytes(b"test")
        with patch.object(core.subprocess, "run") as command:
            command.return_value.stdout = "\n".join(names + [
                "./angledata/", "./chrome.exe", "../external", "foo.pdb", "gen/a.js"])
            core.package()
        with zipfile.ZipFile(core.PACKAGE) as archive:
            self.assertCountEqual(names, archive.namelist())

    def test_incomplete(self):
        (self.root / "compile-result.txt").write_text("unfinished")
        with patch.object(core.sys, "argv", ["core.py", "package"]):
            with self.assertRaisesRegex(SystemExit, "Incomplete"):
                core.main()

    def test_smoke_requires_render(self):
        with zipfile.ZipFile(core.PACKAGE, "w") as archive:
            archive.writestr("chrome.exe", b"test")
        self.enterContext(patch.object(core, "check_identity"))
        with patch.object(core, "free"), patch.object(core.subprocess, "run") as command:
            command.return_value.stdout = b""
            with self.assertRaisesRegex(RuntimeError, "render"):
                core.smoke()
            command.return_value.stdout = b"<title>core-started</title>"
            core.smoke()

    def test_identity_reaches_the_page(self):
        display = core.IDENTITY["display"]
        card = core.IDENTITY["card"]
        real = {"rect": 100, "audio": 2000.0, "canvas": 1, "fonts": False, "closed_port": "open"}
        changed = {
            "cores": 6, "memory_gb": 4, "display": list(display.values()), "device_width": True,
            "timezone": "America/New_York", "offset": 300, "devices": 3, "webrtc": "NotSupportedError",
            "touch": [0, False, False, True], "worker": [6, "America/New_York"], "rect": 100.0001, "audio": 2000.001,
            "canvas": 2, "fonts": True, "card": [card["vendor"], card["renderer"]], "closed_port": "TypeError",
        }
        announced = {"address": core.ANNOUNCED_ADDRESS}
        with patch.object(core, "probe", side_effect=[real, changed, announced]):
            core.check_identity("chrome.exe", self.root)
        for name, value in {"cores": 12, "rect": 100, "canvas": 1, "closed_port": "open"}.items():
            with patch.object(core, "probe", side_effect=[real, changed | {name: value}, announced]):
                with self.assertRaisesRegex(RuntimeError, name):
                    core.check_identity("chrome.exe", self.root)
        with patch.object(core, "probe", side_effect=[real, changed, {"address": "none"}]):
            with self.assertRaisesRegex(RuntimeError, "address"):
                core.check_identity("chrome.exe", self.root)

    def test_build_saves_without_packaging(self):
        output = self.root / "output"
        with patch.dict(os.environ, STARTED="0", CHECKPOINT="", GITHUB_OUTPUT=str(output)):
            for func in ("free", "fetch", "patch", "configure", "save", "package"):
                self.enterContext(patch.object(core, func))
            with patch.object(core, "compile_until", return_value="finished"):
                core.stage(120)
            core.save.assert_called_once()
            core.package.assert_not_called()
            self.assertEqual(output.read_text().strip(), "result=finished")
