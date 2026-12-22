"""Selbsttests für tests/mockdev.py (CSR-USB-Simulator und HID-Simulator).

Ausführen:  python3 -m unittest discover -s tests -v
"""

import errno
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mockdev as m  # noqa: E402
from mockdev import (  # noqa: E402
    HID_APP, HID_SUB, BccmdStatus, BccmdType, DfuRequest, DfuState, DfuStatus, HidOp, MockCsrDevice,
    MockHid30k,
    MockUsbBus, PsStores, USBBusyError, USBInvalidParamError, USBNoDeviceError, USBNotFoundError,
    USBPipeError, USBTimeoutError, Varid, VirtualClock,
)

VID, PID_RT, PID_DFU = 0x092B, 0x3111, 0xFFFF
RT_IF, DFU_IF = 2, 0


# ---------------------------------------------------------------------------
# Host-Hilfen (spec-konformer DFU-Host, BCCMD-Host)
# ---------------------------------------------------------------------------

def dfu_out(h, req, value=0, data=b"", iface=DFU_IF):
    return h.control_transfer(0x21, req, value, iface, data)


def dfu_in(h, req, length, value=0, iface=DFU_IF):
    return h.control_transfer(0xA1, req, value, iface, length)


def getstatus(h, iface=DFU_IF):
    return m.parse_dfu_status(dfu_in(h, DfuRequest.GETSTATUS, 6, iface=iface))


def wait_until(h, clock, states):
    """GETSTATUS-Schleife, die bwPollTimeout respektiert."""
    for _ in range(100):
        st = getstatus(h)
        if st.state in states:
            return st
        clock.sleep(st.poll_timeout_ms / 1000.0)
    raise AssertionError("Zustand nicht erreicht")


def download(h, clock, image, size=1023, zero_length=True):
    blk = 0
    for off in range(0, len(image), size):
        dfu_out(h, DfuRequest.DNLOAD, blk, image[off:off + size])
        st = wait_until(h, clock, (DfuState.DFU_DNLOAD_IDLE, DfuState.DFU_ERROR))
        if st.state == DfuState.DFU_ERROR:
            return st, blk
        blk += 1
    if zero_length:
        dfu_out(h, DfuRequest.DNLOAD, blk, b"")
    return None, blk


def manifest(h, clock):
    return wait_until(h, clock, (DfuState.DFU_MANIFEST_WAIT_RESET, DfuState.DFU_IDLE, DfuState.DFU_ERROR))


def new_dev(**kw):
    clock = VirtualClock()
    dev = MockCsrDevice(clock=clock, **kw)
    return dev, MockUsbBus(dev), clock


def enter_dfu(tc, dev, bus):
    h = bus.open_device(VID, PID_RT)
    h.claim_interface(RT_IF)
    dfu_out(h, DfuRequest.DETACH, 1000, iface=RT_IF)
    tc.assertEqual(getstatus(h, RT_IF).state, DfuState.APP_DETACH)
    with tc.assertRaises(USBNotFoundError):
        h.reset()
    info = bus.wait_for_device(VID, PID_DFU, timeout=5)
    h = info.open()
    h.claim_interface(DFU_IF)
    return h


def open_hci(h):
    h.detach_kernel_driver(0)
    h.claim_interface(0)


def bccmd(h, cmd_type, varid, payload=b"", seq=1, **kw):
    h.control_transfer(0x20, 0, 0, 0, m.build_bccmd_command(cmd_type, varid, seq, payload, **kw))
    return m.parse_bccmd_event(h.interrupt_transfer(0x81, 255, 100))


def ps_get(h, key, length, stores=0, seq=1):
    pdu = bccmd(h, BccmdType.GETREQ, Varid.PS, m.ps_get_payload(key, length, stores), seq)
    w = pdu.words()
    return pdu.status, w[1], w[3:3 + min(w[1], length)]


def ps_set(h, key, words, stores=0, seq=1):
    return bccmd(h, BccmdType.SETREQ, Varid.PS, m.ps_set_payload(key, words, stores), seq).status


# ---------------------------------------------------------------------------
# Deskriptoren, Claims, Kerneltreiber
# ---------------------------------------------------------------------------

class TestDescriptorsAndClaims(unittest.TestCase):
    def test_runtime_descriptors(self):
        dev, bus, _ = new_dev()
        raw = dev.get_descriptor(1, 0, 0, 18)
        self.assertEqual(raw[0], 18)
        self.assertEqual(int.from_bytes(raw[8:10], "little"), VID)
        self.assertEqual(int.from_bytes(raw[10:12], "little"), PID_RT)
        self.assertEqual(tuple(raw[4:7]), (0xE0, 0x01, 0x01))
        cfg = dev.device.config_descriptor()
        dfu_if = cfg.find_interfaces(0xFE, 0x01)
        self.assertEqual([d.number for d in dfu_if], [RT_IF])
        func = dfu_if[0].extra
        self.assertEqual(func[1], 0x21)
        self.assertEqual(int.from_bytes(func[5:7], "little"), 1023)   # wTransferSize
        self.assertEqual(dev.product, "Sena 30K (Mock)")
        self.assertEqual(dev.languages(), [0x0409])
        full = dev.get_descriptor(2, 0, 0, 512)
        self.assertEqual(int.from_bytes(full[2:4], "little"), len(full))

    def test_bus_find(self):
        dev, bus, _ = new_dev()
        self.assertEqual(len(bus.find(VID, PID_RT)), 1)
        self.assertEqual(bus.find(VID, PID_DFU), [])
        info = bus.find_one(VID)
        self.assertEqual(info.interface_drivers(), {0: "btusb", 1: "btusb", 2: None})
        self.assertIs(info.open(), dev)

    def test_claim_requires_detach(self):
        dev, _, _ = new_dev()
        with self.assertRaises(USBBusyError):
            dev.claim_interface(0)
        self.assertTrue(dev.kernel_driver_active(0))
        self.assertTrue(dev.detach_kernel_driver(0))
        self.assertFalse(dev.detach_kernel_driver(2))      # kein Treiber gebunden
        dev.claim_interface(0)
        dev.release_interface(0)
        dev.attach_kernel_driver(0)
        self.assertTrue(dev.kernel_driver_active(0))
        with self.assertRaises(USBNotFoundError):
            dev.claim_interface(7)

    def test_auto_detach_and_context_manager(self):
        dev, _, _ = new_dev()
        dev.set_auto_detach_kernel_driver(True)
        dev.claim_interface(1)
        self.assertNotIn(1, dev.kernel_drivers)
        dev.release_interface(1)
        self.assertIn(1, dev.kernel_drivers)
        with dev.claimed_interface(0):
            self.assertIn(0, dev.claimed)
        self.assertNotIn(0, dev.claimed)
        self.assertIn(0, dev.kernel_drivers)

    def test_set_configuration_busy_with_driver(self):
        dev, _, _ = new_dev()
        with self.assertRaises(USBBusyError):
            dev.set_configuration(1)

    def test_param_checks_like_usbcore(self):
        dev, _, _ = new_dev()
        with self.assertRaises(USBInvalidParamError):
            dev.control_transfer(0x21, 1, 0, 2, 5)          # OUT mit Länge statt Daten
        with self.assertRaises(USBInvalidParamError):
            dev.interrupt_transfer(0x81, b"x")             # IN mit Daten

    def test_vendor_request(self):
        dev, _, _ = new_dev()
        self.assertEqual(dev.control_transfer(0x40, 0, 1, 0, b""), 0)
        with self.assertRaises(USBPipeError):
            dev.control_transfer(0x40, 0x33, 0, 0, b"")


# ---------------------------------------------------------------------------
# DFU: Laufzeit → DFU-Modus
# ---------------------------------------------------------------------------

class TestDfuModeSwitch(unittest.TestCase):
    def test_detach_reset_reenumerates(self):
        dev, bus, _ = new_dev()
        old = bus.open_device(VID, PID_RT)
        h = enter_dfu(self, dev, bus)
        self.assertEqual(dev.mode, "dfu")
        self.assertEqual(dev.idProduct, PID_DFU)
        self.assertEqual(getstatus(h).state, DfuState.DFU_IDLE)
        raw = h.get_descriptor(1, 0, 0, 18)
        self.assertEqual(tuple(raw[4:7]), (0xFE, 0x01, 0x00))
        ifs = h.device.config_descriptor().find_interfaces(0xFE, 0x01)
        self.assertEqual([(d.number, d.interface_protocol) for d in ifs], [(0, 0)])
        del old

    def test_old_handle_is_dead_until_reopen(self):
        dev, bus, _ = new_dev()
        h = bus.open_device(VID, PID_RT)
        h.claim_interface(RT_IF)
        dfu_out(h, DfuRequest.DETACH, 1000, iface=RT_IF)
        with self.assertRaises(USBNotFoundError):
            h.reset()
        with self.assertRaises(USBNoDeviceError):
            getstatus(h)
        stale_info = bus.find_one(VID, PID_DFU)
        stale_info.open()
        self.assertEqual(getstatus(dev).state, DfuState.DFU_IDLE)

    def test_detach_timeout(self):
        dev, bus, clock = new_dev()
        h = bus.open_device(VID, PID_RT)
        h.claim_interface(RT_IF)
        dfu_out(h, DfuRequest.DETACH, 100, iface=RT_IF)
        clock.sleep(0.2)
        self.assertEqual(getstatus(h, RT_IF).state, DfuState.APP_IDLE)
        h.reset()                                   # keine Re-Enumeration
        self.assertEqual(dev.mode, "runtime")

    def test_runtime_rejects_dnload(self):
        dev, bus, _ = new_dev()
        h = bus.open_device(VID, PID_RT)
        h.claim_interface(RT_IF)
        with self.assertRaises(USBPipeError):
            dfu_out(h, DfuRequest.DNLOAD, 0, b"x", iface=RT_IF)
        self.assertEqual(dev.dfu_state, DfuState.APP_IDLE)

    def test_inplace_reset(self):
        dev, _, _ = new_dev(reset_behavior="inplace")
        dev.claim_interface(RT_IF)
        dfu_out(dev, DfuRequest.DETACH, 1000, iface=RT_IF)
        dev.reset()
        self.assertEqual((dev.mode, dev.idProduct), ("dfu", PID_DFU))
        self.assertEqual(getstatus(dev).state, DfuState.DFU_IDLE)
        self.assertTrue(dev.warnings)               # Auto-Claim von Interface 0 protokolliert

    def test_will_detach(self):
        dev, bus, _ = new_dev(dfu_attributes=m.DFU_ATTR_CAN_DNLOAD | m.DFU_ATTR_WILL_DETACH)
        dev.claim_interface(RT_IF)
        dfu_out(dev, DfuRequest.DETACH, 1000, iface=RT_IF)
        self.assertTrue(dev.stale)
        h = bus.wait_for_device(VID, PID_DFU).open()
        self.assertEqual(h.mode, "dfu")

    def test_reenumerate_delay(self):
        dev, bus, clock = new_dev(reenumerate_delay_ms=1500)
        h = bus.open_device(VID, PID_RT)
        h.claim_interface(RT_IF)
        dfu_out(h, DfuRequest.DETACH, 1000, iface=RT_IF)
        with self.assertRaises(USBNotFoundError):
            h.reset()
        self.assertEqual(bus.find(VID), [])
        t0 = clock.time()
        bus.wait_for_device(VID, PID_DFU, timeout=5, interval=0.25)
        self.assertGreaterEqual(clock.time() - t0, 1.5)

    def test_same_pid_option(self):
        dev, bus, _ = new_dev(dfu_product_id=None)
        h = enter_dfu_same_pid(self, dev, bus)
        self.assertEqual(h.idProduct, PID_RT)
        self.assertEqual(h.mode, "dfu")


def enter_dfu_same_pid(tc, dev, bus):
    h = bus.open_device(VID, PID_RT)
    h.claim_interface(RT_IF)
    dfu_out(h, DfuRequest.DETACH, 1000, iface=RT_IF)
    with tc.assertRaises(USBNotFoundError):
        h.reset()
    return bus.wait_for_device(VID, PID_RT).open()


# ---------------------------------------------------------------------------
# DFU: Download, Manifestation, Upload
# ---------------------------------------------------------------------------

class TestDfuDownload(unittest.TestCase):
    def test_valid_download_non_tolerant(self):
        dev, bus, clock = new_dev()
        image = m.make_test_firmware(5000, build_id=0x2345)
        h = enter_dfu(self, dev, bus)
        dfu_out(h, DfuRequest.DNLOAD, 0, image[:1023])
        st = getstatus(h)
        self.assertEqual((st.state, st.poll_timeout_ms), (DfuState.DFU_DNBUSY, 25))   # 5 + 20 (Löschen)
        clock.sleep(0.025)
        self.assertEqual(getstatus(h).state, DfuState.DFU_DNLOAD_IDLE)
        self.assertFalse(dev.firmware_valid)          # alte Firmware gelöscht
        for blk, off in enumerate(range(1023, len(image), 1023), start=1):
            dfu_out(h, DfuRequest.DNLOAD, blk, image[off:off + 1023])
            self.assertEqual(wait_until(h, clock, (DfuState.DFU_DNLOAD_IDLE,)).status, DfuStatus.OK)
        dfu_out(h, DfuRequest.DNLOAD, blk + 1, b"")
        self.assertEqual(dev.dfu_state, DfuState.DFU_MANIFEST_SYNC)
        st = getstatus(h)
        self.assertEqual((st.state, st.poll_timeout_ms), (DfuState.DFU_MANIFEST, 50))
        clock.sleep(0.05)
        self.assertEqual(getstatus(h).state, DfuState.DFU_MANIFEST_WAIT_RESET)
        self.assertEqual(dev.firmware, image)
        with self.assertRaises(USBNotFoundError):
            h.reset()
        h = bus.wait_for_device(VID, PID_RT).open()
        self.assertEqual(dev.mode, "runtime")
        self.assertEqual(dev.update_count, 1)
        open_hci(h)
        pdu = bccmd(h, BccmdType.GETREQ, Varid.BUILDID)
        self.assertEqual(pdu.words()[0], 0x2345)
        self.assertEqual(len(dev.dfu_log(DfuRequest.DNLOAD)), 6)

    def test_manifestation_tolerant(self):
        dev, bus, clock = new_dev(dfu_attributes=m.DFU_ATTR_CAN_DNLOAD | m.DFU_ATTR_MANIFESTATION_TOLERANT)
        image = m.make_test_firmware(3000)
        h = enter_dfu(self, dev, bus)
        err, _ = download(h, clock, image)
        self.assertIsNone(err)
        self.assertEqual(manifest(h, clock).state, DfuState.DFU_IDLE)
        self.assertTrue(dev.firmware_valid)
        with self.assertRaises(USBNotFoundError):
            h.reset()
        self.assertEqual(bus.wait_for_device(VID, PID_RT).open().mode, "runtime")

    def test_getstatus_too_early_stalls(self):
        dev, bus, _ = new_dev()
        h = enter_dfu(self, dev, bus)
        dfu_out(h, DfuRequest.DNLOAD, 0, b"\1" * 100)
        self.assertEqual(getstatus(h).state, DfuState.DFU_DNBUSY)
        with self.assertRaises(USBPipeError):
            getstatus(h)                                 # ohne bwPollTimeout zu warten
        self.assertEqual((dev.dfu_state, dev.dfu_status), (DfuState.DFU_ERROR, DfuStatus.ERR_STALLEDPKT))
        st = getstatus(h)                                # im dfuERROR erlaubt
        self.assertEqual(st.status, DfuStatus.ERR_STALLEDPKT)
        dfu_out(h, DfuRequest.CLRSTATUS)
        self.assertEqual(getstatus(h).state, DfuState.DFU_IDLE)

    def test_poll_timeout_not_enforced(self):
        dev, bus, _ = new_dev(enforce_poll_timeout=False)
        h = enter_dfu(self, dev, bus)
        dfu_out(h, DfuRequest.DNLOAD, 0, b"\1" * 100)
        getstatus(h)
        self.assertEqual(getstatus(h).state, DfuState.DFU_DNLOAD_IDLE)

    def test_no_busy_polls(self):
        dev, bus, _ = new_dev(dnload_busy_polls=0)
        h = enter_dfu(self, dev, bus)
        dfu_out(h, DfuRequest.DNLOAD, 0, b"\1" * 100)
        self.assertEqual(getstatus(h).state, DfuState.DFU_DNLOAD_IDLE)

    def test_protocol_violations(self):
        dev, bus, clock = new_dev()
        h = enter_dfu(self, dev, bus)
        with self.assertRaises(USBPipeError):
            dfu_out(h, DfuRequest.DNLOAD, 0, b"")           # 0-Byte im dfuIDLE
        self.assertEqual(dev.dfu_state, DfuState.DFU_ERROR)
        dfu_out(h, DfuRequest.CLRSTATUS)
        with self.assertRaises(USBPipeError):
            dfu_out(h, DfuRequest.DNLOAD, 0, b"\0" * 1024)  # > wTransferSize
        dfu_out(h, DfuRequest.CLRSTATUS)
        dfu_out(h, DfuRequest.DNLOAD, 0, b"\0" * 10)
        with self.assertRaises(USBPipeError):
            dfu_out(h, DfuRequest.DNLOAD, 1, b"\0" * 10)    # DNLOAD ohne GETSTATUS
        dfu_out(h, DfuRequest.CLRSTATUS)
        with self.assertRaises(USBPipeError):
            dfu_out(h, DfuRequest.CLRSTATUS)                # CLRSTATUS im dfuIDLE
        dfu_out(h, DfuRequest.CLRSTATUS)
        with self.assertRaises(USBPipeError):
            dfu_out(h, DfuRequest.DETACH, 0)                # DETACH im DFU-Modus
        dfu_out(h, DfuRequest.CLRSTATUS)
        with self.assertRaises(USBPipeError):
            h.control_transfer(0x21, 9, 0, DFU_IF, b"")     # unbekannter Request
        dfu_out(h, DfuRequest.CLRSTATUS)
        with self.assertRaises(USBPipeError):
            h.control_transfer(0x21, DfuRequest.GETSTATUS, 0, DFU_IF, b"")   # falsche Richtung
        del clock

    def test_out_of_sequence_block(self):
        dev, bus, clock = new_dev()
        h = enter_dfu(self, dev, bus)
        dfu_out(h, DfuRequest.DNLOAD, 0, b"\1" * 1023)
        wait_until(h, clock, (DfuState.DFU_DNLOAD_IDLE,))
        dfu_out(h, DfuRequest.DNLOAD, 5, b"\1" * 1023)
        st = wait_until(h, clock, (DfuState.DFU_DNLOAD_IDLE, DfuState.DFU_ERROR))
        self.assertEqual((st.state, st.status), (DfuState.DFU_ERROR, DfuStatus.ERR_ADDRESS))

    def test_retransmit_replaces_block(self):
        dev, bus, clock = new_dev()
        h = enter_dfu(self, dev, bus)
        for blk, payload in ((0, b"A" * 1023), (1, b"B" * 1023), (1, b"C" * 1023), (2, b"D" * 10)):
            dfu_out(h, DfuRequest.DNLOAD, blk, payload)
            wait_until(h, clock, (DfuState.DFU_DNLOAD_IDLE,))
        self.assertEqual(dev.received_image, b"A" * 1023 + b"C" * 1023 + b"D" * 10)

    def test_err_target_at_block_n(self):
        dev, bus, clock = new_dev()
        dev.fail_block(3, DfuStatus.ERR_TARGET)
        h = enter_dfu(self, dev, bus)
        err, blk = download(h, clock, m.make_test_firmware(6000))
        self.assertEqual((err.state, err.status, blk), (DfuState.DFU_ERROR, DfuStatus.ERR_TARGET, 3))
        with self.assertRaises(USBPipeError):
            dfu_out(h, DfuRequest.DNLOAD, 3, b"\0" * 10)    # im dfuERROR
        self.assertEqual(dev.dfu_status, DfuStatus.ERR_TARGET)  # Ursprungsfehler bleibt
        dfu_out(h, DfuRequest.CLRSTATUS)
        self.assertEqual(getstatus(h).state, DfuState.DFU_IDLE)
        self.assertFalse(dev.firmware_valid)                    # Blöcke 0–2 haben gelöscht
        h.reset()                                               # gleiche Deskriptoren → kein NOT_FOUND
        self.assertEqual((dev.mode, dev.dfu_state, dev.dfu_status),
                         ("dfu", DfuState.DFU_ERROR, DfuStatus.ERR_FIRMWARE))
        self.assertIn(DFU_IF, dev.claimed)                      # Claims überleben den Reset

    def test_err_on_first_block_keeps_firmware(self):
        dev, bus, clock = new_dev()
        dev.fail_block(0, DfuStatus.ERR_TARGET)
        h = enter_dfu(self, dev, bus)
        err, blk = download(h, clock, m.make_test_firmware(3000))
        self.assertEqual((err.status, blk), (DfuStatus.ERR_TARGET, 0))
        self.assertTrue(dev.firmware_valid)
        with self.assertRaises(USBNotFoundError):
            h.reset()
        self.assertEqual(dev.mode, "runtime")

    def test_fail_block_phase_dnload(self):
        dev, bus, _ = new_dev()
        dev.fail_block(0, DfuStatus.ERR_FILE, phase="dnload")
        h = enter_dfu(self, dev, bus)
        with self.assertRaises(USBPipeError):
            dfu_out(h, DfuRequest.DNLOAD, 0, b"\0" * 100)
        self.assertEqual((dev.dfu_state, dev.dfu_status), (DfuState.DFU_ERROR, DfuStatus.ERR_FILE))

    def test_timeout_before_and_retry(self):
        dev, bus, clock = new_dev()
        dev.timeout_on(dfu_request=DfuRequest.DNLOAD, block=2)
        h = enter_dfu(self, dev, bus)
        image = m.make_test_firmware(4000)
        for blk in range(2):
            dfu_out(h, DfuRequest.DNLOAD, blk, image[blk * 1023:(blk + 1) * 1023])
            wait_until(h, clock, (DfuState.DFU_DNLOAD_IDLE,))
        t0 = clock.time()
        with self.assertRaises(USBTimeoutError):
            dfu_out(h, DfuRequest.DNLOAD, 2, image[2046:3069])
        self.assertAlmostEqual(clock.time() - t0, 1.0)       # Timeout-Zeit vergeht
        self.assertEqual(dev.dfu_state, DfuState.DFU_DNLOAD_IDLE)
        dfu_out(h, DfuRequest.DNLOAD, 2, image[2046:3069])  # Wiederholung klappt
        wait_until(h, clock, (DfuState.DFU_DNLOAD_IDLE,))
        self.assertEqual(len(dev.received_image), 3069)

    def test_timeout_after_phase(self):
        dev, bus, clock = new_dev()
        dev.timeout_on(dfu_request=DfuRequest.DNLOAD, block=1, phase="after")
        h = enter_dfu(self, dev, bus)
        dfu_out(h, DfuRequest.DNLOAD, 0, b"A" * 1023)
        wait_until(h, clock, (DfuState.DFU_DNLOAD_IDLE,))
        with self.assertRaises(USBTimeoutError):
            dfu_out(h, DfuRequest.DNLOAD, 1, b"B" * 1023)
        self.assertEqual(dev.dfu_state, DfuState.DFU_DNLOAD_SYNC)   # Gerät hat den Block
        wait_until(h, clock, (DfuState.DFU_DNLOAD_IDLE,))
        dfu_out(h, DfuRequest.DNLOAD, 1, b"B" * 1023)               # Host wiederholt
        wait_until(h, clock, (DfuState.DFU_DNLOAD_IDLE,))
        self.assertEqual(dev.received_image, b"A" * 1023 + b"B" * 1023)
        self.assertTrue(dev.find_log(result="timeout")[0].fault)

    def test_disconnect_during_download_and_recovery(self):
        dev, bus, clock = new_dev()
        dev.disconnect_on(block=4)
        image = m.make_test_firmware(7000, build_id=0x3001)
        h = enter_dfu(self, dev, bus)
        with self.assertRaises(USBNoDeviceError):
            download(h, clock, image)
        with self.assertRaises(USBNoDeviceError):
            getstatus(h)
        self.assertEqual(bus.find(VID), [])
        dev.replug()
        info = bus.find_one(VID)
        self.assertEqual(info.product_id, PID_DFU)               # Firmware gelöscht → bleibt im DFU-Modus
        h = info.open()
        h.claim_interface(DFU_IF)
        st = getstatus(h)
        self.assertEqual((st.state, st.status), (DfuState.DFU_ERROR, DfuStatus.ERR_FIRMWARE))
        dfu_out(h, DfuRequest.CLRSTATUS)
        err, _ = download(h, clock, image)
        self.assertIsNone(err)
        self.assertEqual(manifest(h, clock).state, DfuState.DFU_MANIFEST_WAIT_RESET)
        with self.assertRaises(USBNotFoundError):
            h.reset()
        self.assertEqual(bus.find_one(VID).product_id, PID_RT)
        self.assertEqual(dev.build_id, 0x3001)

    def test_disconnect_after_transfers(self):
        dev, _, _ = new_dev()
        dev.disconnect_after_transfers(2)
        dev.get_descriptor(1)
        dev.get_descriptor(1)
        with self.assertRaises(USBNoDeviceError):
            dev.get_descriptor(1)
        self.assertFalse(dev.connected)

    def test_manifest_failure(self):
        dev, bus, clock = new_dev()
        dev.fail_manifest(DfuStatus.ERR_VERIFY)
        h = enter_dfu(self, dev, bus)
        download(h, clock, m.make_test_firmware(2000))
        st = manifest(h, clock)
        self.assertEqual((st.state, st.status), (DfuState.DFU_ERROR, DfuStatus.ERR_VERIFY))
        h.reset()
        self.assertEqual((dev.mode, dev.dfu_status), ("dfu", DfuStatus.ERR_FIRMWARE))

    def test_require_csr_magic(self):
        dev, bus, clock = new_dev(require_csr_magic=True)
        h = enter_dfu(self, dev, bus)
        download(h, clock, b"XXXX" + bytes(3000))
        self.assertEqual(manifest(h, clock).status, DfuStatus.ERR_FILE)

    def test_download_complete_check(self):
        dev, bus, clock = new_dev(download_complete_check=lambda d, img: len(img) >= 4000)
        h = enter_dfu(self, dev, bus)
        with self.assertRaises(USBPipeError):
            download(h, clock, bytes(2000))
        self.assertEqual(dev.dfu_status, DfuStatus.ERR_NOTDONE)

    def test_max_image_size(self):
        dev, bus, clock = new_dev(max_image_size=2000)
        h = enter_dfu(self, dev, bus)
        err, blk = download(h, clock, bytes(3000))
        self.assertEqual((err.status, blk), (DfuStatus.ERR_ADDRESS, 1))

    def test_implicit_manifest_on_reset_dfutool_style(self):
        dev, bus, clock = new_dev()
        image = m.make_test_firmware(2500, build_id=0x4444)     # kurzer letzter Block
        h = enter_dfu(self, dev, bus)
        download(h, clock, image, zero_length=False)
        with self.assertRaises(USBNotFoundError):
            h.reset()
        self.assertEqual((dev.mode, dev.firmware, dev.build_id), ("runtime", image, 0x4444))

    def test_implicit_manifest_disabled(self):
        dev, bus, clock = new_dev(implicit_manifest_on_reset=False)
        h = enter_dfu(self, dev, bus)
        download(h, clock, bytes(2500), zero_length=False)
        h.reset()
        self.assertEqual((dev.mode, dev.dfu_status), ("dfu", DfuStatus.ERR_FIRMWARE))

    def test_reset_during_manifest(self):
        dev, bus, clock = new_dev(erase_on_first_block=False)
        h = enter_dfu(self, dev, bus)
        download(h, clock, bytes(2000))
        self.assertEqual(getstatus(h).state, DfuState.DFU_MANIFEST)
        h.reset()
        self.assertEqual((dev.mode, dev.dfu_status), ("dfu", DfuStatus.ERR_FIRMWARE))

    def test_abort(self):
        dev, bus, clock = new_dev()
        h = enter_dfu(self, dev, bus)
        dfu_out(h, DfuRequest.DNLOAD, 0, b"\1" * 1023)
        wait_until(h, clock, (DfuState.DFU_DNLOAD_IDLE,))
        dfu_out(h, DfuRequest.ABORT)
        self.assertEqual(dev.dfu_state, DfuState.DFU_IDLE)
        self.assertFalse(dev.firmware_valid)

    def test_upload(self):
        dev, bus, _ = new_dev()
        h = enter_dfu(self, dev, bus)
        got, blk = b"", 0
        while True:
            chunk = dfu_in(h, DfuRequest.UPLOAD, 1023, value=blk)
            got += chunk
            blk += 1
            if len(chunk) < 1023:
                break
        self.assertEqual(got, dev.firmware)
        self.assertEqual(dev.dfu_state, DfuState.DFU_IDLE)
        with self.assertRaises(USBPipeError):
            dfu_in(h, DfuRequest.UPLOAD, 2048)

    def test_wait_reset_timeout_behavior(self):
        dev, bus, clock = new_dev(wait_reset_behavior="timeout")
        h = enter_dfu(self, dev, bus)
        download(h, clock, bytes(1500))
        st = getstatus(h)
        clock.sleep(st.poll_timeout_ms / 1000)
        with self.assertRaises(USBTimeoutError):
            getstatus(h)
        self.assertEqual(dev.dfu_state, DfuState.DFU_MANIFEST_WAIT_RESET)


# ---------------------------------------------------------------------------
# BCCMD über HCI
# ---------------------------------------------------------------------------

class TestBccmd(unittest.TestCase):
    def setUp(self):
        self.dev, self.bus, self.clock = new_dev()
        self.h = self.dev
        open_hci(self.h)

    def test_event_swallowed_by_btusb(self):
        dev, _, _ = new_dev()
        dev.control_transfer(0x20, 0, 0, 0, m.build_bccmd_command(BccmdType.GETREQ, Varid.BUILDID, 1))
        with self.assertRaises(USBBusyError):
            dev.interrupt_transfer(0x81, 255, 100)
        self.assertTrue(any("verschluckt" in w for w in dev.warnings))

    def test_get_buildid(self):
        pdu = bccmd(self.h, BccmdType.GETREQ, Varid.BUILDID, seq=42)
        self.assertEqual((pdu.type, pdu.status, pdu.seq, pdu.varid, pdu.length),
                         (BccmdType.GETRESP, BccmdStatus.OK, 42, Varid.BUILDID, 9))
        self.assertEqual(pdu.words()[0], 0x1F3A)

    def test_ps_get_existing(self):
        self.assertEqual(ps_get(self.h, 0x02BF, 1), (BccmdStatus.OK, 1, [0x3111]))

    def test_ps_set_get_and_stores(self):
        self.assertEqual(ps_set(self.h, 0x0300, [1, 2, 3]), BccmdStatus.OK)
        self.assertEqual(self.dev.ps.which(0x0300), PsStores.PSI)       # stores=0 → PSI
        self.assertEqual(ps_get(self.h, 0x0300, 3), (BccmdStatus.OK, 3, [1, 2, 3]))
        self.assertEqual(ps_set(self.h, 0x0300, [9, 9, 9], PsStores.PSRAM), BccmdStatus.OK)
        self.assertEqual(ps_get(self.h, 0x0300, 3)[2], [9, 9, 9])        # RAM gewinnt
        self.assertEqual(ps_get(self.h, 0x0300, 3, PsStores.PSI)[2], [1, 2, 3])
        # Warm-Reset leert PSRAM
        self.h.control_transfer(0x20, 0, 0, 0, m.build_bccmd_command(BccmdType.SETREQ, Varid.WARM_RESET, 5))
        with self.assertRaises(USBNoDeviceError):
            self.h.interrupt_transfer(0x81, 255, 100)
        h = self.bus.wait_for_device(VID, PID_RT).open()
        self.assertIn(0, h.kernel_drivers)                              # btusb wieder gebunden
        open_hci(h)
        self.assertEqual(ps_get(h, 0x0300, 3)[2], [1, 2, 3])

    def test_ps_errors(self):
        self.assertEqual(ps_get(self.h, 0x0777, 2)[0], BccmdStatus.NO_VALUE)
        status, length, value = ps_get(self.h, 0x0001, 2)               # Key hat 4 Wörter
        self.assertEqual((status, length, value), (BccmdStatus.TOO_BIG, 4, [0x0030, 0x0C01]))
        status, length, _ = ps_get(self.h, 0x02BF, 4)                   # länger angefragt
        self.assertEqual((status, length), (BccmdStatus.OK, 1))
        self.assertEqual(ps_set(self.h, 0x0300, [1], PsStores.PSROM), BccmdStatus.NO_ACCESS)

    def test_read_only_key(self):
        dev, _, _ = new_dev(ps_read_only_keys=frozenset({0x02BE}))
        open_hci(dev)
        self.assertEqual(ps_set(dev, 0x02BE, [0x1234]), BccmdStatus.NO_ACCESS)

    def test_ps_size_and_next(self):
        pdu = bccmd(self.h, BccmdType.GETREQ, Varid.PS_SIZE, bytes(m.words_to_bytes([0x0001, 0])))
        self.assertEqual(pdu.words()[:2], [0x0001, 4])
        keys, key = [], 0
        while True:
            pdu = bccmd(self.h, BccmdType.GETREQ, Varid.PS_NEXT, m.words_to_bytes([key, 0, 0]))
            key = pdu.words()[2]
            if key == 0:
                break
            keys.append(key)
        self.assertEqual(keys, sorted(self.dev.config.initial_ps_factory))

    def test_ps_clear(self):
        ps_set(self.h, 0x0300, [5])
        pdu = bccmd(self.h, BccmdType.SETREQ, Varid.PS_CLR_STORES, m.words_to_bytes([0x0300, PsStores.PSI]))
        self.assertEqual(pdu.status, BccmdStatus.OK)
        self.assertEqual(ps_get(self.h, 0x0300, 1)[0], BccmdStatus.NO_VALUE)

    def test_varid_errors(self):
        self.assertEqual(bccmd(self.h, BccmdType.GETREQ, 0x1234).status, BccmdStatus.NO_SUCH_VARID)
        self.assertEqual(bccmd(self.h, BccmdType.SETREQ, Varid.BUILDID, b"\1\0").status, BccmdStatus.READ_ONLY)
        self.assertEqual(bccmd(self.h, BccmdType.GETREQ, Varid.COLD_RESET).status, BccmdStatus.WRITE_ONLY)
        self.assertEqual(bccmd(self.h, BccmdType.GETREQ, Varid.BUILDID, length_words=20).status,
                         BccmdStatus.BAD_REQ)
        self.assertEqual(bccmd(self.h, BccmdType.GETRESP, Varid.BUILDID).status, BccmdStatus.BAD_REQ)

    def test_seq_numbers(self):
        dev, _, _ = new_dev(bccmd_strict_seq=True)
        open_hci(dev)
        for seq in (1, 2, 4):
            self.assertEqual(bccmd(dev, BccmdType.GETREQ, Varid.CHIPVER, seq=seq).seq, seq)
        self.assertEqual(dev.bccmd_seqs, [1, 2, 4])
        self.assertEqual(len([w for w in dev.warnings if "seqno" in w]), 1)

    def test_fragmented_pdu(self):
        words = list(range(200))
        pdu = m.build_bccmd_pdu(BccmdType.SETREQ, Varid.PS, 7, m.ps_set_payload(0x0400, words))
        cmds = m.build_csr_vendor_commands(pdu)
        self.assertEqual(len(cmds), 2)
        for c in cmds:
            self.h.control_transfer(0x20, 0, 0, 0, c)
        frags = [m.parse_hci_event(self.h.interrupt_transfer(0x81, 260, 100)).params for _ in range(2)]
        self.assertEqual([f[0] for f in frags], [0x42, 0x82])
        resp = m.parse_bccmd_pdu(b"".join(f[1:] for f in frags))
        self.assertEqual((resp.status, resp.seq), (BccmdStatus.OK, 7))
        self.assertEqual(self.dev.ps.get(0x0400), words)

    def test_interrupt_chunking(self):
        dev, _, _ = new_dev(interrupt_chunk=16)
        open_hci(dev)
        dev.control_transfer(0x20, 0, 0, 0, m.build_bccmd_command(BccmdType.GETREQ, Varid.BUILDID, 3))
        buf = b""
        while len(buf) < 2 or len(buf) < 2 + buf[1]:
            part = dev.interrupt_transfer(0x81, 255, 100)
            self.assertLessEqual(len(part), 16)
            buf += part
        self.assertEqual(m.parse_bccmd_event(buf).seq, 3)

    def test_injected_bccmd_faults(self):
        self.dev.force_bccmd_status(BccmdStatus.ERROR, varid=Varid.PS)
        self.assertEqual(ps_get(self.h, 0x02BF, 1)[0], BccmdStatus.ERROR)
        self.assertEqual(ps_get(self.h, 0x02BF, 1)[0], BccmdStatus.OK)
        self.dev.drop_bccmd_reply(varid=Varid.BUILDID)
        with self.assertRaises(USBTimeoutError):
            bccmd(self.h, BccmdType.GETREQ, Varid.BUILDID)
        self.dev.mutate_bccmd_reply(lambda ev: ev[:2] + b"\x00" + ev[3:])
        with self.assertRaises(ValueError):
            bccmd(self.h, BccmdType.GETREQ, Varid.BUILDID)
        self.dev.timeout_on(kind="interrupt")
        self.h.control_transfer(0x20, 0, 0, 0, m.build_bccmd_command(BccmdType.GETREQ, Varid.BUILDID, 9))
        with self.assertRaises(USBTimeoutError):
            self.h.interrupt_transfer(0x81, 255, 100)
        self.assertEqual(m.parse_bccmd_event(self.h.interrupt_transfer(0x81, 255, 100)).seq, 9)

    def test_no_event_pending_times_out(self):
        with self.assertRaises(USBTimeoutError):
            self.h.interrupt_transfer(0x81, 255, 250)
        self.assertAlmostEqual(self.clock.time(), 0.25)

    def test_chip_reset_into_dfu_hook(self):
        dev, bus, _ = new_dev(enter_dfu_on_chip_reset=lambda d: d.ps.get(0x0399) == [1])
        open_hci(dev)
        ps_set(dev, 0x0399, [1])
        dev.control_transfer(0x20, 0, 0, 0, m.build_bccmd_command(BccmdType.SETREQ, Varid.COLD_RESET, 2))
        self.assertEqual(bus.find_one(VID).product_id, PID_DFU)

    def test_bccmd_in_dfu_mode_stalls(self):
        h = enter_dfu(self, self.dev, self.bus)
        with self.assertRaises(USBPipeError):
            h.control_transfer(0x20, 0, 0, 0, m.build_bccmd_command(BccmdType.GETREQ, Varid.BUILDID, 1))

    def test_halt_and_usb_reset(self):
        self.h.control_transfer(0x20, 0, 0, 0, m.build_bccmd_command(BccmdType.SETREQ, Varid.WARM_HALT, 1))
        self.assertTrue(self.dev.halted)
        self.h.control_transfer(0x20, 0, 0, 0, m.build_bccmd_command(BccmdType.GETREQ, Varid.BUILDID, 2))
        with self.assertRaises(USBTimeoutError):
            self.h.interrupt_transfer(0x81, 255, 100)
        self.h.reset()
        self.assertFalse(self.dev.halted)
        self.assertEqual(bccmd(self.h, BccmdType.GETREQ, Varid.BUILDID, seq=3).status, BccmdStatus.OK)

    def test_standard_hci(self):
        self.h.control_transfer(0x20, 0, 0, 0, m.build_hci_command(m.HCI_OP_READ_LOCAL_VERSION))
        ev = m.parse_hci_event(self.h.interrupt_transfer(0x81, 255, 100))
        self.assertEqual(ev.code, m.HCI_EVT_CMD_COMPLETE)
        self.assertEqual(int.from_bytes(ev.params[1:3], "little"), m.HCI_OP_READ_LOCAL_VERSION)
        self.assertEqual(int.from_bytes(ev.params[8:10], "little"), 0x000A)
        self.h.control_transfer(0x20, 0, 0, 0, m.build_hci_command(m.HCI_OP_READ_BD_ADDR))
        ev = m.parse_hci_event(self.h.interrupt_transfer(0x81, 255, 100))
        self.assertEqual(ev.params[4:10], bytes.fromhex("010c305b0200"))

    def test_transfer_log(self):
        seen = []
        self.dev.on_transfer = seen.append
        ps_get(self.h, 0x02BF, 1, seq=11)
        recs = self.dev.find_log(kind="control", note_contains="varid=0x7003")
        self.assertEqual(len(recs), 1)
        self.assertIn("key=0x02bf", recs[0].note)
        self.assertIn("status=OK", recs[0].note)
        self.assertTrue(any(r.kind == "interrupt" and r.data_in for r in self.dev.log))
        self.assertEqual(len(seen), 2)
        self.assertIn("BCCMD GETREQ", self.dev.log_text())


@unittest.skipIf(sys.platform == "win32", "Windows-Uhr zu grob für den Echtzeit-Test des Mock-Geräts")
class TestRealClock(unittest.TestCase):
    def test_small_download_in_real_time(self):
        dev = MockCsrDevice(reset_behavior="inplace", dnload_poll_timeout_ms=2, erase_poll_timeout_ms=2,
                            manifest_poll_timeout_ms=2)
        dev.claim_interface(RT_IF)
        dfu_out(dev, DfuRequest.DETACH, 1000, iface=RT_IF)
        dev.reset()
        dev.claim_interface(DFU_IF)
        image = m.make_test_firmware(2100)
        err, _ = download(dev, dev.clock, image)
        self.assertIsNone(err)
        self.assertEqual(manifest(dev, dev.clock).state, DfuState.DFU_MANIFEST_WAIT_RESET)
        dev.reset()
        self.assertEqual((dev.mode, dev.firmware), ("runtime", image))


# ---------------------------------------------------------------------------
# HID-Weg (MockHid30k)
# ---------------------------------------------------------------------------

def hid_send(h, op, p2=0, p3=0, data=b""):
    return h.write((bytes([0x01, op, p2, p3]) + data).ljust(1023, b"\0"))


def hid_status(h, max_reads=100, timeout=1.0):
    """Wie 0x4bd520: lesen, solange in[2]==1; Erfolg ⇔ in[2]==0 (vorbelegt 0xFF)."""
    reads = 0
    while reads < max_reads:
        r = h.read(67, timeout)
        reads += 1
        if r is None:
            raise TimeoutError("keine Antwort")
        st = r[2] if len(r) > 2 else 0xFF
        if st != 1:
            return st, r, reads
    raise RuntimeError("busy-Schleife")


def hid_cmd(h, op, p2=0, p3=0, data=b""):
    hid_send(h, op, p2, p3, data)
    return hid_status(h)


def hid_image(h, image_id, data, block, crc=False):
    """01 05 id, Blöcke 01 06 len_be16 data, 01 07.  ``crc=True``: zusätzlich
    01 5A 00 02 lo hi je Block und 01 5B 00 02 lo hi am Ende (§4 Schritt 6b)."""
    st, _, _ = hid_cmd(h, HidOp.START_IMAGE, image_id)
    assert st == 0, st
    for off in range(0, len(data), block):
        chunk = data[off:off + block]
        st, _, _ = hid_cmd(h, HidOp.BLOCK, len(chunk) >> 8, len(chunk) & 0xFF, chunk)
        if st != 0:
            return st
        if crc:
            st = hid_cmd(h, HidOp.BLOCK_CRC, 0, 2, struct.pack("<H", m.crc16_xmodem(chunk)))[0]
            if st != 0:
                return st
    if crc:
        st = hid_cmd(h, HidOp.TOTAL_CRC, 0, 2, struct.pack("<H", m.crc16_xmodem(data)))[0]
        if st != 0:
            return st
    return hid_cmd(h, HidOp.END_IMAGE)[0]


def wait_hid(sim, clock, pid, tries=100):
    for _ in range(tries):
        found = sim.find_hidraw(0x092B, pid)
        if found:
            return found[0].open()
        clock.sleep(1.0)
    raise TimeoutError(f"HID-PID 0x{pid:04x} nicht aufgetaucht")


class TestHid30k(unittest.TestCase):
    def setUp(self):
        self.clock = VirtualClock()

    def sim(self, **kw):
        return MockHid30k(clock=self.clock, **kw)

    def test_manual_flow_steps_1_to_23(self):
        """Belegter Ablauf §4 von Hand (CRC-Pfad, Sub-Version 1.0.3.0)."""
        sim = self.sim()
        sub_img = m.make_hid_test_image(2, 300, b"\x01\x00\x03\x05\x00", seed=5)
        img0 = m.make_hid_test_image(0, 5000, b"\x03\x06\x00\x00\x00", seed=6)
        img1 = m.make_hid_test_image(1, 2500, b"\x03\x06\x00\x00\x00", seed=7)
        app = sim.find_hidraw(0x092B, 0x3110)[0].open()
        st, r, _ = hid_cmd(app, HidOp.VERSION)
        self.assertEqual((st, r[3:8]), (0, bytes([3, 5, 0, 0, 0])))
        self.assertEqual(hid_cmd(app, HidOp.ENTER_UPDATE)[0], 0)              # 2
        self.clock.sleep(3.0)                                                   # 3
        sub = wait_hid(sim, self.clock, 0x3120)
        st, r, _ = hid_cmd(sub, HidOp.VERSION)                                  # 4
        self.assertEqual(r[3:8], bytes([1, 0, 3, 0, 0]))
        self.assertTrue(sim.sub_crc_active())
        self.assertEqual(hid_image(sub, 0, sub_img, 58, crc=True), 0)          # 5, 6b, 7
        self.clock.sleep(1.0)
        self.assertEqual(hid_cmd(app, HidOp.APP_END)[0], 0)                    # 9
        self.clock.sleep(1.0)
        self.assertEqual(hid_cmd(sub, HidOp.RESET, 0)[0], 0)                   # 11
        sub.close()
        self.clock.sleep(10.0)                                                  # 12
        self.assertNotIn(0x3120, sim.present_pids())
        self.assertEqual(sim.installed[HID_SUB][0].data, sub_img)
        self.assertEqual(hid_cmd(app, HidOp.APP_RESUME)[0], 0)                 # 13
        self.assertEqual(hid_cmd(app, HidOp.ENTER_UPDATE)[0], 0)              # 14
        self.clock.sleep(3.0)
        wait_hid(sim, self.clock, 0x3120).close()                               # 15
        self.assertEqual(hid_image(app, 0, img0, 1019), 0)                     # 16–18
        self.assertEqual(hid_image(app, 1, img1, 1019), 0)
        self.assertEqual(hid_cmd(app, HidOp.RESET, 0)[0], 0)                   # 19
        self.clock.sleep(65.0)                                                  # 20
        with self.assertRaises(OSError) as cm:
            hid_cmd(app, HidOp.VERSION)
        self.assertEqual(cm.exception.errno, errno.ENODEV)
        app = wait_hid(sim, self.clock, 0x3110)
        self.assertEqual(hid_cmd(app, HidOp.LANGUAGE, 4)[0], 0)               # 21
        st, r, _ = hid_cmd(app, HidOp.VERSION)                                  # 22
        self.assertEqual(r[3:8], bytes([3, 6, 0, 0, 0]))
        self.assertEqual(sim.installed_app_images, {0: img0, 1: img1})
        self.assertEqual(sim.installed_sub_images, {0: sub_img})
        sec = sim.installed[HID_SUB][0]
        self.assertEqual((sec.crc, sec.host_crc, sec.blocks), (m.crc16_xmodem(sub_img),) * 2 + (6,))
        self.assertIsNone(sim.installed[HID_APP][0].host_crc)
        self.assertEqual(sim.sub_version, bytes([1, 0, 3, 5, 0]))
        self.assertEqual(sim.language_codes, [4])
        self.assertFalse(sim.update_mode)
        self.assertEqual((sim.reboots, sim.sub_resets), (1, 1))
        self.assertTrue(all(c[2][0] == 0x01 and len(c[2]) == 1023 for c in sim.commands))
        self.assertEqual(sim.warnings, [])

    def test_legacy_sub_without_crc(self):
        """Sub-Version < 1.0.2.1: Blöcke werden sofort übernommen, kein 0x5A/0x5B."""
        sim = self.sim(bootloader_version=bytes([1, 0, 2, 0, 0]))
        self.assertFalse(sim.sub_crc_active())
        app = sim.open(0x3110)
        hid_cmd(app, HidOp.ENTER_UPDATE)
        self.clock.sleep(3.0)
        sub = sim.open(0x3120)
        data = bytes(range(200))
        self.assertEqual(hid_image(sub, 0, data, 58), 0)
        sec = sim.completed[HID_SUB][0]
        self.assertEqual((sec.data, sec.host_crc, sec.blocks), (data, None, 4))
        self.assertEqual(hid_cmd(sub, HidOp.BLOCK_CRC, 0, 2, b"\0\0")[0], 0x02)   # ohne Sektion
        self.assertEqual(sim.warnings, [])

    def test_block_crc_mismatch_drops_block(self):
        sim = self.sim()
        hid_cmd(sim.open(0x3110), HidOp.ENTER_UPDATE)
        self.clock.sleep(2.0)
        sub = sim.open(0x3120)
        hid_cmd(sub, HidOp.START_IMAGE, 0)
        a, b = bytes(range(58)), bytes(range(100, 130))
        hid_cmd(sub, HidOp.BLOCK, 0, 58, a)
        bad = (m.crc16_xmodem(a) ^ 1).to_bytes(2, "little")
        self.assertEqual(hid_cmd(sub, HidOp.BLOCK_CRC, 0, 2, bad)[0], 0x02)
        self.assertEqual(hid_cmd(sub, HidOp.BLOCK_CRC, 0, 2, bad)[0], 0x02)   # kein offener Block mehr
        hid_cmd(sub, HidOp.BLOCK, 0, 58, a)                                     # Wiederholung
        self.assertEqual(hid_cmd(sub, HidOp.BLOCK_CRC, 0, 2, struct.pack("<H", m.crc16_xmodem(a)))[0], 0)
        hid_cmd(sub, HidOp.BLOCK, 0, 30, b)
        self.assertEqual(hid_cmd(sub, HidOp.BLOCK_CRC, 0, 2, struct.pack("<H", m.crc16_xmodem(b)))[0], 0)
        self.assertEqual(hid_cmd(sub, HidOp.TOTAL_CRC, 0, 2, struct.pack("<H", m.crc16_xmodem(a + b)))[0], 0)
        self.assertEqual(hid_cmd(sub, HidOp.END_IMAGE)[0], 0)
        sec = sim.completed[HID_SUB][0]
        self.assertEqual((sec.data, sec.blocks, sec.block_crc_errors), (a + b, 2, 1))

    def test_corrupt_block_fault(self):
        sim = self.sim()
        sim.corrupt_block(block=1)
        hid_cmd(sim.open(0x3110), HidOp.ENTER_UPDATE)
        self.clock.sleep(2.0)
        sub = sim.open(0x3120)
        self.assertEqual(hid_image(sub, 0, bytes(range(150)), 58, crc=True), 0x02)   # Block 1: CRC falsch
        self.assertEqual(len(sim._session[HID_SUB]["data"]), 58)

    def test_total_crc_mismatch_restarts_section(self):
        sim = self.sim()
        sim.corrupt_flash(block=2)
        hid_cmd(sim.open(0x3110), HidOp.ENTER_UPDATE)
        self.clock.sleep(2.0)
        sub = sim.open(0x3120)
        data = bytes(range(256)) * 2
        self.assertEqual(hid_image(sub, 0, data, 58, crc=True), 0x02)          # 0x5B scheitert
        sess = sim._session[HID_SUB]
        self.assertEqual((len(sess["data"]), sess["blocks"], sess["restarts"]), (0, 0, 1))
        # zweiter Durchlauf ohne neues 01 05
        for off in range(0, len(data), 58):
            chunk = data[off:off + 58]
            hid_cmd(sub, HidOp.BLOCK, 0, len(chunk), chunk)
            self.assertEqual(hid_cmd(sub, HidOp.BLOCK_CRC, 0, 2, struct.pack("<H", m.crc16_xmodem(chunk)))[0], 0)
        self.assertEqual(hid_cmd(sub, HidOp.TOTAL_CRC, 0, 2, struct.pack("<H", m.crc16_xmodem(data)))[0], 0)
        self.assertEqual(hid_cmd(sub, HidOp.END_IMAGE)[0], 0)
        sec = sim.completed[HID_SUB][0]
        self.assertEqual((sec.data, sec.restarts, sec.host_crc), (data, 1, m.crc16_xmodem(data)))

    def test_end_without_total_crc_rejected(self):
        sim = self.sim()
        hid_cmd(sim.open(0x3110), HidOp.ENTER_UPDATE)
        self.clock.sleep(2.0)
        sub = sim.open(0x3120)
        hid_cmd(sub, HidOp.START_IMAGE, 0)
        hid_cmd(sub, HidOp.BLOCK, 0, 4, b"abcd")
        hid_cmd(sub, HidOp.BLOCK_CRC, 0, 2, struct.pack("<H", m.crc16_xmodem(b"abcd")))
        self.assertEqual(hid_cmd(sub, HidOp.END_IMAGE)[0], 0x02)
        self.assertEqual(sim.completed[HID_SUB], {})

    def test_blocks_without_block_crc_are_tolerated(self):
        """CRC-fähiges Sub-Gerät, Host lässt 0x5A weg: Blöcke werden übernommen, mit Warnung."""
        sim = self.sim()
        hid_cmd(sim.open(0x3110), HidOp.ENTER_UPDATE)
        self.clock.sleep(2.0)
        sub = sim.open(0x3120)
        data = bytes(range(130))
        self.assertEqual(hid_image(sub, 0, data, 58), 0)
        self.assertEqual(sim.completed[HID_SUB][0].data, data)
        self.assertEqual(len(sim.warnings), 3)
        self.assertIn("ohne 0x5A", sim.warnings[0])

    def test_crc_byte_order(self):
        data = b"\x10\x20\x30"
        crc = m.crc16_xmodem(data)
        for order, le_ok, be_ok in (("le", 0, 2), ("be", 2, 0), ("both", 0, 0)):
            with self.subTest(order=order):
                sim = self.sim(crc_byte_order=order, sub_block_crc=True)
                hid_cmd(sim.open(0x3110), HidOp.ENTER_UPDATE)
                self.clock.sleep(2.0)
                sub = sim.open(0x3120)
                hid_cmd(sub, HidOp.START_IMAGE, 0)
                hid_cmd(sub, HidOp.BLOCK, 0, 3, data)
                self.assertEqual(hid_cmd(sub, HidOp.BLOCK_CRC, 0, 2, struct.pack("<H", crc))[0], le_ok)
                hid_cmd(sub, HidOp.BLOCK, 0, 3, data)
                self.assertEqual(hid_cmd(sub, HidOp.BLOCK_CRC, 0, 2, struct.pack(">H", crc))[0], be_ok)
        with self.assertRaises(ValueError):
            self.sim(crc_byte_order="middle")

    def test_crc16_and_version_compare(self):
        self.assertEqual(m.crc16_xmodem(b"123456789"), 0x31C3)       # Prüfwert CRC-16/XMODEM
        self.assertEqual(m.crc16_xmodem(b"6789", m.crc16_xmodem(b"12345")), 0x31C3)
        ref = m.HID_CRC_MIN_VERSION
        for v, want in (((1, 0, 2, 1), 0), ((1, 0, 2, 0), -1), ((1, 0, 3, 0), 1), ((1, 0, 1, 9), -1),
                        ((1, 0, 0, 9), -1), ((1, 1, 1, 0), 1), ((2, 0, 0, 0), 1), ((0, 9, 9, 9), -1)):
            with self.subTest(v=v):
                self.assertEqual(m.hid_version_cmp(v, ref), want)
        self.assertEqual(m.hid_version_cmp((1, 0, 1, 0), (1, 0, 0, 0)), -1)   # Art 1 sortiert ganz unten

    def test_input_report_layout(self):
        sim = self.sim()
        app = sim.open(0x3110)
        hid_send(app, HidOp.VERSION)
        r = app.read(67, 1.0)
        self.assertEqual((len(r), r[0], r[1], r[2]), (67, 0x01, 0x01, 0x00))

    def test_busy_count(self):
        sim = self.sim()
        sim.busy_on(HidOp.BLOCK, count=5)
        app = sim.open(0x3110)
        hid_cmd(app, HidOp.START_IMAGE, 3)
        st, _, reads = hid_cmd(app, HidOp.BLOCK, 0, 4, b"abcd")
        self.assertEqual((st, reads), (0, 6))

    def test_busy_config_per_opcode(self):
        sim = self.sim(busy_reads={HidOp.END_IMAGE: 3})
        app = sim.open(0x3110)
        hid_cmd(app, HidOp.START_IMAGE, 3)
        self.assertEqual(hid_cmd(app, HidOp.END_IMAGE)[2], 4)

    def test_endless_busy_loop(self):
        sim = self.sim()
        sim.busy_on(HidOp.END_IMAGE, count=None)
        app = sim.open(0x3110)
        hid_cmd(app, HidOp.START_IMAGE, 3)
        hid_send(app, HidOp.END_IMAGE)
        with self.assertRaises(RuntimeError):
            hid_status(app, max_reads=50)
        self.assertEqual(app.read(67, 1.0)[2], 1)      # Gerät meldet weiter busy

    def test_wrong_status_at_block(self):
        sim = self.sim()
        sim.fail_status(HidOp.BLOCK, status=0x03, block=2)
        app = sim.open(0x3110)
        self.assertEqual(hid_image(app, 3, bytes(5000), 1019), 0x03)
        self.assertEqual(len(sim._session["app"]["data"]), 2 * 1019)   # abgelehnter Block 2 fehlt

    def test_disconnect_during_critical_image(self):
        sim = self.sim()
        sim.disconnect_on(HidOp.BLOCK, block=3, channel="app")
        app = sim.open(0x3110)
        with self.assertRaises(OSError) as cm:
            hid_image(app, 0, bytes(6000), 1019)
        self.assertEqual(cm.exception.errno, errno.ENODEV)
        self.assertEqual(sim.find_hidraw(), [])
        with self.assertRaises(OSError):
            app.read(67, 1.0)
        sim.replug()
        self.assertEqual(sim.present_pids(), [0x3120])  # App gelöscht → nur Bootloader

    def test_disconnect_after_command(self):
        sim = self.sim()
        sim.disconnect_on(HidOp.ENTER_UPDATE, phase="after")
        app = sim.open(0x3110)
        hid_send(app, HidOp.ENTER_UPDATE)
        self.assertTrue(sim.update_mode)
        with self.assertRaises(OSError):
            app.read(67, 1.0)

    def test_no_reply_and_short_reply(self):
        sim = self.sim()
        app = sim.open(0x3110)
        sim.drop_reply(HidOp.VERSION)
        with self.assertRaises(TimeoutError):
            hid_cmd(app, HidOp.VERSION)
        self.assertAlmostEqual(self.clock.time(), 1.0)
        sim.short_reply(HidOp.VERSION)
        st, r, _ = hid_cmd(app, HidOp.VERSION)
        self.assertEqual((st, len(r)), (0xFF, 2))

    def test_write_error_and_bad_report_id(self):
        sim = self.sim()
        app = sim.open(0x3110)
        sim.write_error_on(HidOp.VERSION)
        with self.assertRaises(OSError) as cm:
            hid_send(app, HidOp.VERSION)
        self.assertEqual(cm.exception.errno, errno.EIO)
        with self.assertRaises(OSError) as cm:
            app.write(bytes([0x02, HidOp.VERSION]).ljust(1023, b"\0"))
        self.assertEqual(cm.exception.errno, errno.EPIPE)

    def test_protocol_errors(self):
        sim = self.sim()
        app = sim.open(0x3110)
        self.assertEqual(hid_cmd(app, HidOp.BLOCK, 0, 4, b"abcd")[0], 0x02)          # ohne 0x05
        self.assertEqual(hid_cmd(app, HidOp.END_IMAGE)[0], 0x02)                     # ohne Image
        self.assertEqual(hid_cmd(app, 0x77)[0], 0x02)                                # unbekannt
        hid_cmd(app, HidOp.ENTER_UPDATE)
        self.clock.sleep(2.0)
        bl = sim.open(0x3120)
        hid_cmd(bl, HidOp.START_IMAGE, 0)
        self.assertEqual(hid_cmd(bl, HidOp.BLOCK, 0, 59, bytes(59))[0], 0x02)        # > 58 am Sub-Gerät
        self.assertEqual(hid_cmd(bl, HidOp.BLOCK, 0, 0)[0], 0x02)                    # Länge 0
        self.assertEqual(hid_cmd(bl, HidOp.LANGUAGE, 1)[0], 0x02)                    # App-Opcode am Sub
        self.assertEqual(hid_cmd(bl, HidOp.BLOCK_CRC, 0, 2, b"\0\0")[0], 0x02)       # kein offener Block
        self.assertEqual(hid_cmd(bl, HidOp.TOTAL_CRC, 0, 3, b"\0\0\0")[0], 0x02)     # Länge ≠ 2
        self.assertEqual(hid_cmd(app, HidOp.BLOCK_CRC, 0, 2, b"\0\0")[0], 0x02)      # 0x5A an der App
        self.assertEqual(len(sim.warnings), 3)

    def test_image_validator(self):
        sim = self.sim(image_validator=lambda ch, n, data: 0 if data.startswith(b"OK") else 0x04)
        app = sim.open(0x3110)
        self.assertEqual(hid_image(app, 1, b"NOPE" * 10, 1019), 0x04)
        self.assertEqual(hid_image(app, 1, b"OK" * 10, 1019), 0)
        self.assertIn(1, sim.completed["app"])

    def test_pid_switch_option(self):
        sim = self.sim(bootloader_coexists=False)
        app = sim.open(0x3110)
        hid_cmd(app, HidOp.ENTER_UPDATE)
        self.clock.sleep(2.0)
        self.assertEqual(sim.present_pids(), [0x3120])
        with self.assertRaises(OSError):
            hid_cmd(app, HidOp.VERSION)
        bl = sim.open(0x3120)
        hid_cmd(bl, HidOp.RESET, 0)
        self.clock.sleep(2.0)
        self.assertEqual(sim.present_pids(), [0x3110])

    def test_blocking_read_without_data(self):
        sim = self.sim()
        app = sim.open(0x3110)
        with self.assertRaises(TimeoutError):
            app.read(67)

    def test_report_length_strict(self):
        sim = self.sim(strict_report_len=True)
        app = sim.open(0x3110)
        with self.assertRaises(OSError) as cm:
            app.write(bytes([0x01, HidOp.VERSION]))
        self.assertEqual(cm.exception.errno, errno.EINVAL)
        lax = self.sim()
        lax.open(0x3110).write(bytes([0x01, HidOp.VERSION]))
        self.assertEqual(len(lax.warnings), 1)

    def test_hid_log_and_info(self):
        sim = self.sim()
        info = sim.find_hidraw(pid=0x3110)[0]
        self.assertEqual((info.vendor_id, info.bustype, info.bus_name), (0x092B, 3, "USB"))
        self.assertTrue(info.report_descriptor().startswith(b"\x06\x00\xff"))
        app = info.open()
        self.assertEqual(app.get_raw_info(), (3, 0x092B, 0x3110))
        hid_cmd(app, HidOp.VERSION)
        self.assertEqual([r.op for r in sim.log if r.op in ("write", "read")], ["write", "read"])
        self.assertIn("VERSION", sim.log_text())


if __name__ == "__main__":
    unittest.main()
