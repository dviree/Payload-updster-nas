"""Update VIREE VI and FruitBasket Port only while idle. Activate verified VIREE VI updates through Payload Manager."""
from dataclasses import dataclass
import base64
import json
import logging
import os
import re
import time
import threading
import ftplib
import hashlib
import io
import secrets
from urllib.request import Request, urlopen

@dataclass(frozen=True)
class Package:
    repo: str
    id: str
    elf: str

    @property
    def base(self):
        return "https://github.com/dviree/" + self.repo

    @property
    def source(self):
        return "https://raw.githubusercontent.com/dviree/" + self.repo + "/main/repo.json"

    @property
    def sources(self):
        return {root + suffix for root in (self.base + "/raw/", self.source.removesuffix("main/repo.json"))
                for suffix in ("main/repo.json", "refs/heads/main/repo.json")}


VI = Package("VIREE-VI", "viree-vi", "VIREE_VI.elf")
FB = Package("FruitBasket-port", "fruitbasket-port", "FruitBasket-port.elf")
BASE = VI.base
SOURCE = VI.source
SOURCES = VI.sources
MANAGER = "http://" + os.environ["PS5_HOST"] + ":8084"
ID = VI.id


def fetch(url, post=False):
    req = Request(url, data=b"" if post else None,
                  headers={"X-PLDMGR-Request": "1", "User-Agent": "VIREE-NAS/1"})
    with urlopen(req, timeout=90 if post else 8) as response:
        return json.load(response)


def version(value, pkg=VI):
    if pkg == FB:
        match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:-port[.-]?(\d+))?", value)
        if not match:
            raise ValueError("Unexpected FruitBasket version")
        return tuple(map(int, match.groups("0")))
    if not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError("Expected stable version: %r" % value)
    return tuple(map(int, value.lstrip("v").split(".")))


def one(rows, label):
    matches = list(rows)
    if len(matches) != 1:
        raise ValueError(f"{label}: expected one match, got {len(matches)}")
    return matches[0]


def entry(repo, pkg=VI):
    return one((p for p in repo["payloads"] if p.get("id") == pkg.id), pkg.id)


def installed_item(pkg=VI):
    rows = fetch(MANAGER + "/list_payloads")["items"]
    matches = [p for p in rows if p.get("id") == pkg.id and p.get("source_url") in pkg.sources]
    if pkg == FB and not matches:
        return None
    return one(matches, "Installed " + pkg.repo + " from dviree")


def installed(pkg=VI):
    item = installed_item(pkg)
    if item:
        return item["source_url"], version(item["version"], pkg)


API = "https://api.github.com/repos/dviree/VIREE-VI/contents/repo.json?ref=main"
_next_api = 0
_latest = None


def catalog():
    global _next_api, _latest
    now = time.monotonic()
    sources = [SOURCE + "?t=" + str(int(time.time()))]
    if now >= _next_api:
        _next_api = now + 90
        sources.append(API)
    for url in sources:
        try:
            data = fetch(url)
            if url == API:
                data = json.loads(base64.b64decode(data["content"]))
            candidate = entry(data)
            validate(candidate)
            if _latest is None or version(candidate["version"]) > version(_latest["version"]):
                _latest = candidate
                logging.info("Catalog %s via %s", candidate["version"], "API" if url == API else "raw")
        except Exception as exc:
            logging.warning("Catalog %s: %s", url.split("?")[0], exc)
    if _latest is None:
        raise ValueError("No valid catalog")
    return _latest


def validate(target, pkg=VI):
    tag = target["version"]
    wanted = version(tag, pkg)
    if (target["id"] != pkg.id or target["url"] != f"{pkg.base}/releases/download/{tag}/{pkg.elf}"
            or target["filename"] != pkg.elf
            or not re.fullmatch("[a-fA-F0-9]{64}", target["checksum"])):
        raise ValueError("Unexpected release URL, filename or SHA-256")
    return wanted


ELF = VI.elf
META = "meta.json"
LIMIT = 32 * 1024 * 1024


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def download(target, pkg=VI):
    validate(target, pkg)
    with urlopen(target["url"], timeout=45) as response:
        if not response.geturl().startswith("https://"):
            raise ValueError("Insecure redirect")
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT or not data.startswith(b"\x7fELF") or digest(data) != target["checksum"].lower():
        raise ValueError("Unexpected ELF or SHA-256")
    return data


def read_remote(ftp, name):
    buf = io.BytesIO()

    def write(block):
        if buf.tell() + len(block) > LIMIT:
            raise ValueError("Oversized file")
        buf.write(block)

    ftp.retrbinary("RETR " + name, write, 65536)
    return buf.getvalue()


def transfer(ftp, item, target, data, pkg=VI):
    slot = item["slot"]
    if (not re.fullmatch(r"repo/" + re.escape(pkg.id) + r"@[a-fA-F0-9]{8}", slot)
            or item["path"] != "/data/pldmgr/payloads/" + slot + "/" + pkg.elf):
        raise ValueError("Unexpected Payload Manager slot: " + slot)
    ftp.cwd(item["path"].rsplit("/", 1)[0])
    original = read_remote(ftp, META)
    meta = json.loads(original)
    if (meta["kind"] != "repo" or meta["id"] != pkg.id or meta["filename"] != pkg.elf
            or meta["source_url"] != item["source_url"] or meta["source_url"] not in pkg.sources
            or version(meta["version"], pkg) != version(item["version"], pkg)
            or version(meta["version"], pkg) >= validate(target, pkg)):
        raise ValueError("Slot changed or metadata mismatch")
    old = read_remote(ftp, pkg.elf)
    # A connection loss between the two renames may leave only metadata pending.
    if old != data and digest(old) != meta["checksum"].lower():
        raise ValueError("Existing ELF checksum differs from metadata")
    for key in ("version", "checksum", "url", "last_update", "details_url",
                "description", "author", "category", "source", "name"):
        if key in target:
            meta[key] = target[key]
    meta["installed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime())
    new_meta = (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode()
    staged = set()

    def stage(name, content):
        tmp = ".nas-" + secrets.token_hex(8) + ".part"
        staged.add(tmp)
        ftp.storbinary("STOR " + tmp, io.BytesIO(content), 65536)
        if read_remote(ftp, tmp) != content:
            raise ValueError("FTP verification failed for " + name)
        return tmp

    try:
        binary = stage(pkg.elf, data) if old != data else None
        record = stage(META, new_meta)
        if read_remote(ftp, META) != original or read_remote(ftp, pkg.elf) != old:
            raise RuntimeError("PS5 changed during transfer")
        idle_guard()
        if binary:
            ftp.rename(binary, pkg.elf)
            staged.remove(binary)
        try:
            if read_remote(ftp, pkg.elf) != data or read_remote(ftp, META) != original:
                raise RuntimeError("PS5 changed before metadata update")
            ftp.rename(record, META)
            staged.remove(record)
        except Exception:
            if binary and read_remote(ftp, META) == original and read_remote(ftp, pkg.elf) == data:
                backup = stage(pkg.elf, old)
                ftp.rename(backup, pkg.elf)
                staged.remove(backup)
            raise
        if read_remote(ftp, META) != new_meta or read_remote(ftp, pkg.elf) != data:
            raise RuntimeError("Final verification failed")
    finally:
        for tmp in staged:
            try:
                ftp.delete(tmp)
            except ftplib.all_errors:
                logging.warning("Could not clean PS5 staging file %s", tmp)


def sync(pkg=VI):
    item = installed_item(pkg)
    if item is None:
        return "Waiting for first installation via Payload Manager"
    target = catalog() if pkg == VI else entry(fetch(pkg.source + "?t=" + str(int(time.time()))), pkg)
    wanted = validate(target, pkg)
    if version(item["version"], pkg) >= wanted:
        return f"Up to date (installed {item['version']})"
    idle_guard()
    tag = target["version"]
    with ftplib.FTP() as ftp:
        ftp.connect(os.environ["PS5_HOST"], 2121, timeout=20)
        ftp.login()
        logging.info("Downloading %s %s from GitHub Releases to RAM", pkg.repo, tag)
        data = download(target, pkg)
        logging.info("SHA-256 OK, transferring %s to PS5", tag)
        transfer(ftp, item, target, data, pkg)
    if installed(pkg) != (item["source_url"], wanted):
        raise RuntimeError("FTP verified, awaiting Payload Manager confirmation")
    return f"Verified installed {tag} via FTP"


STATUS = "http://" + os.environ["PS5_HOST"] + ":4206/api/status"



def live():
    state = fetch(STATUS)
    if type(state.get("game")) is not int or state["game"] not in (0, 1):
        raise ValueError("Missing or invalid game state")
    return version(state["version"]), state["game"]


CONFIG = STATUS.rsplit("/", 1)[0] + "/config"


def config_flag():
    with urlopen(CONFIG, timeout=5) as response:
        raw = response.read(32768)
    flags = re.findall(rb"^auto_update=([01])\r?$", raw, re.M)
    if len(raw) >= 32767 or len(flags) != 1:
        raise ValueError("Unexpected config, leaving it untouched")
    return flags[0] == b"1"


def prepare():
    active, game = live()
    if game:
        return "Waiting for GTA VI to close before setup or installation"
    if config_flag():
        if live() != (active, 0):
            return "Status changed, deferring setup"
        req = Request(CONFIG, data=b"auto_update=0\n", headers={"Content-Type": "text/plain"})
        with urlopen(req, timeout=5) as response:
            response.read(512)
        if config_flag():
            raise RuntimeError("Could not verify auto_update=0")
        return "Saved and verified auto_update=0. Waiting for config reload"
    return None


def idle_guard():
    if live()[1] or config_flag():
        raise RuntimeError("Installation deferred: game running or self-update enabled")


_retry_at = 0


def activate(target):
    """Only replace a responding, older copy. Never start a stopped payload."""
    global _retry_at
    wanted = validate(target)
    tag = target["version"]
    current, game = live()
    if current >= wanted:
        return "Active v" + ".".join(map(str, current))
    if game:
        return f"Installed {tag}, waiting for GTA VI to close"
    if time.monotonic() < _retry_at:
        return f"Waiting for active {tag}"
    # Allow the ELF's own update check at game exit to finish first.
    time.sleep(6)
    item = installed_item()
    slot = item.get("slot", "")
    if (version(item["version"]) != wanted or item.get("checksum", "").lower() != target["checksum"].lower()
            or not re.fullmatch(r"repo/viree-vi@[a-fA-F0-9]{8}", slot)
            or item.get("path") != "/data/pldmgr/payloads/" + slot + "/" + ELF):
        return "Launch deferred: installed slot or checksum differs from catalog"
    if live() != (current, 0):
        return "Launch deferred: game or version changed"
    _retry_at = time.monotonic() + 180
    logging.info("Launching %s through Payload Manager", tag)
    req = Request(MANAGER + "/loadpayload:" + slot, data=b"",
                  headers={"X-PLDMGR-Request": "1"})
    with urlopen(req, timeout=15) as response:
        response.read(1024)
    for _ in range(10):
        time.sleep(1)
        try:
            active, game = live()
        except (OSError, ValueError):
            continue
        if active == wanted:
            return f"Verified active {tag}"
        if game or active > wanted:
            break
    return f"Launch sent, active {tag} not confirmed"


def cycle():
    waiting = prepare()
    if waiting:
        return waiting
    result = sync()
    if result.startswith("Verified installed"):
        logging.info(result)
    try:
        return f"{result}. {activate(_latest)}"
    except Exception as exc:
        return f"{result}. Activation unconfirmed: {exc}"


def both():
    # Keep FTP writes serialized. Each sync also rechecks idle status before replacing files.
    try:
        vi = cycle()
        if vi.startswith(("Waiting", "Status changed", "Saved and verified")):
            return f"Both packages: {vi}"
    except Exception as exc:
        vi = f"Retrying: {exc}"
    try:
        idle_guard()
        fb = sync(FB)
    except Exception as exc:
        fb = f"Deferred: {exc}"
    return f"VIREE VI: {vi} | FruitBasket Port: {fb}"


TOPIC = "dviree-viree-vi-catalog"


def listen(stream, wake):
    for line in stream:
        msg = json.loads(line)
        if (msg.get("event") == "message" and msg.get("topic") == TOPIC
                and msg.get("message") == "check"):
            wake.set()


def notifications(wake):
    delay = 2
    while True:
        try:
            with urlopen(f"https://ntfy.sh/{TOPIC}/json", timeout=100) as stream:
                logging.info("Connected to NAS notification channel")
                delay = 2
                listen(stream, wake)
        except Exception as exc:
            logging.warning("Notification channel offline, polling continues: %s", exc)
        time.sleep(delay)
        delay = min(delay * 2, 120)



# Read-only LAN dashboard; no Docker socket or remote execution.
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections import deque
from datetime import datetime, timezone

dashboard_lock = threading.Lock()
dashboard_history = deque(maxlen=50)
dashboard_state = {"status": "Starting", "checked_at": None, "packages": []}

def dashboard_inventory():
    rows = []
    for pkg in (VI, FB):
        row = {"name": pkg.repo, "installed": None, "active": None}
        try:
            item = installed_item(pkg)
            row["installed"] = item["version"] if item else None
        except Exception:
            row["unavailable"] = True
        if pkg == VI:
            try:
                row["active"] = "v" + ".".join(map(str, live()[0]))
            except Exception:
                pass
        rows.append(row)
    with dashboard_lock:
        dashboard_state["packages"] = rows

def dashboard_poll():
    while True:
        dashboard_inventory()
        time.sleep(15)


def dashboard_record(status):
    with dashboard_lock:
        now = datetime.now(timezone.utc).isoformat()
        if status != dashboard_state["status"]:
            dashboard_history.appendleft({"time": now, "status": status})
        dashboard_state.update(status=status, checked_at=now)

DASHBOARD_HTML = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Payload Updster</title><style>
body{background:#101827;color:#eef4ff;font:clamp(16px,2vw,24px) system-ui,sans-serif;margin:4vw;max-width:1100px}
h1{font-size:clamp(28px,4vw,42px)}article{background:#202c40;padding:24px;margin:16px 0;border-radius:12px}
small{color:#aabbd2}button{font:inherit;padding:12px 24px}button:focus{outline:4px solid #69aaff}
</style></head><body><h1>Payload Updster</h1><small id="connection">Connecting...</small>
<main id="packages"></main><section id="operation"></section><button autofocus onclick="refresh()">Refresh status</button>
<h2>Update history</h2><section id="history"></section><script>
function card(parent,txt){var a=document.createElement('article');a.textContent=txt;parent.appendChild(a);return a} function local(t){return t?new Date(t).toLocaleString('sv-SE',{timeZone:'Europe/Stockholm'}):'pending'}
async function refresh(){try{var r=await fetch('/api/status',{cache:'no-store'});if(!r.ok)throw Error();
var s=await r.json();document.getElementById('connection').textContent='Last check: '+local(s.checked_at);
var p=document.getElementById('packages');p.textContent='';(s.packages||[]).forEach(x=>{var a=card(p,x.name+' — Installed: '+(x.unavailable?'Unavailable':x.installed||'Not installed')+' | Active: '+(x.active||'Not verified'));if(x.active&&x.active===x.installed)a.style.borderLeft='5px solid #55d68b'});var o=document.getElementById('operation');o.textContent='';s.status.split(' | ').forEach(x=>{var a=card(o,x);if(x.includes('Up to date'))a.style.borderLeft='5px solid #55d68b'});
var h=document.getElementById('history');h.textContent='';s.history.forEach(x=>card(h,local(x.time)+' — '+x.status));
}catch(e){document.getElementById('connection').textContent='NAS unavailable; displayed status may be stale'}}
refresh();setInterval(refresh,5000);
</script></body></html>"""

class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/status":
            with dashboard_lock:
                body = json.dumps(dict(dashboard_state, history=list(dashboard_history))).encode()
            kind = "application/json"
        elif self.path == "/":
            body = DASHBOARD_HTML.encode()
            kind = "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

def start_dashboard():
    server = ThreadingHTTPServer(("0.0.0.0", 8646), DashboardHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    start_dashboard()
    threading.Thread(target=dashboard_poll, daemon=True).start()
    wake = threading.Event()
    threading.Thread(target=notifications, args=(wake,), daemon=True).start()
    previous = None
    while True:
        started = time.monotonic()
        try:
            status = both()
        except Exception as exc:
            status = f"Retrying: {exc}"
        dashboard_record(status)
        if status != previous:
            logging.info(status)
            previous = status
        # Coalesce public hints and bound the rate during bursts.
        if wake.wait(15):
            time.sleep(max(0, 5 - (time.monotonic() - started)))
            wake.clear()
            logging.info("Release signal received, checking GitHub")
