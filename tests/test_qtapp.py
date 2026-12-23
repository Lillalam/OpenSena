"""Tests der Qt-App (ohne Bildschirm: QT_QPA_PLATFORM=offscreen) und des gemeinsamen Kerns.

Qt-Tests laufen nur, wenn PySide6 installiert ist (z. B. ``.venv/bin/python -m unittest``).
Es wird nie ein Gerät geöffnet und nichts aus dem Netz geladen.
"""
import contextlib
import dataclasses
import io
import json
import math
import os
import pathlib
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dmsena import firmware_server as fs  # noqa: E402
from dmsena import appcore, dfu, hid30k, i18n, install, vp  # noqa: E402
from dmsena.promptedit import PromptSession  # noqa: E402
from test_webgui import make_firmware, tone, wav_file_bytes  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import QEventLoop, QSettings, Qt, QTimer
    from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLabel, QMessageBox, QPlainTextEdit
    from dmsena import qtapp
    HAVE_QT = True
except ImportError:                                   # pragma: no cover
    HAVE_QT = False


# =============================================================================
# Kern ohne Qt
# =============================================================================
class TestI18n(unittest.TestCase):
    def tearDown(self):
        i18n.set_language("en")

    def test_catalog_complete(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
        import i18n_check
        from dmsena.locale_de import DE, DYNAMIC
        src = i18n_check.strings()
        self.assertGreater(len(src), 100)
        self.assertEqual([s for s in src if s not in DE], [])
        self.assertEqual([s for s in DE if s not in src and s not in DYNAMIC], [])

    def test_placeholders_match(self):
        import string
        from dmsena.locale_de import DE
        names = lambda t: sorted(f[1] for f in string.Formatter().parse(t) if f[1])
        for en, de in DE.items():
            self.assertEqual(names(en), names(de), en)

    def test_detect(self):
        with mock.patch.object(i18n.sys, "platform", "linux"):
            self._detect()

    def _detect(self):
        for env, want in (({"LANG": "de_DE.UTF-8"}, "de"), ({"LANGUAGE": "en_GB:de"}, "en"),
                          ({"LC_ALL": "C", "LANG": "de_AT.UTF-8"}, "de"), ({}, "en"),
                          ({"LANG": "fr_FR.UTF-8"}, "en")):
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(i18n.detect(), want, env)

    def test_env_language(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(i18n.env_language())
        with mock.patch.dict(os.environ, {"LANG": "de_CH.UTF-8"}, clear=True):
            self.assertEqual(i18n.env_language(), "de")

    def test_translate_and_numbers(self):
        i18n.set_language("de")
        self.assertEqual(i18n._("Prompt {n}", n=3), "Ansage 3")
        self.assertEqual(i18n.num(1.5), "1,50")
        self.assertEqual(i18n._("not in catalog {x}", x=1), "not in catalog 1")
        i18n.set_language("en")
        self.assertEqual(i18n._("Prompt {n}", n=3), "Prompt 3")
        self.assertEqual(i18n.num(1.5), "1.50")


class TestAppCore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sdm-core-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_quick_usb_scan(self):
        for name, vid, pid in (("1-2", "092b", "3211"), ("1-3", "046d", "c52b"), ("3-1", "092B", "3220")):
            d = os.path.join(self.tmp, name)
            os.makedirs(d)
            pathlib.Path(d, "idVendor").write_text(vid + "\n")
            pathlib.Path(d, "idProduct").write_text(pid + "\n")
        os.makedirs(os.path.join(self.tmp, "usb1"))            # Hub ohne Dateien
        self.assertEqual(appcore.quick_usb_scan(self.tmp),
                         frozenset({("1-2", 0x3211), ("3-1", 0x3220)}))

    @unittest.skipUnless(sys.platform.startswith("linux"), "nur Linux")
    def test_pkexec_command(self):
        cmd, tmpdir = appcore.pkexec_udev_command()
        try:
            self.assertEqual(cmd[:4], ["pkexec", "/bin/sh", "-c", cmd[3]])
            rule = cmd[-1]
            self.assertTrue(rule.startswith(tmpdir))
            self.assertEqual(pathlib.Path(rule).read_text(), pathlib.Path(appcore.RULE_PATH).read_text())
            self.assertEqual(os.stat(rule).st_mode & 0o777, 0o644)
            self.assertIn("/etc/udev/rules.d/60-device-manager-for-sena.rules", cmd[3])
            self.assertIn('"$1"', cmd[3])                      # Pfad als Argument, nicht eingesetzt
        finally:
            shutil.rmtree(tmpdir)

    def test_windows_devices(self):
        from dmsena import winhid
        paths = [r"\\?\hid#vid_092b&pid_3211&mi_00#7&1&0&0000#{4d1e55b2-f16f-11cf-88cb-001111000030}",
                 r"\\?\hid#vid_092b&pid_3211&mi_00&col02#7&1&0&0001#{4d1e55b2-f16f-11cf-88cb-001111000030}",
                 r"\\?\hid#vid_046d&pid_c52b&mi_01#8&2&0&0000#{4d1e55b2-f16f-11cf-88cb-001111000030}",
                 r"\\?\hid#vid_092b&pid_3220#9&3&0&0000#{4d1e55b2-f16f-11cf-88cb-001111000030}"]
        self.assertEqual(winhid.parse_path(paths[0]), (0x092B, 0x3211))
        self.assertIsNone(winhid.parse_path(r"\\?\root#foo#0000"))
        with mock.patch.object(winhid, "hid_paths", return_value=paths), \
                mock.patch.object(appcore, "IS_WINDOWS", True):
            info = appcore.App(cache_dir=self.tmp, autoload=False).devices()
            scan = appcore.quick_scan()
        devs = {d["usb_id"]: d for d in info["devices"]}
        self.assertEqual(sorted(devs), ["092b:3211"])          # zweiter Chip gehört zum Headset
        self.assertEqual(len(devs["092b:3211"]["hidraw"]), 2)
        self.assertEqual(devs["092b:3211"]["model"], "30KV2")
        self.assertFalse(devs["092b:3211"]["update_mode"])
        self.assertEqual(devs["092b:3211"]["companion"]["usb_id"], "092b:3220")
        self.assertEqual(scan, frozenset({(0x092B, 0x3211), (0x092B, 0x3220)}))
        with mock.patch.object(winhid, "hid_paths", side_effect=OSError("kaputt")), \
                mock.patch.object(appcore, "IS_WINDOWS", True):
            info = appcore.App(cache_dir=self.tmp, autoload=False).devices()
            self.assertEqual(appcore.quick_scan(), frozenset())
        self.assertEqual((info["devices"], info["error"]), ([], "kaputt"))

    def test_mac_devices(self):
        import json
        old = {"SPUSBDataType": [{"_name": "Bus", "_items": [
            {"_name": "Sena 30K", "product_id": "0x3211", "vendor_id": "0x092b  (Sena Technology Inc.)"},
            {"_name": "Hub", "product_id": "0x0610", "vendor_id": "0x05e3", "_items": [
                {"_name": "Maus", "product_id": "0xc52b", "vendor_id": "0x046d  (Logitech)"}]}]}]}
        new = {"SPUSBHostDataType": [{"_items": [
            {"_name": "30K", "USBDeviceKeyVendorID": "0x092B", "USBDeviceKeyProductID": "0x3220"}]}]}
        self.assertEqual(appcore.parse_system_profiler(old),
                         [(0x092B, 0x3211, "Sena 30K"), (0x05E3, 0x0610, "Hub"), (0x046D, 0xC52B, "Maus")])
        self.assertEqual(appcore.parse_system_profiler(new), [(0x092B, 0x3220, "30K")])
        self.assertEqual(appcore.parse_system_profiler({"x": [1, "a", None]}), [])

        def fake_run(cmd, **kw):
            out = json.dumps(new) if cmd[1] == "SPUSBHostDataType" else json.dumps(old)
            return mock.Mock(returncode=0, stdout=out)
        with mock.patch("subprocess.run", side_effect=fake_run), mock.patch.object(appcore, "IS_MAC", True), \
                mock.patch.object(appcore, "IS_WINDOWS", False):
            info = appcore.App(cache_dir=self.tmp, autoload=False).devices()
        self.assertEqual([d["usb_id"] for d in info["devices"]], ["092b:3220"])
        self.assertTrue(info["devices"][0]["update_mode"])
        with mock.patch("subprocess.run", side_effect=OSError("kein system_profiler")), \
                mock.patch.object(appcore, "IS_MAC", True), mock.patch.object(appcore, "IS_WINDOWS", False):
            info = appcore.App(cache_dir=self.tmp, autoload=False).devices()
        self.assertEqual(info["devices"], [])
        self.assertIn("system_profiler", info["error"])

    def test_find_ffmpeg_extra_dirs(self):
        d = os.path.join(self.tmp, "brew")
        os.makedirs(d)
        exe = os.path.join(d, "ffmpeg")
        pathlib.Path(exe).write_text("#!/bin/sh\n")
        os.chmod(exe, 0o755)
        real_which = vp.shutil.which

        def which(name, mode=os.F_OK | os.X_OK, path=None):
            if path is None:
                return None                                   # nicht im PATH
            return real_which(name, mode, d if path == "/opt/homebrew/bin" else path)
        with mock.patch.object(vp.shutil, "which", side_effect=which), \
                mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(vp.find_ffmpeg(), exe)
        with mock.patch.object(vp.shutil, "which", return_value=None), \
                mock.patch.object(sys, "platform", "linux"):
            self.assertIsNone(vp.find_ffmpeg())

    def test_license_files(self):
        lic = pathlib.Path(__file__).resolve().parent.parent / "licenses"
        for f in ("THIRD-PARTY-NOTICES.md", "LGPL-3.0-only.txt", "GPL-3.0-only.txt", "LGPL-2.1-only.txt",
                  "Apache-2.0.txt", "PSF-2.0.txt"):
            self.assertTrue((lic / f).is_file(), f)
        notes = (lic / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
        ci = (lic.parent / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        build = (lic.parent / "tools" / "build_appimage.py").read_text(encoding="utf-8")
        import re
        pyside = re.search(r'PYSIDE = "([\d.]+)"', build).group(1)
        self.assertIn(f"| {pyside} |", notes)                      # Version in den Hinweisen stimmt
        self.assertIn(f"PySide6-Essentials=={pyside}", ci)
        self.assertIn("pyinstaller==6.22.3", ci)
        self.assertIn("| 6.22.3 |", notes)
        own = (lic.parent / "LICENSE").read_text(encoding="utf-8")
        self.assertRegex(own, r"GNU GENERAL PUBLIC LICENSE\s+Version 3")
        self.assertIn('text = "GPL-3.0-only"', (lic.parent / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn("GNU LESSER GENERAL PUBLIC LICENSE", (lic / "LGPL-3.0-only.txt").read_text(encoding="utf-8"))

    def test_beta_version_and_paths(self):
        import dmsena
        self.assertIn("beta", dmsena.__version__)
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
        try:
            import build_macos
        finally:
            sys.path.pop(0)
        self.assertEqual(build_macos.apple_version("0.1.0-beta.1"), "0.1.0")
        self.assertEqual(build_macos.apple_version("1.2"), "1.2")
        if HAVE_QT:
            from dmsena import qtapp
            home = os.path.expanduser("~")
            self.assertEqual(qtapp.display_path(os.path.join(home, ".cache", "x")),
                             "~" + os.sep + os.path.join(".cache", "x"))
            self.assertEqual(qtapp.display_path(os.sep + "opt"), os.path.abspath(os.sep + "opt"))

    @unittest.skipUnless(sys.platform.startswith("linux"), "nur Linux")
    def test_read_installed_version(self):
        from dmsena import hidraw
        sent = []

        class Fake:
            ids, reply = (3, 0x092B, 0x3211), bytes.fromhex("02010004050201") + bytes(60)

            def __init__(self, path): self.path = path
            def __enter__(self): return self
            def __exit__(self, *exc): pass
            def get_raw_info(self): return self.ids
            def lock(self): pass
            def write(self, data): sent.append(bytes(data)); return len(data)
            def read(self, size=67, timeout=None): return self.reply
        dev = {"pid": 0x3211, "hidraw": ["/dev/hidrawX"], "access": True}
        with mock.patch.object(hidraw, "HidrawDevice", Fake):
            self.assertEqual(appcore.read_installed_version(dev), (4, 5, 2, 1, 0))   # Antwort des echten 30K V2
            self.assertEqual(sent, [b"\x01\x01" + bytes(1021)])                      # nur „Version lesen“
            for other in ({**dev, "access": False}, {**dev, "pid": 0x3220}, {**dev, "hidraw": []}):
                self.assertIsNone(appcore.read_installed_version(other))
            Fake.reply = None                                                        # keine Antwort
            self.assertIsNone(appcore.read_installed_version(dev))
            n = len(sent)
            Fake.ids = (3, 0x046D, 0xC52B)                                           # fremdes Gerät: nichts senden
            self.assertIsNone(appcore.read_installed_version(dev))
            self.assertEqual(len(sent), n)

    def test_player_name_args(self):
        with mock.patch.object(qtapp, "_pw_play_has_properties", return_value=True):
            args = qtapp.player_name_args("/usr/bin/pw-play")
        self.assertEqual(args[0], "-P")
        self.assertEqual(json.loads(args[1])["application.name"], qtapp.APP_NAME)
        with mock.patch.object(qtapp, "_pw_play_has_properties", return_value=False):   # alte Version
            self.assertEqual(qtapp.player_name_args("/usr/bin/pw-play"), [])
        self.assertIn(f"--client-name={qtapp.APP_NAME}", qtapp.player_name_args("/usr/bin/paplay"))
        self.assertEqual(qtapp.player_name_args("/usr/bin/aplay"), [])

    def test_second_chip_belongs_to_headset(self):
        def dev(pid, access=True):
            return {"name": "x", "usb_id": f"092b:{pid:04x}", "pid": pid, "model": "30KV2",
                    "update_mode": pid in (0x3120, 0x3220), "hidraw": [f"/dev/h{pid:x}"],
                    "access": access, "firmware_bcd": None}
        for order in ((0x3211, 0x3220), (0x3220, 0x3211)):      # wie am echten 30K V2
            out = appcore.merge_companions([dev(p) for p in order])
            self.assertEqual([d["pid"] for d in out], [0x3211])
            self.assertFalse(out[0]["update_mode"])
            self.assertEqual(out[0]["companion"]["usb_id"], "092b:3220")
        self.assertFalse(appcore.merge_companions([dev(0x3211), dev(0x3220, False)])[0]["access"])
        alone = appcore.merge_companions([dev(0x3220)])
        self.assertTrue(alone[0]["update_mode"])
        self.assertEqual(len(appcore.merge_companions([dev(0x3110), dev(0x3220)])), 2)

    def test_default_cache_dir(self):
        from dmsena import firmware_server as fs
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": "C:/Users/x/AppData/Local"}):
            self.assertEqual(fs.default_cache_dir(), os.path.join("C:/Users/x/AppData/Local", "device-manager-for-sena", "cache"))
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {"XDG_CACHE_HOME": "/tmp/xdg"}):
            self.assertEqual(fs.default_cache_dir(), os.path.join("/tmp/xdg", "device-manager-for-sena"))

    def test_rule_matches_repo_copy(self):
        repo = os.path.join(appcore.PROJECT, "udev", appcore.UDEV_RULE)
        self.assertEqual(pathlib.Path(repo).read_text(), pathlib.Path(appcore.RULE_PATH).read_text())

    def test_desktop_quote(self):
        q = appcore.desktop_quote
        self.assertEqual(q("/a b/x.AppImage"), '"/a b/x.AppImage"')
        self.assertEqual(q('a"b'), '"a\\\\"b"')
        self.assertEqual(q("a$b"), '"a\\\\$b"')
        self.assertEqual(q("a\\b"), '"a\\\\\\\\b"')
        self.assertEqual(q("50%"), '"50%%"')

    @unittest.skipUnless(sys.platform.startswith("linux"), "nur Linux")
    def test_install_desktop_entry_appimage(self):
        with mock.patch.dict(os.environ, {"HOME": self.tmp}):
            path = appcore.install_desktop_entry(appimage="/opt/My Apps/SDM.AppImage")
        lines = pathlib.Path(path).read_text().splitlines()
        self.assertIn('Exec="/opt/My Apps/SDM.AppImage" gui', lines)
        self.assertEqual(sum(1 for x in lines if x.startswith("Exec=")), 1)

    @unittest.skipUnless(sys.platform.startswith("linux"), "nur Linux")
    def test_install_desktop_entry(self):
        with mock.patch.dict(os.environ, {"HOME": self.tmp}):
            path = appcore.install_desktop_entry(python="/usr/bin/python3")
        text = pathlib.Path(path).read_text()
        icon = os.path.join(self.tmp, ".local/share/icons/hicolor/scalable/apps/device-manager-for-sena.svg")
        self.assertIn(f"\nIcon={icon}\n", text)              # voller Pfad: sofort sichtbar in Plasma
        self.assertIn("/usr/bin/python3 -m dmsena gui", text)
        self.assertTrue(os.path.isfile(os.path.join(
            self.tmp, ".local/share/icons/hicolor/scalable/apps/device-manager-for-sena.svg")))


# =============================================================================
# Qt-Oberfläche
# =============================================================================
def spin(ms=50):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_tasks(*owners, timeout=20.0):
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        busy = [t for o in owners for t in o.__dict__.get("_tasks", ())]
        if not busy:
            spin(20)
            return
        spin(20)
    raise AssertionError("Hintergrundaufgabe wurde nicht fertig")


@unittest.skipUnless(HAVE_QT, "PySide6 nicht installiert")
class QtCase(unittest.TestCase):
    lang = "en"

    @classmethod
    def setUpClass(cls):
        cls.qapp = QApplication.instance() or QApplication([])
        qtapp.apply_theme(cls.qapp, dark=False)

    def setUp(self):
        i18n.set_language(self.lang)
        p = mock.patch.object(appcore, "read_installed_version", return_value=None)
        self.read_version = p.start()                         # Tests sprechen nie mit einem echten Headset
        self.addCleanup(p.stop)
        if sys.platform.startswith("linux"):                 # auch dann nicht, wenn eines angesteckt ist
            p = mock.patch("dmsena.hidraw.HidrawDevice", side_effect=AssertionError("echtes Gerät"))
            p.start()
            self.addCleanup(p.stop)
        self.tmp = tempfile.mkdtemp(prefix="sdm-qt-")
        self.blob, self.files = make_firmware()
        self.img = os.path.join(self.tmp, "30K-v4.5.2-test.img")
        with open(self.img, "wb") as fh:
            fh.write(self.blob)
        self.settings = QSettings(os.path.join(self.tmp, "settings.ini"), QSettings.Format.IniFormat)
        self.core = appcore.App(cache_dir=self.tmp)
        self.core.devices = lambda: {"devices": [], "error": None,
                                     "udev": {"installed": [], "command": "sudo …", "rule_exists": True}}
        self.errors = []
        self.win = qtapp.MainWindow(self.core, self.settings)
        self.win.error = lambda msg, details="": self.errors.append((msg, details))
        self.win.hotplug.stop()
        wait_tasks(self.win)

    def tearDown(self):
        for o in (self.win, self.win.prompts, self.win.firmware):
            wait_tasks(o)
        self.win.close()
        self.win.deleteLater()
        spin(10)
        shutil.rmtree(self.tmp, ignore_errors=True)
        i18n.set_language("en")

    def audio(self, seconds, name="sound.wav"):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as fh:
            fh.write(wav_file_bytes(tone(700, seconds)))
        return path


class TestQtWindow(QtCase):
    def test_pages_and_autoload(self):
        self.assertEqual(self.win.nav.count(), 4)
        self.assertIsNotNone(self.core.session)
        self.assertEqual(self.win.prompts.stack.currentIndex(), 1)
        self.assertEqual(self.win.prompts.lang_code, "EN")
        self.assertEqual(self.win.prompts.table.rowCount(), 2)
        self.assertEqual(self.win.firmware.mods.rowCount(), 3)
        for i in range(4):
            self.win.goto(i)
            self.assertEqual(self.win.pages.currentIndex(), i)
        self.assertEqual(self.win.firmware.flash_btn.isEnabled(), appcore.IS_LINUX)
        self.assertFalse(self.win.prompts.save_btn.isEnabled())

    def test_icon_follows_theme(self):
        def pixels():
            icon = qtapp.app_icon()
            self.assertFalse(icon.isNull())
            return icon.pixmap(64, 64).toImage()
        light = pixels()
        self.addCleanup(qtapp.apply_theme, self.qapp, dark=False)
        qtapp.apply_theme(self.qapp, dark=True)
        self.assertNotEqual(pixels(), light)

    @unittest.skipUnless(sys.platform.startswith("linux"), "nur Linux")
    def test_menu_icon_follows_theme(self):
        with mock.patch.dict(os.environ, {"HOME": self.tmp}):
            self.assertFalse(appcore.sync_desktop_icon(True))                 # ohne Menüeintrag: nichts
            path = appcore.install_desktop_entry(appimage="/x/App.AppImage")
            light = open(path).read()
            self.assertTrue(appcore.sync_desktop_icon(True))
            dark = open(path).read()
            self.assertEqual(dark, light.replace("/device-manager-for-sena.svg", "/device-manager-for-sena-dark.svg"))
            self.assertTrue(os.path.isfile(dark.split("Icon=")[1].split("\n")[0]))
            self.assertFalse(appcore.sync_desktop_icon(True))
            self.assertTrue(appcore.sync_desktop_icon(False))
            self.assertEqual(open(path).read(), light)
            own = light.replace(light.split("Icon=")[1].split("\n")[0], "/home/x/eigenes.png")
            with open(path, "w") as fh:
                fh.write(own)
            self.assertFalse(appcore.sync_desktop_icon(True))                 # eigenes Symbol bleibt
            self.assertEqual(open(path).read(), own)

    def test_update_bar(self):
        bar, up = self.win.updates, qtapp.updater
        width = self.win.minimumSizeHint().width()
        self.assertTrue(bar.isHidden())
        with mock.patch.object(up, "check", return_value=None):
            bar.check(quiet=False)
            wait_tasks(bar)
        self.assertTrue(bar.isHidden())
        with mock.patch.object(up, "check", side_effect=up.UpdateError("offline")):
            bar.check()
            wait_tasks(bar)
            self.assertEqual(self.errors, [])                        # beim Start still
            bar.check(quiet=False)
            wait_tasks(bar)
        self.assertEqual(len(self.errors), 1)
        self.errors.clear()
        rel = up.Release("9.0.0", url="https://x", size=100, sha256="0" * 64)
        with mock.patch.object(up, "check", return_value=rel), \
                mock.patch.object(up, "appimage_path", return_value=None), \
                mock.patch.object(qtapp.QDesktopServices, "openUrl") as web:
            bar.check()
            wait_tasks(bar)
            self.assertFalse(bar.isHidden())
            bar.button.click()                                       # nicht aus dem AppImage: Webseite
            web.assert_called_once()
        with mock.patch.object(up, "appimage_path", return_value="/x.AppImage"), \
                mock.patch.object(up, "install", side_effect=up.UpdateError("kaputt")):
            bar.button.click()
            wait_tasks(bar)
            self.assertEqual(len(self.errors), 1)
            self.assertFalse(bar.ready)
        self.errors.clear()
        with mock.patch.object(up, "appimage_path", return_value="/x.AppImage"), \
                mock.patch.object(up, "install", side_effect=lambda r, p, progress: progress(50, 100)), \
                mock.patch.object(self.win, "restart") as restart:
            bar.button.click()
            wait_tasks(bar)
            self.assertTrue(bar.ready)
            bar.button.click()
            restart.assert_called_once()
        self.assertEqual(self.win.minimumSizeHint().width(), width)  # Leiste macht das Fenster nicht breiter

    def test_empty_state_without_firmware(self):
        self.core.session = None
        self.win.refresh_all()
        self.assertEqual(self.win.prompts.stack.currentIndex(), 0)
        self.assertTrue(self.win.start.step_fw.button.isVisible() or
                        not self.win.start.step_fw.button.isHidden())

    def test_replace_save_flow(self):
        p = self.win.prompts
        p.replace(0, self.audio(0.3))
        wait_tasks(p)
        self.assertEqual(self.errors, [])
        rep = self.core.session.replacements
        self.assertEqual(len(rep), 1)
        self.assertTrue(p.save_btn.isEnabled())
        self.assertIsNotNone(p.rows[0]["replacement"])
        out = os.path.join(self.tmp, "out.img")
        with mock.patch.object(QFileDialog, "getSaveFileName", return_value=(out, "")), \
                mock.patch.object(QMessageBox, "information") as info:
            p.save()
            wait_tasks(p)
        self.assertEqual(self.errors, [])
        info.assert_called_once()
        s2 = PromptSession.open(out)
        new = s2.original_samples("EN", 0)
        self.assertAlmostEqual(len(new) / vp.RATE, 0.3, delta=0.02)
        self.assertEqual(s2.original_samples("GM", 0), self.core.session.original_samples("GM", 0))
        self.assertFalse(os.path.exists(out + ".part"))
        self.assertEqual(pathlib.Path(self.img).read_bytes(), self.blob)      # Original unverändert

    def test_too_long_refused_or_trimmed(self):
        p = self.win.prompts
        p.trim.setChecked(False)
        p.replace(0, self.audio(2.0))
        wait_tasks(p)
        self.assertEqual(len(self.errors), 1)
        self.assertIn("0.60", self.errors[0][1])
        self.assertEqual(self.core.session.replacements, {})
        p.trim.setChecked(True)
        p.replace(0, self.audio(2.0))
        wait_tasks(p)
        self.assertEqual(len(self.errors), 1)
        self.assertTrue(next(iter(self.core.session.replacements.values())).trimmed)

    def test_shared_prompt_counts_places(self):
        p = self.win.prompts
        p.replace(1, self.audio(0.1))                         # EN/1 teilt sich den Sound mit GM/1
        wait_tasks(p)
        r = next(iter(self.core.session.replacements.values()))
        self.assertEqual(len(r.targets), 2)
        self.assertIn("2", p.changed.text())

    def test_undo_and_reset(self):
        p = self.win.prompts
        p.replace(0, self.audio(0.2))
        wait_tasks(p)
        p.undo(0)
        self.assertEqual(self.core.session.replacements, {})
        p.replace(0, self.audio(0.2))
        wait_tasks(p)
        p.reset_all()
        self.assertEqual(self.core.session.replacements, {})
        self.assertFalse(p.save_btn.isEnabled())

    def test_drop_on_row(self):
        p = self.win.prompts
        p.table.fileDropped.emit(1, self.audio(0.1, "drop.wav"))
        wait_tasks(p)
        r = next(iter(self.core.session.replacements.values()))
        self.assertEqual((r.lang, r.num, r.source_name), ("EN", 1, "drop.wav"))

    def test_bad_audio_file(self):
        bad = os.path.join(self.tmp, "kaputt.wav")
        pathlib.Path(bad).write_bytes(b"RIFF....nonsense")
        self.win.prompts.replace(0, bad)
        wait_tasks(self.win.prompts)
        self.assertEqual(len(self.errors), 1)

    def test_language_switch_and_search(self):
        p = self.win.prompts
        p.lang.setCurrentIndex(p.lang.findData("GM"))
        self.assertEqual(p.lang_code, "GM")
        p.search.setText("1")
        self.assertEqual([r["num"] for r in p.rows_shown], [1])
        p.search.setText("")
        self.assertEqual(p.table.rowCount(), 2)
        self.assertEqual(p.table.item(1, 1).text(), "1 · Verbunden")         # deutsche Ansage im Wortlaut
        p.search.setText("abge")
        self.assertEqual([r["num"] for r in p.rows_shown], [0])
        p.lang.setCurrentIndex(p.lang.findData("EN"))
        p.search.setText("CONNECTED")
        self.assertEqual([r["num"] for r in p.rows_shown], [1])

    def test_export_wav(self):
        d = os.path.join(self.tmp, "export")
        os.makedirs(d)
        with mock.patch.object(QFileDialog, "getExistingDirectory", return_value=d):
            self.win.prompts.export()
            wait_tasks(self.win.prompts)
        self.assertEqual(sorted(os.listdir(os.path.join(d, "EN"))), ["0.wav", "1.wav"])

    def test_import_folder_roundtrip(self):
        p = self.win.prompts
        d = os.path.join(self.tmp, "export")
        os.makedirs(d)
        with mock.patch.object(QFileDialog, "getExistingDirectory", return_value=d):
            p.export()
            wait_tasks(p)
            p.import_folder()                             # unverändert → nichts ersetzt
            wait_tasks(p)
        self.assertEqual(self.errors, [])
        self.assertEqual(len(self.core.session.replacements), 0)
        vp.write_wav(os.path.join(d, "EN", "0.wav"), [int(3000 * math.sin(i / 3)) for i in range(1600)])
        vp.write_wav(os.path.join(d, "EN", "7.wav"), [0] * 800)            # gibt es nicht
        with mock.patch.object(QMessageBox, "warning") as warn:
            p.import_folder(os.path.join(d, "EN"))
            self.assertFalse(p.import_btn.isEnabled())
            wait_tasks(p)
        self.assertTrue(p.import_btn.isEnabled())
        self.assertEqual(len(self.core.session.replacements), 1)
        self.assertIsNotNone(p.rows[0]["replacement"])
        self.assertIn("7.wav", warn.call_args[0][2])
        empty = os.path.join(self.tmp, "leer")
        os.makedirs(empty)
        p.import_folder(empty)
        wait_tasks(p)
        self.assertTrue(self.errors)
        self.assertTrue(p.import_btn.isEnabled())

    def test_dry_run_dialog(self):
        seen = {}

        def fake_exec(dlg):
            seen["text"] = dlg.findChild(QPlainTextEdit).toPlainText()
            return 0
        with mock.patch.object(QDialog, "exec", fake_exec):
            self.win.firmware.show_plan()
        self.assertEqual(self.errors, [])
        self.assertIn(" 1. ", " " + seen["text"])
        self.assertIn("0x3220", seen["text"])

    def test_open_other_firmware_and_bad_file(self):
        bad = os.path.join(self.tmp, "nope.img")
        pathlib.Path(bad).write_bytes(b"\0" * 100)
        self.win.load_firmware(bad)
        wait_tasks(self.win)
        self.assertEqual(len(self.errors), 1)
        self.assertIsNotNone(self.core.session)              # alte Firmware bleibt geladen
        self.win.load_firmware(self.img)
        wait_tasks(self.win)
        self.assertEqual(len(self.errors), 1)

    def test_download_offline(self):
        class Entry:
            filename, version, url, language = "30K-v9.9.9-build0.img", "9.9.9", "https://x/y", "English"

        def fetch(entry, cache_dir, progress=None):
            for done in (0, 50, 100):
                progress(done, 100)
            path = os.path.join(cache_dir, entry.filename)
            shutil.copyfile(self.img, path)
            return {"path": path, "size": len(self.blob), "cached": False}
        with mock.patch.object(qtapp.fs, "latest_for_model", return_value=Entry()) as lm, \
                mock.patch.object(qtapp.fs, "fetch_firmware", side_effect=fetch):
            self.win.download_latest()
            wait_tasks(self.win)
        self.assertEqual(self.errors, [])
        self.assertEqual(lm.call_args.kwargs["language"], self.win.firmware.server_language())
        self.assertEqual(self.core.session.info()["file"], Entry.filename)
        self.assertEqual(self.win.firmware.prog.value(), 100)
        self.assertIn(Entry.filename, self.win.firmware.check_out.text())

    def test_server_unreachable(self):
        with mock.patch.object(qtapp.fs, "latest_for_model", side_effect=OSError("offline")):
            self.win.firmware.check()
            wait_tasks(self.win.firmware)
            self.win.download_latest()
            wait_tasks(self.win)
        self.assertEqual(len(self.errors), 2)
        self.assertTrue(self.win.firmware.check_btn.isEnabled())
        self.assertTrue(self.win.firmware.dl_btn.isEnabled())

    def test_device_states(self):
        st = self.win.start
        if qtapp.IS_LINUX:
            self.assertFalse(st.step_acc.button.isHidden())     # keine Regel → Knopf da
        dev = {"name": "30K", "usb_id": "092b:3211", "pid": 0x3211, "model": "30KV2",
               "update_mode": False, "hidraw": ["/dev/hidraw9"], "access": True, "firmware_bcd": "4.5"}
        self.core.devices = lambda: {"devices": [dev], "error": None,
                                     "udev": {"installed": ["/etc/udev/rules.d/x"], "command": ""}}
        self.read_version.return_value = (4, 5, 2, 1, 0)
        self.win.refresh_devices()
        wait_tasks(self.win)
        self.assertIn("092b:3211", st.step_dev.detail.text())
        self.assertIn("4.5.1", st.step_dev.detail.text())
        self.assertTrue(st.step_acc.button.isHidden())
        self.assertEqual(st.step_dev.dot.text(), "✓")

    def test_hotplug_triggers_refresh(self):
        calls = []
        self.win.refresh_devices = lambda: calls.append(1)
        self.win._last_scan = frozenset()
        with mock.patch.object(qtapp.appcore, "quick_scan", return_value=frozenset({("1-2", 0x3211)})):
            self.win._hotplug()
            self.win._hotplug()                               # unverändert → kein zweiter Aufruf
        self.assertEqual(calls, [1])

    def test_setup_access_without_pkexec(self):
        self.win.dev_info = {"udev": {"command": "sudo install …"}}
        with mock.patch.object(qtapp.shutil, "which", return_value=None):
            self.win.setup_access()
        self.assertEqual(self.errors[0][1], "sudo install …")

    def test_setup_access_runs_command(self):
        msgs = []
        self.win.status = msgs.append
        for code, want in ((0, "Unplug"), (126, "Cancelled")):
            tmpdir = tempfile.mkdtemp(dir=self.tmp)
            with mock.patch.object(qtapp.shutil, "which", return_value="/usr/bin/pkexec"), \
                    mock.patch.object(qtapp.appcore, "pkexec_udev_command",
                                      return_value=([sys.executable, "-c", f"raise SystemExit({code})"], tmpdir)):
                self.win.setup_access()
                for _ in range(200):
                    if os.path.exists(tmpdir) is False and msgs:
                        break
                    spin(20)
            wait_tasks(self.win)
            self.assertFalse(os.path.exists(tmpdir))          # temporärer Ordner aufgeräumt
            self.assertIn(want, msgs[-1])
        self.assertEqual(self.errors, [])

    def test_about_menu_button(self):
        if not qtapp.IS_LINUX:
            self.skipTest("nur Linux")
        msgs = []
        self.win.status = msgs.append
        with mock.patch.dict(os.environ, {"HOME": self.tmp, "APPIMAGE": "/x/SDM.AppImage"}):
            self.win.about.menu_btn.click()
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, ".local/share/applications/device-manager-for-sena.desktop")))
        self.assertEqual(len(msgs), 1)

    def test_player(self):
        p = self.win.player
        events = []
        p.changed.connect(events.append)
        with mock.patch.object(qtapp.Player, "backend",
                               staticmethod(lambda: [sys.executable, "-c", "import sys"])):
            p.play(("EN", 0, "orig"), appcore.wav_bytes(tone(400, 0.05)))
            for _ in range(100):
                if p.key is None:
                    break
                spin(30)
        self.assertEqual(events, [("EN", 0, "orig"), None])
        with mock.patch.object(qtapp.Player, "backend", staticmethod(lambda: None)):
            if sys.platform != "win32":
                self.assertRaises(RuntimeError, p.play, "k", b"")

    def test_model_switch_keeps_matching_firmware(self):
        self.win.set_model("30KV2")
        self.assertIsNotNone(self.core.session)


class TestQtGerman(QtCase):
    lang = "de"

    def test_german_texts(self):
        self.assertEqual(self.win.nav.item(2).text(), "Sprachansagen")
        self.assertEqual(self.win.prompts.table.item(0, 1).text(), "0 · Abgebrochen")
        self.assertIn(",", self.win.prompts.table.item(0, 2).text())
        self.win.prompts.trim.setChecked(False)
        self.win.prompts.replace(0, self.audio(2.0))
        wait_tasks(self.win.prompts)
        self.assertIn("Platz ist nur für", self.errors[0][1])


class TestPromptTexts(unittest.TestCase):
    def test_language_of_text(self):
        from dmsena import prompt_texts as t
        self.assertEqual(t.text(161, "GM", "en"), "Kanal")
        self.assertEqual(t.text(161, "EN", "de"), "Channel")
        self.assertEqual((t.text(161, "FR", "de"), t.text(161, "FR", "en")), ("Kanal", "Channel"))
        self.assertEqual(t.text(9999, "EN"), "")
        self.assertTrue(all(en.strip() and de.strip() for en, de in t.TEXTS.values()))


class FakeHeadset:
    """Antwortet wie ein 30K V2; `fail_at` = Kommando, das einen Fehler meldet."""

    def __init__(self, fail_at=None):
        self.ops, self.data, self.fail_at, self.closed = [], bytearray(), fail_at, False

    def write(self, data):
        self.ops.append(data[1])
        if data[1] == hid30k.OP_DATA:
            self.data += data[4:4 + int.from_bytes(data[2:4], "big")]
        return len(data)

    def read(self, size=hid30k.IN_LEN, timeout=None):
        buf = bytearray(size)
        if self.ops[-1] == self.fail_at:
            buf[hid30k.IN_STATUS] = 5
        elif self.ops[-1] == hid30k.OP_VERSION:
            buf[3:8] = bytes((4, 5, 2, 1, 0))
        return bytes(buf)

    def close(self):
        self.closed = True


HEADSET = {"devices": [{"pid": 0x3211, "vid": 0x092B, "hidraw": ["/dev/null"], "access": True}]}


@unittest.skipUnless(sys.platform.startswith("linux"), "nur Linux")
class TestInstall(unittest.TestCase):
    """Aufspielen ohne Oberfläche und ohne echtes Gerät."""

    def setUp(self):
        self.s = PromptSession(make_firmware()[0])
        for p in (mock.patch.object(dfu, "PROMPTS_FLASH_ENABLED", True),
                  mock.patch.object(install.shutil, "which", return_value=None),
                  mock.patch.object(install, "_open", side_effect=AssertionError("echtes Gerät"))):
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(appcore, "read_installed_version", return_value=(4, 5, 2, 1, 0))
        self.version = p.start()
        self.addCleanup(p.stop)

    def test_locked_by_default(self):
        job = install.prepare(self.s, HEADSET)
        with mock.patch.object(dfu, "PROMPTS_FLASH_ENABLED", False):
            self.assertFalse(install.available(self.s))
            with self.assertRaises(install.InstallError):
                install.prepare(self.s, HEADSET)
            with self.assertRaises(install.InstallError):
                install.run(job, opener=lambda n: self.fail("darf nichts öffnen"))

    def test_writes_only_prompts(self):
        self.s.prepare_samples("GM", 0, tone(900, 0.3), source_name="a.wav")
        dev, seen = FakeHeadset(), []
        install.run(install.prepare(self.s, HEADSET), seen.append, opener=lambda n: dev)
        want = hid30k.parse_container(self.s.build()).section("vp.bin").data
        self.assertEqual(bytes(dev.data), want)
        self.assertEqual(sorted(set(dev.ops)), [1, 5, 6, 7])                  # nie 0x08 (Neustart)
        self.assertEqual([x for i, x in enumerate([s[0] for s in seen]) if i == 0 or x != seen[i - 1][0]],
                         ["check", "prepare", "write", "finish"])
        self.assertEqual(seen[-1][1], seen[-1][2])
        self.assertTrue(dev.closed)

    def test_refused_before_anything_is_sent(self):
        no_access = {"devices": [dict(HEADSET["devices"][0], access=False)]}
        for info in (None, {"devices": []}, {"devices": HEADSET["devices"] * 2}, no_access):
            with self.assertRaises(install.InstallError):
                install.prepare(self.s, info)
        for v in (None, (3, 5, 0, 0, 0)):
            self.version.return_value = v
            with self.assertRaises(install.InstallError):
                install.prepare(self.s, HEADSET)

    def test_version_checked_again_on_the_wire(self):
        job, dev = install.prepare(self.s, HEADSET), FakeHeadset()
        job.version = (4, 6, 0)
        with self.assertRaises(hid30k.Hid30kError):
            install.run(job, opener=lambda n: dev)
        self.assertEqual(dev.ops, [1])                                        # nur die Versionsabfrage


@unittest.skipUnless(HAVE_QT and sys.platform.startswith("linux"), "nur Linux mit PySide6")
class TestInstallAndSpaceUi(QtCase):
    def dialog(self, dev):
        self.read_version.return_value = (4, 5, 2, 1, 0)
        self.win.dev_info = HEADSET
        for p in (mock.patch.object(dfu, "PROMPTS_FLASH_ENABLED", True),
                  mock.patch.object(install.shutil, "which", return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        d = qtapp.InstallDialog(self.win, runner=lambda job, rep: install.run(job, rep, opener=lambda n: dev))
        return d

    def test_window_keeps_its_size(self):
        self.check_window_size()

    def test_window_keeps_its_size_with_wide_font(self):
        """Andere Systeme haben breitere Schriften (z. B. DejaVu Sans statt Noto Sans)."""
        old = self.qapp.font()
        big = self.qapp.font()
        big.setPointSizeF(old.pointSizeF() * 1.12)
        self.qapp.setFont(big)
        self.addCleanup(self.qapp.setFont, old)
        self.check_window_size()

    def check_window_size(self):
        """Wächst die Mindestgröße durch Inhalte über den Bildschirm, wirft KWin das Fenster aus dem Vollbild."""
        for lang in ("de", "en"):
            i18n.set_language(lang)
            win = qtapp.MainWindow(self.core, self.settings)
            win.hotplug.stop()
            wait_tasks(win)
            win.show()
            seen = set()

            def note():
                for i in range(4):
                    win.goto(i)
                    spin(5)
                    seen.add(win.minimumSizeHint().width())
                    self.assertLessEqual(win.minimumSizeHint().height(), 700)
            note()                                       # erstes Anzeigen: Stil wird erst jetzt angewendet
            seen.clear()
            note()
            self.core.session.prepare_samples("GM", 0, tone(900, 0.3), source_name="ein-sehr-langer-dateiname-" * 6)
            win.refresh_all()
            win.status("x" * 400)
            note()
            self.core.session.clear()
            win.prompts.set_space(["GM"])
            wait_tasks(win.prompts)
            note()
            self.assertEqual(self.errors, [])
            self.assertEqual(len(seen), 1, seen)
            self.assertLessEqual(max(seen), 1000)
            win.prompts.reset_all()
            win.close()

    def test_buttons_never_clipped(self):
        i18n.set_language("de")
        win = qtapp.MainWindow(self.core, self.settings)
        win.hotplug.stop()
        wait_tasks(win)
        win.goto(2)
        win.show()
        win.resize(win.minimumSizeHint())
        spin(20)
        p = win.prompts
        for b in (p.export_btn, p.import_btn, p.reset_btn, p.save_btn, p.install_btn, p.space_btn):
            self.assertGreaterEqual(b.width(), b.sizeHint().width(), b.text())
        self.assertLessEqual(win.width(), 1024)                               # passt auf kleine Bildschirme
        win.close()

    def test_what_is_unlocked(self):
        fp = self.win.firmware
        self.assertTrue(fp.flash_btn.isEnabled())                             # ganze Firmware, 30K V2, Linux
        self.assertTrue(self.win.prompts.install_btn.isEnabled())             # Ansagen, 30K V2, Linux
        s = self.core.session
        for free in (install.available, install.firmware_available):
            with mock.patch.object(appcore, "IS_LINUX", False):
                self.assertFalse(free(s))
            with mock.patch.object(PromptSession, "model_pid", hid30k.PID_30K_APP):
                self.assertFalse(free(s))
            self.assertFalse(free(PromptSession(vp.build_vp(self.files))))    # nackte vp.bin: Modell unbekannt
        with mock.patch.object(dfu, "PROMPTS_FLASH_ENABLED", False):
            self.core.session = s
            self.win.prompts.reload()
            self.assertFalse(self.win.prompts.install_btn.isEnabled())
            with mock.patch.object(qtapp, "InstallDialog", side_effect=AssertionError):
                self.win.prompts.install()

    def test_install_success(self):
        dev = FakeHeadset()
        d = self.dialog(dev)
        self.assertEqual(dev.ops, [])                                         # erst nach dem Klick
        self.assertIn("30K-v4.5.2-test.img", d.text.text())                   # sagt, was aufgespielt wird
        d.start()
        self.win.installing = d
        d.reject()
        self.assertTrue(d.running)
        self.assertFalse(self.win.close())                                    # nicht mittendrin beenden
        wait_tasks(d)
        self.win.installing = None
        self.assertTrue(d.succeeded)
        self.assertFalse(d.running)
        self.assertEqual(d.bar.value(), d.bar.maximum())
        self.assertTrue(d.close_btn.isEnabled())

    def test_warns_before_losing_installed_sounds(self):
        s = self.core.session
        s.prepare_samples("GM", 0, tone(900, 0.3), source_name="a.wav")
        d = self.dialog(FakeHeadset())
        self.assertTrue(d.warn.isHidden())                                    # noch nie aufgespielt
        d.start()
        wait_tasks(d)
        self.assertTrue(d.succeeded)
        path = install.last_installed_path(self.core.cache_dir)
        self.assertEqual(pathlib.Path(path).read_bytes(), s.build())
        self.assertEqual(install.would_lose(s, self.core.cache_dir), [])      # derselbe Sound ist noch dabei
        s.clear()                                                             # wie: Original geöffnet
        s.prepare_samples("EN", 0, tone(700, 0.3), source_name="b.wav")
        self.assertEqual(install.would_lose(s, self.core.cache_dir), [("GM", 0)])
        d = self.dialog(FakeHeadset())
        self.assertFalse(d.warn.isHidden())
        self.assertIn("Abgebrochen (GM)", d.warn.text())
        self.core.session = PromptSession.open(path)                          # richtige Datei: keine Warnung
        self.assertEqual(install.would_lose(self.core.session, self.core.cache_dir), [])

    def test_install_error_tells_what_happened(self):
        d = self.dialog(FakeHeadset(fail_at=hid30k.OP_DATA))
        d.start()
        wait_tasks(d)
        self.assertFalse(d.succeeded)
        self.assertIn("may be missing", d.text.text())
        self.assertFalse(d.go_btn.isHidden())
        d = self.dialog(FakeHeadset(fail_at=hid30k.OP_VERSION))
        d.start()
        wait_tasks(d)
        self.assertIn("Nothing was written", d.text.text())

    def test_progress_texts(self):
        d = self.dialog(FakeHeadset())
        d.progress(("prepare", 0, 100))
        self.assertEqual((d.bar.minimum(), d.bar.maximum()), (0, 0))          # ohne Prozentangabe
        self.assertIn("40", d.step.text())
        d.progress(("write", 0, 100))
        d.progress(("write", 40, 100))
        self.assertEqual((d.bar.value(), d.bar.maximum()), (40, 100))

    def test_choose_languages(self):
        files = {f"/{L}_TARGET/{n}.prm": vp.encode_prompt(tone(300 + 40 * i + 15 * n, 0.5), paths=1)
                 for i, L in enumerate(("EN", "GM", "CN", "SP")) for n in range(5)}
        self.core.session = s = PromptSession(vp.build_vp(files))
        self.win.refresh_all()
        p = self.win.prompts
        dlg = qtapp.SpaceDialog(s, p)
        self.assertEqual(sorted(dlg.boxes), ["CN", "GM", "SP"])               # Englisch ist der Ersatz
        self.assertIn("No extra", dlg.free.text())
        dlg.boxes["CN"].setChecked(True)
        self.assertIn("2 seconds", dlg.free.text())
        dlg.boxes["SP"].setChecked(True)
        self.assertRegex(dlg.free.text(), "[45] seconds")
        p.set_space(dlg.selected())
        wait_tasks(p)
        self.assertEqual(s.give_up, ("CN", "SP"))
        self.assertIn("seconds free", p.space_lbl.text())
        self.assertTrue(p.save_btn.isEnabled())
        p.lang.setCurrentIndex(p.lang.findData("CN"))
        self.assertFalse(p.table.cellWidget(0, 4).isEnabled())                # spielt Englisch
        p.reset_all()
        self.assertEqual((s.give_up, p.space_lbl.text()), ((), ""))

    def test_replace_several_in_two_steps(self):
        files = {f"/{L}_TARGET/{n}.prm": vp.encode_prompt(tone(300 + 40 * i + n, 0.5), paths=1)
                 for i, L in enumerate(("EN", "GM", "CN", "SP")) for n in (5, 7, 78, 79)}
        self.core.session = s = PromptSession(vp.build_vp(files))
        self.win.refresh_all()
        p = self.win.prompts
        p.lang.setCurrentIndex(p.lang.findData("GM"))
        wav = os.path.join(self.tmp, "motor.wav")
        pathlib.Path(wav).write_bytes(appcore.wav_bytes(tone(900, 2.0)))
        dlg = qtapp.GroupDialog(p)
        self.assertFalse(dlg.next.isEnabled())
        dlg.items[5].setCheckState(Qt.CheckState.Checked)
        self.assertFalse(dlg.next.isEnabled())                                # eine reicht nicht
        dlg.mesh.click()
        self.assertEqual(dlg.order, [79, 78])                                 # Reihenfolge wie am Headset
        self.assertEqual(dlg.items[5].checkState(), Qt.CheckState.Unchecked)
        dlg.next.click()
        self.assertEqual((dlg.pages.currentIndex(), dlg.next.isEnabled()), (1, False))
        dlg.set_sound(wav)
        self.assertTrue(dlg.next.isEnabled())
        self.assertIn("only room for", dlg.room.text())
        self.assertFalse(dlg.space.isHidden())
        dlg.apply_space(["CN", "SP"])
        self.assertEqual((dlg.room.text(), dlg.space.isHidden()), ("", True))
        dlg.first.setCurrentIndex(1)
        self.assertEqual(dlg.numbers(), [78, 79])
        dlg.back.click()
        dlg.next.click()
        self.assertEqual(dlg.numbers(), [78, 79])                             # Wahl bleibt erhalten
        dlg.first.setCurrentIndex(0)
        p.replace_group(dlg)
        wait_tasks(p)
        self.assertEqual({k: (r.silent, round(r.seconds, 1)) for k, r in s.replacements.items()},
                         {("GM", 79): (False, 2.0), ("GM", 78): (True, 0.3)})
        row = [r["num"] for r in p.rows_shown].index(78)
        self.assertIn("79", p.table.cellWidget(row, 3).findChild(QLabel).text())
        p.undo(78)
        self.assertEqual(s.replacements, {})


class FakeV2:
    """Beide Chips des 30K V2 für die ganze Firmware: merkt sich, was ankam; meldet danach `after`."""

    def __init__(self, after=(4, 5, 2, 2, 0), fail_block=None):
        self.after, self.fail_block, self.opens, self.apps, self.subs = after, fail_block, [], [], []

    def __call__(self, pid):
        self.opens.append(pid)
        if pid == hid30k.PID_30K_V2_SUB:
            from test_hid30k import FakeSubV2
            self.subs.append(FakeSubV2(bad_crc_block=self.fail_block))
            return self.subs[-1]
        dev = FakeHeadset()
        if self.apps:
            read, v = dev.read, self.after
            if v is None:
                dev.fail_at = hid30k.OP_VERSION
            else:
                dev.read = lambda size=hid30k.IN_LEN, timeout=None: read(size)[:3] + bytes(v) + bytes(size - 8)
        self.apps.append(dev)
        return dev


V2 = {"devices": [dict(HEADSET["devices"][0], model="30KV2", installed=(4, 5, 2, 1, 0),
                       companion={"usb_id": "092b:3220", "hidraw": ["/dev/null"], "access": True})]}


@unittest.skipUnless(sys.platform.startswith("linux"), "nur Linux")
class TestInstallFirmware(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = tmp.name
        self.path = os.path.join(self.cache, "30K-v4.5.2-test.img")
        pathlib.Path(self.path).write_bytes(make_firmware()[0])
        self.s = PromptSession.open(self.path)
        for p in (mock.patch.object(dfu, "REAL_FLASH_ENABLED", True),
                  mock.patch.object(install.shutil, "which", return_value=None),
                  mock.patch("dmsena.hidraw.HidrawDevice", side_effect=AssertionError("echtes Gerät")),
                  mock.patch.object(appcore, "read_installed_version", return_value=(4, 5, 2, 1, 0))):
            p.start()
            self.addCleanup(p.stop)

    def refused(self, info=V2, s=None):
        with self.assertRaises(install.InstallError) as cm:
            install.prepare_firmware(s or self.s, info, self.cache)
        return str(cm.exception)

    def test_only_modules_checked_against_sena(self):
        self.assertIn("server", self.refused())                               # nie von Sena geladen
        install.remember_official(self.cache, self.path)
        self.s.prepare_samples("GM", 0, tone(900, 0.3), source_name="a.wav")  # eigene Ansagen sind erlaubt
        job = install.prepare_firmware(self.s, V2, self.cache)
        self.assertEqual(job.version, (4, 5, 2, 2, 0))
        blob = bytearray(pathlib.Path(self.path).read_bytes())
        c = hid30k.parse_container(bytes(blob))
        for i in (0, 2):                                                      # Hauptprogramm, zweiter Chip
            secs = [dataclasses.replace(x, data=x.data[:-1] + bytes((x.data[-1] ^ 1,)) if x.index == i else x.data)
                    for x in c.sections]
            other = PromptSession(c.rebuild(secs), source_path=self.path)
            self.assertIn("server", self.refused(s=other))

    def test_refuses_without_clear_target(self):
        install.remember_official(self.cache, self.path)
        dev = V2["devices"][0]
        for info in (None, {"devices": []}, {"devices": [dev, dev]}, {"devices": [dict(dev, access=False)]},
                     {"devices": [{k: v for k, v in dev.items() if k != "companion"}]}):
            self.refused(info)
        with mock.patch.object(appcore, "read_installed_version", return_value=None):
            self.refused()
        with mock.patch.object(dfu, "REAL_FLASH_ENABLED", False):
            self.assertFalse(install.firmware_available(self.s))
            self.refused()
        job = install.prepare_firmware(self.s, V2, self.cache)
        with mock.patch.object(dfu, "REAL_FLASH_ENABLED", False), self.assertRaises(install.InstallError):
            install.run_firmware(job, opener=FakeV2())

    def test_sends_exactly_the_file(self):
        install.remember_official(self.cache, self.path)
        job, dev = install.prepare_firmware(self.s, V2, self.cache), FakeV2()
        res = install.run_firmware(job, opener=dev, sleep=lambda s: None)
        a, b, c = hid30k.parse_container(pathlib.Path(self.path).read_bytes()).sections
        self.assertEqual(bytes(dev.subs[0].data), c.data)
        self.assertEqual(bytes(dev.apps[0].data), a.data + b.data)
        self.assertEqual(res["version"], (4, 5, 2, 2, 0))

    def test_copy_survives_other_version(self):
        """Nach dem Wechsel auf eine andere Version bleibt die Kopie mit den eigenen Sounds erhalten."""
        versions = {b"eigene": (4, 5, 2, 2, 0), b"eigene2": (4, 5, 2, 2, 0), b"alt": (4, 2, 0, 0, 2)}
        last = pathlib.Path(install.last_installed_path(self.cache))
        with mock.patch.object(install, "_main_version", side_effect=versions.__getitem__):
            for image in versions:
                install.remember(self.cache, install.Job(None, "", (), image))
        self.assertEqual({f.name: f.read_bytes() for f in last.parent.iterdir()},
                         {last.name: b"alt", last.stem + "-4.5.2.img": b"eigene2"})

    def test_command_line(self):
        args = types.SimpleNamespace(firmware_file=self.path, cache_dir=self.cache, dry_run=False, confirmed=True,
                                     target=None, model="30KV2")
        dev, out = FakeV2(), io.StringIO()
        run = install.run_firmware
        with mock.patch.object(dfu.fs, "_model_from_args", return_value="30KV2"), \
                mock.patch.object(appcore.App, "devices", return_value=V2), \
                mock.patch.object(install, "run_firmware", side_effect=lambda j, r: run(
                    j, r, opener=dev, sleep=lambda s: None)), contextlib.redirect_stdout(out):
            self.assertEqual(dfu.cli_update(args), dfu.EXIT_FAIL)             # noch nicht mit Sena abgeglichen
            self.assertEqual(dev.opens, [])
            install.remember_official(self.cache, self.path)
            self.assertEqual(dfu.cli_update(args), dfu.EXIT_OK)
        self.assertIn("4.5.2", out.getvalue().splitlines()[-1])


@unittest.skipUnless(HAVE_QT and sys.platform.startswith("linux"), "nur Linux mit PySide6")
class TestFirmwareUi(QtCase):
    def dialog(self, dev):
        self.read_version.return_value = (4, 5, 2, 1, 0)
        self.win.dev_info = V2
        for p in (mock.patch.object(dfu, "REAL_FLASH_ENABLED", True),
                  mock.patch.object(install.shutil, "which", return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        install.remember_official(self.core.cache_dir, self.core.session.source_path)
        return qtapp.FirmwareDialog(self.win, runner=lambda job, rep: install.run_firmware(
            job, rep, opener=dev, sleep=lambda s: None))

    def run_dialog(self, dev):
        d = self.dialog(dev)
        d.sure.setChecked(True)
        d.start()
        wait_tasks(d)
        return d

    def test_needs_the_tick(self):
        dev = FakeV2()
        d = self.dialog(dev)
        self.assertIn("4.5.1", d.text.text())
        self.assertIn("4.5.2", d.title.text())
        self.assertIn("check your settings", d.text.text())
        self.assertFalse(d.go_btn.isEnabled())
        d.start()
        self.assertFalse(d.running)
        self.assertEqual(dev.opens, [])

    def test_success_and_wrong_version(self):
        d = self.run_dialog(FakeV2())
        self.assertTrue(d.succeeded)
        self.assertIn("now runs firmware 4.5.2", d.text.text())
        d = self.run_dialog(FakeV2(after=(4, 5, 2, 1, 0)))
        self.assertIn("still reports firmware 4.5.1", d.text.text())
        d = self.run_dialog(FakeV2(after=None))
        self.assertIn("did not report", d.text.text())

    def test_interrupted(self):
        d = self.run_dialog(FakeV2(fail_block=2))
        self.assertFalse(d.succeeded)
        self.assertIn("Sena's own program", d.text.text())
        self.assertFalse(d.go_btn.isHidden())
        self.assertTrue(d.close_btn.isEnabled())

    def test_button_and_versions(self):
        fp = self.win.firmware
        self.assertTrue(fp.flash_btn.isEnabled())
        for p in (mock.patch.object(dfu, "REAL_FLASH_ENABLED", False), mock.patch.object(appcore, "IS_LINUX", False)):
            with p, mock.patch.object(qtapp, "FirmwareDialog", side_effect=AssertionError):
                fp.refresh()
                self.assertFalse(fp.flash_btn.isEnabled())
                fp.install()
        mk = lambda v: fs.FirmwareEntry("30KV2", v, "https://x/" + v, filename=f"30K-v{v}-build0.img")
        self.win.dev_info = V2
        with mock.patch.object(self.core, "check", return_value={"version": "4.5.2", "file": "x.img"}), \
                mock.patch.object(fs, "revisions_for_model", return_value=[mk("4.5.2"), mk("4.2")]):
            fp.check()
            wait_tasks(fp)
        self.assertEqual([fp.version.itemText(i) for i in range(2)], ["4.5.2 (newest)", "4.2"])
        self.assertIn("update is available", fp.check_out.text())
        fp.version.setCurrentIndex(1)
        img, got = self.core.session.source_path, []
        with mock.patch.object(fs, "fetch_firmware", side_effect=lambda e, c, progress: got.append(e.version) or
                               {"path": img, "checksum": "x", "size": 1}):
            self.win.download_latest()
            wait_tasks(self.win)
        self.assertEqual((got, self.errors), (["4.2"], []))


if __name__ == "__main__":
    unittest.main()
