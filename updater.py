"""Synchronize one installed VIREE VI repository slot. Never launch processes."""
import json
import logging
import os
import re
import time
import threading
from urllib.parse import urlencode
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


def installed():
    rows = fetch(MANAGER + "/list_payloads")["items"]
    item = one((p for p in rows if p.get("id") == ID and
                p.get("source_url") in SOURCES), "Installed VIREE VI from dviree")
    return item["source_url"], version(item["version"])


def sync():
    target = entry(fetch(SOURCE + "?t=" + str(int(time.time()))))
    tag = target["version"]
    wanted = version(tag)
    if (target["url"] != f"{BASE}/releases/download/{tag}/VIREE_VI.elf"
            or target["filename"] != "VIREE_VI.elf"
            or not re.fullmatch("[a-fA-F0-9]{64}", target["checksum"])):
        raise ValueError("Unexpected release URL, filename or SHA-256")
    source, current = installed()
    if current >= wanted:
        return f"Up to date (catalog {tag})"
    catalog = fetch(MANAGER + "/repository_refresh", True)
    repo = one((s for s in catalog["sources"] if s["url"] == source), "Source")
    if repo.get("error") or any(entry(repo)[k] != target[k]
                               for k in ("version", "checksum", "url")):
        return f"Waiting for Payload Manager catalog {tag}"
    # The built-in updater may have completed while the catalog was loading.
    before, now = installed()
    if before != source or now >= wanted:
        return "Installation changed, rechecking"
    logging.info("Installing %s", tag)
    query = urlencode({"id": ID, "source_url": source})
    reply = fetch(MANAGER + "/repository_install?" + query, True)
    if installed() != (source, wanted):
        raise RuntimeError(f"Install unconfirmed: {str(reply)[:200]}")
    return f"Verified installed {tag}"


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
            status = sync()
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
