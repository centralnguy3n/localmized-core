import argparse
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
ROOT = Path(r"C:\core")
SOURCE = ROOT / "src"
OUTPUT = SOURCE / "out" / "Core"
TOOLS = ROOT / "depot_tools"
STATE = ROOT.parent / "state.zip"
UNFINISHED = 124

SOLUTIONS = """solutions = [{
  "name": "src",
  "url": "https://chromium.googlesource.com/chromium/src.git",
  "managed": False,
  "custom_deps": {},
  "custom_vars": {"checkout_pgo_profiles": False},
}]
target_os = ["win"]
"""


def environment():
    return os.environ | {
        "DEPOT_TOOLS_WIN_TOOLCHAIN": "0",
        "DEPOT_TOOLS_UPDATE": "0",
        "GCLIENT_SUPPRESS_GIT_VERSION_WARNING": "1",
        "PATH": f"{TOOLS};{os.environ['PATH']}",
    }


def run(*command, folder=ROOT):
    print(">", *command, flush=True)
    subprocess.run([str(part) for part in command], cwd=folder, env=environment(), check=True)


def drop(folder):
    def unlock(remove, path, _):
        os.chmod(path, stat.S_IWRITE)
        remove(path)

    shutil.rmtree(folder, onexc=unlock)


def fetch():
    commit = json.loads((HERE / "version.json").read_text())["commit"]
    ROOT.mkdir()
    run("git", "clone", "--depth=1", "https://chromium.googlesource.com/chromium/tools/depot_tools.git", TOOLS)
    run("cmd", "/c", TOOLS / "bootstrap" / "win_tools.bat", folder=TOOLS)
    (ROOT / ".gclient").write_text(SOLUTIONS)
    for attempt in range(1, 4):
        try:
            run("cmd", "/c", "gclient.bat", "sync", "--no-history", "--nohooks", "--revision", f"src@{commit}")
            break
        except subprocess.CalledProcessError:
            if attempt == 3:
                raise
            time.sleep(60)
    run("cmd", "/c", "gclient.bat", "runhooks")
    for folder in [path for path in SOURCE.rglob(".git") if path.is_dir()]:
        drop(folder)


def configure():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    settings = (HERE / "args.gn").read_text()
    target = OUTPUT / "args.gn"
    if not target.exists() or target.read_text() != settings:
        target.write_text(settings)
    run(SOURCE / "buildtools" / "win" / "gn.exe", "gen", OUTPUT, "--fail-on-unused-args", folder=SOURCE)


def compile_until(deadline):
    command = [str(SOURCE / "third_party" / "ninja" / "ninja.exe"), "-C", str(OUTPUT), "chrome"]
    print(">", *command, flush=True)
    process = subprocess.Popen(
        command,
        cwd=SOURCE,
        env=environment() | {"NINJA_STATUS": "[%f/%t %es] "},
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    try:
        code = process.wait(max(60, deadline - time.time()))
    except subprocess.TimeoutExpired:
        process.send_signal(signal.CTRL_BREAK_EVENT)
        try:
            process.wait(120)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        return False
    if code:
        sys.exit(f"The build failed with exit code {code}.")
    return True


def free():
    print(f"Free: {shutil.disk_usage(ROOT.anchor).free >> 30} GB", flush=True)


def stage(minutes):
    deadline = float(os.environ["STARTED"]) + minutes * 60
    free()
    if STATE.exists():
        run("7z", "x", STATE, f"-o{ROOT.anchor}", "-y", "-bso0", folder=ROOT.anchor)
        STATE.unlink()
    else:
        fetch()
    free()
    configure()
    done = compile_until(deadline)
    free()
    run("7z", "a", "-tzip", "-mx=1", "-mtc=on", "-bso0", STATE, ROOT, folder=ROOT.anchor)
    print(f"State: {STATE.stat().st_size >> 20} MB", flush=True)
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write(f"finished={str(done).lower()}\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--minutes", type=int, required=True)
    stage(parser.parse_args().minutes)


if __name__ == "__main__":
    main()
