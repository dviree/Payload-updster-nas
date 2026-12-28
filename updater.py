"""Install VIREE VI only while idle. Never launch or stop a PS5 process."""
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

BASE = "https://github.com/dviree/VIREE-VI"
RAW = "https://raw.githubusercontent.com/dviree/VIREE-VI/"
SOURCE = RAW + "main/repo.json"
SOURCES = {SOURCE, RAW + "refs/heads/main/repo.json", BASE + "/raw/main/repo.json",
           BASE + "/raw/refs/heads/main/repo.json"}
MANAGER = "http://" + os.environ["PS5_HOST"] + ":8084"
ID = "viree-vi"


def fetch(url, post=False):
    req = Request(url, data=b"" if post else None,
                  headers={"X-PLDMGR-Request": "1", "User-Agent": "VIREE-NAS/1"})
    with urlopen(req, timeout=90 if post else 8) as response:
        return json.load(response)


def version(value):
    if not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError("Expected stable version: %r" % value)
    return tuple(map(int, value.lstrip("v").split(".")))


def one(rows, label):
    matches = list(rows)
    if len(matches) != 1:
        raise ValueError(f"{label}: expected one match, got {len(matches)}")
    return matches[0]


def entry(repo):
    return one((p for p in repo["payloads"] if p.get("id") == ID), ID)


def installed_item():
    rows = fetch(MANAGER + "/list_payloads")["items"]
    item = one((p for p in rows if p.get("id") == ID and
                p.get("source_url") in SOURCES), "Installed VIREE VI from dviree")
    return item


def installed():
    item = installed_item()
    return item["source_url"], version(item["version"])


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


def validate(target):
    tag = target["version"]
    wanted = version(tag)
    if (target["url"] != f"{BASE}/releases/download/{tag}/VIREE_VI.elf"
            or target["filename"] != "VIREE_VI.elf"
            or not re.fullmatch("[a-fA-F0-9]{64}", target["checksum"])):
        raise ValueError("Unexpected release URL, filename or SHA-256")
    return wanted


ELF = "VIREE_VI.elf"
META = "meta.json"
LIMIT = 32 * 1024 * 1024


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def download(target):
    validate(target)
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


def transfer(ftp, item, target, data):
    slot = item["slot"]
    if (not re.fullmatch(r"repo/viree-vi@[a-fA-F0-9]{8}", slot)
            or item["path"] != "/data/pldmgr/payloads/" + slot + "/" + ELF):
        raise ValueError("Unexpected Payload Manager slot: " + slot)
    ftp.cwd(item["path"].rsplit("/", 1)[0])
    original = read_remote(ftp, META)
    meta = json.loads(original)
    if (meta["kind"] != "repo" or meta["id"] != ID or meta["filename"] != ELF
            or meta["source_url"] != item["source_url"] or meta["source_url"] not in SOURCES
            or version(meta["version"]) != version(item["version"])
            or version(meta["version"]) >= validate(target)):
        raise ValueError("Slot changed or metadata mismatch")
    old = read_remote(ftp, ELF)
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
        binary = stage(ELF, data) if old != data else None
        record = stage(META, new_meta)
        if read_remote(ftp, META) != original or read_remote(ftp, ELF) != old:
            raise RuntimeError("PS5 changed during transfer")
        idle_guard()
        if binary:
            ftp.rename(binary, ELF)
            staged.remove(binary)
        try:
            if read_remote(ftp, ELF) != data or read_remote(ftp, META) != original:
                raise RuntimeError("PS5 changed before metadata update")
            ftp.rename(record, META)
            staged.remove(record)
        except Exception:
            if binary and read_remote(ftp, META) == original and read_remote(ftp, ELF) == data:
                backup = stage(ELF, old)
                ftp.rename(backup, ELF)
                staged.remove(backup)
            raise
        if read_remote(ftp, META) != new_meta or read_remote(ftp, ELF) != data:
            raise RuntimeError("Final verification failed")
    finally:
        for tmp in staged:
            try:
                ftp.delete(tmp)
            except ftplib.all_errors:
                logging.warning("Could not clean PS5 staging file %s", tmp)


def sync():
    target = catalog()
    wanted = validate(target)
    item = installed_item()
    if version(item["version"]) >= wanted:
        return f"Up to date (installed {item['version']})"
    idle_guard()
    tag = target["version"]
    with ftplib.FTP() as ftp:
        ftp.connect(os.environ["PS5_HOST"], 2121, timeout=20)
        ftp.login()
        logging.info("Downloading %s from GitHub Releases to RAM", tag)
        data = download(target)
        logging.info("SHA-256 OK, transferring %s to PS5", tag)
        transfer(ftp, item, target, data)
    if installed() != (item["source_url"], wanted):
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


def cycle():
    waiting = prepare()
    if waiting:
        return waiting
    result = sync()
    if result.startswith("Verified installed"):
        logging.info(result)
    current, game = live()
    label = "v" + ".".join(map(str, current))
    if current < validate(_latest):
        return f"{result}. Active {label}. New version on next normal launch"
    return f"{result}. Active {label}"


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


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    wake = threading.Event()
    threading.Thread(target=notifications, args=(wake,), daemon=True).start()
    previous = None
    while True:
        started = time.monotonic()
        try:
            status = cycle()
        except Exception as exc:
            status = f"Retrying: {exc}"
        if status != previous:
            logging.info(status)
            previous = status
        # Coalesce public hints and bound the rate during bursts.
        if wake.wait(15):
            time.sleep(max(0, 5 - (time.monotonic() - started)))
            wake.clear()
            logging.info("Release signal received, checking GitHub")
