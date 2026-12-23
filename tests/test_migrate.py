"""Tests für dmsena/migrate.py – Umzug von den früheren Namen."""
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dmsena import appcore, migrate  # noqa: E402


class FakeSettings(dict):
    allKeys = lambda self: list(self)
    value = dict.get
    setValue = dict.__setitem__
    sync = lambda self: None


class TestMigrate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = pathlib.Path(tmp.name)

    def old_cache(self, *parts, name="sdm-linux"):
        p = self.d.joinpath(name, *parts, "eigene")
        p.mkdir(parents=True)
        (p / "x.img").write_bytes(b"eigene Sounds")

    def test_cache_moves_once_and_old_path_still_works(self):
        new = str(self.d / "device-manager-for-sena")
        self.assertFalse(migrate.cache(new))                                  # nichts da
        self.old_cache()
        self.assertTrue(migrate.cache(new))
        self.assertEqual((self.d / "device-manager-for-sena/eigene/x.img").read_bytes(), b"eigene Sounds")
        if (self.d / "sdm-linux").is_symlink():
            self.assertEqual((self.d / "sdm-linux/eigene/x.img").read_bytes(), b"eigene Sounds")
        self.assertFalse(migrate.cache(new))

    def test_cache_from_second_name(self):
        """Erst SDM Linux → OpenSena (mit Verweis), dann OpenSena → heutiger Name."""
        self.old_cache(name="opensena")
        try:
            (self.d / "sdm-linux").symlink_to(self.d / "opensena", target_is_directory=True)
        except OSError:
            self.skipTest("keine Verweise möglich")
        self.assertTrue(migrate.cache(str(self.d / "device-manager-for-sena")))
        for name in ("device-manager-for-sena", "opensena", "sdm-linux"):
            self.assertEqual((self.d / name / "eigene/x.img").read_bytes(), b"eigene Sounds")
        self.assertFalse((self.d / "device-manager-for-sena").is_symlink())

    def test_cache_never_overwrites(self):
        self.old_cache()
        (self.d / "device-manager-for-sena").mkdir()
        self.assertFalse(migrate.cache(str(self.d / "device-manager-for-sena")))
        self.assertTrue((self.d / "sdm-linux/eigene/x.img").is_file())

    def test_windows_layout(self):
        self.old_cache("cache")
        self.assertTrue(migrate.cache(str(self.d / "device-manager-for-sena" / "cache")))
        self.assertTrue((self.d / "device-manager-for-sena/cache/eigene/x.img").is_file())

    def test_settings(self):
        new, old = FakeSettings(), FakeSettings(language="de")
        self.assertTrue(migrate.settings(new, old))
        self.assertEqual(new, {"language": "de"})
        new["language"] = "en"
        self.assertFalse(migrate.settings(new, old))
        self.assertEqual(new, {"language": "en"})

    @unittest.skipUnless(sys.platform.startswith("linux"), "nur Linux")
    def test_menu_entry_and_rule(self):
        apps = self.d / ".local/share/applications"
        apps.mkdir(parents=True)
        old = apps / "sdm-linux.desktop"
        old.write_text("[Desktop Entry]\nName=Etwas anderes\n")
        second = apps / "opensena.desktop"
        second.write_text("[Desktop Entry]\nName=OpenSena\nExec=x\n")
        with mock.patch.dict(os.environ, {"HOME": str(self.d)}):
            appcore.install_desktop_entry(python="/usr/bin/python3")
            self.assertTrue(old.exists())                                     # fremder Eintrag bleibt
            old.write_text("[Desktop Entry]\nName=SDM Linux\nExec=x\n")
            appcore.install_desktop_entry(python="/usr/bin/python3")
        self.assertFalse(old.exists())
        self.assertFalse(second.exists())
        self.assertTrue((apps / "device-manager-for-sena.desktop").exists())
        (self.d / "60-sdm-linux.rules").touch()
        with mock.patch.object(appcore, "UDEV_DIRS", (str(self.d),)):
            self.assertEqual(len(appcore.udev_installed()), 1)                # alte Regel gilt weiter


if __name__ == "__main__":
    unittest.main()
