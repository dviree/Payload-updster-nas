import os
import unittest
from unittest.mock import patch

os.environ["PS5_HOST"] = "localhost"
import updater as u


class TestSync(unittest.TestCase):
    def setUp(self):
        guard = patch.object(u, "idle_guard")
        self.guard = guard.start()
        self.addCleanup(guard.stop)
        self.data = b"\x7fELFtest"
        self.payload = dict(id=u.ID, version="v2.0.10", checksum=u.digest(self.data),
                            filename=u.ELF, url=u.BASE + "/releases/download/v2.0.10/" + u.ELF)
        slot = "repo/viree-vi@1234abcd"
        self.item = dict(id=u.ID, version="v2.0.9", source_url=u.SOURCE, kind="repo",
                         filename=u.ELF, slot=slot, checksum=u.digest(b"old"),
                         path="/data/pldmgr/payloads/" + slot + "/" + u.ELF)
        self.files = {u.ELF: b"old", u.META: u.json.dumps(self.item).encode()}
        self.original = self.files.copy()
        for key, value in [("_next_api",float("inf")), ("_latest",None)]:
            p = patch.object(u, key, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(u, "fetch", side_effect=self.request)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(u.ftplib, "FTP")
        self.ftp = p.start().return_value.__enter__.return_value
        self.addCleanup(p.stop)
        self.ftp.retrbinary.side_effect = lambda cmd, write, size: write(self.files[cmd[5:]])
        self.ftp.storbinary.side_effect = lambda cmd, f, size: self.files.update({cmd[5:]: f.read()})
        self.ftp.rename.side_effect = self.rename
        self.ftp.delete.side_effect = self.files.pop
        p = patch.object(u, "urlopen")
        self.response = p.start().return_value.__enter__.return_value
        self.addCleanup(p.stop)
        self.response.read.return_value = self.data
        self.response.geturl.return_value = self.payload["url"]

    def request(self, url):
        if url.startswith(u.SOURCE + "?"):
            return dict(payloads=[self.payload])
        self.assertEqual(url, u.MANAGER + "/list_payloads")
        return dict(items=[u.json.loads(self.files[u.META])])

    def rename(self, src, dest):
        self.files[dest] = self.files.pop(src)

    def test_once(self):
        self.assertIn("Verified", u.sync())
        self.assertIn("Up to date", u.sync())
        self.assertEqual(self.files[u.ELF], self.data)
        self.assertEqual(len(self.files), 2)
        self.assertEqual(self.ftp.rename.call_count, 2)
        self.response.read.assert_called_once()

    def test_newer(self):
        self.files[u.META] = u.json.dumps(dict(self.item, version="v2.0.11")).encode()
        u.sync()
        self.ftp.connect.assert_not_called()

    def test_wrong_source(self):
        self.files[u.META] = u.json.dumps(dict(self.item, source_url="wrong")).encode()
        self.assertRaises(ValueError, u.sync)
        self.ftp.connect.assert_not_called()

    def test_wrong_path(self):
        self.files[u.META] = u.json.dumps(dict(self.item, path="/other")).encode()
        self.assertRaises(ValueError, u.sync)
        self.ftp.storbinary.assert_not_called()

    def test_rollback(self):
        def fail(src, dest):
            if dest == u.META:
                raise u.ftplib.error_perm("550 denied")
            self.rename(src, dest)
        self.ftp.rename.side_effect = fail
        self.assertRaises(u.ftplib.error_perm, u.sync)
        self.assertEqual(self.files, self.original)

    def test_recover(self):
        self.files[u.ELF] = self.data
        self.assertIn("Verified", u.sync())
        self.assertEqual(self.ftp.rename.call_count, 1)

    def test_bad_checksum(self):
        self.payload["checksum"] = "a"*64
        self.assertRaises(ValueError, u.sync)
        self.ftp.storbinary.assert_not_called()

    def test_corrupt_upload(self):
        self.ftp.storbinary.side_effect = lambda cmd, f, size: self.files.update({cmd[5:]: b"bad"})
        self.assertRaises(ValueError, u.sync)
        self.assertEqual(self.files, self.original)


    def test_game_started_during_transfer(self):
        self.guard.side_effect = [None, RuntimeError("busy")]
        self.assertRaises(RuntimeError, u.sync)
        self.assertEqual(self.files, self.original)
        self.ftp.rename.assert_not_called()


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


@patch.object(u, "sync")
@patch.object(u, "urlopen")
@patch.object(u, "live")
class TestIdle(unittest.TestCase):
    def test_game(self, live, http, sync):
        live.return_value = ((2, 0, 66), 1)
        self.assertIn("Waiting", u.cycle())
        http.assert_not_called()
        sync.assert_not_called()

    def test_setup(self, live, http, sync):
        live.return_value = ((2, 0, 66), 0)
        http.return_value.__enter__.return_value.read.side_effect = [
            b"radio=1\nauto_update=1\n", b"OK", b"radio=1\nauto_update=0\n"]
        self.assertIn("verified", u.cycle())
        req = http.call_args_list[1].args[0]
        self.assertEqual(req.full_url, u.CONFIG)
        self.assertEqual(req.data, b"auto_update=0\n")
        sync.assert_not_called()

    def test_unknown_config(self, live, http, sync):
        live.return_value = ((2, 0, 66), 0)
        http.return_value.__enter__.return_value.read.return_value = b"# auto_update=1"
        self.assertRaises(ValueError, u.cycle)
        sync.assert_not_called()

    def test_no_launch(self, live, http, sync):
        live.return_value = ((2, 0, 65), 0)
        http.return_value.__enter__.return_value.read.return_value = b"auto_update=0\n"
        sync.return_value = "Verified installed v2.0.66"
        with patch.object(u, "validate", return_value=(2, 0, 66)):
            self.assertIn("next normal launch", u.cycle())
        http.assert_called_once_with(u.CONFIG, timeout=5)

    def test_no_status(self, live, http, sync):
        live.side_effect = OSError("offline")
        self.assertRaises(OSError, u.cycle)
        sync.assert_not_called()
        http.assert_not_called()
