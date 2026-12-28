import os
import unittest
from unittest.mock import patch

os.environ["PS5_HOST"] = "localhost"
import updater as u


class TestSync(unittest.TestCase):
    def setUp(self):
        u._latest = None
        u._next_api = float("inf")
        self.payload = dict(id=u.ID, version="v2.0.10", checksum="a"*64,
                            filename="VIREE_VI.elf",
                            url=u.BASE + "/releases/download/v2.0.10/VIREE_VI.elf")
        self.repo = dict(url=u.SOURCE, payloads=[self.payload])
        self.item = dict(id=u.ID, version="v2.0.9", source_url=u.SOURCE)
        self.calls = []
        mock = patch.object(u, "fetch", side_effect=self.request)
        mock.start()
        self.addCleanup(mock.stop)

    def request(self, url, post=False):
        if url.startswith(u.SOURCE + "?"):
            return self.repo
        if not post:
            self.assertEqual(url, u.MANAGER + "/list_payloads")
            return dict(items=[self.item])
        self.calls.append(url)
        if url.endswith("/repository_refresh"):
            return dict(sources=[self.repo])
        self.assertIn("/repository_install?id=viree-vi&source_url=", url)
        self.item["version"] = self.payload["version"]
        return {"success": True}

    def test_once(self):
        self.assertIn("Verified", u.sync())
        u.sync()
        self.assertEqual(len(self.calls), 2)

    def test_newer(self):
        self.item["version"] = "v2.0.11"
        u.sync()
        self.assertFalse(self.calls)

    def test_wrong_source(self):
        self.item["source_url"] = "https://example.org/repo.json"
        self.assertRaises(ValueError, u.sync)
        self.assertFalse(self.calls)

    def test_stale_catalog(self):
        self.repo["error"] = True
        self.assertIn("Waiting", u.sync())
        self.assertEqual(len(self.calls), 1)

    def test_bad_checksum(self):
        self.payload["checksum"] = ""
        self.assertRaises(ValueError, u.sync)
        self.assertFalse(self.calls)


class TestSignal(unittest.TestCase):
    def test_wakes(self):
        wake = u.threading.Event()
        msg = dict(event="message", topic=u.TOPIC, message="check")
        u.listen([u.json.dumps(msg)], wake)
        self.assertTrue(wake.is_set())

    def test_ignores_other_messages(self):
        wake = u.threading.Event()
        for event, topic, message in [("open", u.TOPIC, "check"),
                                      ("message", "unrelated", "check"),
                                      ("message", u.TOPIC, "install")]:
            u.listen([u.json.dumps(dict(event=event, topic=topic, message=message))], wake)
        self.assertFalse(wake.is_set())

    def test_api_ahead_of_raw(self):
        def data(tag):
            return {"payloads": [dict(id=u.ID, version=tag, checksum="b"*64,
                filename="VIREE_VI.elf", url=f"{u.BASE}/releases/download/{tag}/VIREE_VI.elf")]}
        api = {"content": u.base64.b64encode(u.json.dumps(data("v2.0.58")).encode())}
        with patch.object(u, "_latest", None), patch.object(u, "_next_api", 0), patch.object(
                u, "fetch", side_effect=[data("v2.0.57"), api, data("v2.0.57")]):
            self.assertEqual(u.catalog()["version"], "v2.0.58")
            self.assertEqual(u.catalog()["version"], "v2.0.58")
