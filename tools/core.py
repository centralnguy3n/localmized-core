import argparse
import base64
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
ROOT = Path(r"D:\core")
SOURCE = ROOT / "src"
OUTPUT = SOURCE / "out" / "Core"
TOOLS = ROOT / "depot_tools"
STATE = ROOT.parent / "state.zip"
PACKAGE = ROOT.parent / "chromium.zip"
APPLIED = ROOT / "applied"
PATCHES = HERE / "patches"
SEVEN_ZIP_WARNING = 1
BUILD_ONLY = ("gen", "pyproto", "initialexe")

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


def run_with_retries(*command, folder=ROOT):
    for attempt in range(1, 4):
        try:
            return run(*command, folder=folder)
        except subprocess.CalledProcessError:
            if attempt == 3:
                raise
            time.sleep(60)


def drop(folder):
    def unlock(remove, path, _):
        os.chmod(path, stat.S_IWRITE)
        remove(path)

    shutil.rmtree(folder, onexc=unlock)


def fetch():
    commit = json.loads((HERE / "version.json").read_text())["commit"]
    ROOT.mkdir()
    run_with_retries("git", "clone", "--depth=1", "https://chromium.googlesource.com/chromium/tools/depot_tools.git", TOOLS)
    run_with_retries("cmd", "/c", TOOLS / "bootstrap" / "win_tools.bat", folder=TOOLS)
    (ROOT / ".gclient").write_text(SOLUTIONS)
    run_with_retries("cmd", "/c", "gclient.bat", "sync", "--no-history", "--nohooks", "--revision", f"src@{commit}")
    run_with_retries("cmd", "/c", "gclient.bat", "runhooks")
    for folder in [path for path in SOURCE.rglob(".git") if path.is_dir()]:
        drop(folder)
    for link in [path for path in SOURCE.rglob("*") if path.is_symlink() and not os.path.exists(path)]:
        link.unlink()


def patch():
    wanted = {path.name: path.read_bytes() for path in sorted(PATCHES.glob("*.patch"))}
    applied = {path.name: path.read_bytes() for path in sorted(APPLIED.glob("*.patch"))}
    if wanted == applied:
        return
    for name in reversed(applied):
        run("git", "apply", "--reverse", APPLIED / name, folder=SOURCE)
        (APPLIED / name).unlink()
    APPLIED.mkdir(exist_ok=True)
    for name in wanted:
        run("git", "apply", PATCHES / name, folder=SOURCE)
        shutil.copy(PATCHES / name, APPLIED)


def patched_sources():
    lines = [line for path in sorted(PATCHES.glob("*.patch")) for line in path.read_text(encoding="utf-8").splitlines()]
    return sorted({line.removeprefix("+++ b/") for line in lines if line.startswith("+++ b/") and line.endswith(".cc")})


def configure():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    settings = (HERE / "args.gn").read_text()
    target = OUTPUT / "args.gn"
    if not target.exists() or target.read_text() != settings:
        target.write_text(settings)
    run(SOURCE / "buildtools" / "win" / "gn.exe", "gen", OUTPUT, "--fail-on-unused-args", folder=SOURCE)


def compile_until(deadline, *targets):
    command = [str(SOURCE / "third_party" / "ninja" / "ninja.exe"), "-C", str(OUTPUT), "-k", "0", *targets]
    print(">", *command, flush=True)
    process = subprocess.Popen(
        command,
        cwd=SOURCE,
        env=environment() | {"NINJA_STATUS": "[%f/%t %es] "},
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    try:
        return "failed" if process.wait(max(60, deadline - time.time())) else "finished"
    except subprocess.TimeoutExpired:
        process.send_signal(signal.CTRL_BREAK_EVENT)
        try:
            process.wait(120)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        return "unfinished"


def runtime_files(folder, listed):
    root = folder.resolve()
    files = set()
    for line in listed:
        path = (root / line.strip()).resolve()
        if path == root or not path.is_relative_to(root) or path.relative_to(root).parts[0] in BUILD_ONLY:
            continue
        for item in path.rglob("*") if path.is_dir() else [path]:
            if item.suffix.lower() == ".pdb" or item.is_dir():
                continue
            if not item.is_file() or not item.resolve().is_relative_to(root):
                raise ValueError(f"Invalid runtime file: {item}")
            files.add(item.relative_to(root))
    return sorted(files)


def package():
    listed = subprocess.run(
        [str(SOURCE / "buildtools" / "win" / "gn.exe"), "desc", str(OUTPUT), "//chrome:chrome", "runtime_deps"],
        cwd=SOURCE,
        env=environment(),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    files = runtime_files(OUTPUT, listed)
    with zipfile.ZipFile(PACKAGE, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in files:
            archive.write(OUTPUT / name, name.as_posix())
    with zipfile.ZipFile(PACKAGE) as archive:
        for required in ("chrome.exe", "chrome.dll"):
            archive.getinfo(required)
        bad = archive.testzip()
        if bad:
            raise ValueError(f"Corrupt package entry: {bad}")
    print(f"Package: {PACKAGE.stat().st_size >> 20} MB", flush=True)


GIB = 1 << 30


def free(required=0, location=ROOT.anchor):
    available = shutil.disk_usage(location).free
    print(f"{location}: {available / GIB:.2f} GiB free, need {required / GIB:.2f}", flush=True)
    if available < required:
        raise RuntimeError("Insufficient disk space. Keep the previous checkpoint.")


def restore():
    with zipfile.ZipFile(STATE) as archive:
        expanded = sum(entry.file_size for entry in archive.infolist())
    free(expanded + GIB)
    run("7z", "x", STATE, f"-o{ROOT.anchor}", "-y", "-bso0", folder=ROOT.anchor)
    STATE.unlink()
    wanted = json.loads((HERE / "version.json").read_text())["version"]
    saved = ".".join(line.partition("=")[2] for line in (SOURCE / "chrome" / "VERSION").read_text().split())
    if saved != wanted:
        raise RuntimeError(f"The checkpoint holds Chromium {saved}, version.json asks for {wanted}. Start a new build.")


PROBE = """<!DOCTYPE html><div id=box style="width:100px;height:50px"></div><script>
(async () => {
  const seen = {};
  const note = async (name, read) => {
    const late = new Promise((resolve) => setTimeout(resolve, 15000, "no answer"));
    try { seen[name] = await Promise.race([read(), late]); } catch (error) { seen[name] = error.name; }
  };
  await note("cores", () => navigator.hardwareConcurrency);
  await note("memory_gb", () => navigator.deviceMemory);
  await note("display", () => [screen.width, screen.height, screen.availWidth, screen.availHeight]);
  await note("device_width", () => matchMedia(`(device-width: ${screen.width}px)`).matches);
  await note("timezone", () => Intl.DateTimeFormat().resolvedOptions().timeZone);
  await note("offset", () => new Date(Date.UTC(2026, 0, 1)).getTimezoneOffset());
  await note("rect", () => box.getBoundingClientRect().width);
  await note("devices", async () => (await navigator.mediaDevices.enumerateDevices()).length);
  await note("touch", () => [navigator.maxTouchPoints, "ontouchstart" in window, matchMedia("(any-pointer: coarse)").matches, matchMedia("(pointer: fine) and (hover: hover)").matches]);
  await note("webrtc", () => typeof new RTCPeerConnection());
  await note("audio", async () => {
    const context = new OfflineAudioContext(1, 5000, 44100);
    const tone = new OscillatorNode(context, {type: "triangle", frequency: 10000});
    tone.connect(context.destination);
    tone.start();
    const heard = (await context.startRendering()).getChannelData(0);
    return heard.reduce((sum, sample) => sum + Math.abs(sample), 0);
  });
  await note("canvas", () => {
    const pen = new OffscreenCanvas(200, 40).getContext("2d");
    pen.fillStyle = "#f4e9d8";
    pen.fillRect(0, 0, 200, 40);
    pen.font = "24px sans-serif";
    pen.fillStyle = "#2a4d8f";
    pen.fillText("LocalMized", 5, 28);
    return pen.getImageData(0, 0, 200, 40).data.reduce((sum, value, place) => (sum * 31 + value + place) % 1000003, 0);
  });
  await note("fonts", () => {
    const pen = new OffscreenCanvas(1, 1).getContext("2d");
    const wide = (font) => { pen.font = `40px ${font}`; return pen.measureText("LocalMized wide text").width; };
    return wide("Impact, monospace") === wide("monospace");
  });
  await note("card", () => {
    const view = new OffscreenCanvas(1, 1).getContext("webgl2");
    const names = view.getExtension("WEBGL_debug_renderer_info");
    return [view.getParameter(names.UNMASKED_VENDOR_WEBGL), view.getParameter(names.UNMASKED_RENDERER_WEBGL)];
  });
  await note("closed_port", () => fetch(`http://127.0.0.1:${new URLSearchParams(location.search).get("other")}/`, {mode: "no-cors"}).then(() => "open"));
  await note("address", async () => {
    const link = new RTCPeerConnection({iceServers: [{urls: "stun:nowhere.invalid"}]});
    link.createDataChannel("");
    const found = new Promise((resolve) => { link.onicecandidate = ({candidate}) => { if (!candidate || candidate.type === "srflx") resolve(candidate?.address ?? "none"); }; });
    await link.setLocalDescription();
    return found;
  });
  await note("worker", () => new Promise((resolve) => {
    const code = "postMessage([navigator.hardwareConcurrency, Intl.DateTimeFormat().resolvedOptions().timeZone])";
    new Worker(URL.createObjectURL(new Blob([code]))).onmessage = (event) => resolve(event.data);
  }));
  await fetch("/", {method: "POST", body: JSON.stringify(seen)});
})();
</script>"""

IDENTITY = {
    "seed": 12345,
    "canvas": True,
    "webgl_image": True,
    "battery": True,
    "fonts": ["Impact"],
    "address": "",
    "audio": True,
    "rects": True,
    "webrtc_off": True,
    "touch_off": True,
    "devices": "masked",
    "cores": 6,
    "memory_gb": 4,
    "display": {"width": 1366, "height": 768, "available_width": 1366, "available_height": 728},
    "timezone": "America/New_York",
    "card": {
        "vendor": "Google Inc. (NVIDIA)",
        "renderer": "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "maker": "nvidia", "generation": "ampere", "lacking": [],
    },
}
ANNOUNCED_ADDRESS = "203.0.113.7"
PAGE_HOST = "page.test"


def probe(browser, folder, identity=None):
    answers = []

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PROBE.encode())

        def do_POST(self):
            answers.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()
            answered.set()

        def log_message(self, *_):
            pass

    answered = threading.Event()
    with HTTPServer(("127.0.0.1", 0), Page) as server, HTTPServer(
        ("127.0.0.1", 0), Page
    ) as other, tempfile.TemporaryDirectory(dir=folder, ignore_cleanup_errors=True) as profile:
        for listener in (server, other):
            threading.Thread(target=listener.serve_forever, daemon=True).start()
        if identity:
            values = identity | {"closed_ports": [other.server_port]}
            text = base64.b64encode(json.dumps(values).encode()).decode()
            switches = [f"--localmized-identity={text}"]
        else:
            switches = []
        page = f"http://{PAGE_HOST}:{server.server_port}"
        process = subprocess.Popen(
            [str(browser), "--headless", "--no-first-run", "--disable-background-networking",
             "--enable-unsafe-swiftshader", f"--user-data-dir={profile}", *switches,
             f"--host-resolver-rules=MAP {PAGE_HOST} 127.0.0.1", f"--unsafely-treat-insecure-origin-as-secure={page}",
             f"{page}/?other={other.server_port}"],
        )
        try:
            if not answered.wait(60):
                raise RuntimeError("The test page did not answer within 60 seconds")
        finally:
            process.terminate()
            process.wait(30)
            server.shutdown()
            other.shutdown()
    return answers[0]


def check_identity(browser, folder):
    real = probe(browser, folder)
    changed = probe(browser, folder, IDENTITY)
    announced = probe(browser, folder, IDENTITY | {"webrtc_off": False, "address": ANNOUNCED_ADDRESS})
    print(f"Real: {real}\nWith identity: {changed}\nWith address: {announced}", flush=True)
    display = IDENTITY["display"]
    wanted = {
        "cores": IDENTITY["cores"],
        "memory_gb": IDENTITY["memory_gb"],
        "display": [display["width"], display["height"], display["available_width"], display["available_height"]],
        "device_width": True,
        "timezone": IDENTITY["timezone"],
        "offset": 300,
        "devices": 3,
        "touch": [0, False, False, True],
        "webrtc": "NotSupportedError",
        "worker": [IDENTITY["cores"], IDENTITY["timezone"]],
        "fonts": True,
        "card": [IDENTITY["card"]["vendor"], IDENTITY["card"]["renderer"]],
        "closed_port": "TypeError",
    }
    wrong = [name for name, value in wanted.items() if changed[name] != value]
    wrong += [name for name in ("rect", "audio") if not 0 < abs(changed[name] / real[name] - 1) < 1e-4]
    if changed["canvas"] == real["canvas"]:
        wrong.append("canvas")
    if announced["address"] != ANNOUNCED_ADDRESS:
        wrong.append("address")
    if wrong:
        raise RuntimeError(f"The identity was not applied to: {', '.join(wrong)}")


def smoke(installed=None):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp)
        if installed is None:
            with zipfile.ZipFile(PACKAGE) as archive:
                free(sum(entry.file_size for entry in archive.infolist()) + GIB, folder)
                archive.extractall(folder)
            installed = folder / "chrome.exe"
            check_identity(installed, folder)
        result = subprocess.run(
            [str(installed), "--headless", "--no-first-run",
             "--disable-background-networking", f"--user-data-dir={folder / 'test-profile'}",
             "--dump-dom", "data:text/html,<title>core-started</title>"],
            stdout=subprocess.PIPE, timeout=90, check=True, cwd=folder,
        )
        if b"<title>core-started</title>" not in result.stdout:
            raise RuntimeError("Packaged Chromium failed to render the test page")
        print(f"{installed} rendered the offline test page.")


def save():
    command = ["7z", "a", "-tzip", "-mx=1", "-mtc=on", "-bso0", str(STATE), str(ROOT)]
    print(">", *command, flush=True)
    code = subprocess.run(command, cwd=ROOT.anchor).returncode
    if code not in (0, SEVEN_ZIP_WARNING):
        sys.exit(f"Saving the state failed with exit code {code}.")
    print(f"State: {STATE.stat().st_size >> 20} MB", flush=True)


def stage(minutes):
    deadline = float(os.environ["STARTED"]) + minutes * 60
    free()
    if os.environ.get("CHECKPOINT"):
        previous = STATE.stat().st_size
        restore()
    else:
        previous = 0
        free(30 * GIB)
        fetch()
    free(previous + 5 * GIB)
    patch()
    configure()
    result = compile_until(deadline, *[f"../../{name}^" for name in patched_sources()])
    if result == "finished":
        result = compile_until(deadline, "chrome")
    (ROOT / "compile-result.txt").write_text(result)
    free()
    save()
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write(f"result={result}\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["build", "restore", "package", "smoke"])
    parser.add_argument("--minutes", type=int, default=120)
    args = parser.parse_args()
    if args.operation == "build":
        stage(args.minutes)
    elif args.operation == "restore":
        restore()
    elif args.operation == "package":
        marker = ROOT / "compile-result.txt"
        if marker.exists() and marker.read_text().strip() != "finished":
            sys.exit("Incomplete checkpoint. Resume the build first.")
        free(2 * GIB)
        package()
    else:
        smoke()


if __name__ == "__main__":
    main()
