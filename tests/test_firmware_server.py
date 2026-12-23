"""Tests für opensena/firmware_server.py – Index-Parser und Versionsvergleich.

Offline: nutzt nachgebaute Index-Texte. Kein Netz, kein Download.
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from opensena import firmware_server as fs

SAMPLE = """SENA
33iV2:v4.1:33i-v4.1-build0.img
QCC5S:v2.3:5S-v2.3.3-build0.img
QCC5S:3
30K:v3.5:English:30K_v3.5-build0.img
30K:v3.5:German:30K_v3.5-build0.img
30KV2:v4.5:English:30K-v4.5.2-build0.img
30KV2:v4.5:German:30K-v4.5.2-build0.img
30KV2:2
OTAMODEL:v1.0:OTA:x.img
OTAMODEL:v1.0:English:never.img
"""


class TestParser(unittest.TestCase):
    def test_sample_30k(self):
        e = fs.select_entry(fs.parse_manifest(SAMPLE, model="30K"))
        self.assertEqual((e.major, e.minor, e.patch), (3, 5, 0))
        self.assertEqual(e.version, "3.5")
        self.assertEqual(e.filename, "30K_v3.5-build0.img")
        self.assertEqual(e.url, fs.BASE_URLS[0] + "30K_v3.5-build0.img")

    def test_patch_line_applies_to_block(self):
        e = fs.select_entry(fs.parse_manifest(SAMPLE, model="30KV2"))
        self.assertEqual((e.major, e.minor, e.patch), (4, 5, 2))
        self.assertEqual(e.version, "4.5.2")

    def test_no_language_form(self):
        e = fs.select_entry(fs.parse_manifest(SAMPLE, model="QCC5S"))
        self.assertIsNone(e.language)
        self.assertEqual(e.version, "2.3.3")

    def test_language_selection(self):
        entries = fs.parse_manifest(SAMPLE, model="30K")
        self.assertEqual(fs.select_entry(entries, language="German").language, "German")
        # unbekannte Sprache -> erste
        self.assertEqual(fs.select_entry(entries, language="Klingon").language, "English")

    def test_ota_stops_block(self):
        self.assertEqual(fs.parse_manifest(SAMPLE, model="OTAMODEL"), [])

    def test_header_skipped(self):
        models = {e.model for e in fs.parse_manifest(SAMPLE)}
        self.assertNotIn("SENA", models)

    def test_model_key(self):
        self.assertEqual(fs.model_key_for_pid(0x3110), "30K")
        self.assertEqual(fs.model_key_for_pid(0x3211), "30KV2")
        self.assertEqual(fs.model_key_for_pid(0x3211, v2_flag=False), "30K")
        with self.assertRaises(fs.ServerError):
            fs.model_key_for_pid(0x1234)


class TestLongIndex(unittest.TestCase):
    """Nachgebauter Index mit vielen Modellen, allen Sprachen, BOM-freiem Text und CRLF."""

    @classmethod
    def setUpClass(cls):
        def block(model, ver, file, patch=None):
            rows = [f"{model}:{ver}:{lang}:{file}" for lang in fs.LANGUAGES]
            return rows + ([f"{model}:{patch}"] if patch is not None else [])
        rows = ["SENA"]
        for i in range(20):
            rows += block(f"DEMO{i}", f"v1.{i}", f"demo{i}-v1.{i}.img", i % 3)
        rows += block("30K", "v3.5", "30K_v3.5-build0.img")
        rows += block("30KDEMO", "v9.9", "falsch.img", 9)
        rows += block("30KV2", "v4.5", "30K-v4.5.2-build0.img", 2)
        cls.text = "\r\n".join(rows) + "\r\n"

    def test_30k_is_v3_5(self):
        entries = fs.parse_manifest(self.text, model="30K")
        self.assertEqual(len(entries), 11)                 # 11 Sprachen
        e = fs.select_entry(entries)
        self.assertEqual(e.version, "3.5")
        self.assertEqual(e.filename, "30K_v3.5-build0.img")

    def test_30kv2_is_v4_5_2(self):
        e = fs.select_entry(fs.parse_manifest(self.text, model="30KV2"))
        self.assertEqual(e.version, "4.5.2")
        self.assertEqual(e.filename, "30K-v4.5.2-build0.img")


class TestVersionCompare(unittest.TestCase):
    def srv(self, major, minor, patch=0):
        return fs.FirmwareEntry(model="30K", version="", url="", major=major,
                                minor=minor, patch=patch)

    def test_older_device(self):
        self.assertTrue(fs.is_update_available(3, 4, self.srv(3, 5)))
        self.assertTrue(fs.is_update_available(2, 9, self.srv(3, 0)))

    def test_same_version(self):
        self.assertFalse(fs.is_update_available(3, 5, self.srv(3, 5)))

    def test_newer_device(self):
        self.assertFalse(fs.is_update_available(3, 6, self.srv(3, 5)))

    def test_patch(self):
        self.assertTrue(fs.is_update_available(4, 5, self.srv(4, 5, 2), dev_patch=1))
        self.assertFalse(fs.is_update_available(4, 5, self.srv(4, 5, 2), dev_patch=2))

    def test_rc(self):
        self.assertTrue(fs.is_update_available(3, 5, self.srv(3, 5), dev_rc=True))
        self.assertFalse(fs.is_update_available(3, 6, self.srv(3, 5), dev_rc=True))


class TestRevisions(unittest.TestCase):
    def test_newest_first_then_older(self):
        idx = {"Firmware": "SENA\n30KV2:2\n30KV2:v4.5:English:30K-v4.5.2-build0.img\n30KV2:v4.5:German:30K-v4.5.2-build0.img\n",
               "Revisions": "SENA\n30KV2:v4.2:English:30K-v4.2-build2.img\n30KV2:v4.0:English:30K-v4.0.4-build2.img\n"
                            "30K:v3.4:English:30K_v3.4-build0.img\n"}
        with mock.patch.object(fs, "fetch_text", side_effect=lambda n, timeout=0: (idx[n], "https://x/y/" + n)):
            out = fs.revisions_for_model("30KV2")
            self.assertEqual([(e.version, e.filename) for e in out],
                             [("4.5.2", "30K-v4.5.2-build0.img"), ("4.2", "30K-v4.2-build2.img"),
                              ("4.0.4", "30K-v4.0.4-build2.img")])
            self.assertEqual(out[1].url, "https://x/y/30K-v4.2-build2.img")
            self.assertRaises(fs.ServerError, fs.revisions_for_model, "XYZ")


if __name__ == "__main__":
    unittest.main()
