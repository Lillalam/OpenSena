"""Tests für die Audio-Verbesserungen 0.2: Umrechnung, WAV-Varianten, Trellis-Kodierer, Ordner-Import.

Alles synthetisch; kein Gerät, kein Flashen, kein ffmpeg nötig (wird abgeschaltet).
"""
import io
import math
import os
import pathlib
import struct
import sys
import tempfile
import unittest
from array import array
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sdm_linux import hid30k, promptedit, prompts, vp  # noqa: E402


def tone(freq, seconds, amp=8000, rate=8000):
    return [int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(int(seconds * rate))]


def level_db(x, ref_amp):
    x = x[len(x) // 10:-len(x) // 10]
    r = math.sqrt(sum(v * v for v in x) / len(x)) or 1e-9
    return 20 * math.log10(r * math.sqrt(2) / ref_amp)


def snr(ref, x):
    n = min(len(ref), len(x))
    err = sum((ref[i] - x[i]) ** 2 for i in range(n))
    return 10 * math.log10(sum(v * v for v in ref[:n]) / max(err, 1))


def wav_bytes(payload: bytes, *, tag, channels, rate, bits, extensible=False) -> bytes:
    width = (bits + 7) // 8
    align = width * channels
    if extensible:
        fmt = struct.pack("<HHIIHHHHI", 0xFFFE, channels, rate, rate * align, align, bits, 22, bits, 0)
        fmt += struct.pack("<H", tag) + b"\x00\x00\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71"
    else:
        fmt = struct.pack("<HHIIHH", tag, channels, rate, rate * align, align, bits)
    chunks = b"fmt " + struct.pack("<I", len(fmt)) + fmt
    chunks += b"LIST" + struct.pack("<I", 5) + b"INFO!" + b"\0"          # ungerader Abschnitt mit Füllbyte
    chunks += b"data" + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks


class TestResample(unittest.TestCase):
    def test_no_aliasing_and_flat_passband(self):
        for src in (48000, 44100, 22050):
            self.assertAlmostEqual(level_db(vp.resample(tone(1000, 0.5, rate=src), src, 8000), 8000), 0, delta=0.3)
            self.assertAlmostEqual(level_db(vp.resample(tone(3000, 0.5, rate=src), src, 8000), 8000), 0, delta=0.5)
            # 5 kHz läge über der Nyquist-Grenze von 8 kHz und würde als 3-kHz-Ton zurückspiegeln
            self.assertLess(level_db(vp.resample(tone(5000, 0.5, rate=src), src, 8000), 8000), -60)

    def test_length_timing_and_upsampling(self):
        self.assertEqual(len(vp.resample(tone(1000, 1.0, rate=44100), 44100, 8000)), 8000)
        imp = [0] * 4800
        imp[2400] = 30000
        out = vp.resample(imp, 48000, 8000)
        self.assertEqual(out.index(max(out)), 400)                     # keine Zeitverschiebung
        up = vp.resample(tone(500, 0.5, rate=4000), 4000, 8000)
        self.assertEqual(len(up), 4000)
        self.assertAlmostEqual(level_db(up, 8000), 0, delta=0.5)
        self.assertEqual(vp.resample([], 44100, 8000), [])
        self.assertIs(vp._resample_linear, vp.resample)


class TestReadWav(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.sig = tone(700, 0.25, amp=12000, rate=16000)

    def tearDown(self):
        self.td.cleanup()

    def write(self, name, data):
        path = os.path.join(self.td.name, name)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def check(self, path, *, channels=1, tol=2):
        samples, rate, ch = vp.read_wav(path)
        self.assertEqual((rate, ch), (16000, channels))
        mono = samples[::channels]
        self.assertEqual(len(mono), len(self.sig))
        self.assertLessEqual(max(abs(a - b) for a, b in zip(mono, self.sig)), tol)

    def test_formats(self):
        s16 = array("h", self.sig).tobytes()
        self.check(self.write("a16.wav", wav_bytes(s16, tag=1, channels=1, rate=16000, bits=16)), tol=0)
        s24 = b"".join(struct.pack("<i", v << 8)[:3] for v in self.sig)
        self.check(self.write("a24.wav", wav_bytes(s24, tag=1, channels=1, rate=16000, bits=24)), tol=0)
        self.check(self.write("x24.wav", wav_bytes(s24, tag=1, channels=1, rate=16000, bits=24,
                                                   extensible=True)), tol=0)
        s32 = b"".join(struct.pack("<i", v << 16) for v in self.sig)
        self.check(self.write("a32.wav", wav_bytes(s32, tag=1, channels=1, rate=16000, bits=32)), tol=0)
        f32 = array("f", [v / 32767 for v in self.sig]).tobytes()
        self.check(self.write("f32.wav", wav_bytes(f32, tag=3, channels=1, rate=16000, bits=32)), tol=1)
        f64 = array("d", [v / 32767 for v in self.sig]).tobytes()
        self.check(self.write("f64.wav", wav_bytes(f64, tag=3, channels=1, rate=16000, bits=64)), tol=1)
        u8 = bytes((v >> 8) + 128 for v in self.sig)
        self.check(self.write("u8.wav", wav_bytes(u8, tag=1, channels=1, rate=16000, bits=8)), tol=256)
        st = array("h", [x for v in self.sig for x in (v, -v)]).tobytes()
        self.check(self.write("st.wav", wav_bytes(st, tag=1, channels=2, rate=16000, bits=16)), channels=2, tol=0)

    def test_errors(self):
        with self.assertRaises(vp.VpError):
            vp.read_wav(self.write("x.wav", b"ID3\x03" + b"\0" * 40))
        with self.assertRaises(vp.VpError):
            vp.read_wav(self.write("y.wav", wav_bytes(b"\0" * 8, tag=0x55, channels=1, rate=8000, bits=16)))
        no_data = wav_bytes(b"", tag=1, channels=1, rate=8000, bits=16).replace(b"data", b"junk")
        with self.assertRaises(vp.VpError):
            vp.read_wav(self.write("z.wav", no_data))

    def test_load_audio_without_ffmpeg(self):
        s24 = b"".join(struct.pack("<i", v << 8)[:3] for v in tone(700, 0.5, amp=9000, rate=48000))
        path = self.write("rec.wav", wav_bytes(s24, tag=1, channels=1, rate=48000, bits=24))
        mp3 = self.write("song.mp3", b"ID3\x03" + b"\0" * 100)
        with mock.patch.object(vp, "find_ffmpeg", return_value=None):
            out = vp.load_audio(path)
            self.assertEqual(len(out), 4000)
            self.assertAlmostEqual(level_db(out, 9000), 0, delta=0.3)
            with mock.patch.object(vp.sys, "platform", "linux"), self.assertRaises(vp.VpError) as cm:
                vp.load_audio(mp3)
        self.assertIn("WAV", str(cm.exception))

    def test_afconvert_on_mac(self):
        mp3 = self.write("song.mp3", b"ID3\x03" + b"\0" * 100)

        def fake_run(cmd, **kw):
            with open(cmd[-1], "wb") as fh:               # afconvert schreibt 8-kHz-WAV
                fh.write(wav_bytes(array("h", tone(400, 0.2)).tobytes(), tag=1, channels=1, rate=8000, bits=16))
            return mock.Mock(returncode=0)
        with mock.patch.object(vp, "find_ffmpeg", return_value=None), \
                mock.patch.object(vp.sys, "platform", "darwin"), \
                mock.patch.object(vp.os.path, "exists", return_value=True), \
                mock.patch.object(vp.subprocess, "run", side_effect=fake_run) as run:
            out = vp.load_audio(mp3)
        self.assertEqual(len(out), 1600)
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[:5], ["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@8000"])


class TestTrellis(unittest.TestCase):
    def test_better_than_greedy_and_exact_roundtrip(self):
        import random
        rnd = random.Random(3)
        # sprachähnlich: Tonhöhe und Lautstärke wechseln, harte Einsätze, Rauschen
        x = []
        for seg in range(8):
            f, a = 150 + 90 * seg, 2000 + 3000 * (seg % 3)
            x += [int(a * math.sin(2 * math.pi * f * i / 8000) + 0.4 * a * math.sin(2 * math.pi * 3 * f * i / 8000)
                      + rnd.gauss(0, 80)) for i in range(800)]
        greedy = vp.decode_prompt(vp.encode_prompt(x, paths=1))
        trellis = vp.decode_prompt(vp.encode_prompt(x))
        self.assertGreater(snr(x, trellis), snr(x, greedy) + 0.5)
        data = vp.encode_prompt(x, paths=1)
        again = vp.encode_prompt(vp.decode_prompt(data))
        self.assertEqual(again, data)                     # Ansage unverändert → Bytes unverändert
        self.assertEqual(len(vp.encode_prompt(tone(300, 0.001))) % 2, 0)

    def test_greedy_path_matches_reference_encoder(self):
        s = tone(440, 0.1)
        self.assertEqual(vp.encode_prompt(s, paths=1)[:len(s) // 2], prompts.adpcm_encode(s)[0][:len(s) // 2])


class TestFolderImport(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = self.td.name
        from tests.test_webgui import make_firmware as mk
        self.fw = os.path.join(self.root, "fw.img")
        with open(self.fw, "wb") as fh:
            fh.write(mk()[0])
        self.s = promptedit.PromptSession.open(self.fw)
        self.exp = os.path.join(self.root, "export")
        for L in self.s.languages():
            os.makedirs(os.path.join(self.exp, L))
            for r in self.s.rows(L):
                vp.write_wav(os.path.join(self.exp, L, f"{r['num']}.wav"), self.s.original_samples(L, r["num"]))

    def tearDown(self):
        self.td.cleanup()

    def test_unchanged_export_does_nothing(self):
        res = self.s.import_folder(self.exp)
        total = sum(len(self.s.rows(L)) for L in self.s.languages())
        self.assertEqual((len(res.replaced), res.unchanged, res.skipped), (0, total, []))

    def test_changed_files_names_and_all(self):
        lang = self.s.languages()[0]
        n0 = self.s.rows(lang)[0]["num"]
        vp.write_wav(os.path.join(self.exp, lang, f"{n0}.wav"), tone(600, 0.2, amp=2000))
        os.rename(os.path.join(self.exp, lang, f"{n0}.wav"), os.path.join(self.exp, lang, f"0{n0} mein sound.wav"))
        os.makedirs(os.path.join(self.exp, "all"))
        n1 = self.s.rows(lang)[1]["num"]
        vp.write_wav(os.path.join(self.exp, "all", f"{n1}.wav"), tone(900, 0.1, amp=2000))
        vp.write_wav(os.path.join(self.exp, lang, "999.wav"), tone(900, 0.1))
        with open(os.path.join(self.exp, lang, "notes.txt"), "w") as fh:
            fh.write("ignored")
        seen = []
        res = self.s.import_folder(self.exp, report=seen.append)
        self.assertEqual(len(res.replaced), 2)
        self.assertEqual(res.replaced[0].source_name, os.path.join("all", f"{n1}.wav"))
        self.assertEqual(len(res.replaced[0].targets), len(self.s.targets_for(lang, n1, all_languages=True)))
        self.assertEqual([f for f, _w in res.skipped], [os.path.join(lang, "999.wav")])
        self.assertTrue(seen and seen[0][1] == len(self.s.scan_folder(self.exp)))
        out = self.s.build()
        hid30k.parse_container(out)
        self.assertNotEqual(out, pathlib.Path(self.fw).read_bytes())

    def test_language_folder_selected_directly(self):
        lang = self.s.languages()[-1]
        n0 = self.s.rows(lang)[0]["num"]
        vp.write_wav(os.path.join(self.exp, lang, f"{n0}.wav"), tone(600, 0.2))
        res = self.s.import_folder(os.path.join(self.exp, lang))
        self.assertEqual([r.lang for r in res.replaced], [lang])
        flat = os.path.join(self.root, "flat")
        os.makedirs(flat)
        vp.write_wav(os.path.join(flat, f"{n0}.wav"), tone(600, 0.2))
        with self.assertRaises(promptedit.EditError):
            self.s.import_folder(flat)                    # Sprache unbekannt
        self.assertEqual(len(self.s.import_folder(flat, lang=lang).replaced), 1)
        with self.assertRaises(promptedit.EditError):
            self.s.import_folder(os.path.join(self.root, "leer-gibt-es-nicht"))
        os.makedirs(os.path.join(self.root, "empty"))
        with self.assertRaises(promptedit.EditError):
            self.s.import_folder(os.path.join(self.root, "empty"))

    def test_duplicates_too_long_and_keep_level(self):
        lang = self.s.languages()[0]
        n0 = self.s.rows(lang)[0]["num"]
        vp.write_wav(os.path.join(self.exp, lang, f"{n0} b.wav"), tone(600, 0.2))
        res = self.s.import_folder(self.exp)
        self.assertEqual(len(res.skipped), 1)
        self.assertIn(str(n0), res.skipped[0][0])
        os.remove(os.path.join(self.exp, lang, f"{n0} b.wav"))
        vp.write_wav(os.path.join(self.exp, lang, f"{n0}.wav"), tone(600, 30.0))
        res = self.s.import_folder(self.exp, trim=False)
        self.assertEqual(len(res.replaced), 0)
        self.assertEqual(len(res.skipped), 1)
        res = self.s.import_folder(self.exp, trim=True)
        self.assertTrue(res.replaced[0].trimmed)
        vp.write_wav(os.path.join(self.exp, lang, f"{n0}.wav"), tone(600, 0.1, amp=1000))
        rep = self.s.import_folder(self.exp, keep_level=True).replaced[0]
        got = vp.decode_prompt(rep.data)
        self.assertAlmostEqual(vp.active_rms(got), vp.active_rms(tone(600, 0.1, amp=1000)), delta=60)

    def test_cli_import(self):
        from sdm_linux import cli
        lang = self.s.languages()[0]
        n0 = self.s.rows(lang)[0]["num"]
        out = os.path.join(self.root, "neu.img")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["prompts", "import", self.fw, self.exp, out])
        self.assertEqual(code, 1)                          # nichts geändert
        self.assertFalse(os.path.exists(out))
        vp.write_wav(os.path.join(self.exp, lang, f"{n0}.wav"), tone(600, 0.2))
        with redirect_stdout(buf):
            code = cli.main(["prompts", "import", self.fw, self.exp, out, "--trim"])
        self.assertEqual(code, 0, buf.getvalue())
        hid30k.parse_container(pathlib.Path(out).read_bytes())
        self.assertIn("1 ersetzt", buf.getvalue())
        before = pathlib.Path(out).read_bytes()
        with redirect_stdout(buf), mock.patch("sys.stderr", io.StringIO()):
            code = cli.main(["prompts", "import", self.fw, self.exp, out])   # existiert schon
        self.assertNotEqual(code, 0)
        self.assertEqual(pathlib.Path(out).read_bytes(), before)
        vp.write_wav(os.path.join(self.exp, lang, "999.wav"), tone(600, 0.2))
        with redirect_stdout(buf):
            code = cli.main(["prompts", "import", self.fw, self.exp, out, "--force"])
        self.assertEqual(code, 3)                          # geschrieben, aber mit Übersprungenen


if __name__ == "__main__":
    unittest.main()
