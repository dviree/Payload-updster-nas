"""Run with: python3 -m unittest -v (needs ffmpeg)."""
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import server

STAT = SimpleNamespace(st_mtime=1)


def make(path, *args):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args, str(path)], check=True)


class Names(unittest.TestCase):
    def entry(self, name):
        return server.describe(Path(name), STAT)

    def test_movies(self):
        for name, title, year in (("Blade.Runner.2049.2017.1080p.x264.mkv", "Blade Runner 2049", 2017),
                                  ("2001 A Space Odyssey (1968).mp4", "2001 A Space Odyssey", 1968),
                                  ("1917.mkv", "1917", None), ("Semester.1080p.WEB-DL.mkv", "Semester", None)):
            entry = self.entry(name)
            self.assertEqual((entry["type"], entry["title"], entry["year"]), ("movie", title, year))

    def test_episodes(self):
        for name, show, season, episode, title in (
                ("Bron.S01E02.Titel.1080p.mkv", "Bron", 1, 2, "Titel"),
                ("Bron/Säsong 2/2x03.mkv", "Bron", 2, 3, "Avsnitt 3"),
                ("Bron/Season 1/s1e4 - Slutet.mkv", "Bron", 1, 4, "Slutet")):
            entry = self.entry(name)
            self.assertEqual((entry["show"], entry["season"], entry["episode"], entry["title"]),
                             (show, season, episode, title))
        self.assertEqual(self.entry("Film 1920x1080.mkv")["type"], "movie")

    def test_other_files_are_ignored(self):
        self.assertIsNone(self.entry("readme.txt"))


class Subtitles(unittest.TestCase):
    def test_srt_and_vtt(self):
        srt = "1\r\n00:00:01,500 --> 00:00:03,000\r\n<i>Hej</i>\r\ndå\r\n\r\n2\r\n01:00:00,000 --> 01:00:01,000\r\n{\\an8}Å &amp; ä\r\n"
        self.assertEqual(server.parse_cues(srt), [[1.5, 3.0, "Hej\ndå"], [3600.0, 3601.0, "Å & ä"]])
        self.assertEqual(server.parse_cues("WEBVTT\n\n00:01.000 --> 00:02.000 line:0\nHej"), [[1.0, 2.0, "Hej"]])


class Plans(unittest.TestCase):
    def mode(self, name, codec, audio="aac", level=0, hevc=False, track=0, **extra):
        info = {"format": {}, "streams": [{"codec_type": "video", "codec_name": codec, "pix_fmt": "yuv420p", "level": 40, **extra},
                                          {"codec_type": "audio", "codec_name": audio}]}
        return server.plan(Path(name), info, track, level, hevc)

    def test_least_conversion_first(self):
        self.assertEqual(self.mode("a.mp4", "h264"), "direct")
        self.assertEqual(self.mode("a.mp4", "h264", "ac3"), "remux")
        self.assertEqual(self.mode("a.mp4", "h264", track=1), "remux")
        self.assertEqual(self.mode("a.mkv", "h264"), "remux")
        self.assertEqual(self.mode("a.mkv", "hevc"), "transcode")
        self.assertEqual(self.mode("a.mkv", "hevc", hevc=True), "remux")
        self.assertEqual(self.mode("a.mkv", "h264", pix_fmt="yuv420p10le"), "transcode")
        self.assertEqual(self.mode("a.mp4", "h264", field_order="tt"), "transcode")
        self.assertEqual([self.mode("a.mp4", "h264", level=n) for n in (1, 2)], ["remux", "transcode"])


class App(unittest.TestCase):
    def test_address_is_written_into_the_elf(self):
        data = server.ps5_app("192.168.1.20:8380")
        self.assertEqual(len(data), server.ELF.stat().st_size)
        self.assertIn(b"http://192.168.1.20:8380/\0", data)
        self.assertNotIn(b"@@NAS_MEDIA_URL@@", data)
        self.assertTrue(data.startswith(b"\x7fELF"))

    def test_bad_addresses(self):
        for host in ("", "localhost:8380", "127.0.0.1", 'a"b', "a/b"):
            with self.subTest(host), self.assertRaises(server.Problem):
                server.ps5_app(host)

    def test_install_sends_the_app_and_reads_the_result(self):
        for answer, expected in ((b"NAS-MEDIA: OK\n", True), (b"", False), (b"NAS-MEDIA: ERROR init (0x1)\n", None)):
            with self.subTest(answer), server.socket.create_server(("127.0.0.1", 0)) as listener:
                received = []

                def console():
                    connection, _ = listener.accept()
                    with connection:
                        while chunk := connection.recv(65536):
                            received.append(chunk)
                        connection.sendall(answer)
                thread = threading.Thread(target=console)
                thread.start()
                with mock.patch.multiple(server, PS5_HOST="127.0.0.1", ELF_PORT=listener.getsockname()[1]):
                    if expected is None:
                        with self.assertRaisesRegex(server.Problem, "init"):
                            server.install_on_ps5("nas:8380")
                    else:
                        self.assertIs(server.install_on_ps5("nas:8380"), expected)
                thread.join()
                self.assertEqual(b"".join(received), server.ps5_app("nas:8380"))


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        root = Path(cls.temp.name)
        media = root / "media"
        source = ["-f", "lavfi", "-i", "testsrc=size=320x180:rate=25:duration=40", "-f", "lavfi", "-i", "sine=duration=40"]
        make(media / "Film (2020).mp4", *source, "-c:v", "libx264", "-g", "175", "-pix_fmt", "yuv420p", "-c:a", "aac")
        make(media / "Bron.S01E01.mkv", *source, "-c:v", "libx264", "-g", "175", "-pix_fmt", "yuv420p", "-c:a", "ac3")
        make(media / "Gammal.avi", *source, "-c:v", "mpeg4", "-c:a", "mp3")
        (media / "Film (2020).sv.srt").write_bytes("1\n00:00:01,000 --> 00:00:02,000\nRäksmörgås\n".encode("cp1252"))
        (media / "Trasig.mkv").write_bytes(b"nope")
        (media / "@eaDir").mkdir()
        (media / "@eaDir" / "x.mp4").write_bytes(b"")
        (root / "secret.mp4").write_bytes(b"secret")
        (media / "link.mp4").symlink_to(root / "secret.mp4")
        patch = mock.patch.multiple(server, MEDIA=media, CACHE=root / "cache", CONFIG=root / "config")
        patch.start()
        cls.addClassCleanup(patch.stop)
        server.progress = server.Progress()
        server.library.scan()
        cls.ids = {i["title"]: i["id"] for i in server.library.items.values()}
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_port
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.httpd.server_close)
        cls.addClassCleanup(cls.httpd.shutdown)

    def tearDown(self):
        for key in list(server.sessions.active):
            server.sessions.stop(key)

    def call(self, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        headers = {**({"Content-Type": "application/json"} if data else {}), **(headers or {})}
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, data, headers), timeout=60) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read(), error.headers

    def play(self, title, **body):
        status, data, _ = self.call("/api/play", {"id": self.ids[title], **body})
        self.assertEqual(status, 200, data)
        return json.loads(data)

    def test_library_skips_links_and_system_folders(self):
        self.assertEqual(set(self.ids), {"Film", "Avsnitt 1", "Gammal", "Trasig"})

    def test_ranges(self):
        path, size = "/file/" + self.ids["Film"], os.path.getsize(server.MEDIA / "Film (2020).mp4")
        status, data, headers = self.call(path, headers={"Range": "bytes=4-7"})
        self.assertEqual((status, data, headers["Content-Range"]), (206, b"ftyp", "bytes 4-7/%d" % size))
        self.assertEqual(len(self.call(path, headers={"Range": "bytes=-10"})[1]), 10)
        self.assertEqual(self.call(path, headers={"Range": "bytes=%d-" % size})[0], 416)
        self.assertEqual(len(self.call(path)[1]), size)

    def test_unknown_paths(self):
        for path in ("/file/../server.py", "/static/../server.py", "/static/..%2fserver.py", "/hls/x/ffmpeg.log", "/file/x", "/thumb/x"):
            self.assertEqual(self.call(path)[0], 404, path)

    def test_posts_from_other_sites_are_refused(self):
        self.assertEqual(self.call("/api/scan", {}, {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.call("/api/play", {"id": "x", "position": "nan"})[0], 400)
        self.assertEqual(self.call("/api/play", [])[0], 400)

    def test_direct_play(self):
        self.assertEqual(self.play("Film")["mode"], "direct")

    def test_copied_video_starts_on_the_real_keyframe(self):
        result = self.play("Avsnitt 1", position=20)
        self.assertEqual(result["mode"], "remux")
        self.assertAlmostEqual(result["offset"], 14, delta=0.1)
        folder = result["url"].rsplit("/", 1)[0]
        playlist = self.call(result["url"])[1].decode()
        first = [line for line in playlist.splitlines() if line.endswith(".m4s")][0]
        joined = Path(self.temp.name) / "joined.mp4"
        joined.write_bytes(self.call(folder + "/init.mp4")[1] + self.call(folder + "/" + first)[1])
        info = server.probe(joined)
        self.assertEqual([s["codec_name"] for s in info["streams"]], ["h264", "aac"])

    def test_transcode_and_stop(self):
        result = self.play("Gammal", position=10)
        self.assertEqual((result["mode"], result["offset"]), ("transcode", 10))
        session = server.sessions.get(result["session"])
        self.call("/api/stop", {"session": result["session"]})
        self.assertIsNotNone(session.process.poll())
        self.assertFalse(session.dir.exists())
        self.assertEqual(self.call(result["url"])[0], 404)

    def test_throttle(self):
        result = self.play("Gammal")
        session = server.sessions.get(result["session"])
        session.process.wait(30)
        for n in range(8):
            self.assertEqual(self.call(result["url"].replace("index.m3u8", "seg%05d.m4s" % n))[0], 200)
        with mock.patch.object(session, "process") as process, mock.patch.object(server, "SEGMENTS_AHEAD", 1):
            process.poll.return_value = None
            session.throttle()
            process.send_signal.assert_called_once_with(server.signal.SIGSTOP)
            session.wanted = 99
            session.throttle()
            process.send_signal.assert_called_with(server.signal.SIGCONT)
        self.assertFalse((session.dir / "seg00001.m4s").exists())

    def test_broken_file(self):
        status, data, _ = self.call("/api/play", {"id": self.ids["Trasig"]})
        self.assertEqual(status, 422, data)
        self.assertEqual(self.call("/thumb/" + self.ids["Trasig"])[0], 422)

    def test_subtitles_thumbnail_and_progress(self):
        film = self.ids["Film"]
        self.assertEqual(json.loads(self.call("/api/item/" + film)[1])["subs"], [{"lang": "sv", "label": "Fil · sv"}])
        self.assertEqual(json.loads(self.call("/api/subs/%s/0" % film)[1]), [[1.0, 2.0, "Räksmörgås"]])
        self.assertEqual(self.call("/api/subs/%s/9" % film)[0], 404)
        self.assertTrue(self.call("/thumb/" + film)[1].startswith(b"\xff\xd8"))
        self.call("/api/progress", {"id": film, "position": 12, "duration": 40})
        self.assertEqual(server.Progress().data[film]["pos"], 12)


if __name__ == "__main__":
    unittest.main()
