"""Tests für sdm_linux.devices, tools/gen_devices.py und sdm_linux.hidraw.

Besteht ohne angeschlossenes Sena-Gerät.  Der Abgleich Tabelle ↔ INF läuft
nur, wenn die INF der Windows-App gefunden wird (``$SDM_INF`` oder
Wine-Standardpfad).
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

if not sys.platform.startswith("linux"):
    raise unittest.SkipTest("Geräteerkennung über sysfs/hidraw gibt es nur unter Linux")

from sdm_linux import devices as d  # noqa: E402
from sdm_linux import hidraw  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _load_generator():
    spec = importlib.util.spec_from_file_location("gen_devices", ROOT / "tools" / "gen_devices.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["gen_devices"] = mod
    spec.loader.exec_module(mod)
    return mod


gen = _load_generator()

SAMPLE_INF = """\
; Beispiel
[Version]
Signature="$Windows NT$"
DriverVer=11/27/2020,2.5.5.9

[CSR]
%30K.DeviceDesc%=CSRBC.Inst,               USB\\VID_092b&PID_3111 ; Sena ...30K
%Solo.DeviceDesc%=CSRBC.Inst,              USB\\VID_092b&PID_4010 ; Sena ...Solo
%SoloDFU.DeviceDesc%=CSRBC.Inst,           USB\\VID_092b&PID_C010 ; Sena ...Solo DFU
%BlueCoreDFU.DeviceDesc%=CSRBC.Inst,       USB\\VID_0A12&PID_ffff ; CSR ...sira DFU

[CSR.NTamd64]
%30K.DeviceDesc%=CSRBC.Inst.NTamd64,       USB\\VID_092b&PID_3111 ; Sena ...30K

[Strings]
30K.DeviceDesc="Sena 30K"
Solo.DeviceDesc="Sena Solo"
SoloDFU.DeviceDesc ="Sena Solo DFU"
BlueCoreDFU.DeviceDesc="CSR BlueCore in DFU mode"
"""


class ModelTableTest(unittest.TestCase):
    def test_30k_present(self):
        m = d.lookup(0x092B, 0x3111)
        self.assertIsNotNone(m)
        self.assertEqual(m.name, "Sena 30K")
        self.assertEqual(m.key, "30K")
        self.assertEqual(m.brand, "Sena")
        self.assertFalse(m.dfu)
        self.assertEqual(d.model_name(0x092B, 0x3111), "Sena 30K")
        self.assertIn((0x092B, 0x3111), d.PRIMARY_MODELS)

    def test_table_sanity(self):
        self.assertGreater(len(d.MODELS), 100)
        for (vid, pid), m in d.MODELS.items():
            self.assertEqual((m.vid, m.pid), (vid, pid))
            self.assertIn(vid, d.KNOWN_VIDS)
            self.assertTrue(0 <= pid <= 0xFFFF)
            self.assertTrue(m.name)
            self.assertTrue(m.key)
        all_ids = [(v, p) for v, p, *_ in (*d._RAW_MODELS, *d._EXE_MODELS)]
        self.assertEqual(len(all_ids), len(set(all_ids)), "doppelte (VID, PID) in der Tabelle")
        self.assertEqual(len(d.MODELS), len(all_ids))

    def test_exe_models_30k_hid(self):
        # 30K-HID-PIDs aus der EXE-Analyse (research/exe-other-paths.md)
        self.assertEqual(d.lookup(0x092B, 0x3110).base_key, "30K")
        self.assertTrue(d.lookup(0x092B, 0x3120).dfu)
        self.assertEqual(d.lookup(0x092B, 0x3120).base_key, "30K")
        self.assertEqual(d.lookup(0x092B, 0x3211).base_key, "30KV2")
        self.assertEqual(d.lookup(0x092B, 0x3220).base_key, "30KV2")
        self.assertIn((0x092B, 0x3110), d.PRIMARY_MODELS)

    def test_dfu_flags(self):
        self.assertTrue(d.lookup(0x092B, 0xC010).dfu)          # Solo DFU
        self.assertTrue(d.lookup(0x092B, 0xFFFF).dfu)          # generisch
        self.assertTrue(d.lookup(0x0A12, 0xFFFF).dfu)          # CSR DFU
        self.assertFalse(d.lookup(0x0A12, 0x0001).dfu)
        self.assertTrue(d.lookup(0x0A12, 0x0001).generic)
        self.assertEqual(d.lookup(0x092B, 0xC010).base_key, "Solo")

    def test_unknown(self):
        self.assertIsNone(d.lookup(0x092B, 0x0000))
        self.assertIn("unbekannt", d.model_name(0x1234, 0x5678))

    def test_find_by_name(self):
        # 0x3111 laut INF, 0x3110 laut EXE (HID) – beide sind der 30K
        self.assertEqual(sorted(m.pid for m in d.find_by_name("30k") if m.key == "30K"),
                         [0x3110, 0x3111])
        self.assertEqual(d.find_by_name(""), [])
        self.assertTrue(all("solo" in m.name.lower() or "solo" in m.key.lower() for m in d.find_by_name("solo")))

    def test_is_candidate(self):
        self.assertTrue(d.is_candidate(0x092B, 0x3111))
        self.assertTrue(d.is_candidate(0x092B, 0x1234))   # unbekannte Sena-PID
        self.assertTrue(d.is_candidate(0x0A12, 0xFFFF))
        self.assertFalse(d.is_candidate(0x0A12, 0x0001))  # generischer CSR-Dongle
        self.assertFalse(d.is_candidate(0x04CA, 0x3015))

    def test_dfu_pid_candidates(self):
        # Der echte 30K-Bootloader (0x3120, aus der EXE) steht vorn.
        self.assertEqual(d.dfu_pid_candidates(0x3111),
                         [(0x092B, 0x3120), (0x092B, 0xB111), (0x092B, 0xFFFF), (0x0A12, 0xFFFF)])
        self.assertEqual(d.dfu_pid_candidates(0x3110)[0], (0x092B, 0x3120))
        self.assertEqual(d.dfu_pid_candidates(0x3211)[0], (0x092B, 0x3220))
        solo = d.dfu_pid_candidates(0x4010)
        self.assertEqual(solo[0], (0x092B, 0xC010))       # aus der INF
        self.assertEqual(len(solo), len(set(solo)))
        nolan = d.dfu_pid_candidates(0x6021)              # INF-Paar weicht von |0x8000 ab
        self.assertEqual(nolan[0], (0x092B, 0xE020))
        self.assertIn((0x092B, 0xE021), nolan)
        self.assertEqual(d.dfu_pid_candidates(0xC010), [(0x092B, 0xC010)])


class GeneratorTest(unittest.TestCase):
    def test_parse_sample(self):
        models, ver = gen.parse_inf(SAMPLE_INF)
        self.assertEqual(ver, "11/27/2020,2.5.5.9")
        by_id = {(m.vid, m.pid): m for m in models}
        self.assertEqual(len(models), 4)
        self.assertEqual(by_id[(0x092B, 0x3111)].name, "Sena 30K")
        self.assertEqual(by_id[(0x092B, 0xC010)].name, "Sena Solo DFU")
        self.assertTrue(by_id[(0x092B, 0xC010)].dfu)
        self.assertEqual(by_id[(0x0A12, 0xFFFF)].brand, "CSR")
        self.assertEqual([(m.vid, m.pid) for m in models], sorted(by_id))

    def test_encodings(self):
        ascii_bytes = SAMPLE_INF.replace("\n", "\r\n").encode("ascii")
        variants = {
            "ascii": ascii_bytes,
            "utf8-bom": b"\xef\xbb\xbf" + ascii_bytes,
            "utf16-bom": SAMPLE_INF.encode("utf-16"),
            "utf16le": SAMPLE_INF.encode("utf-16-le"),
            # 8-Bit-Datei fälschlich als UTF-16LE gelesen und als UTF-8 gespeichert
            "mojibake": ascii_bytes.decode("utf-16-le", "surrogatepass").encode("utf-8", "surrogatepass"),
        }
        expected, _ = gen.parse_inf(SAMPLE_INF)
        for name, raw in variants.items():
            with self.subTest(encoding=name):
                models, _ = gen.parse_inf(gen.decode_inf_bytes(raw))
                self.assertEqual(models, expected)

    def test_render_and_replace(self):
        models, ver = gen.parse_inf(SAMPLE_INF)
        block = gen.render_block(models, ver, "x.inf")
        self.assertTrue(block.startswith(gen.BEGIN_MARKER))
        self.assertTrue(block.endswith(gen.END_MARKER))
        ns: dict = {}
        exec(block, ns)  # der Block muss gültiges Python sein
        self.assertEqual(len(ns["_RAW_MODELS"]), 4)
        src = f"a = 1\n{gen.BEGIN_MARKER}\nalt\n{gen.END_MARKER}\nb = 2\n"
        out = gen.replace_block(src, block)
        self.assertIn("a = 1", out)
        self.assertIn("b = 2", out)
        self.assertNotIn("\nalt\n", out)

    def test_table_matches_inf(self):
        inf = gen.find_default_inf()
        if inf is None or not inf.is_file():
            self.skipTest("SenaBluetoothDeviceUSB.inf nicht gefunden (SDM_INF setzen)")
        models, ver = gen.parse_inf(gen.read_inf_text(inf))
        self.assertEqual(ver, d.INF_DRIVER_VER)
        self.assertEqual(
            [(m.vid, m.pid, m.key, m.name, m.brand, m.dfu) for m in models],
            list(d._RAW_MODELS),
            "devices.py ist veraltet – tools/gen_devices.py --write ausführen",
        )


class DetectTest(unittest.TestCase):
    def test_detect_sena_only(self):
        found = d.detect()
        self.assertIsInstance(found, list)
        for dev in found:
            self.assertIn(dev.vid, d.KNOWN_VIDS)
            self.assertIsInstance(d.format_device(dev), str)

    def test_detect_all_vendors(self):
        found = d.detect(include_all=True)
        self.assertIsInstance(found, list)
        for dev in found:
            with self.subTest(dev=dev.usb_id):
                self.assertTrue(dev.usbfs_path.startswith("/dev/bus/usb/"))
                self.assertIn(dev.mode, ("normal", "dfu"))
                self.assertIsInstance(dev.kernel_drivers, dict)
                self.assertIsInstance(dev.hints(), list)
                text = d.format_device(dev)
                self.assertIn(dev.usb_id, text)
                data = dev.to_dict()
                self.assertEqual(data["usb_id"], dev.usb_id)
                for itf in dev.interfaces:
                    self.assertRegex(itf.class_triple, r"^[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{2}$")

    def test_sysfs_fallback_matches_libusb(self):
        via_libusb = {(x.bus, x.address, x.vid, x.pid) for x in d.detect(include_all=True)}
        via_sysfs = {(x.bus, x.address, x.vid, x.pid) for x in d._detect_sysfs(None)}
        self.assertEqual(via_libusb, via_sysfs)

    def test_btusb_hint(self):
        dev = d.DetectedDevice(
            bus=1, address=9, port_path="1-2", vid=0x092B, pid=0x3111, name="Sena 30K",
            model=d.lookup(0x092B, 0x3111), usbfs_path="/dev/bus/usb/001/009",
            interfaces=[
                d.InterfaceInfo(0, 0, 0xE0, 0x01, 0x01, "Bluetooth (HCI)", "btusb"),
                d.InterfaceInfo(1, 0, 0xE0, 0x01, 0x01, "Bluetooth (HCI)", "btusb"),
                d.InterfaceInfo(2, 0, 0xFE, 0x01, 0x01, "DFU (Runtime)", None),
            ],
        )
        self.assertEqual(dev.btusb_bound, [0, 1])
        self.assertTrue(dev.has_dfu_runtime)
        self.assertEqual(dev.mode, "normal")
        hints = " ".join(dev.hints())
        self.assertIn("btusb", hints)
        self.assertIn("udev", hints)
        self.assertIn("DFU-IDs", d.format_device(dev))

    def test_version_to_bcd(self):
        self.assertEqual(d._version_to_bcd(" 2.00"), 0x0200)
        self.assertEqual(d._version_to_bcd(" 2.10"), 0x0210)
        self.assertEqual(d._version_to_bcd("3.20"), 0x0320)
        self.assertEqual(d._version_to_bcd(None), 0)


class HidrawTest(unittest.TestCase):
    def test_ioctl_numbers(self):
        # Referenzwerte aus linux/hidraw.h (x86_64)
        self.assertEqual(hidraw.HIDIOCGRDESCSIZE, 0x80044801)
        self.assertEqual(hidraw.HIDIOCGRDESC, 0x90044802)
        self.assertEqual(hidraw.HIDIOCGRAWINFO, 0x80084803)
        self.assertEqual(hidraw.HIDIOCGRAWNAME(256), 0x81004804)
        self.assertEqual(hidraw.HIDIOCSFEATURE(64), 0xC0404806)
        self.assertEqual(hidraw.HIDIOCGFEATURE(64), 0xC0404807)
        self.assertEqual(hidraw.HIDIOCGINPUT(64), 0xC040480A)
        self.assertEqual(hidraw.HIDIOCSOUTPUT(64), 0xC040480B)
        with self.assertRaises(ValueError):
            hidraw.HIDIOCGFEATURE(1 << 14)

    def test_find_hidraw(self):
        nodes = hidraw.find_hidraw()
        self.assertIsInstance(nodes, list)
        for n in nodes:
            self.assertTrue(n.devnode.startswith("/dev/hidraw"))
            self.assertTrue(0 <= n.vendor_id <= 0xFFFF)
        self.assertEqual(hidraw.find_hidraw(0x092B, 0x3111), [])  # kein Sena-HID angeschlossen
        if nodes:
            first = nodes[0]
            same = hidraw.find_hidraw(first.vendor_id, first.product_id)
            self.assertIn(first, same)

    def test_find_hidraw_missing_root(self):
        self.assertEqual(hidraw.find_hidraw(sysfs_root="/nonexistent/hidraw"), [])


if __name__ == "__main__":
    unittest.main()
