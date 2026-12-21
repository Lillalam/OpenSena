"""Tests für sdm_linux/csrfs.py (CSR iFel-Dateisystem) mit synthetischen Daten."""

import os
import sys
import unittest

# Projektverzeichnis (Elternverzeichnis von tests/) in den Pfad aufnehmen,
# damit `from sdm_linux import ...` ohne installiertes Paket funktioniert.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from sdm_linux import csrfs  # noqa: E402


class TestPdp(unittest.TestCase):
    def test_swap_is_involution(self):
        for v in (0, 1, 0x1234, 0xFFFF, 0x00010000, 0xDEADBEEF, 0xFFFFFFFF):
            self.assertEqual(csrfs.pdp_swap(csrfs.pdp_swap(v)), v)

    def test_swap_known(self):
        self.assertEqual(csrfs.pdp_swap(0x11223344), 0x33441122)

    def test_pack_read_roundtrip(self):
        for v in (0, 0x2A, 0x12345678, 0xFFFFFFFF):
            packed = csrfs.pack_pdp_u32(v)
            self.assertEqual(len(packed), 4)
            self.assertEqual(csrfs.read_pdp_u32(packed, 0), v)

    def test_xor16_even_and_odd(self):
        self.assertEqual(csrfs.xor16(b""), 0)
        self.assertEqual(csrfs.xor16(b"\x34\x12\x34\x12"), 0)  # zwei gleiche Worte
        self.assertEqual(csrfs.xor16(b"\x01\x00"), 1)
        self.assertEqual(csrfs.xor16(b"\x00\x01"), 0x100)


class TestBuildParse(unittest.TestCase):
    def _sample_tree(self):
        return {
            "prompts": {
                "0.prm": b"\x11\x22\x33\x44",
                "1.prm": b"ABCDE",          # ungerade Länge -> Padding testen
            },
            "headers": {
                "0.idx": bytes(range(12)),
            },
            "ext_version": b"3.0.1",
        }

    def test_from_tree_build_parse(self):
        fs = csrfs.CsrFilesystem.from_tree(self._sample_tree())
        blob = fs.build()
        parsed = csrfs.CsrFilesystem.parse(blob)
        files = parsed.files()
        self.assertIn("/prompts/0.prm", files)
        self.assertIn("/prompts/1.prm", files)
        self.assertIn("/headers/0.idx", files)
        self.assertIn("/ext_version", files)
        self.assertEqual(parsed.read_file("/prompts/0.prm"), b"\x11\x22\x33\x44")
        self.assertEqual(parsed.read_file("/prompts/1.prm"), b"ABCDE")
        self.assertEqual(parsed.read_file("/headers/0.idx"), bytes(range(12)))
        self.assertEqual(parsed.read_file("/ext_version"), b"3.0.1")

    def test_xor_is_zero(self):
        fs = csrfs.CsrFilesystem.from_tree(self._sample_tree())
        blob = fs.build()
        # Body beginnt am iFel-Magic (bare: Offset 0).
        off = blob.find(csrfs.FS_MAGIC)
        self.assertEqual(csrfs.xor16(blob[off:]), 0)

    def test_build_is_idempotent(self):
        fs = csrfs.CsrFilesystem.from_tree(self._sample_tree())
        blob1 = fs.build()
        blob2 = csrfs.CsrFilesystem.parse(blob1).build()
        self.assertEqual(blob1, blob2)

    def test_names_utf16_and_flags(self):
        fs = csrfs.CsrFilesystem.from_tree({"Ümläut.prm": b"\x00\x00"})
        parsed = csrfs.CsrFilesystem.parse(fs.build())
        self.assertIn("/Ümläut.prm", parsed.files())
        # Wurzel ist Verzeichnis, Datei ist narrow (flags 0).
        root = parsed.entries[0]
        self.assertTrue(root.is_dir)
        self.assertEqual(parsed.files()["/Ümläut.prm"].flags, 0)

    def test_replace_file_roundtrip(self):
        fs = csrfs.CsrFilesystem.from_tree(self._sample_tree())
        blob = fs.build()
        parsed = csrfs.CsrFilesystem.parse(blob)
        parsed.replace_file("/prompts/0.prm", b"NEUER INHALT (laenger)")
        rebuilt = parsed.build()
        again = csrfs.CsrFilesystem.parse(rebuilt)
        self.assertEqual(again.read_file("/prompts/0.prm"), b"NEUER INHALT (laenger)")
        # andere Datei unverändert
        self.assertEqual(again.read_file("/prompts/1.prm"), b"ABCDE")
        # XOR weiterhin 0
        off = rebuilt.find(csrfs.FS_MAGIC)
        self.assertEqual(csrfs.xor16(rebuilt[off:]), 0)

    def test_list_files_sorted(self):
        fs = csrfs.CsrFilesystem.from_tree(self._sample_tree())
        parsed = csrfs.CsrFilesystem.parse(fs.build())
        listing = parsed.list_files()
        paths = [p for p, _s, _f in listing]
        self.assertEqual(paths, sorted(paths))


class TestSigned(unittest.TestCase):
    def _signed_blob(self):
        # Ein signiertes FS synthetisieren: from_tree(signed=True) füllt Signatur/
        # Digest beim build mit Nullen in korrekter Länge.
        fs = csrfs.CsrFilesystem.from_tree(
            {"prompts": {"0.prm": b"\xaa\xbb\xcc\xdd"}}, signed=True
        )
        return fs.build()

    def test_signed_header_present(self):
        blob = self._signed_blob()
        self.assertEqual(blob[:8], csrfs.AREA_ID)
        parsed = csrfs.CsrFilesystem.parse(blob)
        self.assertTrue(parsed.signed)
        self.assertEqual(len(parsed.signature), csrfs.SIGNATURE_SIZE)
        self.assertEqual(len(parsed.digest), csrfs.DIGEST_SIZE)
        self.assertEqual(parsed.read_file("/prompts/0.prm"), b"\xaa\xbb\xcc\xdd")

    def test_signed_roundtrip_byte_identical(self):
        blob = self._signed_blob()
        rebuilt = csrfs.CsrFilesystem.parse(blob).build()
        self.assertEqual(blob, rebuilt)

    def test_signature_and_digest_passed_through(self):
        # Signatur/Digest mit erkennbarem Muster setzen und prüfen, dass sie
        # beim Rebuild unverändert durchgereicht werden.
        fs = csrfs.CsrFilesystem.from_tree({"a.prm": b"\x00\x00"}, signed=True)
        base = fs.build()
        parsed = csrfs.CsrFilesystem.parse(base)
        parsed.signature = bytes((i * 7) & 0xFF for i in range(csrfs.SIGNATURE_SIZE))
        parsed.digest = b"\xde\xad\xbe\xef"
        rebuilt = parsed.build()
        again = csrfs.CsrFilesystem.parse(rebuilt)
        self.assertEqual(again.signature, parsed.signature)
        self.assertEqual(again.digest, b"\xde\xad\xbe\xef")
        self.assertFalse(parsed.signature_is_recomputed())


class TestErrors(unittest.TestCase):
    def test_missing_magic(self):
        with self.assertRaises(csrfs.CsrFsError):
            csrfs.CsrFilesystem.parse(b"not a filesystem at all")

    def test_read_missing_file(self):
        fs = csrfs.CsrFilesystem.from_tree({"x.prm": b"\x00\x00"})
        parsed = csrfs.CsrFilesystem.parse(fs.build())
        with self.assertRaises(KeyError):
            parsed.read_file("/does/not/exist")


if __name__ == "__main__":
    unittest.main()
