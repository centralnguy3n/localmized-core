import argparse
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
WORK = HERE / "work"
VERSION = HERE / "version.json"
PATCHES = HERE / "patches"
ERRORS = HERE / "work-errors.txt"
CHANGES = HERE / "work-changes.diff"
SOURCE = "https://chromium.googlesource.com/chromium/src"
CATALOG = "https://chromiumdash.appspot.com"
BRANCH = "chromium-"
MOST_BUILDS = 8
MOST_ERROR_LINES = 400
REPAIRED_STEPS = {"Report compilation failure", "Test browser startup from extracted ZIP"}
SUFFIXES = {".cc", ".gn", ".h", ".idl", ".mojom"}
CONTEXT = (
    "base",
    "cc/paint",
    "chrome/browser/ui/views/location_bar",
    "content/browser/renderer_host",
    "gpu/command_buffer/client",
    "media/base",
    "third_party/blink/common",
    "third_party/blink/public",
    "third_party/blink/renderer/core",
    "third_party/blink/renderer/modules",
    "third_party/blink/renderer/platform",
    "ui/gfx",
)


def git(*command, check=True):
    result = subprocess.run(
        ["git", *map(str, command)], cwd=WORK, capture_output=True, text=True, encoding="utf-8",
        env=os.environ | {"GIT_EDITOR": "true", "GIT_SEQUENCE_EDITOR": "true"},
    )
    if check and result.returncode:
        raise RuntimeError(f"git {' '.join(map(str, command))}: {result.stderr.strip() or result.stdout.strip()}")
    return result


def lines(*command):
    return git(*command).stdout.splitlines()


def read_json(address):
    with urllib.request.urlopen(address, timeout=60) as answer:
        return json.load(answer)


def github_text(path):
    return subprocess.run(
        ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"],
        capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout


def github(path):
    return json.loads(github_text(path))


def numbers(version):
    return tuple(int(part) for part in version.split("."))


def newest_stable():
    builds = read_json(f"{CATALOG}/fetch_releases?channel=Stable&platform=Windows&num=50")
    for milestone in sorted({build["milestone"] for build in builds}, reverse=True):
        schedule = read_json(f"{CATALOG}/fetch_milestone_schedule?mstone={milestone}")["mstones"][0]
        if date.fromisoformat(schedule["stable_date"][:10]) <= date.today():
            build = max((build for build in builds if build["milestone"] == milestone), key=lambda build: numbers(build["version"]))
            return build["version"], build["hashes"]["chromium"]
    raise RuntimeError("The Chromium catalog names no stable version for Windows.")


def newest_state(runs):
    for run in runs:
        states = [
            artifact["name"] for artifact in github(f"actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
            if artifact["name"].startswith("state-") and not artifact["expired"]
        ]
        if states:
            return str(run["id"]), max(states, key=lambda name: int(name.removeprefix("state-")))
    return "", ""


def failed_steps(run):
    jobs = github(f"actions/runs/{run}/jobs?per_page=100")["jobs"]
    return {step["name"]: job["id"] for job in jobs for step in job["steps"] if step["conclusion"] == "failure"}


def next_step():
    current = json.loads(VERSION.read_text())["version"]
    names = [branch["name"] for branch in github("branches?per_page=100")]
    major = max((int(name.removeprefix(BRANCH)) for name in names if re.fullmatch(rf"{BRANCH}\d+", name)), default=0)
    if major <= numbers(current)[0]:
        version, commit = newest_stable()
        if numbers(version)[0] <= numbers(current)[0]:
            return {"action": "none"}
        return {"action": "port", "branch": f"{BRANCH}{numbers(version)[0]}", "version": version, "commit": commit}
    branch = f"{BRANCH}{major}"
    runs = github(f"actions/workflows/core.yml/runs?branch={branch}&per_page=100")["workflow_runs"]
    if runs and runs[0]["status"] != "completed":
        return {"action": "none"}
    if runs and runs[0]["conclusion"] == "success":
        return {"action": "finish", "branch": branch}
    if len(runs) >= MOST_BUILDS:
        raise RuntimeError(f"Chromium {major} was not built in {MOST_BUILDS} runs. Last run: {runs[0]['html_url']}")
    run, state = newest_state(runs)
    broken = runs and failed_steps(runs[0]["id"]).keys() & REPAIRED_STEPS
    return {
        "action": "repair" if broken else "build",
        "branch": branch, "run": run, "state": state, "failed": str(runs[0]["id"]) if broken else "",
    }


def unpack(commit, folder):
    with urllib.request.urlopen(f"{SOURCE}/+archive/{commit}/{folder}.tar.gz", timeout=300) as answer:
        content = io.BytesIO(answer.read())
    with tarfile.open(fileobj=content) as archive:
        wanted = [entry for entry in archive if Path(entry.name).suffix in SUFFIXES and "test" not in Path(entry.name).stem]
        archive.extractall(WORK / folder, wanted, filter="data")


def add_source(commit):
    git("rm", "--quiet", "-r", "--ignore-unmatch", ".")
    with ThreadPoolExecutor(4) as pool:
        for done in [pool.submit(unpack, commit, folder) for folder in CONTEXT]:
            done.result()
    git("add", "--all", "--force")
    git("commit", "--quiet", "--message", commit)


def start_work(commit):
    WORK.mkdir()
    git("init", "--quiet", "--initial-branch=patches")
    for name, value in {
        "core.autocrlf": "false", "core.longpaths": "true", "user.name": "LocalMized", "user.email": "core@localhost",
        "commit.gpgsign": "false", "rebase.autosquash": "true", "advice.detachedHead": "false",
    }.items():
        git("config", name, value)
    add_source(commit)
    git("tag", "chromium")


def apply_patches():
    for path in sorted(PATCHES.glob("*.patch")):
        git("apply", "--index", path)
        git("commit", "--quiet", "--message", path.name)


def conflicts():
    return lines("diff", "--name-only", "--diff-filter=U")


def report():
    if not (WORK / ".git" / "rebase-merge").exists():
        print("Every patch fits.")
        return False
    print("These files hold conflict markers:", *conflicts(), sep="\n")
    return True


def port(version, commit):
    start_work(json.loads(VERSION.read_text())["commit"])
    git("checkout", "--quiet", "-b", "next")
    add_source(commit)
    git("tag", "chromium-next")
    git("checkout", "--quiet", "patches")
    apply_patches()
    files = lines("diff", "--name-only", "chromium", "HEAD")
    CHANGES.write_text(git("diff", "chromium", "chromium-next", "--", *files).stdout, encoding="utf-8")
    VERSION.write_text(json.dumps({"version": version, "commit": commit}, indent=2) + "\n")
    git("rebase", "--onto", "chromium-next", "chromium", check=False)
    git("tag", "--force", "chromium", "chromium-next")
    return report()


def proceed():
    files = conflicts()
    marked = [name for name in files if (WORK / name).exists() and re.search(r"^(<{7}|>{7}|={7}$)", (WORK / name).read_text(encoding="utf-8"), re.M)]
    if marked:
        sys.exit("Conflict markers are left in:\n" + "\n".join(marked))
    git("add", "--all")
    git("rebase", "--continue", check=False)
    report()


def failure_text(log):
    kept = []
    left = 0
    for line in log.partition("Run python tools/core.py ")[2].splitlines():
        text = line.partition("Z ")[2]
        if re.search(r"FAILED:|error:|RuntimeError:|^Real:|^With identity:", text):
            left = 12
        elif re.match(r"\[\d+/\d+ ", text):
            left = 0
        if left:
            kept.append(text[:400])
            left -= 1
    return "\n".join(kept[:MOST_ERROR_LINES]) + "\n"


def prepare_repair(run):
    steps = failed_steps(run)
    log = github_text(f"actions/jobs/{next(steps[name] for name in REPAIRED_STEPS if name in steps)}/logs")
    ERRORS.write_text(failure_text(log), encoding="utf-8")
    start_work(json.loads(VERSION.read_text())["commit"])
    apply_patches()


def fold():
    git("add", "--all")
    owners = {}
    for name in lines("diff", "--cached", "--name-only"):
        owner = git("log", "-1", "--format=%H", "chromium..HEAD", "--", name).stdout.strip() or git("rev-parse", "HEAD").stdout.strip()
        owners.setdefault(owner, []).append(name)
    git("reset", "--quiet")
    for owner, names in owners.items():
        git("add", "--all", "--", *names)
        git("commit", "--quiet", "--fixup", owner)
    if owners:
        git("rebase", "--interactive", "chromium")


def collect():
    if (WORK / ".git" / "rebase-merge").exists():
        raise RuntimeError("Not resolved: " + ", ".join(conflicts()))
    fold()
    names = [path.name for path in sorted(PATCHES.glob("*.patch"))]
    commits = [line.split(" ", 1) for line in lines("log", "--reverse", "--format=%H %s", "chromium..HEAD")]
    if [name for _, name in commits] != names:
        raise RuntimeError(f"Expected {', '.join(names)}, found {', '.join(name for _, name in commits)}")
    for commit, name in commits:
        text = git("diff", "--abbrev=7", f"{commit}^", commit).stdout
        (PATCHES / name).write_text(text, encoding="utf-8", newline="\n")


def output(values):
    print(values)
    with open(os.environ["GITHUB_OUTPUT"], "a") as file:
        file.writelines(f"{name}={value}\n" for name, value in values.items())


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("next")
    moved = commands.add_parser("port")
    moved.add_argument("version")
    moved.add_argument("commit")
    commands.add_parser("continue")
    commands.add_parser("repair").add_argument("run")
    commands.add_parser("collect")
    args = parser.parse_args()
    if args.command == "next":
        output(next_step())
    elif args.command == "port":
        output({"conflicts": str(port(args.version, args.commit)).lower()})
    elif args.command == "continue":
        proceed()
    elif args.command == "repair":
        prepare_repair(args.run)
    else:
        collect()


if __name__ == "__main__":
    main()
