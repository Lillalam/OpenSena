"""Tests für die Oberfläche: promptedit (Logik) und webgui (lokaler Server).

Alles synthetisch und offline: eigener Firmware-Container in einem Temp-Cache,
Server auf 127.0.0.1 mit freiem Port. Kein Gerät, kein Netz.
"""
import http.client
import io
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import threading
import unittest
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dmsena import hid30k, vp, webgui
from dmsena.promptedit import EditError, PromptSession


def tone(freq, seconds, amp=3000, rate=vp.RATE):
    return [int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(int(seconds * rate))]


def wav_file_bytes(samples, rate=vp.RATE):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


def make_firmware():
    shared = vp.encode_prompt(tone(1000, 0.2))
    files = {
        "/EN_TARGET/0.prm": vp.encode_prompt(tone(400, 0.6)),
        "/EN_TARGET/1.prm": shared,
        "/GM_TARGET/0.prm": vp.encode_prompt(tone(500, 0.5)),
        "/GM_TARGET/1.prm": shared,
        "/kal/x.kap": b"\x12\x34" * 40,
    }
    vpdata = vp.build_vp(files)
    mk = lambda n, seed: bytes((i * seed + 7) & 0xFF for i in range(n))
    secs = [
        hid30k.Section(0, 0, 0, 0, 0, b"", "30K.img", (4, 5, 2, 2, 0), b"CSR-dfu2" + mk(3000, 3)),
        hid30k.Section(1, 1, 1, 0, 0, b"", "vp.bin", (0, 0, 0, 0, 0), vpdata),
        hid30k.Section(2, 3, 1, 0, 0, b"", "Submesh.bin", (0, 5, 0, 0, 4), mk(900, 11)),
    ]
    return hid30k.build_container("v4.5.2-test", hid30k.PID_30K_V2_APP, secs), files


class TestPromptSession(unittest.TestCase):
    def setUp(self):
        self.blob, self.files = make_firmware()
        self.s = PromptSession(self.blob, source_path="/x/30K-test.img")

    def session_with_languages(self):
        files = {f"/{L}_TARGET/{n}.prm": vp.encode_prompt(tone(300 + 40 * i + 15 * n, 0.5), paths=1)
                 for i, L in enumerate(("EN", "GM", "CN", "SP")) for n in range(5)}
        return PromptSession(vp.build_vp(files)), files

    def test_give_up_languages_for_longer_sounds(self):
        s, files = self.session_with_languages()
        self.assertEqual(s.free_seconds(), 0.0)
        with self.assertRaises(EditError):                        # Originalplatz: 0,5 s
            s.prepare_samples("GM", 2, tone(900, 2.0), source_name="lang.wav", trim=False)
        self.assertAlmostEqual(s.set_give_up(["CN", "sp"]), 5.0, delta=0.1)
        rep = s.prepare_samples("GM", 2, tone(900, 2.0), source_name="lang.wav", trim=False)
        self.assertEqual((rep.targets, rep.trimmed), (["/GM_TARGET/2.prm"], False))
        self.assertAlmostEqual(s.free_seconds(), 3.5, delta=0.1)
        out = PromptSession(s.build())
        self.assertAlmostEqual(len(out.original_samples("GM", 2)) / vp.RATE, 2.0, delta=0.01)
        self.assertEqual(out.img.read("/CN_TARGET/2.prm"), files["/EN_TARGET/2.prm"])
        self.assertEqual(out.img.read("/GM_TARGET/3.prm"), files["/GM_TARGET/3.prm"])
        self.assertEqual(len(out.blob), len(s.blob))

    def test_sound_shortened_before_making_room_gets_whole(self):
        s, _files = self.session_with_languages()
        rep = s.prepare_samples("GM", 1, tone(900, 2.0), source_name="x.wav")
        self.assertEqual((rep.trimmed, round(rep.seconds, 1)), (True, 0.5))
        s.set_give_up(["CN", "SP"])
        rep = s.replacements[("GM", 1)]
        self.assertEqual((rep.trimmed, round(rep.seconds, 1)), (False, 2.0))
        self.assertAlmostEqual(len(PromptSession(s.build()).original_samples("GM", 1)) / vp.RATE, 2.0, delta=0.01)
        s.prepare_samples("GM", 2, tone(700, 1.5), source_name="y.wav", trim=False)
        with self.assertRaises(EditError):
            s.set_give_up([])                                     # y darf nicht gekürzt werden
        self.assertEqual((s.give_up, len(s.replacements)), (("CN", "SP"), 2))
        self.assertEqual(round(s.replacements[("GM", 1)].seconds, 1), 2.0)      # nichts verändert

    def test_one_sound_for_several_prompts(self):
        s, _files = self.session_with_languages()
        s.set_give_up(["CN", "SP"])
        snd = tone(900, 2.0)
        a, b = s.replace_group("GM", [3, 1], snd, source_name="x.wav")
        self.assertEqual((a.num, a.silent, round(a.seconds, 1), a.group), (3, False, 2.0, (3, 1)))
        self.assertEqual((b.num, b.silent, round(b.seconds, 1)), (1, True, 0.3))
        out = PromptSession(s.build())
        self.assertAlmostEqual(len(out.original_samples("GM", 3)) / vp.RATE, 2.0, delta=0.01)
        self.assertEqual(max(map(abs, out.original_samples("GM", 1))), 0)
        self.assertEqual(out.img.read("/GM_TARGET/2.prm"), s.img.read("/GM_TARGET/2.prm"))
        s.set_give_up([])                                         # Gruppe übersteht den Platzwechsel
        self.assertEqual(s.replacements[("GM", 1)].group, (3, 1))
        s.remove("GM", 1)                                         # gehört zusammen → beide zurück
        self.assertEqual(s.replacements, {})
        reps = s.replace_group("GM", [1, 2, 3], snd, source_name="x.wav", once=False)
        self.assertEqual([(r.silent, r.trimmed) for r in reps], [(False, True)] * 3)
        before = dict(s.replacements)
        with self.assertRaises(EditError):                        # zu lang, kürzen aus → nichts geändert
            s.replace_group("GM", [1, 4], snd, source_name="y.wav", trim=False)
        self.assertEqual(s.replacements, before)
        with self.assertRaises(EditError):
            s.replace_group("GM", [1, 1], snd, source_name="y.wav")

    def test_space_survives_reload(self):
        """Eine schon angepasste Datei weiter bearbeiten: Der freie Platz am Ende zählt noch."""
        s, _files = self.session_with_languages()
        first = s.set_give_up(["CN", "SP"])
        again = PromptSession(s.build())
        self.assertAlmostEqual(again.set_give_up(["CN", "SP"]), first, delta=0.01)
        again.prepare_samples("GM", 1, tone(900, 3.0), source_name="x.wav", trim=False)
        out = PromptSession(again.build())
        self.assertEqual((len(out.blob), out.img.xor16()), (len(s.blob), 0))
        self.assertAlmostEqual(len(out.original_samples("GM", 1)) / vp.RATE, 3.0, delta=0.01)

    def test_give_up_limits(self):
        s, _files = self.session_with_languages()
        with self.assertRaises(EditError):
            s.set_give_up(["EN"])                                 # Ersatzsprache
        s.set_give_up(["CN"])
        with self.assertRaises(EditError):
            s.prepare_samples("CN", 1, tone(900, 0.2), source_name="x.wav")
        rep = s.prepare_samples("GM", 1, tone(900, 9.0), source_name="x.wav", trim=True)
        self.assertTrue(rep.trimmed)                              # 2,5 s frei + 0,5 s eigener Platz
        self.assertAlmostEqual(rep.seconds, 3.0, delta=0.05)
        s.build()
        with self.assertRaises(EditError):
            s.prepare_samples("GM", 2, tone(900, 2.0), source_name="y.wav", trim=False)
        self.assertEqual(list(s.replacements), [("GM", 1)])
        s.set_give_up([])                                         # darf gekürzt werden → wieder kurz
        self.assertAlmostEqual(s.replacements[("GM", 1)].seconds, 0.5, delta=0.01)
        s.set_give_up(["CN"])                                     # … und mit Platz wieder lang
        self.assertAlmostEqual(s.replacements[("GM", 1)].seconds, 3.0, delta=0.05)
        with self.assertRaises(EditError):
            s.set_give_up(["GM"])                                 # hat eigene Sounds
        self.assertEqual(s.give_up, ("CN",))
        s.clear()
        self.assertEqual(s.set_give_up([]), 0.0)
        rep = s.prepare_samples("GM", 1, tone(900, 0.2), source_name="x.wav", all_languages=True)
        s.set_give_up(["CN"])                                     # „alle Sprachen“ stört nicht
        self.assertEqual(PromptSession(s.build()).img.read("/CN_TARGET/1.prm"), rep.data)

    def test_no_change_builds_identical(self):
        self.assertEqual(self.s.build(), self.blob)

    def test_replace_and_build(self):
        rep = self.s.prepare_samples("GM", 0, tone(900, 0.3, amp=20000), source_name="a.wav")
        self.assertEqual(rep.targets, ["/GM_TARGET/0.prm"])
        out = self.s.build()
        c = hid30k.parse_container(out)
        new = vp.VpImage(c.section("vp.bin").data)
        for p, data in self.files.items():
            if p != "/GM_TARGET/0.prm":
                self.assertEqual(new.read(p), data)
        self.assertEqual(new.read("/GM_TARGET/0.prm"), rep.data)
        self.assertEqual(c.section("30K.img").data, hid30k.parse_container(self.blob).section("30K.img").data)
        self.assertEqual(self.s.output_name(), "30K-test-eigene-ansagen.img")

    def test_trim_and_refuse(self):
        long = tone(700, 3.0)
        with self.assertRaises(EditError):
            self.s.prepare_samples("GM", 0, long, source_name="lang.wav", trim=False)
        rep = self.s.prepare_samples("GM", 0, long, source_name="lang.wav", trim=True)
        self.assertTrue(rep.trimmed)
        self.assertLessEqual(len(rep.data), self.s.img.capacity("/GM_TARGET/0.prm"))
        self.s.build()

    def test_shared_and_all_languages(self):
        rep = self.s.prepare_samples("GM", 1, tone(600, 0.1), source_name="s.wav")
        self.assertEqual(sorted(rep.targets), ["/EN_TARGET/1.prm", "/GM_TARGET/1.prm"])
        rep = self.s.prepare_samples("EN", 0, tone(600, 0.1), source_name="s.wav", all_languages=True)
        self.assertEqual(sorted(rep.targets), ["/EN_TARGET/0.prm", "/GM_TARGET/0.prm"])
        rows = {r["num"]: r for r in self.s.rows("GM")}
        self.assertIsNotNone(rows[0]["replacement"])
        self.assertEqual(rows[1]["shared_with"], ["EN/1"])
        self.s.build()
        self.s.remove("GM", 0)
        self.assertIsNone(self.s.replacement_for("/EN_TARGET/0.prm"))

    def test_unknown_prompt(self):
        with self.assertRaises(EditError):
            self.s.rows("XX")
        with self.assertRaises(EditError):
            self.s.original_samples("GM", 99)


class ServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sdm-gui-test-")
        cls.blob, cls.files = make_firmware()
        with open(os.path.join(cls.tmp, "30K-v4.5.2-test.img"), "wb") as fh:
            fh.write(cls.blob)
        cls.app = webgui.App(cache_dir=cls.tmp)
        cls.srv, cls.url, cls.token = webgui.make_server(cls.app)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None, headers=None, token=True, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        if token:
            h["X-DMSena-Token"] = self.token
        h.update(headers or {})
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, dict(r.getheaders()), data

    def jget(self, path, **kw):
        st, h, data = self.req("GET", path, **kw)
        return st, json.loads(data)


class TestServerSecurity(ServerCase):
    def test_page_without_token(self):
        st, h, data = self.req("GET", "/", token=False)
        self.assertEqual(st, 200)
        self.assertIn(b"Device Manager for Sena", data)
        self.assertIn("frame-ancestors 'none'", h.get("Content-Security-Policy", ""))

    def test_api_needs_token(self):
        st, _, _ = self.req("GET", "/api/state", token=False)
        self.assertEqual(st, 403)
        st, _, _ = self.req("GET", "/api/state", token=False, headers={"X-DMSena-Token": "falsch"})
        self.assertEqual(st, 403)
        st, _, _ = self.req("GET", f"/api/state?t={self.token}", token=False)
        self.assertEqual(st, 200)

    def test_wrong_host_rejected(self):
        st, _, _ = self.req("GET", "/api/state", host="evil.example:80")
        self.assertEqual(st, 403)
        st, _, _ = self.req("GET", "/", host=f"rebind.example:{self.port}")
        self.assertEqual(st, 403)

    def test_foreign_origin_post_rejected(self):
        st, _, _ = self.req("POST", "/api/undo", body={"all": True},
                            headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)

    def test_load_outside_cache_refused(self):
        st, data = self.req("POST", "/api/load", body={"path": "/etc/passwd"})[0], None
        self.assertEqual(st, 403)

    def test_binds_loopback_only(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")


class TestServerFlow(ServerCase):
    def test_state_autoloaded(self):
        st, d = self.jget("/api/state")
        self.assertEqual(st, 200)
        self.assertEqual(d["model"], "30KV2")
        self.assertEqual(d["firmware"]["version"], "v4.5.2-test")
        self.assertEqual([m["name"] for m in d["firmware"]["modules"]], ["30K.img", "vp.bin", "Submesh.bin"])
        self.assertIn("GM", d["languages"])

    def test_prompts_audio_replace_build(self):
        st, d = self.jget("/api/prompts?lang=GM")
        self.assertEqual([r["num"] for r in d["rows"]], [0, 1])
        st, h, wavdata = self.req("GET", "/api/audio?lang=GM&num=0")
        self.assertEqual(st, 200)
        self.assertEqual(wavdata[:4], b"RIFF")

        body = wav_file_bytes(tone(880, 0.3, amp=15000))
        st, h, data = self.req("POST", "/api/replace?lang=GM&num=0&trim=1&gain=0&all=0", body=body,
                               headers={"X-Filename": "gong.wav", "Content-Type": "application/octet-stream"})
        self.assertEqual(st, 200, data)
        rep = json.loads(data)
        self.assertEqual(rep["targets"], ["/GM_TARGET/0.prm"])
        st, h, newwav = self.req("GET", "/api/audio?lang=GM&num=0&which=new")
        self.assertEqual(newwav[:4], b"RIFF")

        st, h, out = self.req("GET", "/api/build")
        self.assertEqual(st, 200)
        self.assertIn("eigene-ansagen", h["Content-Disposition"])
        report = json.loads(h["X-DMSena-Report"])
        self.assertGreater(report["changed_bytes"], 0)
        c = hid30k.parse_container(out)
        new = vp.VpImage(c.section("vp.bin").data)
        for p, data in self.files.items():
            if p != "/GM_TARGET/0.prm":
                self.assertEqual(new.read(p), data)

        st, _, _ = self.req("POST", "/api/undo", body={"all": True})
        self.assertEqual(st, 200)
        st, h, data = self.req("GET", "/api/build")
        self.assertEqual(st, 400)

    def test_bad_audio_gives_message(self):
        st, h, data = self.req("POST", "/api/replace?lang=GM&num=0", body=b"kein audio",
                               headers={"X-Filename": "x.wav"})
        self.assertEqual(st, 400)
        self.assertIn("error", json.loads(data))

    def test_export_zip(self):
        import zipfile
        st, h, data = self.req("GET", "/api/export?lang=EN")
        self.assertEqual(st, 200)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(sorted(z.namelist()), ["EN/0.wav", "EN/1.wav"])

    def test_plan_reports_state(self):
        st, d = self.jget("/api/plan")
        self.assertEqual(st, 200)
        self.assertFalse(d["flash_enabled"])
        self.assertIn("supported", d)

    def test_upload_firmware(self):
        st, h, data = self.req("POST", "/api/upload", body=self.blob, headers={"X-Filename": "meine.img"})
        self.assertEqual(st, 200, data)
        self.assertEqual(json.loads(data)["file"], "meine.img")
        st, h, data = self.req("POST", "/api/upload", body=b"Unsinn", headers={"X-Filename": "kaputt.img"})
        self.assertEqual(st, 400)


if __name__ == "__main__":
    unittest.main()
