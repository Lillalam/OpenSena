"""Tests für sdm_linux.usbcore.

Rein lesend: echte Enumeration über libusb, Deskriptoren, sysfs-Abgleich.
Besteht auch ohne angeschlossenes Sena-Gerät (und ohne Schreibrechte auf
/dev/bus/usb).  Fehlt libusb komplett, werden die Hardware-Tests übersprungen.
"""

from __future__ import annotations

import os
import pickle
import time
import unittest

from sdm_linux import usbcore as u

try:
    u.get_lib()
    HAVE_LIBUSB = True
except u.LibUSBUnavailable:
    HAVE_LIBUSB = False

# eine VID/PID, die es garantiert nicht gibt (VID 0xFFFF ist reserviert)
NONEXISTENT = (0xFFFF, 0xFFFE)


class ErrorMappingTest(unittest.TestCase):
    def test_from_code_subclasses(self):
        cases = {
            -1: u.USBIOError, -2: u.USBInvalidParamError, -3: u.USBAccessError,
            -4: u.USBNoDeviceError, -5: u.USBNotFoundError, -6: u.USBBusyError,
            -7: u.USBTimeoutError, -8: u.USBOverflowError, -9: u.USBPipeError,
            -10: u.USBInterruptedError, -11: u.USBNoMemError, -12: u.USBNotSupportedError,
            -99: u.USBOtherError,
        }
        for code, cls in cases.items():
            err = u.USBError.from_code(code, "test")
            self.assertIs(type(err), cls)
            self.assertIsInstance(err, u.USBError)
            self.assertEqual(err.code, code)
            self.assertTrue(err.name.startswith("LIBUSB_ERROR_"), err.name)
            self.assertIn(err.name, str(err))
            self.assertIn("test", str(err))

    def test_builtin_exception_compat(self):
        self.assertIsInstance(u.USBError.from_code(-7), TimeoutError)
        self.assertIsInstance(u.USBError.from_code(-3), PermissionError)
        self.assertIsInstance(u.USBError.from_code(-5), LookupError)
        self.assertIsInstance(u.USBError.from_code(-2), ValueError)
        with self.assertRaises(TimeoutError):
            raise u.USBError.from_code(u.LIBUSB_ERROR_TIMEOUT, "bulk_transfer")

    def test_unknown_code(self):
        err = u.USBError.from_code(-1234)
        self.assertIs(type(err), u.USBError)
        self.assertIn("-1234", err.name)

    def test_pickle_roundtrip(self):
        err = u.USBError.from_code(-9, "control_transfer")
        clone = pickle.loads(pickle.dumps(err))
        self.assertIs(type(clone), u.USBPipeError)
        self.assertEqual(clone.code, -9)
        self.assertEqual(clone.function, "control_transfer")

    @unittest.skipUnless(HAVE_LIBUSB, "libusb-1.0 nicht verfügbar")
    def test_names_match_libusb(self):
        lib = u.get_lib()
        for code, name in u.ERROR_NAMES.items():
            if code == u.LIBUSB_SUCCESS:  # libusb: "LIBUSB_SUCCESS / LIBUSB_TRANSFER_COMPLETED"
                continue
            self.assertEqual(lib.libusb_error_name(code).decode(), name)


class HelperTest(unittest.TestCase):
    def test_bcd(self):
        self.assertEqual(u.bcd_to_str(0x0200), "2.00")
        self.assertEqual(u.bcd_to_str(0x0110), "1.10")
        self.assertEqual(u.bcd_to_str(0x1234), "12.34")

    def test_class_names(self):
        self.assertEqual(u.class_name(0xE0, 0x01, 0x01), "Bluetooth (HCI)")
        self.assertEqual(u.class_name(0xFE, 0x01, 0x01), "DFU (Runtime)")
        self.assertEqual(u.class_name(0xFE, 0x01, 0x02), "DFU (DFU-Modus)")
        self.assertEqual(u.class_name(0x03), "HID")
        self.assertIn("0x42", u.class_name(0x42))

    def test_endpoint_properties(self):
        ep = u.EndpointDescriptor(address=0x81, attributes=0x03, max_packet_size=16, interval=1)
        self.assertTrue(ep.is_in)
        self.assertEqual(ep.number, 1)
        self.assertEqual(ep.direction, "IN")
        self.assertEqual(ep.transfer_type, u.TRANSFER_TYPE_INTERRUPT)
        self.assertEqual(ep.transfer_type_name, "interrupt")
        ep2 = u.EndpointDescriptor(address=0x02, attributes=0x02, max_packet_size=64, interval=0)
        self.assertFalse(ep2.is_in)
        self.assertEqual(ep2.transfer_type_name, "bulk")


@unittest.skipUnless(HAVE_LIBUSB, "libusb-1.0 nicht verfügbar")
class EnumerationTest(unittest.TestCase):
    def setUp(self):
        self.ctx = u.Context()

    def tearDown(self):
        self.ctx.close()

    def test_version(self):
        major, minor, micro, _nano = u.libusb_version()
        self.assertEqual(major, 1)
        self.assertGreaterEqual(minor, 0)
        self.assertGreaterEqual(micro, 0)

    def test_devices_and_descriptors(self):
        devs = self.ctx.devices()
        self.assertIsInstance(devs, list)
        for dev in devs:
            with self.subTest(dev=repr(dev)):
                d = dev.descriptor
                self.assertTrue(0 <= d.vendor_id <= 0xFFFF)
                self.assertTrue(0 <= d.product_id <= 0xFFFF)
                self.assertIn(d.max_packet_size0, (8, 16, 32, 64, 9))  # 9 = 2^9 bei SuperSpeed
                self.assertGreaterEqual(dev.bus, 1)
                self.assertGreaterEqual(dev.address, 1)
                self.assertTrue(dev.usbfs_path.startswith("/dev/bus/usb/"))
                self.assertIsInstance(dev.speed_name, str)
                for i in range(d.num_configurations):
                    cfg = dev.config_descriptor(i)
                    self.assertEqual(len(cfg.interfaces), cfg.num_interfaces)
                    self.assertGreaterEqual(cfg.total_length, 9)
                    for alt in cfg.altsettings():
                        self.assertIsInstance(alt.class_name, str)
                        for ep in alt.endpoints:
                            self.assertNotEqual(ep.number, 0)  # EP0 steht nie im Deskriptor
                            self.assertIn(ep.transfer_type, (0, 1, 2, 3))
                dev.close()
                self.assertTrue(dev.closed)
                dev.close()  # idempotent
                # Basisdaten bleiben nach close lesbar
                self.assertEqual(dev.vendor_id, d.vendor_id)
                with self.assertRaises(u.USBError):
                    dev.config_descriptor(0)

    def test_sysfs_consistency(self):
        for dev in self.ctx.devices():
            sysfs = dev.sysfs_path
            if not sysfs:
                continue
            with self.subTest(dev=repr(dev)):
                with open(os.path.join(sysfs, "idVendor")) as fh:
                    self.assertEqual(int(fh.read(), 16), dev.vendor_id)
                with open(os.path.join(sysfs, "idProduct")) as fh:
                    self.assertEqual(int(fh.read(), 16), dev.product_id)
                with open(os.path.join(sysfs, "busnum")) as fh:
                    self.assertEqual(int(fh.read()), dev.bus)
                with open(os.path.join(sysfs, "devnum")) as fh:
                    self.assertEqual(int(fh.read()), dev.address)
                strings = dev.cached_strings()
                self.assertEqual(set(strings), {"manufacturer", "product", "serial"})
                prod_file = os.path.join(sysfs, "product")
                if os.path.exists(prod_file) and strings["product"] is not None:
                    with open(prod_file) as fh:
                        self.assertEqual(fh.read().strip(), strings["product"])
                drivers = dev.interface_drivers()
                self.assertIsInstance(drivers, dict)
                for num, drv in drivers.items():
                    self.assertIsInstance(num, int)
                    self.assertTrue(drv is None or isinstance(drv, str))

    def test_find_filters(self):
        self.assertEqual(self.ctx.find(*NONEXISTENT), [])
        self.assertEqual(self.ctx.find(0x092B, {0x3111, 0xFFFF}, predicate=lambda d: False), [])
        devs = self.ctx.devices()
        if not devs:
            self.skipTest("keine USB-Geräte sichtbar")
        first = devs[0]
        found = self.ctx.find(first.vendor_id, first.product_id)
        self.assertTrue(any((d.bus, d.address) == (first.bus, first.address) for d in found))
        with self.assertRaises(u.USBNotFoundError):
            self.ctx.find_one(*NONEXISTENT)

    def test_open_readonly_descriptor_if_permitted(self):
        """Öffnen gelingt nur mit Schreibrecht auf usbfs; dann rein lesend
        GET_DESCRIPTOR(DEVICE) prüfen.  Sonst muss USBAccessError kommen."""
        devs = self.ctx.devices()
        if not devs:
            self.skipTest("keine USB-Geräte sichtbar")
        for dev in devs:
            try:
                h = dev.open()
            except u.USBAccessError:
                self.assertFalse(dev.has_write_access())
                continue
            with h:
                raw = h.get_descriptor(u.DT_DEVICE, 0, 0, 18)
                self.assertEqual(len(raw), 18)
                self.assertEqual(raw[1], u.DT_DEVICE)
                self.assertEqual(int.from_bytes(raw[8:10], "little"), dev.vendor_id)
                self.assertEqual(int.from_bytes(raw[10:12], "little"), dev.product_id)
                with self.assertRaises(u.USBInvalidParamError):
                    h.control_transfer(0x80, 0x06, 0x10000, 0, 18)
            self.assertTrue(h.closed)
            return
        self.skipTest("kein Gerät mit Schreibrecht – Öffnen korrekt mit USBAccessError abgelehnt")

    def test_wait_for_device_timeout(self):
        t0 = time.monotonic()
        with self.assertRaises(u.DeviceWaitTimeout):
            self.ctx.wait_for_device(*NONEXISTENT, timeout=0.3, interval=0.05)
        self.assertLess(time.monotonic() - t0, 3.0)
        with self.assertRaises(TimeoutError):  # DeviceWaitTimeout ist ein TimeoutError
            u.wait_for_device(*NONEXISTENT, timeout=0.1, interval=0.05, context=self.ctx)

    def test_wait_for_present_device_and_ignore(self):
        devs = self.ctx.devices()
        if not devs:
            self.skipTest("keine USB-Geräte sichtbar")
        target = devs[0]
        same = [d for d in devs if (d.vendor_id, d.product_id) == (target.vendor_id, target.product_id)]
        found = self.ctx.wait_for_device(target.vendor_id, target.product_id, timeout=1.0)
        self.assertEqual((found.vendor_id, found.product_id), (target.vendor_id, target.product_id))
        # mit port_path-Filter
        found2 = self.ctx.wait_for_device(target.vendor_id, [target.product_id], timeout=1.0,
                                          port_path=target.port_path)
        self.assertEqual(found2.port_path, target.port_path)
        # alle Instanzen ignorieren -> Timeout (simuliert "auf Re-Enumeration warten")
        with self.assertRaises(u.DeviceWaitTimeout):
            self.ctx.wait_for_device(target.vendor_id, target.product_id, timeout=0.2,
                                     interval=0.05, ignore=same)

    def test_wait_for_device_gone(self):
        # ein nicht existierendes Bus/Adress-Paar ist sofort "weg"
        self.ctx.wait_for_device_gone((250, 250), timeout=0.5)
        devs = self.ctx.devices()
        if not devs:
            self.skipTest("keine USB-Geräte sichtbar")
        with self.assertRaises(u.DeviceWaitTimeout):
            self.ctx.wait_for_device_gone(devs[0], timeout=0.2, interval=0.05)


@unittest.skipUnless(HAVE_LIBUSB, "libusb-1.0 nicht verfügbar")
class ContextLifecycleTest(unittest.TestCase):
    def test_context_manager_closes(self):
        with u.Context() as ctx:
            devs = ctx.devices()
            self.assertFalse(ctx.closed)
        self.assertTrue(ctx.closed)
        for dev in devs:
            self.assertTrue(dev.closed)
        with self.assertRaises(u.USBError):
            ctx.devices()
        ctx.close()  # idempotent

    def test_debug_level(self):
        with u.Context(debug=u.LOG_LEVEL_NONE) as ctx:
            ctx.set_debug(u.LOG_LEVEL_NONE)

    def test_many_contexts(self):
        for _ in range(20):
            with u.Context() as ctx:
                for dev in ctx.devices():
                    dev.active_config_descriptor() if dev.descriptor.num_configurations else None

    def test_capabilities(self):
        self.assertIsInstance(u.has_capability(u.CAP_HAS_CAPABILITY), bool)
        self.assertTrue(u.has_capability(u.CAP_HAS_CAPABILITY))


if __name__ == "__main__":
    unittest.main()
