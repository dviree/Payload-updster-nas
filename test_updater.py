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
        if url.startswith((u.SOURCE + "?", u.FB.source + "?")):
            return dict(payloads=[self.payload])
        self.assertEqual(url, u.MANAGER + "/list_payloads")
        return dict(items=[u.json.loads(self.files[u.META])])

    def rename(self, src, dest):
        self.files[dest] = self.files.pop(src)

    def setup_port(self):
        pkg = u.FB
        slot = "repo/fruitbasket-port@aabbccdd"
        self.item.update(id=pkg.id, version="v0.3.10-port9", filename=pkg.elf,
                         slot=slot, source_url=pkg.source,
                         path=f"/data/pldmgr/payloads/{slot}/{pkg.elf}")
        self.files = {pkg.elf: b"old", u.META: u.json.dumps(self.item).encode()}
        url = pkg.base + "/releases/download/v0.3.10-port10/" + pkg.elf
        self.payload.update(id=pkg.id, filename=pkg.elf, url=url, version="v0.3.10-port10")
        self.response.geturl.return_value = url

    def test_port_upgrade(self):
        self.setup_port()
        self.assertIn("Verified", u.sync(u.FB))
        self.assertIn("Up to date", u.sync(u.FB))
        self.assertEqual(self.files[u.FB.elf], self.data)
        self.assertNotIn(u.ELF, self.files)

    def test_port_source_isolation(self):
        self.assertIn("Waiting", u.sync(u.FB))
        self.ftp.connect.assert_not_called()

    def test_port_cannot_replace_viree(self):
        self.setup_port()
        self.files[u.META] = u.json.dumps(dict(self.item, slot="repo/viree-vi@1234abcd")).encode()
        self.assertRaises(ValueError, u.sync, u.FB)
        self.ftp.storbinary.assert_not_called()

    def test_port_checksum(self):
        self.setup_port()
        self.payload["checksum"] = "0"*64
        self.assertRaises(ValueError, u.sync, u.FB)
        self.ftp.storbinary.assert_not_called()

    def test_port_version_rules(self):
        for v in ("v0.3.10-port2-beta", "main", "v0.3.10-port"):
            self.assertRaises(ValueError, u.version, v, u.FB)
        self.assertRaises(ValueError, u.version, "v2.0.96-port1")
        self.assertLess(u.version("v0.3.10-port1", u.FB), u.version("v0.3.11", u.FB))

    def test_port_does_not_hide_vi(self):
        with patch.object(u, "cycle", return_value="OK"), patch.object(u, "sync", side_effect=ValueError("broken")):
            self.assertIn("VIREE VI: OK | FruitBasket Port: Deferred", u.both())

    def test_both_busy(self):
        with patch.object(u, "live", return_value=((2, 0, 97), 1)):
            self.assertIn("Waiting", u.both())
            self.ftp.connect.assert_not_called()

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

    def test_already_installed_activation(self, live, http, sync):
        live.return_value = ((2, 0, 97), 0)
        http.return_value.__enter__.return_value.read.return_value = b"auto_update=0\n"
        sync.return_value = "Up to date (installed v2.0.98)"
        with patch.object(u, "_latest", dict(version="v2.0.98")), patch.object(
                u, "activate", return_value="Verified active v2.0.98") as activate:
            self.assertIn("Verified active v2.0.98", u.cycle())
            activate.assert_called_once_with(u._latest)

    def test_no_status(self, live, http, sync):
        live.side_effect = OSError("offline")
        self.assertRaises(OSError, u.cycle)
        sync.assert_not_called()
        http.assert_not_called()


@patch.object(u.time, "sleep")
@patch.object(u, "urlopen")
@patch.object(u, "installed_item")
@patch.object(u, "live")
class TestActivation(unittest.TestCase):
    def setUp(self):
        u._retry_at = 0
        self.old = ((2, 0, 64), 0)
        self.new = ((2, 0, 65), 0)
        self.target = dict(id=u.ID, version="v2.0.65", filename=u.ELF, checksum="a"*64,
                           url=u.BASE + "/releases/download/v2.0.65/" + u.ELF)
        slot = "repo/viree-vi@1234abcd"
        self.item = dict(self.target, slot=slot, path="/data/pldmgr/payloads/"+slot+"/"+u.ELF)

    def test_idle(self, live, item, post, sleep):
        item.return_value = self.item
        live.side_effect = [self.old, self.old, OSError(), self.new]
        self.assertIn("Verified active", u.activate(self.target))
        self.assertEqual(post.call_args.args[0].full_url, u.MANAGER+"/loadpayload:"+self.item["slot"])
        self.assertEqual(post.call_args.args[0].get_method(), "POST")
        post.assert_called_once()

    def test_no_launch(self, live, item, post, sleep):
        item.return_value = self.item
        busy = (self.old[0], 1)
        for readings in [[busy], [self.new], [self.old, busy], [self.old, self.new]]:
            live.side_effect = readings
            u.activate(self.target)
        post.assert_not_called()

    def test_checksum(self, live, item, post, sleep):
        live.return_value = self.old
        item.return_value = dict(self.item, checksum="b"*64)
        u.activate(self.target)
        post.assert_not_called()

    def test_throttle(self, live, item, post, sleep):
        live.return_value = self.old
        item.return_value = self.item
        u.activate(self.target)
        u.activate(self.target)
        post.assert_called_once()
