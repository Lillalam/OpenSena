"""hid30k.run_update gegen den Simulator MockHid30k (belegter 30K-Ablauf).

Grundlage: research/exe-30k-flow.md §4 (Schritte 1–23).  Der Host-Code
(sdm_linux/hid30k.py) und der Simulator (tests/mockdev.py) sind unabhängig
voneinander geschrieben: eigene CRC-16/XMODEM, eigener Versionsvergleich.
Kein echtes Gerät, keine Downloads; die Zeit läuft über eine VirtualClock,
die als ``sleep`` an run_update geht (65 s Wartezeit kosten nichts).
"""
import errno
import os
import random
import struct
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from sdm_linux import hid30k as h  # noqa: E402
from mockdev import HID_APP, HID_SUB, HidOp, MockHid30k, VirtualClock  # noqa: E402

APP0, APP1, SUB = 5000, 2500, 300          # → 5 + 3 App-Blöcke à ≤1019 B, 6 Sub-Blöcke à ≤58 B
SUB_BLOCKS = -(-SUB // 58)


def make_plan(app0=APP0, app1=APP1, sub=SUB, *, types=(0, 1, 3), language=0):
    """3-Modul-Container über hid30k.build_container, dann wie die CLI geprüft
    (parse_container: MD5) und verteilt (plan_from_container)."""
    rnd = random.Random(30)
    sections = [
        h.Section(0, types[0], 0, 0, 0, b"", "BT.dfu", (3, 6, 0, 0, 0), rnd.randbytes(app0)),
        h.Section(1, types[1], 1, 0, 0, b"", "vp.bin", (0, 0, 0, 0, 0), rnd.randbytes(app1)),
        h.Section(2, types[2], 1, 0, 0, b"", "sub.bin", (1, 0, 3, 5, 0), rnd.randbytes(sub)),
    ]
    blob = h.build_container("30K-mock-test", h.PID_30K_APP, sections)
    return h.plan_from_container(h.parse_container(blob), language_code=language)


def bounded(fn, timeout=20.0):
    """fn in einem Thread ausführen; hängt sie, schlägt der Test fehl statt zu hängen."""
    box = {}

    def target():
        try:
            box["result"] = fn()
        except BaseException as exc:          # noqa: BLE001 – wird unten ausgewertet
            box["error"] = exc

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise AssertionError(f"run_update hängt (> {timeout} s Echtzeit)")
    if "error" in box:
        raise box["error"]
    return box["result"]


class Hid30kAgainstMock(unittest.TestCase):
    def setUp(self):
        self.clock = VirtualClock()

    def make_sim(self, **cfg):
        cfg.setdefault("version_from_images", lambda imgs: bytes([3, 6, 0, 0, 0]) if 0 in imgs else None)
        self.sim = MockHid30k(clock=self.clock, **cfg)
        return self.sim

    def run_update(self, plan=None, sim=None):
        sim = sim or self.sim
        plan = plan or make_plan()
        return bounded(lambda: h.run_update(plan, sim.open, dry_run=False, sleep=self.clock.sleep))

    def reports(self, channel, op):
        return [r for ch, o, r in self.sim.commands if ch == channel and o == op]

    def assert_installed(self, plan):
        sim = self.sim
        app0, app1 = plan.app_sections
        sub = plan.sub_sections[0]
        self.assertEqual(sorted(sim.installed[HID_APP]), [app0.ident, app1.ident])
        for sec in (app0, app1):
            got = sim.installed[HID_APP][sec.ident]
            self.assertEqual(got.data, sec.data)
            self.assertEqual(got.crc, h.crc16_xmodem(sec.data))     # Host- und Simulator-CRC gleich
        got = sim.installed[HID_SUB][0]                              # 01 05 00 → ID 0
        self.assertEqual(got.data, sub.data)
        self.assertEqual(got.crc, h.crc16_xmodem(sub.data))
        return got

    def assert_all_closed(self):
        self.assertEqual(self.sim.open_handles(), [])

    # -- Gutfall ---------------------------------------------------------------

    def test_full_update_crc_path(self):
        sim = self.make_sim()
        plan = make_plan(language=4)
        result = self.run_update(plan)
        self.assertFalse(result["dry_run"])
        sub = self.assert_installed(plan)
        self.assertEqual((sub.host_crc, sub.blocks, sub.restarts, sub.block_crc_errors),
                         (h.crc16_xmodem(plan.sub_sections[0].data), SUB_BLOCKS, 0, 0))
        self.assertIsNone(sim.installed[HID_APP][0].host_crc)          # App-Weg ohne CRC
        # Reihenfolge je Gerät (Schritte 2–22)
        self.assertEqual(sim.opcodes(HID_SUB),
                         [0x01, 0x05] + [0x06, 0x5A] * SUB_BLOCKS + [0x5B, 0x07, 0x08])
        self.assertEqual(sim.opcodes(HID_APP),
                         [0x50, 0x52, 0x53, 0x50, 0x05] + [0x06] * 5 + [0x07, 0x05] + [0x06] * 3
                         + [0x07, 0x08, 0x59, 0x01])
        # Parameter
        self.assertEqual([r[2] for r in self.reports(HID_SUB, 0x05)], [0])
        self.assertEqual([r[2] for r in self.reports(HID_APP, 0x05)], [0, 1])
        self.assertEqual([r[2] for r in self.reports(HID_APP, 0x08) + self.reports(HID_SUB, 0x08)], [0, 0])
        self.assertTrue(all(r[2:4] == b"\x00\x02" for r in self.reports(HID_SUB, 0x5A) + self.reports(HID_SUB, 0x5B)))
        self.assertEqual(max(struct.unpack(">H", r[2:4])[0] for r in self.reports(HID_SUB, 0x06)), 58)
        self.assertEqual(max(struct.unpack(">H", r[2:4])[0] for r in self.reports(HID_APP, 0x06)), 1019)
        self.assertTrue(all(len(r) == 1023 and r[0] == 0x01 for _c, _o, r in sim.commands))
        # Zustand danach
        self.assertEqual(sim.language_codes, [4])
        self.assertEqual(sim.app_version, bytes([3, 6, 0, 0, 0]))
        self.assertEqual(sim.sub_version, bytes([1, 0, 3, 0, 0]))
        self.assertEqual((sim.reboots, sim.sub_resets), (1, 1))
        self.assertTrue(sim.app_firmware_valid)
        self.assertFalse(sim.update_mode)
        self.assertEqual(sim.present_pids(), [0x3110])
        self.assertAlmostEqual(self.clock.time(), 3 + 1 + 1 + 10 + 3 + 65)   # feste Wartezeiten der EXE
        self.assertIn("Version zweites Gerät: 1.0.3.0", result["steps"])
        self.assertIn("App-Version nach Update: 3.6.0.0", result["steps"])
        self.assertEqual(sim.warnings, [])
        self.assert_all_closed()

    def test_crc_path_decision_matches_device(self):
        """Host (hid30k.compare_version) und Simulator (eigener Vergleich)
        entscheiden gleich über den CRC-Pfad – sonst gäbe es Warnungen/Fehler."""
        for version, crc in (((1, 0, 2, 1, 0), True), ((1, 0, 2, 0, 0), False), ((1, 0, 1, 9, 0), False),
                             ((1, 0, 0, 7, 0), False), ((1, 1, 1, 0, 0), True), ((2, 0, 0, 0, 0), True)):
            with self.subTest(version=version):
                self.clock = VirtualClock()
                sim = self.make_sim(bootloader_version=bytes(version))
                plan = make_plan()
                self.run_update(plan)
                sub = self.assert_installed(plan)
                self.assertEqual(sim.opcodes(HID_SUB).count(0x5A), SUB_BLOCKS if crc else 0)
                self.assertEqual(sim.opcodes(HID_SUB).count(0x5B), 1 if crc else 0)
                self.assertEqual(sub.host_crc, h.crc16_xmodem(plan.sub_sections[0].data) if crc else None)
                self.assertEqual(sim.warnings, [])

    def test_no_commit_without_type0_section(self):
        sim = self.make_sim()
        plan = make_plan(types=(1, 1, 3))
        self.run_update(plan)
        self.assertNotIn(0x08, sim.opcodes(HID_APP))
        self.assertEqual(sim.reboots, 0)
        self.assertEqual(sorted(sim.completed[HID_APP]), [0, 1])     # empfangen, aber nicht installiert
        self.assertEqual(sim.installed[HID_APP], {})
        self.assertEqual(sim.opcodes(HID_APP)[-2:], [0x59, 0x01])
        self.assert_all_closed()

    def test_language_rejected_falls_back_to_zero(self):
        sim = self.make_sim(finish_accepts=frozenset({0}))
        self.run_update(make_plan(language=4))
        self.assertEqual(sim.language_codes, [4, 0])

    def test_dry_run_touches_nothing(self):
        sim = self.make_sim()
        result = h.run_update(make_plan(), sim.open, dry_run=True, sleep=self.clock.sleep)
        self.assertTrue(result["dry_run"])
        self.assertEqual((sim.commands, sim.handles), ([], []))
        self.assertEqual((result["sub_blocks"], result["app_blocks"]), (SUB_BLOCKS, 8))

    def test_sub_version_unreadable_uses_legacy_path(self):
        """Schritt 4: ohne Antwort auf 01 01 rechnet der Host mit 1.0.0.0 → Altpfad.
        Ein CRC-fähiges Sub-Gerät nimmt die Blöcke dann ohne 0x5A an (Annahme
        des Simulators; meldet es als Warnung)."""
        sim = self.make_sim()
        sim.drop_reply(HidOp.VERSION, channel=HID_SUB)
        result = self.run_update()
        self.assertIn("Version zweites Gerät: 1.0.0.0", result["steps"])
        self.assertNotIn(0x5A, sim.opcodes(HID_SUB))
        self.assertEqual(sim.installed[HID_SUB][0].host_crc, None)
        self.assertTrue(sim.warnings and all("ohne 0x5A" in w for w in sim.warnings))

    # -- Block-CRC (0x5A) --------------------------------------------------------

    def test_block_crc_error_resends_block(self):
        sim = self.make_sim()
        sim.corrupt_block(block=2)                     # Block 2 kommt verfälscht an
        plan = make_plan()
        self.run_update(plan)
        sub = self.assert_installed(plan)
        self.assertEqual((sub.block_crc_errors, sub.restarts), (1, 0))
        ops = sim.opcodes(HID_SUB)
        self.assertEqual((ops.count(0x06), ops.count(0x5A), ops.count(0x5B)), (SUB_BLOCKS + 1, SUB_BLOCKS + 1, 1))
        blocks = self.reports(HID_SUB, 0x06)
        self.assertEqual(blocks[2], blocks[3])         # derselbe Block noch einmal
        self.assertEqual(sim.warnings, [])
        self.assert_all_closed()

    def test_block_crc_rejected_three_times(self):
        sim = self.make_sim()
        sim.fail_status(HidOp.BLOCK_CRC, block=4, times=3)
        plan = make_plan()
        self.run_update(plan)
        self.assertEqual(self.assert_installed(plan).block_crc_errors, 3)
        self.assertEqual(sim.opcodes(HID_SUB).count(0x06), SUB_BLOCKS + 3)

    def test_block_crc_never_ok_aborts_before_app(self):
        sim = self.make_sim()
        sim.fail_status(HidOp.BLOCK_CRC, block=1, times=None)
        with self.assertRaisesRegex(h.Hid30kError, "Block-CRC"):
            self.run_update()
        self.assertEqual(sim.opcodes(HID_SUB).count(0x06), 1 + h.BLOCK_RETRIES)
        self.assertNotIn(0x07, sim.opcodes(HID_SUB))
        self.assertEqual(sim.opcodes(HID_APP), [0x50])  # App-Sektionen nie begonnen
        self.assertTrue(sim.app_firmware_valid)
        self.assertEqual(sim.installed, {HID_APP: {}, HID_SUB: {}})
        self.assert_all_closed()

    def test_crc_byte_order_big_endian_device_aborts_safely(self):
        """Offene Frage §9: Erwartet das Gerät die CRC Big-Endian, scheitert schon Block 0 –
        vor jedem Byte an die App."""
        sim = self.make_sim(crc_byte_order="be")
        with self.assertRaises(h.Hid30kError):
            self.run_update()
        self.assertEqual(sim.opcodes(HID_APP), [0x50])
        self.assertTrue(sim.app_firmware_valid)

    # -- Gesamt-CRC (0x5B) -------------------------------------------------------

    def test_total_crc_error_restarts_section(self):
        sim = self.make_sim()
        sim.corrupt_flash(block=3)                     # Block 3 falsch gespeichert
        plan = make_plan()
        self.run_update(plan)
        sub = self.assert_installed(plan)
        self.assertEqual((sub.restarts, sub.block_crc_errors), (1, 0))
        ops = sim.opcodes(HID_SUB)
        self.assertEqual((ops.count(0x05), ops.count(0x06), ops.count(0x5B)), (1, 2 * SUB_BLOCKS, 2))
        self.assertEqual(sim.warnings, [])
        self.assert_all_closed()

    def test_total_crc_ok_on_sixth_attempt(self):
        sim = self.make_sim()
        sim.fail_status(HidOp.TOTAL_CRC, times=5)
        plan = make_plan()
        self.run_update(plan)
        self.assertEqual(self.assert_installed(plan).restarts, 5)
        self.assertEqual(sim.opcodes(HID_SUB).count(0x5B), 6)

    def test_total_crc_six_failures_abort(self):
        sim = self.make_sim()
        sim.fail_status(HidOp.TOTAL_CRC, times=None)
        with self.assertRaisesRegex(h.Hid30kError, "6 Versuchen"):
            self.run_update()
        ops = sim.opcodes(HID_SUB)
        self.assertEqual((ops.count(0x5B), ops.count(0x06)), (h.SECTION_TRIES, h.SECTION_TRIES * SUB_BLOCKS))
        self.assertNotIn(0x07, ops)
        self.assertNotIn(0x08, ops)
        self.assertEqual(sim.opcodes(HID_APP), [0x50])
        self.assertTrue(sim.app_firmware_valid)
        self.assertEqual(sim.installed, {HID_APP: {}, HID_SUB: {}})
        self.assert_all_closed()

    # -- Trennen / Stille ---------------------------------------------------------

    def test_disconnect_in_section0_raises(self):
        sim = self.make_sim()
        sim.disconnect_on(HidOp.BLOCK, channel=HID_APP, image=0, block=2)
        plan = make_plan()
        with self.assertRaises(OSError) as cm:
            self.run_update(plan)
        self.assertEqual(cm.exception.errno, errno.ENODEV)
        self.assertLess(self.clock.time(), 30.0)       # sofort, ohne auf Timeouts zu warten
        self.assertEqual(sim.opcodes(HID_APP)[-1], 0x06)
        self.assertEqual(sim.present_pids(), [])
        self.assertEqual(sim.installed[HID_APP], {})
        self.assertEqual(sim.installed[HID_SUB][0].data, plan.sub_sections[0].data)   # Sub war schon fertig
        self.assertFalse(sim.app_firmware_valid)
        self.assert_all_closed()
        sim.replug()
        self.assertEqual(sim.present_pids(), [0x3120])  # [Annahme] nur noch das zweite Gerät

    def test_disconnect_after_block_raises(self):
        sim = self.make_sim()
        sim.disconnect_on(HidOp.BLOCK, channel=HID_APP, image=0, block=1, phase="after")
        with self.assertRaises(OSError) as cm:
            self.run_update()
        self.assertEqual(cm.exception.errno, errno.ENODEV)
        self.assert_all_closed()

    def test_device_stops_answering_in_section0(self):
        sim = self.make_sim()
        sim.drop_reply(HidOp.BLOCK, channel=HID_APP, image=0, block=2)
        with self.assertRaisesRegex(h.Hid30kError, "keine Antwort"):
            self.run_update()
        self.assertGreaterEqual(self.clock.time(), 18 + h.READ_TIMEOUT)
        self.assert_all_closed()

    def test_disconnect_during_sub_section_raises(self):
        sim = self.make_sim()
        sim.disconnect_on(HidOp.BLOCK_CRC, channel=HID_SUB, block=3)
        with self.assertRaises(OSError):
            self.run_update()
        self.assertTrue(sim.app_firmware_valid)         # App noch unberührt
        self.assert_all_closed()

    def test_sub_reset_without_reply_aborts(self):
        """Schritt 11: Antwortet 0x3120 nicht mehr auf 01 08 00, bricht der Host ab
        (die EXE meldet dann [12]).  Weil die EXE in der Praxis funktioniert,
        quittiert das echte Gerät 0x08 offenbar vor dem Reset."""
        sim = self.make_sim(reset_sends_reply=False)
        with self.assertRaisesRegex(h.Hid30kError, "0x08"):
            self.run_update()
        self.assertEqual(sim.opcodes(HID_APP), [0x50, 0x52])
        self.assert_all_closed()


if __name__ == "__main__":
    unittest.main()
