"""Builds main.c for this computer and runs it against a pretend Payload Manager. Run: python3 -m unittest -v"""
import json
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
VI = "https://raw.githubusercontent.com/dviree/VIREE-VI/main/repo.json"
FB = "https://raw.githubusercontent.com/dviree/FruitBasket-port/main/repo.json"


class Manager(BaseHTTPRequestHandler):
    """Answers like PAYLOAD_API.md in itsPLK/ps5-payload-manager."""

    def log_message(self, *args):
        pass

    def answer(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        s, query = self.server, parse_qs(urlsplit(self.path).query)
        if s.error:
            return self.answer({"ok": False, "error": s.error, "message": "x"}, 403)
        item = query["id"][0]
        slots = [{"slot": "repo/%s@%s" % (item, tag), "kind": "repo", "source_name": 'A "q" name', "source_url": source,
                  "installed_version": have, "latest_version": s.latest[item], "update_available": have != s.latest[item],
                  "updatable": True, "stale": s.stale}
                 for (i, tag), (source, have) in s.slots.items() if i == item]
        self.answer({"ok": True, "id": item, "installed": bool(slots), "slots": slots})

    def do_POST(self):
        s, url = self.server, urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        s.calls.append((url.path, query, self.headers["X-PLDMGR-Request"]))
        time.sleep(s.delay)
        if url.path == "/sources_add":
            return self.answer({"ok": False, "message": "Source already exists"}, 400)
        if url.path == "/repository_install":
            s.slots[query["id"], "new"] = [query["source_url"], s.latest[query["id"]]]
            return self.answer({"ok": True})
        item, tag = query["slot"].removeprefix("repo/").split("@")
        if url.path == "/api/v1/update":
            if s.fail_update:
                return self.answer({"ok": False, "error": "download_failed", "message": "x"}, 502)
            s.slots[item, tag][1] = s.latest[item]
        self.answer({"ok": True, "updated": True})


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Apps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.manager = ThreadingHTTPServer(("127.0.0.1", 0), Manager)
        threading.Thread(target=cls.manager.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.manager.server_close)
        cls.addClassCleanup(cls.manager.shutdown)
        cls.port = free_port()
        cls.binary = temp.name + "/apps"
        subprocess.run(["gcc", "-D_GNU_SOURCE", "-DHOST_TEST", "-DWEB_PORT=%d" % cls.port, "-DPM_PORT=%d" % cls.manager.server_port,
                        "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-o", cls.binary, "main.c", "-lpthread"],
                       cwd=HERE, check=True)

    def setUp(self):
        m = self.manager
        m.latest = {"viree-vi": "v2.0.104", "fruitbasket-port": "v0.3.10-port3"}
        m.slots = {("viree-vi", "aa"): [VI, "v2.0.103"], ("fruitbasket-port", "bb"): [FB, "v0.3.10-port3"]}
        m.calls, m.error, m.stale, m.fail_update, m.delay = [], "", False, False, 0
        self.process = self.start()

    def start(self):
        process = subprocess.Popen([self.binary], stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.end, process)
        self.assertIn("klar", process.stderr.readline())
        return process

    def end(self, process):
        process.kill()
        self.assertNotIn("Sanitizer", process.communicate()[1] or "")

    def call(self, path, post=False, headers=None):
        request = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), b"" if post else None,
                                         {"X-VIREE-Apps": "1"} if headers is None else headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read()

    def job(self, path):
        self.assertEqual(self.call(path, True)[0], 202)
        for _ in range(200):
            state = json.loads(self.call("/api/state")[1])
            if not state["busy"]:
                return state["summary"], {a["id"]: a for a in state["apps"]}
            time.sleep(0.02)
        self.fail("still busy")

    def paths(self):
        return [path for path, _, _ in self.manager.calls]

    def test_update_only_what_is_old(self):
        _, apps = self.job("/api/check")
        self.assertEqual((apps["viree-vi"]["have"], apps["viree-vi"]["latest"], apps["viree-vi"]["update"]), ("v2.0.103", "v2.0.104", True))
        self.assertEqual(self.manager.calls, [])
        summary, apps = self.job("/api/update")
        self.assertEqual(summary, "Klart: 1 hämtade")
        self.assertEqual(self.manager.calls, [("/api/v1/update", {"slot": "repo/viree-vi@aa"}, "1")])
        self.assertEqual(apps["viree-vi"]["have"], "v2.0.104")
        self.assertEqual(self.job("/api/update")[0], "Allt är redan uppdaterat")

    def test_first_install(self):
        # A copy from somebody else's source is left alone.
        self.manager.slots = {("viree-vi", "zz"): ["https://example.com/other/repo.json", "v1.0.0"]}
        summary, apps = self.job("/api/update")
        self.assertEqual(summary, "Klart: 2 hämtade")
        self.assertEqual(self.paths(), ["/sources_add", "/repository_install"] * 2)
        self.assertEqual(self.manager.calls[1][1], {"id": "viree-vi", "source_url": VI, "mode": "keep_both"})
        self.assertEqual(self.manager.calls[3][1]["source_url"], FB)
        self.assertEqual(self.manager.slots["viree-vi", "zz"][1], "v1.0.0")
        self.assertEqual(apps["fruitbasket-port"]["have"], "v0.3.10-port3")

    def test_launch(self):
        self.assertEqual(self.call("/api/launch/viree-vi", True)[0], 404)  # Not looked up yet.
        self.job("/api/check")
        self.assertEqual(self.job("/api/launch/viree-vi")[1]["viree-vi"]["say"], "Startad")
        self.assertEqual(self.manager.calls, [("/api/v1/launch", {"slot": "repo/viree-vi@aa"}, "1")])

    def test_errors_are_told(self):
        self.manager.fail_update = True
        summary, apps = self.job("/api/update")
        self.assertEqual((summary, apps["viree-vi"]["say"]), ("0 hämtade, 1 misslyckades", "Nedladdningen misslyckades. Inget ändrades."))
        self.manager.stale = True
        self.assertEqual(self.job("/api/update")[1]["viree-vi"]["say"], "Kunde inte nå GitHub.")
        self.manager.error = "api_disabled"
        self.assertIn("Slå på Payload API", self.job("/api/update")[1]["viree-vi"]["say"])

    def test_one_job_at_a_time(self):
        self.manager.delay = 0.5
        self.assertEqual(self.call("/api/update", True)[0], 202)
        self.assertEqual(self.call("/api/update", True)[0], 409)
        while json.loads(self.call("/api/state")[1])["busy"]:
            time.sleep(0.05)

    def test_tile_button(self):
        self.assertIn("Titta under Media", self.job("/api/tile")[0])
        self.assertIn("PS5 tog emot den", json.loads(self.call("/api/state")[1])["tile"])

    def test_requests(self):
        self.assertIn(b"Uppdatera", self.call("/")[1])
        self.assertTrue(self.call("/icon.png")[1].startswith(b"\x89PNG"))
        self.assertEqual(self.call("/api/update", True, {})[0], 403)
        self.assertEqual(self.call("/nope")[0], 404)
        with socket.create_connection(("127.0.0.1", self.port)) as s:
            s.sendall(b"A" * 9000)
        self.assertEqual(self.call("/api/state")[0], 200)

    def test_new_copy_takes_over(self):
        self.start()
        self.assertEqual(self.process.wait(5), 0)
        self.assertEqual(self.call("/api/state")[0], 200)


class NoManager(unittest.TestCase):
    def test_tells_that_payload_manager_is_not_running(self):
        with tempfile.TemporaryDirectory() as temp:
            port = free_port()
            subprocess.run(["gcc", "-D_GNU_SOURCE", "-DHOST_TEST", "-DWEB_PORT=%d" % port, "-DPM_PORT=%d" % free_port(),
                            "-o", temp + "/apps", "main.c", "-lpthread"], cwd=HERE, check=True)
            process = subprocess.Popen([temp + "/apps"], stderr=subprocess.PIPE, text=True)
            try:
                process.stderr.readline()
                base = "http://127.0.0.1:%d" % port
                urllib.request.urlopen(urllib.request.Request(base + "/api/check", b"", {"X-VIREE-Apps": "1"})).close()
                time.sleep(0.5)
                with urllib.request.urlopen(base + "/api/state") as r:
                    self.assertIn("Payload Manager svarar inte", json.load(r)["apps"][0]["say"])
            finally:
                process.kill()
                process.communicate()


if __name__ == "__main__":
    unittest.main()
