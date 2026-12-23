"""Tests für dmsena/vp.py – Sprachansagen-Partition des 30K.

Synthetische Images laufen immer; die Tests an der echten Firmware nur, wenn
~/.cache/device-manager-for-sena/30K_v3.5-build0.img vorhanden ist. Kein Gerät, kein Flashen.
"""
import math
import os
import shutil
import struct
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dmsena import hid30k, vp

REAL_IMG = os.path.expanduser("~/.cache/device-manager-for-sena/30K_v3.5-build0.img")
REAL_V2_IMG = os.path.expanduser("~/.cache/device-manager-for-sena/30K-v4.5.2-build0.img")


def tone(freq, seconds, amp=3000, rate=vp.RATE):
    return [int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(int(seconds * rate))]


def goertzel_power(samples, freq, rate=vp.RATE):
    k = 2 * math.cos(2 * math.pi * freq / rate)
    s1 = s2 = 0.0
    for x in samples:
        s1, s2 = x + k * s1 - s2, s1
    return s1 * s1 + s2 * s2 - k * s1 * s2


def make_image():
    shared = vp.encode_prompt(tone(1000, 0.2))
    files = {
        "/EN_TARGET/0.prm": vp.encode_prompt(tone(400, 0.5)),
        "/EN_TARGET/1.prm": shared,
        "/GM_TARGET/0.prm": vp.encode_prompt(tone(500, 0.4)),
        "/GM_TARGET/1.prm": shared,
        "/kal/x.kap": b"\x12\x34" * 50,
    }
    return vp.build_vp(files), files


class TestFormat(unittest.TestCase):
    def test_parse_synthetic(self):
        blob, files = make_image()
        img = vp.VpImage(blob)
        self.assertEqual(img.languages(), ["EN", "GM"])
        self.assertEqual(img.prompt_ids("EN"), [0, 1])
        for p, data in files.items():
            self.assertEqual(img.read(p), data)
        self.assertEqual(img.sharers("/EN_TARGET/1.prm"), ["/GM_TARGET/1.prm"])
        self.assertEqual(img.xor16(), 0)
        self.assertEqual(img.to_bytes(), blob)

    def test_corruption_detected(self):
        blob, _ = make_image()
        for mutate in (lambda b: b"Xile" + b[4:],                 # Kennung
                       lambda b: b[:-1] + b"x",                    # Trailer
                       lambda b: b[:4] + b"\x00\x00\x00\x01" + b[8:]):  # Größe
            with self.assertRaises(vp.VpError):
                vp.VpImage(mutate(blob))


class TestRearrange(unittest.TestCase):
    """Andere Sprachen geben Platz ab, damit eigene Ansagen länger werden können."""

    def image(self):
        files = {}
        for i, lang in enumerate(("EN", "GM", "CN", "SP")):
            for n in range(6):
                files[f"/{lang}_TARGET/{n}.prm"] = vp.encode_prompt(tone(300 + 50 * i + 20 * n, 0.3 + 0.05 * n), paths=1)
        files["/NowSpeakASR/x.kap"] = b"\x12\x34" * 500
        return vp.build_vp(files), files

    def test_long_prompt_fits_and_rest_is_unchanged(self):
        blob, files = self.image()
        img = vp.VpImage(blob)
        asr = img.entry("/NowSpeakASR/x.kap").start
        new = vp.encode_prompt(tone(700, 3.5), paths=1)
        with self.assertRaises(vp.VpError):
            img.rearrange({"/GM_TARGET/5.prm": new})               # ohne Opfer kein Platz
        self.assertEqual(img.to_bytes(), blob)                     # und nichts verändert
        res = img.rearrange({"/GM_TARGET/5.prm": new}, give_up=("CN", "SP"))
        out = vp.VpImage(img.to_bytes())
        self.assertEqual(len(out.buf), len(blob))                  # gleich groß
        self.assertEqual(out.read("/GM_TARGET/5.prm"), new)
        for path, data in files.items():
            lang, name = path[1:].split("/", 1)
            if path == "/GM_TARGET/5.prm":
                continue
            want = files[f"/EN_TARGET/{name}"] if lang in ("CN_TARGET", "SP_TARGET") else data
            self.assertEqual(out.read(path), want, path)
        self.assertEqual(out.entry("/NowSpeakASR/x.kap").start, asr)
        self.assertEqual(out.prompt_ids("CN"), out.prompt_ids("EN"))
        self.assertGreater(res["free"], 0)
        spans = sorted({(e.start, e.start + e.size) for e in out.files().values()})
        self.assertTrue(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])))   # nichts überlappt

    def test_refusals(self):
        blob, _ = self.image()
        img = vp.VpImage(blob)
        ok = vp.encode_prompt(tone(700, 0.5), paths=1)
        for new, kw in (({"/CN_TARGET/1.prm": ok}, {"give_up": ("CN",)}),
                        ({"/GM_TARGET/99.prm": ok}, {"give_up": ("CN",)}),
                        ({"/NowSpeakASR/x.kap": ok}, {"give_up": ("CN",)}),
                        ({"/GM_TARGET/1.prm": bytes(vp.MAX_PROMPT + 2)}, {"give_up": ("CN", "SP")}),
                        ({}, {"give_up": ("EN",)}), ({}, {"give_up": ("XX",)})):
            with self.assertRaises(vp.VpError):
                img.rearrange(new, **kw)
            self.assertEqual(img.to_bytes(), blob)


class TestReplace(unittest.TestCase):
    def test_in_place_keeps_everything_else(self):
        blob, files = make_image()
        img = vp.VpImage(blob)
        e = img.entry("/EN_TARGET/0.prm")
        start, cap = e.start, img.capacity("/EN_TARGET/0.prm")
        new = vp.encode_prompt(tone(800, 0.3))
        self.assertEqual(img.replace("/EN_TARGET/0.prm", new), "an Ort und Stelle")
        out = img.to_bytes()
        self.assertEqual(len(out), len(blob))
        img2 = vp.VpImage(out)
        self.assertEqual(img2.read("/EN_TARGET/0.prm"), new)
        for p, data in files.items():
            if p != "/EN_TARGET/0.prm":
                self.assertEqual(img2.read(p), data)
        entry_off = vp.HEADER + e.index * vp.BLOCK
        allowed = set(range(start, start + cap)) | set(range(entry_off, entry_off + 12)) \
            | {img.data_end, img.data_end + 1}
        changed = {i for i, (a, b) in enumerate(zip(out, blob)) if a != b}
        self.assertTrue(changed <= allowed, f"unerwartete Änderungen: {sorted(changed - allowed)[:10]}")

    def test_too_large_rejected_then_trim_or_grow(self):
        blob, _ = make_image()
        img = vp.VpImage(blob)
        big = tone(800, 2.0)
        with self.assertRaises(vp.VpError):
            img.replace("/EN_TARGET/0.prm", vp.encode_prompt(big))
        cap = img.capacity("/EN_TARGET/0.prm")
        fitted = vp.encode_prompt(vp.fit_to(big, cap))
        self.assertLessEqual(len(fitted), cap)
        img.replace("/EN_TARGET/0.prm", fitted)
        vp.VpImage(img.to_bytes())

        img = vp.VpImage(blob)
        how = img.replace("/EN_TARGET/0.prm", vp.encode_prompt(big), allow_grow=True)
        self.assertIn("angehängt", how)
        out = img.to_bytes()
        self.assertGreater(len(out), len(blob))
        self.assertEqual(vp.VpImage(out).read("/EN_TARGET/0.prm"), vp.encode_prompt(big))

    def test_shared_needs_all_sharers(self):
        blob, files = make_image()
        img = vp.VpImage(blob)
        new = vp.encode_prompt(tone(1500, 0.1))
        with self.assertRaises(vp.VpError):
            img.replace("/EN_TARGET/1.prm", new)
        res = img.replace_all(["/EN_TARGET/1.prm", "/GM_TARGET/1.prm"], new)
        self.assertTrue(all("gemeinsam" in v for v in res.values()))
        img2 = vp.VpImage(img.to_bytes())
        self.assertEqual(img2.read("/GM_TARGET/1.prm"), new)
        self.assertEqual(img2.read("/EN_TARGET/0.prm"), files["/EN_TARGET/0.prm"])

    def test_code_file_protected(self):
        blob, _ = make_image()
        img = vp.VpImage(blob)
        self.assertTrue(img.entry("/kal/x.kap").flags & vp.FLAG_CODE)
        with self.assertRaises(vp.VpError):
            img.replace("/kal/x.kap", b"\0\0")
        with self.assertRaises(vp.VpError):
            img.replace_all(["/kal/x.kap"], b"\0\0")
        self.assertEqual(img.to_bytes(), blob)              # nichts verändert


class TestAudio(unittest.TestCase):
    def test_adpcm_roundtrip_snr(self):
        s = tone(440, 0.5, amp=8000)
        d = vp.decode_prompt(vp.encode_prompt(s))[:len(s)]
        err = sum((a - b) ** 2 for a, b in zip(s, d))
        sig = sum(a * a for a in s)
        self.assertGreater(10 * math.log10(sig / err), 20)

    def test_load_audio_resamples(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "x.wav")
            with wave.open(path, "wb") as w:
                w.setnchannels(2); w.setsampwidth(2); w.setframerate(44100)
                frames = [int(5000 * math.sin(2 * math.pi * 700 * i / 44100)) for i in range(44100 // 2)]
                w.writeframes(struct.pack(f"<{2 * len(frames)}h", *[x for f in frames for x in (f, f)]))
            s = vp.load_audio(path)
            self.assertAlmostEqual(len(s), 4000, delta=40)
            self.assertGreater(goertzel_power(s, 700), 50 * goertzel_power(s, 2000))

    def test_match_level(self):
        loud, ref = tone(500, 0.3, amp=30000), tone(500, 0.3, amp=1000)
        out = vp.match_level(loud, ref)
        self.assertAlmostEqual(vp.active_rms(out) / vp.active_rms(ref), 1.0, delta=0.05)
        out6 = vp.match_level(loud, ref, gain_db=6)
        self.assertAlmostEqual(vp.active_rms(out6) / vp.active_rms(ref), 2.0, delta=0.1)


@unittest.skipUnless(os.path.exists(REAL_IMG), "echte Firmware nicht im Cache")
class TestRealFirmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(REAL_IMG, "rb") as fh:
            cls.blob = fh.read()
        cls.container = hid30k.parse_container(cls.blob)
        cls.vpdata = cls.container.section("vp.bin").data

    def test_structure(self):
        img = vp.VpImage(self.vpdata)
        self.assertEqual(len(img.languages()), 11)
        self.assertTrue(all(len(img.prompt_ids(L)) == 89 for L in img.languages()))
        self.assertEqual(img.xor16(), 0)
        self.assertEqual(img.to_bytes(), self.vpdata)
        kap = img.entry("/t2sisxtts_kal/t2sisxtts_kal.kap")
        self.assertTrue(kap.flags & vp.FLAG_CODE)                        # DSP-Code geschützt

    def test_prompts_are_speech_like(self):
        img = vp.VpImage(self.vpdata)
        s = vp.decode_prompt(img.read("/EN_TARGET/0.prm"))
        self.assertLess(abs(sum(s) / len(s)), 0.1 * vp.active_rms(s))   # kein Gleichanteil
        self.assertLess(max(abs(x) for x in s[-200:]), 200)             # endet in Stille

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg fehlt")
    def test_cli_replace_end_to_end(self):
        from dmsena import cli
        with tempfile.TemporaryDirectory() as td:
            gong = os.path.join(td, "gong.wav")
            with wave.open(gong, "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(44100)
                fr = [int(12000 * math.sin(2 * math.pi * 880 * i / 44100)) for i in range(13230)]
                w.writeframes(struct.pack(f"<{len(fr)}h", *fr))
            out = os.path.join(td, "custom.img")
            rc = cli.main(["prompts", "replace", REAL_IMG, out, "--set", f"GM/0={gong}"])
            self.assertEqual(rc, 0)
            with open(out, "rb") as fh:
                new = hid30k.parse_container(fh.read())
            old_vp, new_vp = vp.VpImage(self.vpdata), vp.VpImage(new.section("vp.bin").data)
            for p in old_vp.files():
                if p != "/GM_TARGET/0.prm":
                    self.assertEqual(new_vp.read(p), old_vp.read(p), p)
            s = vp.decode_prompt(new_vp.read("/GM_TARGET/0.prm"))
            self.assertGreater(goertzel_power(s, 880), 20 * goertzel_power(s, 440))
            for name in ("30KBT.dfu", "MESH3.0_v3.0.0.7.ldr"):
                self.assertEqual(new.section(name).data, self.container.section(name).data)


@unittest.skipUnless(os.path.exists(REAL_V2_IMG), "echte V2-Firmware nicht im Cache")
class TestRealFirmwareV2(unittest.TestCase):
    """vp.bin der 30K-V2-Firmware 4.5.2 (Gerät des Nutzers)."""

    @classmethod
    def setUpClass(cls):
        with open(REAL_V2_IMG, "rb") as fh:
            cls.container = hid30k.parse_container(fh.read())
        cls.vpdata = cls.container.section("vp.bin").data

    def test_structure(self):
        img = vp.VpImage(self.vpdata)
        self.assertEqual(len(img.languages()), 11)
        self.assertTrue(all(len(img.prompt_ids(L)) == 94 for L in img.languages()))
        self.assertEqual(img.xor16(), 0)
        self.assertNotIn(b"fsr_dfu1", self.vpdata)                       # unsigniert
        self.assertEqual(img.to_bytes(), self.vpdata)
        self.assertTrue(img.entry("/NowSpeakASR/NowSpeakASR.kap").flags & vp.FLAG_CODE)

    def test_replace_german_prompt(self):
        img = vp.VpImage(self.vpdata)
        path = img.prompt_path("GM", 0)
        new = vp.encode_prompt(tone(880, 0.3))
        img.replace(path, new)
        out = vp.VpImage(img.to_bytes())
        self.assertEqual(out.read(path), new)
        old = vp.VpImage(self.vpdata)
        changed = [p for p in old.files() if old.read(p) != out.read(p)]
        self.assertEqual(changed, [path])


if __name__ == "__main__":
    unittest.main()
