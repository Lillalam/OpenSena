"""Tests für dmsena/hid30k.py – Container, CRC, Versionsvergleich, Update-Ablauf.

Kein echtes Gerät, kein Flashen. Der Ablauf wird gegen ein kleines Fake-HID
geprüft, das jedes Kommando mitschreibt. Der Test gegen die echte Firmware
läuft nur, wenn sie im Cache liegt (~/.cache/device-manager-for-sena/30K_v3.5-build0.img).
"""
import errno
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dmsena import hid30k as h

REAL_IMG = os.path.expanduser("~/.cache/device-manager-for-sena/30K_v3.5-build0.img")
REAL_V2_IMG = os.path.expanduser("~/.cache/device-manager-for-sena/30K-v4.5.2-build0.img")


def make_sections(app0=2500, app1=1500, sub=130):
    mk = lambda n, seed: bytes((i * seed + 7) & 0xFF for i in range(n))
    return [
        h.Section(0, 0, 0, 0, 0, b"", "BT.dfu", (3, 5, 0, 0, 0), mk(app0, 3)),
        h.Section(1, 1, 1, 0, 0, b"", "vp.bin", (0, 0, 0, 0, 0), mk(app1, 5)),
        h.Section(2, 3, 1, 0, 0, b"", "x.ldr", (3, 0, 0, 7, 0), mk(sub, 11)),
    ]


def make_container(model=h.PID_30K_APP, **kw):
    return h.parse_container(h.build_container("v9.9-test", model, make_sections(**kw)))


class FakeHid:
    """Schreibt jedes Kommando mit; antwortet mit Status OK (oder injiziertem Fehler)."""

    def __init__(self, pid, version=(1, 0, 2, 1, 0), fail=None):
        self.pid = pid
        self.version = version
        self.fail = dict(fail or {})
        self.ops = []
        self.closed = False
        self._last = None

    def write(self, data):
        assert len(data) == h.OUT_LEN and data[0] == h.REPORT_ID
        self._last = data[1]
        self.ops.append((data[1], bytes(data[2:])))
        return len(data)

    def read(self, size=h.IN_LEN, timeout=None):
        buf = bytearray(size)
        if self.fail.get(self._last, 0) > 0:
            self.fail[self._last] -= 1
            buf[h.IN_STATUS] = 0x02
            return bytes(buf)
        if self._last == h.OP_VERSION:
            buf[3:8] = bytes(self.version)
        return bytes(buf)

    def close(self):
        self.closed = True

    def opcodes(self):
        return [op for op, _ in self.ops]


def data_of(dev):
    """Setzt die Nutzdaten aller 0x06-Blöcke wieder zusammen."""
    out = bytearray()
    for op, p in dev.ops:
        if op == h.OP_DATA:
            n = struct.unpack(">H", p[:2])[0]
            out += p[2:2 + n]
    return bytes(out)


def run(plan, sub_version=(1, 0, 2, 1, 0), sub_fail=None):
    devs = {}

    def opener(pid):
        d = FakeHid(pid, version=sub_version if pid == h.PID_30K_SUB else (3, 5, 0, 0, 0),
                    fail=sub_fail if pid == h.PID_30K_SUB else None)
        devs.setdefault(pid, []).append(d)
        return d

    result = h.run_update(plan, opener, dry_run=False, sleep=lambda s: None)
    return result, devs


class TestCrcAndVersion(unittest.TestCase):
    def test_crc16_xmodem_check_value(self):
        self.assertEqual(h.crc16_xmodem(b"123456789"), 0x31C3)   # Standard-Prüfwert

    def test_crc_continues(self):
        self.assertEqual(h.crc16_xmodem(b"6789", h.crc16_xmodem(b"12345")),
                         h.crc16_xmodem(b"123456789"))

    def test_compare_version(self):
        ref = h.CRC_PATH_MIN_VERSION
        self.assertEqual(h.compare_version((1, 0, 2, 1), ref), 0)
        self.assertEqual(h.compare_version((1, 0, 3, 0), ref), 1)
        self.assertEqual(h.compare_version((2, 0, 0, 0), ref), 1)
        self.assertEqual(h.compare_version((0, 9, 9, 9), ref), -1)
        self.assertEqual(h.compare_version((1, 0, 1, 9), ref), -1)   # Art 1 = niedrigste
        self.assertEqual(h.compare_version((1, 0, 2, 0), ref), -1)


class TestContainer(unittest.TestCase):
    def test_roundtrip(self):
        c = make_container()
        self.assertEqual(c.model, h.PID_30K_APP)
        self.assertEqual([s.name for s in c.sections], ["BT.dfu", "vp.bin", "x.ldr"])
        self.assertEqual(c.warnings, [])
        self.assertEqual(c.sections[0].offset, 0x24 + 3 * 0x20 + 3 * 0x138)

    def test_md5_mismatch_rejected(self):
        blob = bytearray(h.build_container("v", h.PID_30K_APP, make_sections()))
        blob[-1] ^= 0xFF
        with self.assertRaises(h.ContainerError):
            h.parse_container(bytes(blob))

    def test_model_mismatch_rejected(self):
        with self.assertRaises(h.ContainerError):
            h.plan_from_container(make_container(model=0x3211), model_pid=h.PID_30K_APP)

    def test_v2_plan(self):
        plan = h.plan_from_container(make_container(model=0x3211), model_pid=h.PID_30K_V2_APP)
        self.assertEqual([s.name for s in plan.sub_sections], ["x.ldr"])
        self.assertEqual([s.name for s in plan.app_sections], ["BT.dfu", "vp.bin"])

    def test_unknown_model_refused(self):
        with self.assertRaises(h.Hid30kError):
            h.plan_from_container(make_container(model=0x3999), model_pid=0x3999)

    def test_replace_vp_bin_rebuild(self):
        c = make_container()
        new_vp = b"NEUE-ANSAGEN" * 100
        secs = [s if s.name != "vp.bin" else h.Section(s.index, s.type, s.ident, 0, 0, b"",
                                                         s.name, s.version, new_vp)
                for s in c.sections]
        c2 = h.parse_container(h.build_container(c.version_string, c.model, secs))
        self.assertEqual(c2.section("vp.bin").data, new_vp)
        self.assertEqual(c2.section("BT.dfu").data, c.section("BT.dfu").data)

    def test_language_code(self):
        self.assertEqual(h.language_code_for_filename("30K_v3.5-build0.img"), 0)
        self.assertEqual(h.language_code_for_filename("30K_v2.0_de.img"), 4)
        self.assertEqual(h.language_code_for_filename("/x/30K_v2.0_es.img"), 2)


@unittest.skipUnless(os.path.exists(REAL_IMG), "echte Firmware nicht im Cache")
class TestRealFirmware(unittest.TestCase):
    def test_real_30k_v3_5(self):
        plan = h.plan_from_img(REAL_IMG)
        c = plan.container
        self.assertEqual(c.version_string, "v3.5-build0")
        self.assertEqual(c.magic, h.CONTAINER_MAGIC)
        self.assertEqual([s.name for s in c.sections],
                         ["30KBT.dfu", "vp.bin", "MESH3.0_v3.0.0.7.ldr"])
        self.assertEqual([s.name for s in plan.sub_sections], ["MESH3.0_v3.0.0.7.ldr"])
        self.assertEqual([s.name for s in plan.app_sections], ["30KBT.dfu", "vp.bin"])
        self.assertTrue(c.section("30KBT.dfu").data.startswith(b"CSR-dfu2"))

    def test_real_rebuild_is_identical(self):
        with open(REAL_IMG, "rb") as fh:
            blob = fh.read()
        c = h.parse_container(blob)
        self.assertEqual(h.build_container(c.version_string, c.model, c.sections), blob)


@unittest.skipUnless(os.path.exists(REAL_V2_IMG), "echte V2-Firmware nicht im Cache")
class TestRealFirmwareV2(unittest.TestCase):
    """30K V2 (PID 0x3211), Firmware 4.5.2 – das Gerät des Nutzers."""

    def setUp(self):
        with open(REAL_V2_IMG, "rb") as fh:
            self.blob = fh.read()
        self.c = h.parse_container(self.blob)

    def test_structure(self):
        c = self.c
        self.assertEqual(c.version_string, "v4.5.2-build0")
        self.assertEqual(c.magic, h.CONTAINER_MAGIC)
        self.assertEqual(c.model, h.PID_30K_V2_APP)
        self.assertEqual([s.name for s in c.sections],
                         ["30K.img", "vp.bin", "Submesh_v0.5b0.bin"])
        self.assertEqual([s.type for s in c.sections], [0, 1, 3])
        self.assertTrue(c.section("30K.img").data.startswith(b"CSR-dfu2"))
        self.assertTrue(c.section("vp.bin").data.startswith(b"File"))
        # Ziel-PID je Modul (Long-Table +0x24, dezimal geschrieben)
        targets = [int.from_bytes(s.raw_long[0x24:0x26], "little") for s in c.sections]
        self.assertEqual(targets, [3211, 3211, 3220])

    def test_rebuild_is_identical(self):
        self.assertEqual(h.build_container(self.c.version_string, self.c.model,
                                           self.c.sections), self.blob)


class TestUpdateFlow(unittest.TestCase):
    def test_dry_run_opens_nothing(self):
        plan = h.plan_from_container(make_container())
        res = h.run_update(plan, lambda pid: self.fail("darf nichts öffnen"), dry_run=True)
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["sub_blocks"], 3)          # 130 B -> 58+58+14
        self.assertEqual(res["app_blocks"], 3 + 2)      # 2500 -> 3, 1500 -> 2

    def test_full_sequence_crc_path(self):
        plan = h.plan_from_container(make_container())
        _, devs = run(plan)
        app1, app_final = devs[h.PID_30K_APP]
        sub1, sub2 = devs[h.PID_30K_SUB]

        self.assertEqual(sub1.opcodes(),
                         [0x01, 0x05] + [0x06, 0x5A] * 3 + [0x5B, 0x07, 0x08])
        self.assertEqual(sub1.ops[1][1][:1], b"\x00")            # 01 05 00
        self.assertEqual(data_of(sub1), plan.sub_sections[0].data)
        for (op, p), (op2, p2) in zip(sub1.ops, sub1.ops[1:]):
            if op == 0x06 and op2 == 0x5A:                       # Block-CRC passt
                n = struct.unpack(">H", p[:2])[0]
                self.assertEqual(p2[:4], b"\x00\x02" + struct.pack("<H", h.crc16_xmodem(p[2:2 + n])))
        total = [p for op, p in sub1.ops if op == 0x5B][0]
        self.assertEqual(total[:4], b"\x00\x02" + struct.pack("<H", h.crc16_xmodem(plan.sub_sections[0].data)))
        self.assertEqual(sub2.ops, [])                           # Schritt 15: nur öffnen/schließen

        self.assertEqual(app1.opcodes(),
                         [0x50, 0x52, 0x53, 0x50, 0x05] + [0x06] * 3 + [0x07, 0x05] + [0x06] * 2 + [0x07, 0x08])
        begins = [p[:1] for op, p in app1.ops if op == 0x05]
        self.assertEqual(begins, [b"\x00", b"\x01"])             # Ziel-IDs der Sektionen
        self.assertEqual(data_of(app1), plan.app_sections[0].data + plan.app_sections[1].data)
        self.assertEqual(app_final.opcodes(), [0x59, 0x01])
        self.assertTrue(all(d.closed for ds in devs.values() for d in ds))

    def test_legacy_path_without_crc(self):
        plan = h.plan_from_container(make_container())
        _, devs = run(plan, sub_version=(1, 0, 1, 5, 0))
        ops = devs[h.PID_30K_SUB][0].opcodes()
        self.assertNotIn(0x5A, ops)
        self.assertNotIn(0x5B, ops)
        self.assertEqual(ops.count(0x06), 3)

    def test_block_crc_failure_resends_block(self):
        plan = h.plan_from_container(make_container())
        _, devs = run(plan, sub_fail={0x5A: 1})
        sub = devs[h.PID_30K_SUB][0]
        self.assertEqual(sub.opcodes().count(0x06), 4)           # erster Block doppelt
        self.assertEqual(data_of(sub)[58:], plan.sub_sections[0].data)

    def test_no_reset_without_type0(self):
        c = make_container()
        c.sections[0].type = 2                                   # keine Typ-0-Sektion
        plan = h.plan_from_container(c)
        _, devs = run(plan)
        self.assertNotIn(0x08, devs[h.PID_30K_APP][0].opcodes())


class TestPromptsOnlyV2(unittest.TestCase):
    """Nur Ansagen: Haupt-Firmware und zweiter Chip dürfen nie angesprochen werden."""

    def plan(self, model=h.PID_30K_V2_APP, head=b"File", **kw):
        secs = make_sections(**kw)
        secs[1].data = head + secs[1].data[len(head):]
        return h.plan_from_container(h.parse_container(h.build_container("v4.5.2-test", model, secs)),
                                     model_pid=model)

    def run_it(self, plan, **kw):
        devs = []

        def opener(pid):
            self.assertEqual(pid, h.PID_30K_V2_APP)
            devs.append(FakeHid(pid, version=(4, 5, 2, 1, 0), **kw))
            return devs[-1]
        try:
            return h.run_prompts_v2(plan, opener, dry_run=False), devs[0]
        except h.Hid30kError as exc:
            return exc, devs[0]

    def test_dry_run_is_default_and_opens_nothing(self):
        res = h.run_prompts_v2(self.plan(), lambda pid: self.fail("darf nichts öffnen"))
        self.assertTrue(res["dry_run"])

    def test_exact_sequence(self):
        for size in (h.APP_BLOCK, h.APP_BLOCK * 3, 1500, h.APP_BLOCK + 1):
            plan = self.plan(app1=size)
            res, dev = self.run_it(plan)
            n = -(-size // h.APP_BLOCK)
            self.assertEqual(dev.opcodes(), [0x01, 0x05] + [0x06] * n + [0x07])
            self.assertEqual(dev.ops[1][1], b"\x01" + bytes(h.OUT_LEN - 3))        # Ziel 1 = Ansagen
            self.assertEqual(data_of(dev), plan.container.section("vp.bin").data)
            self.assertEqual(res["sent"], size)
            self.assertTrue(dev.closed)

    def test_errors_stop_immediately(self):
        for op, want in ((0x01, [0x01]), (0x05, [0x01, 0x05]), (0x06, [0x01, 0x05, 0x06]),
                         (0x07, [0x01, 0x05, 0x06, 0x06, 0x07])):
            exc, dev = self.run_it(self.plan(), fail={op: 1})
            self.assertIsInstance(exc, h.Hid30kError)
            self.assertEqual(dev.opcodes(), want)
            self.assertTrue(dev.closed)

    def test_wrong_images_refused(self):
        never = lambda pid: self.fail("darf nichts öffnen")
        with self.assertRaises(h.Hid30kError):
            h.run_prompts_v2(self.plan(model=h.PID_30K_APP), never, dry_run=False)
        with self.assertRaises(h.ContainerError):
            h.run_prompts_v2(self.plan(head=b"XXXX"), never, dry_run=False)
        plan = self.plan()
        plan.app_sections[1].ident = 0                          # würde auf die Haupt-Firmware zielen
        with self.assertRaises(h.ContainerError):
            h.run_prompts_v2(plan, never, dry_run=False)


class TestOpenRetry(unittest.TestCase):
    def test_absent_is_retried_then_found(self):
        calls, slept = [], []

        def opener(pid):
            calls.append(pid)
            if len(calls) < 4:
                raise OSError(errno.ENOENT, "noch nicht da")
            return "dev"
        self.assertEqual(h._open_retry(opener, 0x3120, slept.append), "dev")
        self.assertEqual(len(slept), 3)

    def test_absent_gives_up_after_tries(self):
        slept = []

        def opener(pid):
            raise h.DeviceNotPresent("weg")
        with self.assertRaises(h.DeviceNotPresent):
            h._open_retry(opener, 0x3120, slept.append, tries=5)
        self.assertEqual(len(slept), 5)

    def test_permission_error_aborts_immediately(self):
        slept = []

        def opener(pid):
            raise PermissionError(errno.EACCES, "Zugriff verweigert")
        with self.assertRaises(h.Hid30kError) as cm:
            h._open_retry(opener, 0x3120, slept.append)
        self.assertIn("udev", str(cm.exception))
        self.assertEqual(slept, [])

    def test_programming_error_is_not_swallowed(self):
        def opener(pid):
            raise TypeError("Fehler im Code")
        with self.assertRaises(TypeError):
            h._open_retry(opener, 0x3120, lambda t: None)

    def test_missing_after_transfer_is_reported_as_unconfirmed(self):
        plan = h.plan_from_container(make_container(), model_pid=h.PID_30K_APP)
        opened = []

        def opener(pid):
            opened.append(pid)
            if pid == h.PID_30K_APP and opened.count(h.PID_30K_APP) > 1:
                raise OSError(errno.ENODEV, "kommt nicht zurück")
            return FakeHid(pid)
        with self.assertRaises(h.TransferredUnconfirmed) as cm:
            h.run_update(plan, opener, dry_run=False, sleep=lambda t: None)
        self.assertIn("übertragen", str(cm.exception))


class FakeSubV2:
    """0x3220 mit Protokoll B: 62-Byte-Output, Antwort per GET_REPORT (ID 2).

    `split` verteilt jede Antwort auf mehrere Input-Reports, `empty_polls`
    schiebt leere Reports davor (wie ein langsames Gerät).
    """

    def __init__(self, bad_crc_block=None, status=None, split=1, empty_polls=0):
        self.ops = []
        self.closed = False
        self.bad_crc_block = bad_crc_block
        self.status = dict(status or {})
        self.split = split
        self.empty_polls = empty_polls
        self.queue = []
        self.blocks = 0
        self.data = bytearray()

    def set_output_report(self, data):
        assert len(data) == h.B_REPORT_LEN and data[0] == 0x01 and data[1] == 0x3C
        op, param = data[2], data[3]
        self.ops.append((op, bytes(data[3:])))
        payload = b""
        if op == h.OP_DATA:
            chunk = bytes(data[4:4 + param])
            self.data += chunk
            crc = h.crc16_xmodem(chunk)
            if self.bad_crc_block == self.blocks:
                crc ^= 0x0001
            self.blocks += 1
            payload = struct.pack("<H", crc)
        elif op == h.OP_VERSION:
            payload = bytes((0, 5, 0, 0, 4))
        elif op == h.OP_V2_FINISH:
            payload = b"\x01"
        st = self.status.get(op, 0)
        reply = bytes((op, st)) + payload
        size = max(1, -(-len(reply) // self.split))
        self.queue = [b""] * self.empty_polls + [reply[i:i + size] for i in range(0, len(reply), size)]
        return len(data)

    def get_input_report(self, report_id, length):
        assert report_id == 0x02 and length == h.B_REPORT_LEN
        part = self.queue.pop(0) if self.queue else b""
        buf = bytearray(length)
        buf[0] = 0x02
        buf[1] = len(part)
        buf[2:2 + len(part)] = part
        return bytes(buf)

    def close(self):
        self.closed = True

    def opcodes(self):
        return [op for op, _ in self.ops]


def run_v2(plan, **sub_kw):
    devs = {}

    def opener(pid):
        d = FakeSubV2(**sub_kw) if pid == h.PID_30K_V2_SUB else FakeHid(pid, version=(4, 5, 2, 2, 0))
        devs.setdefault(pid, []).append(d)
        return d
    result = h.run_update(plan, opener, dry_run=False, sleep=lambda s: None)
    return result, devs


class TestVersionText(unittest.TestCase):
    def test_like_sena(self):
        """Links die Stellen aus Senas Dateien (und vom Headset), rechts der Name auf dem Server."""
        for v, name in (((4, 5, 2, 2, 0), "4.5.2"), ((4, 5, 2, 1, 0), "4.5.1"), ((4, 5, 0, 0, 0), "4.5"),
                        ((4, 2, 0, 0, 2), "4.2"), ((4, 1, 0, 0, 3), "4.1"), ((4, 0, 2, 4, 2), "4.0.4")):
            self.assertEqual(h.version_text(v), name)
        self.assertLess(h.version_key((4, 5, 2, 1, 0)), h.version_key((4, 5, 2, 2, 0)))
        self.assertLess(h.version_key((4, 0, 2, 4, 2)), h.version_key((4, 1, 0, 0, 3)))


class TestUpdateFlowV2(unittest.TestCase):
    def test_stages(self):
        seen = []
        plan = self.plan(sub=200)
        def opener(pid):
            return FakeSubV2() if pid == h.PID_30K_V2_SUB else FakeHid(pid, version=(4, 5, 2, 2, 0))
        h.run_update_v2(plan, opener, dry_run=False, sleep=lambda s: None, stage=lambda *a: seen.append(a))
        names = [n for i, (n, _d, _t) in enumerate(seen) if not i or seen[i - 1][0] != n]
        self.assertEqual(names, ["check", "chip_prepare", "write", "chip_restart", "prepare", "write", "finish",
                                 "prepare", "write", "finish", "restart"])
        self.assertTrue(all(0 <= d <= t for _n, d, t in seen))
        self.assertEqual(seen[-1][1], seen[-1][2])

    def plan(self, **kw):
        return h.plan_from_container(make_container(model=h.PID_30K_V2_APP, **kw),
                                     model_pid=h.PID_30K_V2_APP)

    def test_other_window_reads_version_after_restart(self):
        """Ein zweites App-Fenster hält das Headset nach dem Neustart kurz gesperrt: warten, nicht abbrechen."""
        apps = []

        def opener(pid):
            if pid == h.PID_30K_V2_SUB:
                return FakeSubV2()
            apps.append(pid)
            if len(apps) == 2:
                raise BlockingIOError(errno.EAGAIN, "gesperrt")
            return FakeHid(pid, version=(4, 2, 0, 0, 2))
        res = h.run_update_v2(self.plan(sub=200), opener, dry_run=False, sleep=lambda s: None)
        self.assertEqual((len(apps), tuple(res["version"][:4])), (3, (4, 2, 0, 0)))

    def test_dry_run_touches_nothing(self):
        def opener(pid):
            raise AssertionError("Probelauf darf nichts öffnen")
        res = h.run_update(self.plan(), opener, dry_run=True, sleep=lambda s: None)
        self.assertTrue(res["dry_run"])
        text = "\n".join(res["steps"])
        self.assertIn("01 3C 5B 00 02", text)
        self.assertIn("Keine Wiederholungen", text)

    def test_full_flow(self):
        plan = self.plan(sub=200)
        res, devs = run_v2(plan)
        app = devs[h.PID_30K_V2_APP]
        self.assertEqual(len(app), 2)                         # vor Update + nach 65 s
        self.assertEqual(app[0].opcodes(),
                         [h.OP_VERSION, h.OP_BRIDGE_ON, h.OP_BEGIN] + [h.OP_DATA] * 3 + [h.OP_END_SECTION]
                         + [h.OP_BEGIN] + [h.OP_DATA] * 2 + [h.OP_END_SECTION, h.OP_COMMIT_RESET])
        self.assertEqual(app[1].opcodes(), [h.OP_VERSION])                    # Kontrolle danach
        self.assertEqual(res["version"], (4, 5, 2, 2, 0))
        sub1, sub2 = devs[h.PID_30K_V2_SUB]
        blocks = -(-200 // 58)
        self.assertEqual(sub1.opcodes(), [h.OP_VERSION, h.OP_BEGIN] + [h.OP_DATA] * blocks
                         + [h.OP_TOTAL_CRC, h.OP_COMMIT_RESET])
        self.assertEqual(sub2.opcodes(), [h.OP_V2_FINISH])
        sec = plan.sub_sections[0]
        self.assertEqual(bytes(sub1.data), sec.data)
        crc = h.crc16_xmodem(sec.data)
        total = dict(sub1.ops)[h.OP_TOTAL_CRC]
        self.assertEqual(total[:4], bytes((0x00, 0x02, crc & 0xFF, crc >> 8)))
        self.assertEqual(dict(sub1.ops)[h.OP_BEGIN][0], 0x00)
        self.assertEqual(data_of(app[0]), plan.app_sections[0].data + plan.app_sections[1].data)
        self.assertTrue(all(d.closed for ds in devs.values() for d in ds))
        self.assertFalse(res["dry_run"])

    def test_fragmented_and_slow_replies(self):
        res, devs = run_v2(self.plan(sub=130), split=3, empty_polls=4)
        self.assertEqual(devs[h.PID_30K_V2_SUB][1].opcodes(), [h.OP_V2_FINISH])

    def test_block_crc_mismatch_aborts_before_app(self):
        with self.assertRaises(h.Hid30kError) as cm:
            run_v2(self.plan(sub=200), bad_crc_block=1)
        self.assertIn("Write CRC Check Fail", str(cm.exception))

    def test_block_crc_mismatch_no_app_data(self):
        devs = {}

        def opener(pid):
            d = FakeSubV2(bad_crc_block=0) if pid == h.PID_30K_V2_SUB else FakeHid(pid)
            devs.setdefault(pid, []).append(d)
            return d
        with self.assertRaises(h.Hid30kError):
            h.run_update(self.plan(), opener, dry_run=False, sleep=lambda s: None)
        app = devs[h.PID_30K_V2_APP][0]
        self.assertNotIn(h.OP_DATA, app.opcodes())             # App unberührt
        self.assertEqual(devs[h.PID_30K_V2_SUB][0].opcodes().count(h.OP_DATA), 1)   # kein Retry
        self.assertTrue(all(d.closed for ds in devs.values() for d in ds))

    def test_total_crc_status_error_aborts(self):
        with self.assertRaises(h.Hid30kStatusError):
            run_v2(self.plan(), status={h.OP_TOTAL_CRC: 0x01})

    def test_real_v2_dry_run(self):
        if not os.path.exists(REAL_V2_IMG):
            self.skipTest("echte V2-Firmware nicht im Cache")
        plan = h.plan_from_img(REAL_V2_IMG, model_pid=h.PID_30K_V2_APP)
        res = h.run_update(plan, None, dry_run=True)
        self.assertEqual(res["sub_blocks"], 19574)
        self.assertEqual(res["app_blocks"], 1043 + 5115)
        self.assertIn("01 3C 5B 00 02 1D A3", "\n".join(res["steps"]))   # Testvektor 0xA31D


if __name__ == "__main__":
    unittest.main()
