"""NAS Media: serves a read-only media folder to the PS5 browser, converting only what it cannot play."""
import hashlib
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import threading
import time
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MEDIA = Path(os.environ.get("MEDIA_DIR", "/media"))
CACHE = Path(os.environ.get("CACHE_DIR", "/cache"))
CONFIG = Path(os.environ.get("CONFIG_DIR", "/config"))
PORT = int(os.environ.get("PORT", "8380"))
PS5_HOST = os.environ.get("PS5_HOST", "")
ELF_PORT = int(os.environ.get("PS5_ELF_PORT", "9021"))
HERE = Path(__file__).resolve().parent
ELF = HERE / "ps5" / "nas-media.elf"

VIDEO = {".mp4", ".m4v", ".mkv", ".avi", ".mov", ".webm", ".ts", ".m2ts", ".mts", ".wmv", ".mpg", ".mpeg", ".flv"}
AUDIO = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".wma"}
PHOTO = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
IMAGES = (".jpg", ".jpeg", ".png", ".webp")
TEXT_SUBS = {"subrip", "ass", "ssa", "mov_text", "webvtt", "text"}
SKIP_DIRS = {"@eadir", "#recycle", "@recycle", "#snapshot", "lost+found", "$recycle.bin"}
MIME = {".mp4": "video/mp4", ".m4v": "video/mp4", ".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac",
        ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4s": "video/iso.segment", ".webp": "image/webp",
        ".m3u8": "application/vnd.apple.mpegurl", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".html": "text/html; charset=utf-8"}

EPISODE = re.compile(r"(?i)(?:^|[ ._\-\[(])(?:s(\d{1,2})[ ._-]*e(\d{1,3})|(\d{1,2})x(\d{2,3}))(?!\d)")
SEASON_DIR = re.compile(r"(?i)^(season|säsong|sasong|series|s)[ ._-]*\d+$|^specials$")
YEAR = re.compile(r"[ ._(\[]((?:19|20)\d\d)(?=[ ._)\]]|$)")
JUNK = re.compile(r"(?i)[ ._\-\[(](2160p|1080p|720p|480p|4k|uhd|blu-?ray|bdrip|web-?dl|webrip|hdtv|dvdrip|x26[45]|h\.?26[45]|hevc|remux)\b.*$")
SEGMENT = re.compile(r"seg(\d{5})\.m4s")
URL = re.compile(r"http://[A-Za-z0-9.-]{1,200}(?::\d{1,5})?/")

SEGMENTS_AHEAD = 30
BYTES_AHEAD = 256 << 20
SESSION_IDLE = 120
MAX_SESSIONS = 4


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


# --- Library -----------------------------------------------------------------

def clean(name):
    name = re.sub(r"\[[^\]]*\]", " ", name)
    return re.sub(r"\s+", " ", re.sub(r"[._]+", " ", name)).strip(" -([") or name


def movie_title(stem):
    years = [m for m in YEAR.finditer(stem) if m.start() > 0]
    if years:
        return clean(stem[:years[-1].start()]), int(years[-1][1])
    return clean(JUNK.sub("", stem)), None


def describe(rel, stat):
    """Build the public entry for one file, or None when it is not media."""
    ext = rel.suffix.lower()
    kind = "video" if ext in VIDEO else "music" if ext in AUDIO else "photo" if ext in PHOTO else None
    if not kind:
        return None
    entry = {"id": hashlib.sha256(os.fsencode(rel)).hexdigest()[:20], "added": int(stat.st_mtime)}
    folder = rel.parent.name
    if kind == "video":
        match = EPISODE.search(rel.stem)
        if match:
            show = clean(YEAR.sub("", rel.stem[:match.start()])) if rel.stem[:match.start()].strip(" ._-") else ""
            if not show:
                parents = [p for p in rel.parts[:-1] if not SEASON_DIR.match(p)]
                show = clean(parents[-1]) if parents else "Okänd serie"
            season, episode = int(match[1] or match[3]), int(match[2] or match[4])
            tail = clean(JUNK.sub("", " " + rel.stem[match.end():]))
            entry.update(type="episode", show=show, season=season, episode=episode,
                         title=tail.strip() or "Avsnitt %d" % episode)
        else:
            title, year = movie_title(rel.stem)
            entry.update(type="movie", title=title, year=year)
    else:
        entry.update(type=kind, title=rel.stem, folder=str(rel.parent) if folder else "", album=folder or "Övrigt")
    return entry


class Library:
    def __init__(self):
        self.items, self.paths = {}, {}
        self.scanning = threading.Lock()
        self.ready = False

    def scan(self):
        if not self.scanning.acquire(blocking=False):
            return False
        try:
            items, paths = {}, {}
            for root, dirs, files in os.walk(MEDIA):
                dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d.lower() not in SKIP_DIRS)
                names = {f.lower() for f in files}
                for name in sorted(files):
                    path = Path(root, name)
                    if name.startswith(".") or path.is_symlink():
                        continue
                    if path.suffix.lower() in PHOTO and is_artwork(path, names):
                        continue
                    try:
                        entry = describe(path.relative_to(MEDIA), path.stat())
                        json.dumps(entry, ensure_ascii=False).encode()  # Skip names that are not valid UTF-8.
                    except (OSError, UnicodeError):
                        continue
                    if entry:
                        items[entry["id"]], paths[entry["id"]] = entry, path
            self.items, self.paths, self.ready = items, paths, True
            logging.info("Library: %d files", len(items))
            return True
        finally:
            self.scanning.release()

    def path(self, item):
        path = self.paths.get(item)
        if not path or not path.is_file():
            raise Problem(404, "Filen finns inte längre")
        return path


def is_artwork(path, siblings):
    """Posters and covers next to other media are artwork, not photos."""
    stem = path.stem.lower()
    has_media = any(os.path.splitext(n)[1] in VIDEO | AUDIO for n in siblings)
    if stem in {"poster", "folder", "cover", "fanart", "backdrop", "banner"}:
        return has_media or stem in {"poster", "fanart"}
    stem = re.sub(r"-(poster|thumb|fanart)$", "", stem)
    return has_media and any(stem + ext in siblings for ext in VIDEO | AUDIO)


def artwork(path):
    names = [path.stem + "-poster", path.stem + "-thumb", path.stem]
    # A folder poster would be wrong for movies that share one folder, and for episodes.
    if path.suffix.lower() in AUDIO or sum(p.suffix.lower() in VIDEO for p in path.parent.iterdir()) == 1:
        names += ["poster", "folder", "cover"]
    present = {p.name.lower(): p for p in path.parent.iterdir()}
    for name in names:
        for ext in IMAGES:
            found = present.get((name + ext).lower())
            if found and found != path and not found.is_symlink():
                return found
    return None


# --- Inspection --------------------------------------------------------------

def run(args, timeout):
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=True).stdout
    except subprocess.TimeoutExpired:
        raise Problem(504, "Filen tog för lång tid att läsa") from None
    except subprocess.CalledProcessError as error:
        logging.warning("%s: %s", args[0], error.stderr.decode(errors="replace")[-400:])
        raise Problem(422, "Filen kunde inte läsas") from None


probes = {}


def probe(path):
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in probes:
        if len(probes) > 500:
            probes.clear()
        probes[key] = json.loads(run(["ffprobe", "-v", "error", "-of", "json", "-show_format", "-show_streams",
                                      "file:" + str(path)], 60))
    return probes[key]


def streams(info, kind):
    return [s for s in info["streams"] if s["codec_type"] == kind
            and not s.get("disposition", {}).get("attached_pic")]


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def label(stream, position):
    tags = {k.lower(): v for k, v in stream.get("tags", {}).items()}
    lang = tags.get("language", "und")
    parts = [tags.get("title"), None if lang == "und" else lang]
    return {"lang": lang, "label": " · ".join(p for p in parts if p) or "Spår %d" % (position + 1)}


def subtitles(path, info):
    """Text subtitles only; image subtitles (PGS, VobSub) are left out."""
    result = []
    for candidate in sorted(path.parent.iterdir()):
        if candidate.suffix.lower() in {".srt", ".vtt"} and not candidate.is_symlink() and (
                candidate.stem == path.stem or candidate.stem.startswith(path.stem + ".")):
            lang = candidate.stem[len(path.stem):].strip(".") or "und"
            result.append(({"lang": lang, "label": "Fil" + ("" if lang == "und" else " · " + lang)}, candidate))
    for position, stream in enumerate(streams(info, "subtitle")):
        if stream.get("codec_name") in TEXT_SUBS:
            result.append((label(stream, position), position))
    return result


def details(item):
    path = library.path(item)
    info = probe(path)
    video = streams(info, "video")
    return {**library.items[item], "duration": number(info["format"].get("duration")),
            "audio": [label(s, n) for n, s in enumerate(streams(info, "audio"))],
            "subs": [s for s, _ in subtitles(path, info)],
            "video": "%s %dp" % (video[0]["codec_name"].upper(), video[0].get("height", 0)) if video else None}


STAMP = r"(?:(\d+):)?(\d{1,2}):(\d{1,2})[,.](\d{1,3})"
CUE = re.compile(STAMP + r"\s*-->\s*" + STAMP)


def parse_cues(text):
    """Parse SRT or WebVTT into [start, end, text]."""
    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = block.strip("\n").split("\n")
        for at, line in enumerate(lines):
            match = CUE.search(line)
            if match:
                v = match.groups("0")
                start, end = (int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000
                              for h, m, s, ms in (v[:4], v[4:]))
                body = unescape(re.sub(r"<[^>]*>|\{\\[^}]*\}", "", "\n".join(lines[at + 1:]))).strip()
                if body and end > start:
                    cues.append([start, end, body])
                break
    return sorted(cues)


def cues(item, index):
    path = library.path(item)
    found = subtitles(path, probe(path))
    if not 0 <= index < len(found):
        raise Problem(404, "Undertexten finns inte")
    source = found[index][1]
    if isinstance(source, Path):
        raw = source.read_bytes()
    else:
        target = CACHE / "subs" / ("%s-%d-%d.srt" % (item, path.stat().st_mtime_ns, source))
        if not target.exists():
            # Extracting an embedded track reads the whole file, so keep the result.
            data = run(["ffmpeg", "-nostdin", "-v", "error", "-i", "file:" + str(path),
                        "-map", "0:s:%d" % source, "-f", "srt", "-"], 900)
            write_atomic(target, data)
        raw = target.read_bytes()
    for encoding in ("utf-8-sig", "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "cp1252", "latin-1"):
        try:
            return parse_cues(raw.decode(encoding))
        except UnicodeDecodeError:
            continue
    return []


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + secrets.token_hex(4))
    temporary.write_bytes(data)
    temporary.replace(path)


thumb_slots = threading.Semaphore(2)


def thumbnail(item):
    path = library.path(item)
    kind = library.items[item]["type"]
    source = (artwork(path) if kind != "photo" else None) or path
    target = CACHE / "thumbs" / ("%s-%d.jpg" % (item, source.stat().st_mtime_ns))
    if not target.exists():
        with thumb_slots:
            if not target.exists():
                seek = []
                if source == path and kind in ("movie", "episode"):
                    seek = ["-ss", "%.1f" % (number(probe(path)["format"].get("duration")) * 0.15)]
                try:
                    if source == path and kind == "music" and not any(
                            s["codec_type"] == "video" for s in probe(path)["streams"]):
                        raise Problem(422, "Ingen bild")
                    data = run(["ffmpeg", "-nostdin", "-v", "error", *seek, "-i", "file:" + str(source),
                                "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=min(480\\,iw):-2",
                                "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "-"], 60)
                except Problem as problem:
                    if problem.status != 422:
                        raise
                    data = b""  # Remember that there is no picture.
                write_atomic(target, data)
    if not target.stat().st_size:
        raise Problem(404, "Ingen bild")
    return target


# --- Playback ----------------------------------------------------------------

def playable(stream, hevc):
    """True when the browser can decode this video without conversion."""
    if stream.get("field_order", "progressive") not in ("progressive", "unknown"):
        return False
    if stream["codec_name"] == "h264":
        return stream.get("pix_fmt") in ("yuv420p", "yuvj420p") and stream.get("level", 0) <= 52
    return stream["codec_name"] == "hevc" and hevc and stream.get("pix_fmt") in ("yuv420p", "yuv420p10le")


def plan(path, info, audio, level, hevc):
    """Choose direct, remux or transcode. A higher level is the client's retry after a playback failure."""
    video, sound = streams(info, "video"), streams(info, "audio")
    ext = path.suffix.lower()
    if not video:
        return "direct" if level == 0 and ext in {".mp3", ".m4a", ".aac", ".wav", ".flac"} and \
            sound and sound[0]["codec_name"] != "alac" else "transcode"
    if level < 2 and playable(video[0], hevc):
        simple = ext in {".mp4", ".m4v"} and video[0].get("codec_tag_string") != "hev1" and audio == 0 and \
            (not sound or sound[0]["codec_name"] in ("aac", "mp3"))
        return "direct" if level == 0 and simple else "remux"
    return "transcode"


def filters_available():
    global _filters
    if _filters is None:
        _filters = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    return _filters


_filters = None


def video_options(stream, mode):
    if mode == "remux":
        return ["-c:v", "copy"] + (["-tag:v", "hvc1"] if stream["codec_name"] == "hevc" else [])
    chain = []
    if stream.get("field_order", "progressive") not in ("progressive", "unknown"):
        chain.append("yadif")
    chain.append("scale=w='min(1920,iw)':h='min(1080,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2")
    if stream.get("color_transfer") in ("smpte2084", "arib-std-b67") and " zscale " in filters_available():
        chain.append("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,"
                     "zscale=t=bt709:m=bt709:r=tv")
    chain.append("format=yuv420p")
    return ["-vf", ",".join(chain), "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-maxrate", "12M",
            "-bufsize", "24M", "-profile:v", "high", "-level", "4.2", "-force_key_frames", "expr:gte(t,n_forced*4)"]


def keyframe_before(path, info, start):
    """Copied video can only start on a keyframe; return its real time so subtitles and the clock stay in sync."""
    base = number(info["format"].get("start_time"))
    try:
        out = json.loads(run(["ffprobe", "-v", "error", "-of", "json", "-select_streams", "v:0", "-read_intervals",
                              "%.3f%%+#1" % (start + base), "-show_entries", "packet=pts_time",
                              "file:" + str(path)], 30))
        return max(0.0, number(out["packets"][0]["pts_time"]) - base)
    except (Problem, KeyError, IndexError):
        return start


class Session:
    def __init__(self, path, info, mode, start, audio):
        self.id = secrets.token_hex(12)
        self.dir = CACHE / "hls" / self.id
        self.touched = time.monotonic()
        self.wanted = 0
        self.oldest = 0
        self.paused = False
        self.lock = threading.Lock()
        video, sound = streams(info, "video"), streams(info, "audio")
        if mode == "remux" and start > 0:
            start = keyframe_before(path, info, start)
        self.offset = start
        self.dir.mkdir(parents=True)
        args = ["ffmpeg", "-nostdin", "-v", "error"]
        if start > 0:
            args += ["-ss", "%.3f" % (start + (0.005 if mode == "remux" else 0))]
        args += ["-i", "file:" + str(path)]
        if video:
            args += ["-map", "0:%d" % video[0]["index"], *video_options(video[0], mode)]
        if sound:
            args += ["-map", "0:%d" % sound[min(audio, len(sound) - 1)]["index"],
                     "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k"]
        args += ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1", "-max_muxing_queue_size", "2048",
                 "-f", "hls", "-hls_time", "4", "-hls_playlist_type", "event", "-hls_segment_type", "fmp4",
                 "-hls_flags", "temp_file", "-hls_fmp4_init_filename", "init.mp4",
                 "-hls_segment_filename", str(self.dir / "seg%05d.m4s"), str(self.dir / "index.m3u8")]
        self.log = open(self.dir / "ffmpeg.log", "wb")
        self.process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=self.log)

    def wait_ready(self):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            done = self.process.poll() is not None
            if (self.dir / "index.m3u8").exists():
                return
            if done:
                logging.warning("ffmpeg: %s", (self.dir / "ffmpeg.log").read_text(errors="replace")[-500:])
                raise Problem(422, "Filen kunde inte konverteras")
            time.sleep(0.1)
        raise Problem(504, "Konverteringen startade inte i tid")

    def throttle(self):
        """Pause ffmpeg when it is far ahead and delete segments that were already played."""
        with self.lock:
            while self.oldest < self.wanted - 5:
                (self.dir / ("seg%05d.m4s" % self.oldest)).unlink(missing_ok=True)
                self.oldest += 1
            if self.process.poll() is not None:
                return
            ahead = [p for p in self.dir.glob("seg*.m4s") if int(p.name[3:8]) > self.wanted]
            full = len(ahead) >= SEGMENTS_AHEAD or (len(ahead) > 2 and sum(p.stat().st_size for p in ahead) > BYTES_AHEAD)
            if full != self.paused:
                self.process.send_signal(signal.SIGSTOP if full else signal.SIGCONT)
                self.paused = full

    def close(self):
        with self.lock:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait()
            self.log.close()
            shutil.rmtree(self.dir, ignore_errors=True)


class Sessions:
    def __init__(self):
        self.active = {}
        self.lock = threading.Lock()

    def start(self, *args):
        with self.lock:
            stale = sorted(self.active.values(), key=lambda s: s.touched)[:max(0, len(self.active) - MAX_SESSIONS + 1)]
            session = Session(*args)
            self.active[session.id] = session
        for old in stale:
            self.stop(old.id)
        try:
            session.wait_ready()
        except Problem:
            self.stop(session.id)
            raise
        return session

    def get(self, key):
        session = self.active.get(key)
        if session:
            session.touched = time.monotonic()
        return session

    def stop(self, key):
        with self.lock:
            session = self.active.pop(key, None)
        if session:
            session.close()

    def watch(self):
        while True:
            time.sleep(1)
            for session in list(self.active.values()):
                try:
                    if time.monotonic() - session.touched > SESSION_IDLE:
                        self.stop(session.id)
                    else:
                        session.throttle()
                except OSError as error:
                    logging.warning("Session: %s", error)


class Progress:
    def __init__(self):
        self.file = CONFIG / "progress.json"
        self.lock = threading.Lock()
        try:
            self.data = json.loads(self.file.read_text())
        except FileNotFoundError:
            self.data = {}
        except ValueError:
            logging.warning("progress.json is damaged; saved as progress.json.bad")
            self.file.replace(self.file.with_suffix(".json.bad"))
            self.data = {}

    def save(self, item, position, duration):
        with self.lock:
            self.data[item] = {"pos": round(position, 1), "dur": round(duration, 1), "at": int(time.time())}
            write_atomic(self.file, json.dumps(self.data).encode())


# --- PS5 app -----------------------------------------------------------------

def ps5_app(host):
    """Return the installer with this server's address written into its placeholder."""
    url = "http://%s/" % host
    if not URL.fullmatch(url):
        raise Problem(400, "Öppna sidan via NAS:ens IP-adress")
    if re.match(r"http://(localhost|127\.)", url):
        raise Problem(400, "Öppna sidan via NAS:ens IP-adress, inte localhost")
    data = ELF.read_bytes()
    marker = b"@@NAS_MEDIA_URL@@".ljust(256, b"\0")
    if data.count(marker) != 1:
        raise Problem(500, "PS5-appen är skadad")
    return data.replace(marker, url.encode().ljust(256, b"\0"))


def install_on_ps5(host):
    if not PS5_HOST:
        raise Problem(400, "PS5_HOST saknas i .env")
    data = ps5_app(host)
    output = b""
    try:
        with socket.create_connection((PS5_HOST, ELF_PORT), timeout=5) as connection:
            connection.settimeout(30)
            connection.sendall(data)
            connection.shutdown(socket.SHUT_WR)
            while len(output) < 65536:
                chunk = connection.recv(4096)
                if not chunk:
                    break
                output += chunk
    except OSError as error:
        if not output:
            raise Problem(502, "PS5 svarar inte på port %d (%s). Är ELF-laddaren igång?" % (ELF_PORT, error)) from None
    text = output.decode(errors="replace")
    logging.info("PS5 installer: %s", text.strip()[-300:])
    if "NAS-MEDIA: ERROR" in text:
        raise Problem(502, text[text.index("NAS-MEDIA: ERROR"):].splitlines()[0])
    return "NAS-MEDIA: OK" in text


# --- HTTP --------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120

    def log_message(self, *args):
        pass

    def reply(self, status, body, kind, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, value, status=200):
        self.reply(status, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def file(self, path, cache="no-cache"):
        with open(path, "rb") as source:
            size = os.fstat(source.fileno()).st_size
            first, last, status = 0, size - 1, 200
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if match and any(match.groups()):
                if match[1]:
                    first = int(match[1])
                    last = min(last, int(match[2])) if match[2] else last
                else:
                    first = max(0, size - int(match[2]))
                if first > last:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            left = last - first + 1
            self.send_response(status)
            ext = path.suffix.lower()
            self.send_header("Content-Type", MIME.get(ext) or mimetypes.types_map.get(ext, "application/octet-stream"))
            self.send_header("Content-Length", str(left))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (first, last, size))
            self.end_headers()
            if self.command == "HEAD":
                return
            source.seek(first)
            while left > 0:
                chunk = source.read(min(left, 1 << 18))
                if not chunk:
                    self.close_connection = True
                    return
                self.wfile.write(chunk)
                left -= len(chunk)

    def guarded(self, action):
        try:
            action()
        except Problem as problem:
            self.json({"error": str(problem)}, problem.status)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except FileNotFoundError:
            self.json({"error": "Finns inte"}, 404)
        except Exception:
            logging.exception("Request failed")
            self.close_connection = True
            try:
                self.json({"error": "Internt fel"}, 500)
            except OSError:
                pass

    def do_GET(self):
        self.guarded(self.get)

    do_HEAD = do_GET

    def do_POST(self):
        self.guarded(self.post)

    def get(self):
        url = urlsplit(self.path)
        parts = url.path.strip("/").split("/")
        name, args = parts[0], parts[1:]
        if url.path == "/":
            return self.file(HERE / "static" / "index.html")
        if name == "static" and len(args) == 1 and re.fullmatch(r"[a-z.]+\.(js|css|png)", args[0]):
            return self.file(HERE / "static" / args[0])
        if name == "api" and args == ["library"]:
            return self.json({"ready": library.ready, "items": list(library.items.values()),
                              "progress": progress.data, "ps5": bool(PS5_HOST)})
        if name == "api" and len(args) == 2 and args[0] == "item":
            return self.json(details(args[1]))
        if name == "api" and len(args) == 3 and args[0] == "subs" and args[2].isdecimal():
            return self.json(cues(args[1], int(args[2])))
        if name == "thumb" and len(args) == 1:
            return self.file(thumbnail(args[0]), "max-age=86400")
        if name == "file" and len(args) == 1:
            return self.file(library.path(args[0]))
        if name == "hls" and len(args) == 2:
            return self.hls(*args)
        if url.path == "/nas-media.elf":
            return self.reply(200, ps5_app(self.headers.get("Host", "")), "application/octet-stream")
        raise Problem(404, "Finns inte")

    def hls(self, key, name):
        session = sessions.get(key)
        match = SEGMENT.fullmatch(name)
        if not session or not (match or name in ("index.m3u8", "init.mp4")):
            raise Problem(404, "Uppspelningen har avslutats")
        if match:
            session.wanted = max(session.wanted, int(match[1]))
        self.file(session.dir / name, "no-store")

    def post(self):
        # Requiring JSON makes browsers preflight, and so block, requests from other sites.
        length = int(self.headers.get("Content-Length", "0") or 0)
        if not 0 <= length <= 65536:
            self.close_connection = True
            raise Problem(413, "För stor förfrågan")
        raw = self.rfile.read(length)
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            raise Problem(415, "JSON krävs")
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError
            position, duration = float(body.get("position", 0)), float(body.get("duration", 0))
            audio, level = int(body.get("audio", 0)), int(body.get("level", 0))
            if not (0 <= position < 1e7 and 0 <= duration < 1e7 and audio >= 0):
                raise ValueError
        except (ValueError, TypeError):
            raise Problem(400, "Ogiltig förfrågan") from None
        item, key = str(body.get("id", "")), str(body.get("session", ""))
        route = urlsplit(self.path).path
        if route == "/api/play":
            sessions.stop(key)
            path = library.path(item)
            info = probe(path)
            mode = plan(path, info, audio, level, body.get("hevc") is True)
            if mode == "direct":
                return self.json({"mode": mode, "url": "/file/" + item, "offset": 0})
            session = sessions.start(path, info, mode, position, audio)
            return self.json({"mode": mode, "url": "/hls/%s/index.m3u8" % session.id, "offset": session.offset,
                              "session": session.id})
        if route == "/api/progress":
            sessions.get(key)
            if item in library.items and duration > 0:
                progress.save(item, position, duration)
            return self.json({})
        if route == "/api/stop":
            sessions.stop(key)
            return self.json({})
        if route == "/api/scan":
            library.scan()
            return self.json({"count": len(library.items)})
        if route == "/api/install":
            return self.json({"confirmed": install_on_ps5(self.headers.get("Host", ""))})
        raise Problem(404, "Finns inte")


library = Library()
sessions = Sessions()
progress = None


def scan_forever():
    while True:
        try:
            library.scan()
        except Exception:
            logging.exception("Scan failed")
        time.sleep(600)


def main():
    global progress
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit))
    shutil.rmtree(CACHE / "hls", ignore_errors=True)
    progress = Progress()
    threading.Thread(target=scan_forever, daemon=True).start()
    threading.Thread(target=sessions.watch, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    logging.info("NAS Media on port %d", PORT)
    try:
        server.serve_forever()
    finally:
        for key in list(sessions.active):
            sessions.stop(key)


if __name__ == "__main__":
    main()
