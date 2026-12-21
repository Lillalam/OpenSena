"""Tests für sdm_linux.dfufile (nur synthetische Dateien, kein Gerät, keine Downloads)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import random
import struct
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from sdm_linux import dfufile as D  # noqa: E402


def _rand(n: int, seed: int) -> bytes:
    return random.Random(seed).randbytes(n)


def _fix_suffix_crc(data: bytes) -> bytes:
    """dwCRC einer (absichtlich manipulierten) Datei neu setzen."""
    body = data[:-4]
    return body + struct.pack("<I", D.crc32_dfu(body))


def _fix_inner_crc(data: bytes) -> bytes:
    """Inneren CRC und danach dwCRC neu setzen."""
    content = data[:-16]
    body = content[:-4]
    content = body + struct.pack("<I", D.crc32_dfu(body))
    return _fix_suffix_crc(content + data[-16:])


SECTIONS = [
    b"CSRbcfw1" + bytes(10) + b"\x01\x00" + _rand(300, 1),
    _rand(1000, 2),
    b"",
    _rand(77, 3),
    b"\x00" * 33,
]


def sample(**kw) -> bytes:
    args = dict(sections=SECTIONS, comment="Sena 30K Testkommentar", id_vendor=0x092B,
                id_product=0x3111, bcd_device=0x0102, header_extra=_rand(200, 9))
    args.update(kw)
    return D.build_csr_dfu(**args)


class CrcTests(unittest.TestCase):
    def test_check_value(self):
        # CRC-32/JAMCRC ("123456789") = Standard-CRC-32 ohne Final-XOR
        self.assertEqual(D.crc32_dfu(b"123456789"), 0xCBF43926 ^ 0xFFFFFFFF)

    def test_zlib_matches_table_implementation(self):
        for n in (0, 1, 7, 1023, 4097):
            data = _rand(n, n)
            self.assertEqual(D.crc32_dfu(data), D.crc32_dfu_reference(data))

    def test_incremental(self):
        a, b = _rand(500, 5), _rand(321, 6)
        self.assertEqual(D.crc32_dfu(b, D.crc32_dfu(a)), D.crc32_dfu(a + b))
        self.assertEqual(D.crc32_dfu_reference(b, D.crc32_dfu_reference(a)), D.crc32_dfu(a + b))

    def test_residue_zero(self):
        # Eigenschaft, die BlueZ dfutool nutzt: CRC über Daten + angehängten CRC (LE) = 0
        data = _rand(999, 7)
        self.assertEqual(D.crc32_dfu(data + struct.pack("<I", D.crc32_dfu(data))), 0)


class SuffixTests(unittest.TestCase):
    def test_roundtrip(self):
        s = D.DfuSuffix(0x0102, 0x3111, 0x092B, 0x0100, b"UFD", 16, 0xDEADBEEF)
        raw = s.to_bytes()
        self.assertEqual(len(raw), 16)
        self.assertEqual(raw[8:11], b"UFD")
        self.assertEqual(raw[:8], bytes.fromhex("0201 1131 2b09 0001".replace(" ", "")))
        self.assertEqual(D.DfuSuffix.from_bytes(raw), s)

    def test_finalize_crc_covers_suffix_body(self):
        data = D.build_plain_dfu(b"payload", id_vendor=1, id_product=2, bcd_device=3)
        self.assertEqual(struct.unpack("<I", data[-4:])[0], D.crc32_dfu(data[:-4]))


class DllCheckTests(unittest.TestCase):
    def test_valid_csr_file_state_2(self):
        v = D.dll_check(sample())
        self.assertTrue(v.is_valid)
        self.assertEqual(v.state, 2)
        self.assertTrue(v.csr_valid)

    def test_too_short(self):
        for n in (0, 1, 15, 16):
            v = D.dll_check(bytes(n))
            self.assertFalse(v.is_valid)
            self.assertEqual(v.code, D.RC_FILE_TOO_SHORT)

    def test_bad_signature(self):
        d = bytearray(sample())
        d[-8:-5] = b"DFU"            # falsche Reihenfolge
        v = D.dll_check(_fix_suffix_crc(bytes(d)))
        self.assertEqual(v.code, D.RC_FILE_INVALID)

    def test_bad_bcd_dfu(self):
        d = bytearray(sample())
        d[-10:-8] = struct.pack("<H", 0x011A)   # DFU 1.1a wird von der DLL abgelehnt
        self.assertEqual(D.dll_check(_fix_suffix_crc(bytes(d))).code, D.RC_FILE_INVALID)

    def test_blength_too_small_or_too_big(self):
        for bl in (0, 15):
            d = bytearray(sample())
            d[-5] = bl
            self.assertEqual(D.dll_check(_fix_suffix_crc(bytes(d))).code, D.RC_FILE_INVALID)
        small = D.build_plain_dfu(b"x" * 10)        # 26 Bytes
        d = bytearray(small)
        d[-5] = 27                                   # bLength > Dateigröße
        self.assertEqual(D.dll_check(_fix_suffix_crc(bytes(d))).code, D.RC_FILE_INVALID)
        d[-5] = 26                                   # genau Dateigröße: erlaubt
        self.assertTrue(D.dll_check(_fix_suffix_crc(bytes(d))).is_valid)

    def test_crc_mismatch(self):
        d = bytearray(sample())
        d[-1] ^= 0x01
        self.assertEqual(D.dll_check(bytes(d)).code, D.RC_FILE_CORRUPT)

    def test_every_bitflip_is_detected(self):
        data = sample(sections=[b"a" * 5, b"b", b"", b"", b""], header_length=0x68, comment=None)
        for pos in range(0, len(data), 7):
            d = bytearray(data)
            d[pos] ^= 0x40
            self.assertFalse(D.dll_check(bytes(d)).is_valid, pos)

    def test_plain_dfu_without_csr_header_is_accepted_state_1(self):
        v = D.dll_check(D.build_plain_dfu(b"irgendwas" * 10))
        self.assertTrue(v.is_valid)
        self.assertEqual(v.state, 1)
        self.assertFalse(v.csr_valid)

    def test_inner_crc_wrong_still_valid_for_dll(self):
        d = bytearray(sample())
        d[-17] ^= 0xFF                      # letztes Byte des inneren CRC
        v = D.dll_check(_fix_suffix_crc(bytes(d)))
        self.assertTrue(v.is_valid)          # IsDFUFileValid ignoriert den CSR-Teil
        self.assertEqual(v.state, 1)

    def test_csr_field_checks(self):
        base = sample()
        cases = {
            "magic": (0, b"CSR-dfu3"),
            "version0": (8, b"\x00\x00"),
            "hdrlen<16": (14, struct.pack("<H", 15)),
        }
        for name, (off, patch) in cases.items():
            d = bytearray(base)
            d[off:off + len(patch)] = patch
            v = D.dll_check(_fix_inner_crc(bytes(d)))
            self.assertTrue(v.is_valid, name)
            self.assertFalse(v.csr_valid, name)
        # CSR-dfu1 und Version 1 sind erlaubt
        d = bytearray(base)
        d[0:8] = b"CSR-dfu1"
        d[8:10] = b"\x01\x00"
        self.assertTrue(D.dll_check(_fix_inner_crc(bytes(d))).csr_valid)

    def test_header_length_longer_than_file(self):
        d = bytearray(sample(sections=[b"", b"", b"", b"", b""], header_length=0x68, comment=None))
        d[14:16] = struct.pack("<H", 0x3C8)   # DLL will 0x3c8 Bytes lesen, Datei ist kürzer
        v = D.dll_check(_fix_inner_crc(bytes(d)))
        self.assertTrue(v.is_valid)
        self.assertFalse(v.csr_valid)


class ParseTests(unittest.TestCase):
    def test_layout(self):
        data = sample()
        f = D.DfuFile(data)
        h = f.header
        self.assertEqual(h.magic, b"CSR-dfu2")
        self.assertEqual(h.version, 2)
        self.assertEqual(h.header_length, 0x3C8)
        self.assertEqual(h.section_lengths, [len(s) for s in SECTIONS])
        self.assertEqual([s.data for s in f.sections], SECTIONS)
        off = 0x3C8
        for sec, blob in zip(f.sections, SECTIONS):
            self.assertEqual(sec.offset, off)
            off += len(blob)
        self.assertEqual(f.comment_offset, off)
        self.assertEqual(f.unicode_comment, "Sena 30K Testkommentar".encode("utf-16-le"))
        self.assertEqual(f.dll_comment(), "Sena 30K Testkommentar")
        self.assertEqual(f.trailer, b"")
        self.assertEqual(h.total_length, len(f.content))
        self.assertEqual(f.suffix.id_vendor, 0x092B)
        self.assertEqual(f.suffix.id_product, 0x3111)
        self.assertIn("CSRbcfw1", f.sections[0].kind)
        self.assertEqual(f.sections[2].kind, "leer")
        self.assertEqual(f.sections[4].kind, "konstant 0x00")

    def test_v1_header_ascii_comment(self):
        data = sample(header_length=0x64, comment=None, ascii_comment=b"Alte Firmware".ljust(64, b" "),
                      magic=b"CSR-dfu1", version=1, header_extra=b"")
        f = D.DfuFile(data)
        self.assertIsNone(f.header.unicode_comment_length)
        self.assertEqual(f.dll_comment(), "Alte Firmware")
        self.assertEqual(f.verdict.state, 2)

    def test_header_longer_than_dll_read_limit(self):
        data = sample(header_length=0x400)
        f = D.DfuFile(data)
        self.assertEqual(f.verdict.state, 2)
        self.assertEqual(f.sections[0].offset, 0x400)
        self.assertEqual([s.data for s in f.sections], SECTIONS)
        self.assertTrue(any(x.code == "header-lang" for x in f.findings()))

    def test_trailer_detected_and_preserved(self):
        data = sample(trailer=b"SIGNATUR?" * 3)
        f = D.DfuFile(data)
        self.assertEqual(f.trailer, b"SIGNATUR?" * 3)
        self.assertTrue(any(x.code == "unbekannter-rest" for x in f.findings()))
        self.assertEqual(f.rebuild(), data)
        new = D.DfuFile(f.rebuild(sections={1: b"neu"}))
        self.assertEqual(new.trailer, b"SIGNATUR?" * 3)

    def test_sections_exceed_file(self):
        d = bytearray(sample())
        struct.pack_into("<I", d, 0x50 + 4, 10_000_000)
        f = D.DfuFile(_fix_inner_crc(bytes(d)))
        self.assertTrue(f.verdict.csr_valid)          # die DLL merkt davon nichts
        self.assertTrue(any(x.code == "sektionen-zu-lang" and x.level == "fehler" for x in f.findings()))
        self.assertTrue(f.sections[1].truncated)

    def test_garbage_never_raises(self):
        for n in range(0, 300, 13):
            f = D.DfuFile(_rand(n, n))
            f.findings()
            f.to_dict()


class RebuildTests(unittest.TestCase):
    def test_identity(self):
        data = sample()
        self.assertEqual(D.DfuFile(data).rebuild(), data)

    def test_identity_plain(self):
        data = D.build_plain_dfu(_rand(500, 11), id_vendor=0x0A12, id_product=0xFFFF)
        self.assertEqual(D.DfuFile(data).rebuild(), data)

    def test_replace_section(self):
        data = sample()
        orig = D.DfuFile(data)
        new_blob = _rand(4321, 12)
        out = D.DfuFile(orig.rebuild(sections={1: new_blob}))
        self.assertEqual(out.verdict.state, 2)
        self.assertEqual(out.sections[1].data, new_blob)
        for i in (0, 2, 3, 4):
            self.assertEqual(out.sections[i].data, orig.sections[i].data)
        self.assertEqual(out.header.section_lengths[1], 4321)
        self.assertEqual(out.header.total_length - orig.header.total_length, 4321 - 1000)
        # unbekannter Headerbereich (0x68..) unverändert
        self.assertEqual(out.header.raw[0x68:], orig.header.raw[0x68:])
        self.assertEqual(out.dll_comment(), orig.dll_comment())
        self.assertEqual(out.suffix.to_bytes()[:12], orig.suffix.to_bytes()[:12])

    def test_total_length_modes(self):
        orig = D.DfuFile(sample())
        # Gesamtlänge absichtlich "seltsam" (z. B. ohne CRC gezählt): delta muss den Abstand halten
        d = bytearray(orig.data)
        struct.pack_into("<I", d, 0x0A, len(orig.content) - 4)
        odd = D.DfuFile(_fix_inner_crc(bytes(d)))
        out = D.DfuFile(odd.rebuild(sections={0: b"kurz"}))
        self.assertEqual(out.header.total_length, len(out.content) - 4)
        out = D.DfuFile(odd.rebuild(sections={0: b"kurz"}, total_length_mode="content"))
        self.assertEqual(out.header.total_length, len(out.content))
        out = D.DfuFile(odd.rebuild(sections={0: b"kurz"}, total_length_mode="keep"))
        self.assertEqual(out.header.total_length, len(orig.content) - 4)

    def test_set_comment_like_dll_on_v1_header(self):
        data = sample(header_length=0x64, comment=None, magic=b"CSR-dfu1", version=1, header_extra=b"",
                      ascii_comment=b"x" * 64)
        orig = D.DfuFile(data)
        text = "Grüße ✓ " + "A" * 70
        out = D.DfuFile(orig.rebuild(comment_text=text))
        h = out.header
        self.assertEqual(out.verdict.state, 2)
        self.assertEqual(h.version, 2)
        self.assertEqual(h.header_length, 0x3C8)
        self.assertEqual(h.raw[0x68:], bytes(0x3C8 - 0x68))     # mit Nullen erweitert
        self.assertEqual(h.unicode_comment_length, len(text) * 2)
        self.assertEqual(out.dll_comment(), text.rstrip())
        expected_ascii = "Gr  e   " + "A" * 56                   # ü, ß, ✓ -> je ein Leerzeichen; 64 Zeichen
        self.assertEqual(h.ascii_comment.decode("ascii"), expected_ascii)
        self.assertEqual(h.total_length - orig.header.total_length, len(out.content) - len(orig.content))
        self.assertEqual([s.data for s in out.sections], [s.data for s in orig.sections])

    def test_dll_ascii_comment(self):
        self.assertEqual(D.dll_ascii_comment(""), b" " * 64)
        self.assertEqual(D.dll_ascii_comment("a\tb\x7f"), b"a b ".ljust(64, b" "))
        self.assertEqual(len(D.dll_ascii_comment("z" * 100)), 64)

    def test_plain_payload_replace(self):
        orig = D.DfuFile(D.build_plain_dfu(b"alt", id_vendor=0x092B, id_product=0xFFFF))
        out = D.DfuFile(orig.rebuild(payload=b"neuer Inhalt"))
        self.assertTrue(out.verdict.is_valid)
        self.assertEqual(out.content, b"neuer Inhalt")
        self.assertEqual(out.suffix.id_vendor, 0x092B)
        with self.assertRaises(ValueError):
            orig.rebuild(sections={0: b"x"})
        with self.assertRaises(ValueError):
            D.DfuFile(sample()).rebuild(payload=b"x")

    def test_suffix_override(self):
        orig = D.DfuFile(sample())
        sfx = D.DfuSuffix(bcd_device=0x0200, id_product=0x1234, id_vendor=0x0A12)
        out = D.DfuFile(orig.rebuild(suffix=sfx))
        self.assertEqual((out.suffix.id_vendor, out.suffix.id_product, out.suffix.bcd_device),
                         (0x0A12, 0x1234, 0x0200))
        self.assertEqual(out.content, orig.content)     # Suffix geht nicht in den inneren CRC ein
        self.assertTrue(out.verdict.csr_valid)


class ExtractRebuildDirTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_extract_and_rebuild_identical(self):
        data = sample(trailer=b"\xAA" * 9)
        f = D.DfuFile(data, name="x.dfu")
        m = D.extract(f, self.dir / "ex")
        self.assertTrue(m["csr"])
        for i, blob in enumerate(SECTIONS):
            self.assertEqual((self.dir / "ex" / f"section{i}.bin").read_bytes(), blob)
        self.assertEqual((self.dir / "ex" / "header.bin").read_bytes(), f.header.raw)
        self.assertEqual(D.rebuild_from_dir(self.dir / "ex"), data)

    def test_rebuild_dir_with_edited_section(self):
        data = sample()
        D.extract(D.DfuFile(data), self.dir / "ex")
        (self.dir / "ex" / "section3.bin").write_bytes(b"geaendert" * 50)
        out = D.DfuFile(D.rebuild_from_dir(self.dir / "ex"))
        self.assertEqual(out.verdict.state, 2)
        self.assertEqual(out.sections[3].data, b"geaendert" * 50)
        self.assertEqual(out.header.total_length, len(out.content))

    def test_plain_extract_rebuild(self):
        data = D.build_plain_dfu(_rand(100, 4))
        D.extract(D.DfuFile(data), self.dir / "ex")
        self.assertEqual(D.rebuild_from_dir(self.dir / "ex"), data)


def _run_cli(*argv) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = D.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.src = self.dir / "fw.dfu"
        self.src.write_bytes(sample())

    def tearDown(self):
        self.tmp.cleanup()

    def test_info_text_and_json(self):
        rc, out, _ = _run_cli("info", str(self.src))
        self.assertEqual(rc, 0)
        self.assertIn("IsDFUFileValid(): JA", out)
        self.assertIn("CSR-dfu2", out)
        rc, out, _ = _run_cli("info", "--json", "--expect-vid", "0x092b", "--expect-pid", "0x3111",
                              str(self.src))
        self.assertEqual(rc, 0)
        j = json.loads(out)
        self.assertEqual(j["dll"]["state"], 2)
        self.assertEqual(len(j["sections"]), 5)
        self.assertFalse([x for x in j["findings"] if x["code"] in ("suffix-vid", "suffix-pid")])

    def test_info_invalid_exit_code(self):
        bad = self.dir / "bad.dfu"
        d = bytearray(self.src.read_bytes())
        d[100] ^= 1
        bad.write_bytes(bytes(d))
        rc, out, _ = _run_cli("info", str(bad))
        self.assertEqual(rc, 2)
        self.assertIn("NEIN", out)

    def test_extract_rebuild_cli(self):
        ex = self.dir / "ex"
        rc, _, _ = _run_cli("extract", str(self.src), "-o", str(ex))
        self.assertEqual(rc, 0)
        same = self.dir / "same.dfu"
        rc, _, err = _run_cli("rebuild", str(ex), "-o", str(same))
        self.assertEqual(rc, 0, err)
        self.assertEqual(same.read_bytes(), self.src.read_bytes())
        # Sektion ersetzen + Kommentar setzen + Suffix-IDs ändern
        newsec = self.dir / "s2.bin"
        newsec.write_bytes(b"\x01\x02" * 1234)
        mod = self.dir / "mod.dfu"
        rc, out, err = _run_cli("rebuild", str(self.src), "-o", str(mod), "--section", f"2={newsec}",
                                "--comment", "Eigene Ansagen", "--pid", "0xffff")
        self.assertEqual(rc, 0, err)
        self.assertIn("Signatur", out)
        f = D.DfuFile.load(mod)
        self.assertEqual(f.verdict.state, 2)
        self.assertEqual(f.sections[2].data, b"\x01\x02" * 1234)
        self.assertEqual(f.dll_comment(), "Eigene Ansagen")
        self.assertEqual(f.suffix.id_product, 0xFFFF)
        # vorhandene Ausgabe wird nicht ohne --force überschrieben
        rc, _, err = _run_cli("rebuild", str(self.src), "-o", str(mod))
        self.assertEqual(rc, 1)
        self.assertIn("existiert", err)

    def test_rebuild_refuses_invalid_source(self):
        bad = self.dir / "bad.dfu"
        bad.write_bytes(b"\x00" * 64)
        rc, _, err = _run_cli("rebuild", str(bad), "-o", str(self.dir / "o.dfu"))
        self.assertEqual(rc, 1)
        self.assertIn("ungültig", err)

    def test_module_entry_point(self):
        import subprocess
        # ohne -I, damit das Projektverzeichnis (cwd) im Suchpfad liegt
        r = subprocess.run([sys.executable, "-m", "sdm_linux.dfufile", "info", str(self.src)],
                           cwd=PROJECT_DIR, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CSR-Header", r.stdout)


class SenaContainerTests(unittest.TestCase):
    @staticmethod
    def make_container(modules: list[tuple[str, bytes]]) -> bytes:
        n = len(modules)
        head = b"30K-TEST".ljust(24, b"\0") + D.SENA_CONTAINER_MAGIC + struct.pack("<II", 0x1234, n)
        data_start = 36 + n * (32 + 312)
        shorts, longs, blobs, off = b"", b"", b"", data_start
        for name, blob in modules:
            rec = bytearray(312)
            struct.pack_into("<II", rec, 8, off, len(blob))
            rec[168:168 + len(name)] = name.encode()
            rec[296:312] = hashlib.md5(blob).digest()
            shorts += bytes(32)
            longs += bytes(rec)
            blobs += blob
            off += len(blob)
        return head + shorts + longs + blobs

    def test_detect_list_extract(self):
        dfu = sample()
        cont = self.make_container([("main.dfu", dfu), ("vp.bin", b"\x00\x01" * 100)])
        f = D.DfuFile(cont, name="c.img")
        self.assertIsNotNone(f.container)
        self.assertFalse(f.verdict.is_valid)
        names = [r.name for r in f.container.records]
        self.assertEqual(names, ["main.dfu", "vp.bin"])
        self.assertEqual(f.container.module(cont, f.container.records[0]), dfu)
        j = f.to_dict()
        self.assertTrue(j["sena_container"]["records"][0]["is_dfu"])
        with tempfile.TemporaryDirectory() as t:
            m = D.extract(f, t)
            self.assertTrue(m["container_only"])
            self.assertEqual((Path(t) / m["sena_container"]["modules"][0]["file"]).read_bytes(), dfu)
            self.assertTrue(m["sena_container"]["modules"][0]["md5_ok"])
            with self.assertRaises(ValueError):
                D.rebuild_from_dir(t)

    def test_plain_dfu_is_not_container(self):
        self.assertIsNone(D.DfuFile(sample()).container)


if __name__ == "__main__":
    unittest.main()
