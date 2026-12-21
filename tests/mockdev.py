"""Simuliertes Sena 30K (CSR BlueCore) am USB – Testdoppel für sdm-linux.

Zweck
-----
Ein Fehlflash kann das Headset zerstören, und während der Entwicklung ist
kein Gerät angeschlossen.  :class:`MockCsrDevice` verhält sich deshalb wie
ein geöffnetes :class:`sdm_linux.usbcore.DeviceHandle` (gleiche
Methodennamen, Parameter, Rückgabewerte und Fehlerklassen), hinter dem ein
simuliertes CSR-BlueCore-Gerät steckt:

* **USB-DFU 1.0/1.1** mit vollständigem Zustandsautomaten (appIDLE …
  dfuERROR), Laufzeit- und DFU-Modus (DETACH + USB-Reset → DFU-Modus mit
  eigener PID), Blockempfang, GETSTATUS mit ``bwPollTimeout``,
  Manifestation, UPLOAD und allen Fehlerzuständen.
* **CSR-BCCMD über HCI**: HCI-Kommando 0xFC00 als Class-Request
  (bmRequestType 0x20) auf EP0, Antwort als HCI-Vendor-Event 0xFF auf dem
  Interrupt-IN-Endpoint 0x81.  PS-Store (RAM/I/F/ROM) als Dicts, GET/SET,
  Statuscodes, Sequenznummern, Fragmentierung.
* **Protokoll** aller Transfers und Verwaltungsaufrufe (:attr:`MockCsrDevice.log`).
* **Fehlerinjektion** (:class:`Fault`): DFU-Status bei Block N, Timeouts,
  STALLs, unerwartetes Trennen, BCCMD-Statuscodes, verlorene Antworten …
* :class:`MockUsbBus` ersetzt :class:`sdm_linux.usbcore.Context`
  (``find``/``find_one``/``open_device``/``wait_for_device``/
  ``wait_for_device_gone``) für Re-Enumerationen nach Reset/DETACH.

Herkunft der Werte
------------------
Alle Protokollkonstanten stehen in Abschnitt 1, alle gerätespezifischen
Werte in :class:`MockConfig` (Abschnitt 2).  Jede Zeile ist markiert:

* ``[Spec]``   USB-DFU 1.1 (usb.org, DFU_1.1.pdf) bzw. USB 2.0 Kap. 9
* ``[BlueZ]``  BlueZ 5.50 ``tools/csr.h``, ``csr.c``, ``csr_usb.c``,
  ``bccmd.c`` bzw. BlueZ 4.101 ``tools/dfutool.c``; nur als
  Protokollbeschreibung gelesen, kein Code übernommen
* ``[RE]``     ``research/*.md`` (Rekonstruktion von csrbc.sys/DFUEngine.dll/INF)
* ``[Annahme]`` nicht belegt – gegen Rekonstruktion bzw. Gerät prüfen

Benutzung (Kurzfassung)
-----------------------
::

    from mockdev import MockCsrDevice, MockUsbBus, VirtualClock
    clock = VirtualClock()
    dev = MockCsrDevice(clock=clock)          # Laufzeitmodus, PID 0x3111
    bus = MockUsbBus(dev)                     # statt usbcore.Context()
    h = bus.open_device(0x092B, 0x3111)       # == dev
    h.claim_interface(2)
    h.control_transfer(0x21, 0, 1000, 2)      # DFU_DETACH
    try:
        h.reset()                             # wie usbcore: NOT_FOUND bei Re-Enumeration
    except USBNotFoundError:
        pass
    h = bus.wait_for_device(0x092B, 0xFFFF).open()
    ...                                       # DFU-Download, siehe test_mockdev.py
    print(dev.log_text())

Für schnelle Tests ``VirtualClock`` verwenden und im Code unter Test
``clock.sleep`` statt ``time.sleep`` injizieren.  Mit der Standarduhr
(:class:`RealClock`) laufen die (kleinen) Poll-Timeouts in Echtzeit.

Grenzen
-------
* Das Objekt ist Gerät *und* Handle zugleich: nach ``reopen()``/``open()``
  funktioniert auch eine alte Referenz wieder (echte Handles bleiben tot).
* Der HID-Weg (laut ``research/exe-30k-flow.md`` der tatsächliche
  Update-Weg des 30K: App-HID 0x3110, nach ``01 50`` zusätzlich das zweite
  HID-Gerät 0x3120) ist separat als :class:`MockHid30k` simuliert
  (Schnittstelle wie :class:`sdm_linux.hidraw.HidrawDevice`, Abschnitt 10;
  ``sim.open`` passt direkt als ``opener`` für ``hid30k.run_update``).
* Isochrone Transfers (SCO) werden nicht simuliert.
"""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import enum
import errno
import os
import random
import struct
import sys
import threading
import time
import zlib
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Iterator

__all__ = [
    # Konstanten / Enums
    "DfuRequest", "DfuState", "DfuStatus", "BccmdType", "BccmdStatus", "Varid", "PsStores",
    # Konfiguration, Uhr, Fehler
    "MockConfig", "RealClock", "VirtualClock", "default_error_factory",
    "USBError", "USBIOError", "USBTimeoutError", "USBPipeError", "USBNoDeviceError",
    "USBBusyError", "USBNotFoundError", "USBInvalidParamError",
    # Hilfsfunktionen für Pakete
    "BccmdPdu", "HciEvent", "DfuStatusResponse",
    "build_bccmd_pdu", "parse_bccmd_pdu", "build_hci_command", "build_csr_vendor_commands",
    "build_bccmd_command", "parse_hci_event", "parse_bccmd_event", "parse_dfu_status",
    "words_to_bytes", "bytes_to_words", "ps_get_payload", "ps_set_payload", "make_test_firmware",
    "default_image_validator",
    # Simulator
    "PsStoreSim", "Fault", "FaultContext", "TransferRecord", "MockCsrDevice", "MockDeviceInfo",
    "MockUsbBus",
    # HID-Weg (30K laut research/exe-30k-flow.md)
    "HidOp", "MockHidConfig", "HidFault", "HidRecord", "HidSection", "MockHidrawInfo", "MockHidHandle",
    "MockHid30k", "make_hid_test_image", "crc16_xmodem", "hid_version_cmp", "HID_APP", "HID_SUB", "HID_BL",
]

# ===========================================================================
# 1. PROTOKOLLKONSTANTEN
# ===========================================================================

# --- libusb-Fehlercodes (enum libusb_error, libusb.h) ----------------------
LIBUSB_SUCCESS = 0
LIBUSB_ERROR_IO = -1
LIBUSB_ERROR_INVALID_PARAM = -2
LIBUSB_ERROR_ACCESS = -3
LIBUSB_ERROR_NO_DEVICE = -4
LIBUSB_ERROR_NOT_FOUND = -5
LIBUSB_ERROR_BUSY = -6
LIBUSB_ERROR_TIMEOUT = -7
LIBUSB_ERROR_OVERFLOW = -8
LIBUSB_ERROR_PIPE = -9            # = STALL
LIBUSB_ERROR_OTHER = -99

LIBUSB_ERROR_NAMES = {
    LIBUSB_SUCCESS: "LIBUSB_SUCCESS",
    LIBUSB_ERROR_IO: "LIBUSB_ERROR_IO",
    LIBUSB_ERROR_INVALID_PARAM: "LIBUSB_ERROR_INVALID_PARAM",
    LIBUSB_ERROR_ACCESS: "LIBUSB_ERROR_ACCESS",
    LIBUSB_ERROR_NO_DEVICE: "LIBUSB_ERROR_NO_DEVICE",
    LIBUSB_ERROR_NOT_FOUND: "LIBUSB_ERROR_NOT_FOUND",
    LIBUSB_ERROR_BUSY: "LIBUSB_ERROR_BUSY",
    LIBUSB_ERROR_TIMEOUT: "LIBUSB_ERROR_TIMEOUT",
    LIBUSB_ERROR_OVERFLOW: "LIBUSB_ERROR_OVERFLOW",
    LIBUSB_ERROR_PIPE: "LIBUSB_ERROR_PIPE",
    LIBUSB_ERROR_OTHER: "LIBUSB_ERROR_OTHER",
}

# Kurznamen für das Transferprotokoll (TransferRecord.result)
RESULT_NAMES = {
    LIBUSB_ERROR_IO: "io_error",
    LIBUSB_ERROR_INVALID_PARAM: "invalid_param",
    LIBUSB_ERROR_ACCESS: "access",
    LIBUSB_ERROR_NO_DEVICE: "no_device",
    LIBUSB_ERROR_NOT_FOUND: "not_found",
    LIBUSB_ERROR_BUSY: "busy",
    LIBUSB_ERROR_TIMEOUT: "timeout",
    LIBUSB_ERROR_OVERFLOW: "overflow",
    LIBUSB_ERROR_PIPE: "stall",
    LIBUSB_ERROR_OTHER: "other",
}

# --- USB 2.0 Kap. 9 [Spec] --------------------------------------------------
USB_DIR_IN = 0x80
USB_TYPE_MASK = 0x60
USB_TYPE_STANDARD = 0x00
USB_TYPE_CLASS = 0x20
USB_TYPE_VENDOR = 0x40
USB_RECIP_MASK = 0x1F
USB_RECIP_DEVICE = 0x00
USB_RECIP_INTERFACE = 0x01
USB_RECIP_ENDPOINT = 0x02

USB_REQ_GET_STATUS = 0x00
USB_REQ_CLEAR_FEATURE = 0x01
USB_REQ_SET_FEATURE = 0x03
USB_REQ_GET_DESCRIPTOR = 0x06
USB_REQ_GET_CONFIGURATION = 0x08
USB_REQ_SET_CONFIGURATION = 0x09
USB_REQ_GET_INTERFACE = 0x0A
USB_REQ_SET_INTERFACE = 0x0B

USB_DT_DEVICE = 0x01
USB_DT_CONFIG = 0x02
USB_DT_STRING = 0x03
USB_DT_INTERFACE = 0x04
USB_DT_ENDPOINT = 0x05
USB_DT_DFU_FUNCTIONAL = 0x21      # [Spec] DFU 1.1 Tab. 4.2

USB_EP_ISO = 0x01
USB_EP_BULK = 0x02
USB_EP_INTERRUPT = 0x03

# --- USB-DFU 1.1 [Spec] -----------------------------------------------------
DFU_REQTYPE_OUT = 0x21            # Class | Interface | Host→Gerät
DFU_REQTYPE_IN = 0xA1             # Class | Interface | Gerät→Host
DFU_IFACE_CLASS = 0xFE            # Application Specific
DFU_IFACE_SUBCLASS = 0x01         # Device Firmware Upgrade
DFU_STATUS_LEN = 6                # bStatus, bwPollTimeout[3], bState, iString

DFU_ATTR_CAN_DNLOAD = 0x01        # bitCanDnload
DFU_ATTR_CAN_UPLOAD = 0x02        # bitCanUpload
DFU_ATTR_MANIFESTATION_TOLERANT = 0x04  # bitManifestationTolerant
DFU_ATTR_WILL_DETACH = 0x08       # bitWillDetach (erst DFU 1.1)


class DfuRequest(enum.IntEnum):
    """bRequest der DFU-Class-Requests (DFU 1.1 Tab. 3.2)."""
    DETACH = 0
    DNLOAD = 1
    UPLOAD = 2
    GETSTATUS = 3
    CLRSTATUS = 4
    GETSTATE = 5
    ABORT = 6


DFU_IN_REQUESTS = frozenset({DfuRequest.UPLOAD, DfuRequest.GETSTATUS, DfuRequest.GETSTATE})


class DfuState(enum.IntEnum):
    """bState (DFU 1.1 Kap. 6.1.2)."""
    APP_IDLE = 0
    APP_DETACH = 1
    DFU_IDLE = 2
    DFU_DNLOAD_SYNC = 3
    DFU_DNBUSY = 4
    DFU_DNLOAD_IDLE = 5
    DFU_MANIFEST_SYNC = 6
    DFU_MANIFEST = 7
    DFU_MANIFEST_WAIT_RESET = 8
    DFU_UPLOAD_IDLE = 9
    DFU_ERROR = 10


DFU_STATE_NAMES = {
    DfuState.APP_IDLE: "appIDLE",
    DfuState.APP_DETACH: "appDETACH",
    DfuState.DFU_IDLE: "dfuIDLE",
    DfuState.DFU_DNLOAD_SYNC: "dfuDNLOAD-SYNC",
    DfuState.DFU_DNBUSY: "dfuDNBUSY",
    DfuState.DFU_DNLOAD_IDLE: "dfuDNLOAD-IDLE",
    DfuState.DFU_MANIFEST_SYNC: "dfuMANIFEST-SYNC",
    DfuState.DFU_MANIFEST: "dfuMANIFEST",
    DfuState.DFU_MANIFEST_WAIT_RESET: "dfuMANIFEST-WAIT-RESET",
    DfuState.DFU_UPLOAD_IDLE: "dfuUPLOAD-IDLE",
    DfuState.DFU_ERROR: "dfuERROR",
}


class DfuStatus(enum.IntEnum):
    """bStatus (DFU 1.1 Kap. 6.1.2)."""
    OK = 0x00
    ERR_TARGET = 0x01        # Datei nicht für dieses Gerät
    ERR_FILE = 0x02          # herstellerspezifische Prüfung fehlgeschlagen
    ERR_WRITE = 0x03
    ERR_ERASE = 0x04
    ERR_CHECK_ERASED = 0x05
    ERR_PROG = 0x06
    ERR_VERIFY = 0x07
    ERR_ADDRESS = 0x08       # Adresse außerhalb des Bereichs
    ERR_NOTDONE = 0x09       # 0-Byte-DNLOAD, Gerät hält Daten für unvollständig
    ERR_FIRMWARE = 0x0A      # Firmware defekt, kein Rückweg in den Laufzeitmodus
    ERR_VENDOR = 0x0B
    ERR_USBR = 0x0C
    ERR_POR = 0x0D
    ERR_UNKNOWN = 0x0E
    ERR_STALLEDPKT = 0x0F    # Gerät hat einen unerwarteten Request gestallt


# --- HCI über USB [BlueZ csr_usb.c, RE csrbc-sys.md §5] ---------------------
HCI_REQTYPE_COMMAND = 0x20        # Class | Device | Host→Gerät; bRequest/wValue/wIndex = 0
HCI_REQ_COMMAND = 0x00
HCI_OGF_VENDOR = 0x3F
HCI_OPCODE_CSR_VENDOR = 0xFC00    # OGF 0x3F, OCF 0x000
HCI_OP_RESET = 0x0C03
HCI_OP_READ_LOCAL_NAME = 0x0C14
HCI_OP_READ_LOCAL_VERSION = 0x1001
HCI_OP_READ_BD_ADDR = 0x1009
HCI_EVT_CMD_COMPLETE = 0x0E
HCI_EVT_CMD_STATUS = 0x0F
HCI_EVT_VENDOR = 0xFF
HCI_ERR_UNKNOWN_COMMAND = 0x01
HCI_MAX_PARAM_LEN = 255

# Kanalbyte ("payload descriptor") vor dem BCCMD-PDU [BlueZ]: 0xC2 = erstes+letztes
# Fragment, Kanal 2.  Bit 7 = letztes Fragment, Bit 6 = erstes Fragment.
CSR_DESC_LAST = 0x80
CSR_DESC_FIRST = 0x40
CSR_DESC_CHANNEL_MASK = 0x3F
CSR_CHANNEL_BCCMD = 2
CSR_CHANNEL_HQ = 3
CSR_MAX_FRAGMENT = HCI_MAX_PARAM_LEN - 1   # 254 Byte PDU je HCI-Kommando/Event


class BccmdType(enum.IntEnum):
    """BCCMD-Kommandotyp (erstes Wort des PDU) [BlueZ csr.c / csr_usb.c]."""
    GETREQ = 0x0000
    GETRESP = 0x0001
    SETREQ = 0x0002


class BccmdStatus(enum.IntEnum):
    """BCCMD-Status (fünftes Wort).  [Annahme] Nur OK = 0 ist in BlueZ belegt
    (alles ≠ 0 → ENXIO); die übrigen Werte entsprechen der üblichen CSR-
    Nummerierung, ließen sich aber nicht öffentlich verifizieren."""
    OK = 0x0000
    NO_SUCH_VARID = 0x0001
    TOO_BIG = 0x0002
    NO_VALUE = 0x0003
    BAD_REQ = 0x0004
    NO_ACCESS = 0x0005
    READ_ONLY = 0x0006
    WRITE_ONLY = 0x0007
    ERROR = 0x0008
    PERMISSION_DENIED = 0x0009


BCCMD_HEADER_WORDS = 5            # type, length, seqno, varid, status [BlueZ]
BCCMD_MIN_WORDS = 9               # BlueZ füllt kurze PDUs auf 9 Wörter auf [BlueZ csr_usb.c]


class Varid(enum.IntEnum):
    """BCCMD-Variablen-IDs [BlueZ csr.h] (Typ im Kommentar)."""
    PS_CLR_ALL = 0x000B            # valueless
    PS_FACTORY_SET = 0x000C        # valueless
    PS_CLR_ALL_STORES = 0x082D     # uint16 (stores)
    BC01_STATUS = 0x2801           # uint16
    BUILDID = 0x2819               # uint16
    CHIPVER = 0x281A               # uint16
    CHIPREV = 0x281B               # uint16
    INTERFACE_VERSION = 0x2825     # uint16
    RAND = 0x282A                  # uint16
    MAX_CRYPT_KEY_LENGTH = 0x282C  # uint16
    CHIPANAREV = 0x2836            # uint16
    BUILDID_LOADER = 0x2838        # uint16
    BT_CLOCK = 0x2C00              # uint32 (oberes Wort zuerst)
    PS_NEXT = 0x3005               # complex: key, stores, next
    PS_SIZE = 0x3006               # complex: key, stores→len
    ADC_RES = 0x3007
    CRYPT_KEY_LENGTH = 0x3008
    PICONET_INSTANCE = 0x3009
    GET_CLR_EVT = 0x300A
    GET_NEXT_BUILDDEF = 0x300B
    PS_MEMORY_TYPE = 0x3012        # complex: stores, type
    READ_BUILD_NAME = 0x301C       # complex
    COLD_RESET = 0x4001            # valueless, keine Antwort
    WARM_RESET = 0x4002            # valueless, keine Antwort
    COLD_HALT = 0x4003             # valueless, keine Antwort
    WARM_HALT = 0x4004             # valueless, keine Antwort
    INIT_BT_STACK = 0x4005
    ACTIVATE_BT_STACK = 0x4006
    ENABLE_TX = 0x4007
    DISABLE_TX = 0x4008
    RECAL = 0x4009
    PS_FACTORY_RESTORE = 0x400D
    PS_FACTORY_RESTORE_ALL = 0x400E
    PS_DEFRAG_RESET = 0x400F
    KILL_VM_APPLICATION = 0x4010
    HOPPING_ON = 0x4011
    CANCEL_PAGE = 0x4012
    PS_CLR = 0x4818                # uint16 (key)
    MAP_SCO_PCM = 0x481C           # uint16
    ADC = 0x4829
    SINGLE_CHAN = 0x482E
    RADIOTEST = 0x5004
    PS_CLR_STORES = 0x500C         # complex: key, stores
    NO_VARIABLE = 0x6000
    CONFIG_UART = 0x6802
    PANIC_ARG = 0x6805
    FAULT_ARG = 0x6806
    MAX_TX_POWER = 0x6827
    DEFAULT_TX_POWER = 0x682B
    PS = 0x7003                    # complex: key, len, stores, value…


# BCCMD-Resets/Halts, auf die BlueZ keine Antwort erwartet [BlueZ csr_usb.c]
BCCMD_NO_REPLY_VARIDS = frozenset({Varid.COLD_RESET, Varid.WARM_RESET, Varid.COLD_HALT, Varid.WARM_HALT})


class PsStores(enum.IntFlag):
    """PS-Store-Auswahl [BlueZ bccmd.c]: 0 = default, 1 = PSI (implementation),
    2 = PSF (factory), 4 = PSROM, 8 = PSRAM."""
    DEFAULT = 0x0000
    PSI = 0x0001
    PSF = 0x0002
    PSROM = 0x0004
    PSRAM = 0x0008


# Suchreihenfolge beim Lesen (oberster Store gewinnt). [Annahme] CSR-übliche
# Reihenfolge RAM → I → F → ROM; Store 0 (default) = alle.
PS_READ_ORDER = (PsStores.PSRAM, PsStores.PSI, PsStores.PSF, PsStores.PSROM)

# Testfirmware: hinter dem CSR-Magic eine Kennung und die Build-ID.
CSR_DFU_MAGIC_PREFIX = b"CSR-dfu"       # [BlueZ dfutool] "CSR-dfu1"/"CSR-dfu2"
MOCK_FW_TAG = b"MOCKFW"

RUNTIME = "runtime"
DFU = "dfu"


# ===========================================================================
# 2. GERÄTESPEZIFISCHE WERTE – hier an die Rekonstruktion anpassen
# ===========================================================================

def _default_factory_ps() -> dict[int, list[int]]:
    """Beispiel-PS-Inhalt (Factory-Store).  Keys aus research/exe-settings.md
    bzw. research/prior-art.md, Werte sind PLATZHALTER [Annahme]."""
    name = b"SENA 30K".ljust(16, b"\0")
    return {
        0x0001: [0x0030, 0x0C01, 0x005B, 0x0002],   # PSKEY_BDADDR, 8 B, Layout opak
        0x0108: bytes_to_words(name),              # Gerätename (gekürzt)
        0x02A3: [0x3110],                          # Modell-ID (USR25) [RE] – Wert geraten
        0x02A4: [0x0001, 0x0000],                  # FW-Version (USR26) [RE] – Wert geraten
        0x02BE: [0x092B],                          # PSKEY_USB_VENDOR_ID [RE]
        0x02BF: [0x3111],                          # PSKEY_USB_PRODUCT_ID [RE]
        0x02CB: [0xFFFF],                          # PSKEY_USB_DFU_PRODUCT_ID [RE]
    }


@dataclass
class MockConfig:
    """Alle anpassbaren Eigenschaften des simulierten Geräts.

    Übergabe: ``MockCsrDevice(MockConfig(...))`` oder einzelne Felder als
    Schlüsselwortargumente: ``MockCsrDevice(dfu_product_id=0xB111)``.
    """

    # --- Identität ------------------------------------------------------
    vendor_id: int = 0x092B                    # [RE] INF USB\VID_092b
    runtime_product_id: int = 0x3111           # [RE] INF "Sena 30K"
    dfu_product_id: int | None = 0xFFFF        # [RE] INF "Sena BluetoothDevice DFU" (PID_ffff), für den 30K
    #                                            vermutet; Alternative CSR-Muster Bit 15 → 0xB111. None = PID bleibt.
    bcd_usb: int = 0x0200
    bcd_device_runtime: int = 0x0100           # [Annahme]
    bcd_device_dfu: int = 0x0100               # [Annahme]
    max_packet_size0: int = 64                 # [Annahme]
    manufacturer: str = "Sena (Mock)"
    product_runtime: str = "Sena 30K (Mock)"
    product_dfu: str = "Sena BluetoothDevice DFU (Mock)"
    serial_number: str = "MOCK30K0001"
    runtime_device_class: tuple[int, int, int] = (0xE0, 0x01, 0x01)   # [Annahme] BT-Controller wie CSR-Dongles
    dfu_device_class: tuple[int, int, int] = (0xFE, 0x01, 0x00)       # [RE] csrbc.sys: DFU-Modus = FE/01/(00|02)
    bus_number: int = 1
    port_numbers: tuple[int, ...] = (2,)

    # --- Interfaces / Endpoints -----------------------------------------
    hci_interface: int = 0                     # [RE] HCI-EPs auf Interface 0
    sco_interface: int | None = 1              # [RE] Iso auf Interface 1
    sco_alt_settings: int = 6                  # [RE] csrbc: Alt 0…5
    runtime_dfu_interface: int | None = 2      # [Annahme] CSR-Dongle-Layout; None = kein Laufzeit-DFU-Interface
    dfu_mode_interface: int = 0                # [Spec] DFU-Modus hat genau ein Interface
    runtime_dfu_protocol: int = 0x01           # [Spec]/[RE] Runtime-Protokoll 01
    dfu_mode_protocol: int = 0x00              # [Annahme] DFU 1.0 / CSR: 00 (DFU 1.1: 02)
    ep_hci_event: int = 0x81                   # [BlueZ] csr_usb liest EP 0x81
    ep_acl_in: int = 0x82                      # [Annahme]
    ep_acl_out: int = 0x02                     # [Annahme]
    ep_sco_in: int = 0x83                      # [Annahme]
    ep_sco_out: int = 0x03                     # [Annahme]
    hci_event_max_packet: int = 16             # [Annahme] wMaxPacketSize des Interrupt-EP
    #: Kernel-Treiber, die nach jeder Enumeration gebunden sind (Interface → Name).
    kernel_drivers_runtime: dict[int, str] = field(default_factory=lambda: {0: "btusb", 1: "btusb"})  # [Annahme]
    kernel_drivers_dfu: dict[int, str] = field(default_factory=dict)
    #: False: wie usbfs – Transfer auf ein nicht geclaimtes, treiberfreies Interface
    #: claimt es automatisch (mit Warnung).  True: Fehler LIBUSB_ERROR_IO.
    strict_claim: bool = False

    # --- DFU-Funktionsdeskriptor ------------------------------------------
    dfu_attributes: int = DFU_ATTR_CAN_DNLOAD | DFU_ATTR_CAN_UPLOAD   # [Annahme] nicht tolerant, kein WillDetach
    detach_timeout_ms: int = 5000              # [Annahme] wDetachTimeOut
    transfer_size: int = 1023                  # [BlueZ dfutool] / [RE] fwupd dfu-csr: 1023 Byte
    bcd_dfu: int = 0x0100                      # [Annahme] DFU 1.0

    # --- DFU-Zeitverhalten ------------------------------------------------
    dnload_busy_polls: int = 1                 # GETSTATUS-Antworten mit dfuDNBUSY je Block (0 = sofort fertig)
    dnload_poll_timeout_ms: int = 5            # bwPollTimeout in dfuDNBUSY [Annahme]
    erase_poll_timeout_ms: int = 20            # Zuschlag beim ersten Block (Flash löschen) [Annahme]
    idle_poll_timeout_ms: int = 0              # bwPollTimeout in ruhigen Zuständen
    manifest_poll_timeout_ms: int = 50         # bwPollTimeout in dfuMANIFEST [Annahme]
    enforce_poll_timeout: bool = True          # [Spec] Request vor Ablauf in dfuDNBUSY/dfuMANIFEST → STALL, dfuERROR
    poll_tolerance_ms: float = 0.5             # Messungenauigkeit bei RealClock
    runtime_getstatus_supported: bool = True   # [Spec] GETSTATUS/GETSTATE im appIDLE optional
    status_istring: int = 0
    #: Verhalten in dfuMANIFEST-WAIT-RESET [Spec: Gerät reagiert evtl. gar nicht]:
    #: "answer" (GETSTATUS/GETSTATE werden beantwortet), "timeout", "stall"
    wait_reset_behavior: str = "answer"

    # --- DFU-Downloadregeln -------------------------------------------------
    first_block_number: int = 0                # [BlueZ dfutool] Blöcke ab 0
    check_block_sequence: bool = True
    allow_block_retransmit: bool = True        # gleiche Blocknummer nochmal = Block ersetzen
    sequence_error_status: int = DfuStatus.ERR_ADDRESS   # [Annahme]
    max_image_size: int = 2 * 1024 * 1024      # [Annahme]
    erase_on_first_block: bool = True          # [Annahme] nach dem 1. Block ist die alte Firmware weg
    #: [BlueZ dfutool] setzt nach dem letzten (kurzen) Block bzw. 0-Byte-DNLOAD
    #: ohne weitere GETSTATUS zurück → das Gerät manifestiert beim Reset.
    implicit_manifest_on_reset: bool = True
    #: (dev, image) -> DfuStatus; None → default_image_validator
    image_validator: Callable[["MockCsrDevice", bytes], int] | None = None
    require_csr_magic: bool = False            # Image muss mit b"CSR-dfu" beginnen (sonst errFILE)
    #: (dev, image) -> bool; False → 0-Byte-DNLOAD wird mit errNOTDONE gestallt
    download_complete_check: Callable[["MockCsrDevice", bytes], bool] | None = None
    #: (dev, image) -> Build-ID oder None (Default: liest make_test_firmware-Kennung)
    build_id_from_image: Callable[[bytes], int | None] | None = None
    #: Rückruf nach erfolgreicher Manifestation: (dev, image)
    on_firmware_installed: Callable[["MockCsrDevice", bytes], None] | None = None

    # --- Re-Enumeration -----------------------------------------------------
    #: "reenumerate": wie libusb/usbcore – reset() wirft NOT_FOUND, wenn sich
    #: die Deskriptoren ändern; nach Chip-Reset/WillDetach ist das Handle tot
    #: (NO_DEVICE) bis reopen()/MockUsbBus.open_device().  "inplace": das
    #: Objekt bleibt gültig, der Modus wechselt stillschweigend.
    reset_behavior: str = "reenumerate"
    reenumerate_delay_ms: int = 0              # Zeit, in der das Gerät nach Re-Enumeration fehlt
    #: [Annahme] Soll ein BCCMD-Cold/Warm-Reset in den DFU-Modus führen?
    #: bool oder (dev) -> bool (z. B. abhängig von einem PS-Key).
    enter_dfu_on_chip_reset: bool | Callable[["MockCsrDevice"], bool] = False

    # --- Firmware -----------------------------------------------------------
    initial_firmware: bytes | None = None      # None → make_test_firmware(initial_firmware_size, build_id)
    initial_firmware_size: int = 8192
    firmware_version: str = "mock-1.0"

    # --- BCCMD / HCI ----------------------------------------------------------
    build_id: int = 0x1F3A                     # [Annahme] Platzhalter
    build_id_loader: int = 0x1F00              # [Annahme]
    chip_version: int = 0x0000                 # [Annahme]
    chip_revision: int = 0x0000                # [Annahme]
    chip_ana_revision: int = 0x0000            # [Annahme]
    interface_version: int = 0x0000            # [Annahme]
    build_name: str = "sena_30k_mock"          # [Annahme] Layout von READ_BUILD_NAME unbelegt
    bccmd_max_pdu_words: int = 256             # [Annahme] größere PDUs → TOO_BIG
    bccmd_reply_to_reset: bool = False         # [BlueZ] Reset/Halt ohne Antwort
    bccmd_strict_seq: bool = False             # True: nicht fortlaufende seqno → Eintrag in dev.warnings
    #: Max. Bytes je interrupt_transfer (None = ganzes Event).  [RE] Der
    #: Windows-Treiber liefert Stücke ≤ 128 B → Host muss zusammensetzen.
    interrupt_chunk: int | None = None
    ps_missing_key_status: int = BccmdStatus.NO_VALUE    # [Annahme]
    ps_short_read_status: int = BccmdStatus.TOO_BIG      # [Annahme] angefragte Länge < Key-Länge
    ps_read_only_status: int = BccmdStatus.NO_ACCESS     # [Annahme] Key in ps_read_only_keys / Ziel ROM
    ps_default_write_store: int = PsStores.PSI           # [Annahme] stores=0 beim Schreiben → PSI
    ps_clr_stores: int = PsStores.PSI | PsStores.PSRAM   # [Annahme] Wirkung von PS_CLR / PS_CLR_ALL
    ps_max_key_words: int = 512                          # [Annahme]
    ps_read_only_keys: frozenset[int] = frozenset()
    initial_ps_factory: dict[int, list[int]] = field(default_factory=_default_factory_ps)
    initial_ps_implementation: dict[int, list[int]] = field(default_factory=dict)
    initial_ps_rom: dict[int, list[int]] = field(default_factory=dict)
    bd_addr: str = "00:02:5B:30:0C:01"         # [Annahme] 00:02:5B = CSR-OUI
    hci_version: int = 0x07                    # [Annahme] Bluetooth 4.1
    hci_revision: int = 0x0000
    lmp_version: int = 0x07
    manufacturer_id: int = 0x000A              # Bluetooth-SIG-Company-ID von CSR
    local_name: str = "SENA 30K"
    #: Vendor-Requests (bmRequestType, bRequest, wValue, wIndex), die mit ACK
    #: beantwortet werden.  [RE] csrbc.sys sendet 0x40/0x00/0x0001/0 beim Close.
    vendor_requests_ok: frozenset[tuple[int, int, int, int]] = frozenset({(0x40, 0x00, 0x0001, 0x0000)})


# ===========================================================================
# 3. FEHLER UND UHREN
# ===========================================================================

def _import_usbcore():
    """sdm_linux.usbcore importieren (lädt libusb erst bei Bedarf)."""
    try:
        from sdm_linux import usbcore as mod  # type: ignore[import-not-found]
        return mod
    except Exception:
        pass
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.isfile(os.path.join(root, "sdm_linux", "usbcore.py")):
        if root not in sys.path:
            sys.path.insert(0, root)
        try:
            from sdm_linux import usbcore as mod  # type: ignore[import-not-found]
            return mod
        except Exception:
            return None
    return None


_usbcore = _import_usbcore()


class _FallbackUSBError(Exception):
    """Ersatz für usbcore.USBError, falls usbcore nicht importierbar ist."""

    def __init__(self, code: int, function: str | None = None, description: str | None = None):
        self.code = int(code)
        self.name = LIBUSB_ERROR_NAMES.get(self.code, f"LIBUSB_ERROR_UNKNOWN({code})")
        self.function = function
        self.description = description or ""
        self.transferred = 0
        self.data = b""
        super().__init__(self.code, self.name)

    def __str__(self) -> str:
        text = f"{self.function}: {self.name}" if self.function else self.name
        return f"{text} ({self.description})" if self.description else text

    @staticmethod
    def from_code(code: int, function: str | None = None, description: str | None = None):
        return _FALLBACK_CLASSES.get(int(code), _FallbackUSBError)(code, function, description)


class _FallbackIOError(_FallbackUSBError): pass
class _FallbackInvalidParamError(_FallbackUSBError): pass
class _FallbackNoDeviceError(_FallbackUSBError): pass
class _FallbackNotFoundError(_FallbackUSBError): pass
class _FallbackBusyError(_FallbackUSBError): pass
class _FallbackTimeoutError(_FallbackUSBError): pass
class _FallbackPipeError(_FallbackUSBError): pass


_FALLBACK_CLASSES = {
    LIBUSB_ERROR_IO: _FallbackIOError,
    LIBUSB_ERROR_INVALID_PARAM: _FallbackInvalidParamError,
    LIBUSB_ERROR_NO_DEVICE: _FallbackNoDeviceError,
    LIBUSB_ERROR_NOT_FOUND: _FallbackNotFoundError,
    LIBUSB_ERROR_BUSY: _FallbackBusyError,
    LIBUSB_ERROR_TIMEOUT: _FallbackTimeoutError,
    LIBUSB_ERROR_PIPE: _FallbackPipeError,
}

if _usbcore is not None:
    USBError = _usbcore.USBError
    USBIOError = _usbcore.USBIOError
    USBInvalidParamError = _usbcore.USBInvalidParamError
    USBNoDeviceError = _usbcore.USBNoDeviceError
    USBNotFoundError = _usbcore.USBNotFoundError
    USBBusyError = _usbcore.USBBusyError
    USBTimeoutError = _usbcore.USBTimeoutError
    USBPipeError = _usbcore.USBPipeError
    DeviceWaitTimeout = _usbcore.DeviceWaitTimeout
else:  # pragma: no cover - nur ohne sdm_linux
    USBError = _FallbackUSBError
    USBIOError = _FallbackIOError
    USBInvalidParamError = _FallbackInvalidParamError
    USBNoDeviceError = _FallbackNoDeviceError
    USBNotFoundError = _FallbackNotFoundError
    USBBusyError = _FallbackBusyError
    USBTimeoutError = _FallbackTimeoutError
    USBPipeError = _FallbackPipeError

    class DeviceWaitTimeout(TimeoutError):
        pass


def default_error_factory(code: int, function: str | None = None, description: str | None = None) -> Exception:
    """Erzeugt die Exception zu einem libusb-Fehlercode – mit usbcore dessen
    Klassen (``USBError.from_code``), sonst die Ersatzklassen."""
    return USBError.from_code(code, function, description)


class RealClock:
    """Echtzeituhr (monoton)."""

    def time(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class VirtualClock:
    """Simulierte Uhr: ``sleep`` rückt nur die Zeit vor (Tests ohne Wartezeit)."""

    def __init__(self, start: float = 0.0):
        self._now = float(start)

    def time(self) -> float:
        return self._now

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self._now += float(seconds)

    advance = sleep


# ===========================================================================
# 4. PAKET-HILFSFUNKTIONEN (BCCMD/HCI/DFU)
# ===========================================================================

def words_to_bytes(words: Iterable[int]) -> bytes:
    """uint16-Wörter → Bytes (little-endian)."""
    words = list(words)
    return struct.pack(f"<{len(words)}H", *[w & 0xFFFF for w in words])


def bytes_to_words(data: bytes) -> list[int]:
    """Bytes → uint16-Wörter (little-endian, ungerade Länge wird mit 0 aufgefüllt)."""
    data = bytes(data)
    if len(data) % 2:
        data += b"\0"
    return list(struct.unpack(f"<{len(data) // 2}H", data))


@dataclass(frozen=True)
class BccmdPdu:
    """Ein BCCMD-PDU: fünf Header-Wörter plus Nutzdaten."""
    type: int
    length: int          # Gesamtlänge in Wörtern inkl. Header
    seq: int
    varid: int
    status: int
    payload: bytes

    def words(self) -> list[int]:
        return bytes_to_words(self.payload)

    def to_bytes(self) -> bytes:
        return struct.pack("<5H", self.type, self.length, self.seq, self.varid, self.status) + self.payload


def build_bccmd_pdu(cmd_type: int, varid: int, seq: int, payload: bytes = b"", status: int = 0, *,
                    min_words: int = BCCMD_MIN_WORDS, length_words: int | None = None) -> bytes:
    """BCCMD-PDU bauen.  Nutzdaten werden auf ganze Wörter und – wie bei
    BlueZ – auf mindestens ``min_words`` Wörter gesamt aufgefüllt.
    ``length_words`` überschreibt das Längenfeld (für Fehlertests)."""
    payload = bytes(payload)
    if len(payload) % 2:
        payload += b"\0"
    words = BCCMD_HEADER_WORDS + len(payload) // 2
    if words < min_words:
        payload += b"\0" * (2 * (min_words - words))
        words = min_words
    if length_words is None:
        length_words = words
    return struct.pack("<5H", cmd_type & 0xFFFF, length_words & 0xFFFF, seq & 0xFFFF,
                       varid & 0xFFFF, status & 0xFFFF) + payload


def parse_bccmd_pdu(data: bytes) -> BccmdPdu:
    data = bytes(data)
    if len(data) < 2 * BCCMD_HEADER_WORDS:
        raise ValueError(f"BCCMD-PDU zu kurz ({len(data)} B)")
    t, ln, seq, varid, status = struct.unpack_from("<5H", data)
    return BccmdPdu(t, ln, seq, varid, status, data[2 * BCCMD_HEADER_WORDS:])


def build_hci_command(opcode: int, params: bytes = b"") -> bytes:
    """HCI-Kommando ohne H4-Typbyte: Opcode (LE), plen, Parameter."""
    params = bytes(params)
    if len(params) > HCI_MAX_PARAM_LEN:
        raise ValueError("HCI-Parameter > 255 Byte")
    return struct.pack("<HB", opcode, len(params)) + params


def build_csr_vendor_commands(pdu: bytes, channel: int = CSR_CHANNEL_BCCMD,
                              max_fragment: int = CSR_MAX_FRAGMENT) -> list[bytes]:
    """PDU in ein oder mehrere HCI-Kommandos 0xFC00 mit Kanalbyte verpacken."""
    pdu = bytes(pdu)
    frags = [pdu[i:i + max_fragment] for i in range(0, len(pdu), max_fragment)] or [b""]
    out = []
    for i, frag in enumerate(frags):
        desc = channel & CSR_DESC_CHANNEL_MASK
        if i == 0:
            desc |= CSR_DESC_FIRST
        if i == len(frags) - 1:
            desc |= CSR_DESC_LAST
        out.append(build_hci_command(HCI_OPCODE_CSR_VENDOR, bytes([desc]) + frag))
    return out


def build_bccmd_command(cmd_type: int, varid: int, seq: int, payload: bytes = b"", **kw) -> bytes:
    """Ein komplettes HCI-Kommando (Kanal 2, ein Fragment) mit BCCMD-PDU –
    genau das, was als Datenstufe des Control-Transfers 0x20/0/0/0 geht."""
    cmds = build_csr_vendor_commands(build_bccmd_pdu(cmd_type, varid, seq, payload, **kw))
    if len(cmds) != 1:
        raise ValueError("PDU passt nicht in ein HCI-Kommando – build_csr_vendor_commands verwenden")
    return cmds[0]


@dataclass(frozen=True)
class HciEvent:
    code: int
    params: bytes


def parse_hci_event(data: bytes) -> HciEvent:
    data = bytes(data)
    if len(data) < 2:
        raise ValueError("HCI-Event zu kurz")
    code, plen = data[0], data[1]
    if len(data) < 2 + plen:
        raise ValueError(f"HCI-Event unvollständig ({len(data)} von {2 + plen} B)")
    return HciEvent(code, data[2:2 + plen])


def parse_bccmd_event(data: bytes) -> BccmdPdu:
    """Vendor-Event 0xFF mit Kanalbyte 0xC2 → BCCMD-PDU (ein Fragment)."""
    ev = parse_hci_event(data)
    if ev.code != HCI_EVT_VENDOR:
        raise ValueError(f"kein Vendor-Event (0x{ev.code:02x})")
    if not ev.params or ev.params[0] != (CSR_DESC_FIRST | CSR_DESC_LAST | CSR_CHANNEL_BCCMD):
        raise ValueError("kein vollständiges BCCMD-Fragment")
    return parse_bccmd_pdu(ev.params[1:])


def ps_get_payload(key: int, length_words: int, stores: int = PsStores.DEFAULT) -> bytes:
    """Nutzdaten für BCCMD GETREQ varid PS: key, len, stores, Platz für den Wert."""
    return struct.pack("<3H", key, length_words, stores) + b"\0" * (2 * length_words)


def ps_set_payload(key: int, words: Iterable[int], stores: int = PsStores.DEFAULT) -> bytes:
    """Nutzdaten für BCCMD SETREQ varid PS: key, len, stores, Wert."""
    words = list(words)
    return struct.pack("<3H", key, len(words), stores) + words_to_bytes(words)


@dataclass(frozen=True)
class DfuStatusResponse:
    status: int
    poll_timeout_ms: int
    state: int
    istring: int

    @property
    def state_name(self) -> str:
        return DFU_STATE_NAMES.get(self.state, f"state{self.state}")


def parse_dfu_status(raw: bytes) -> DfuStatusResponse:
    raw = bytes(raw)
    if len(raw) < DFU_STATUS_LEN:
        raise ValueError(f"GETSTATUS-Antwort zu kurz ({len(raw)} B)")
    return DfuStatusResponse(raw[0], raw[1] | (raw[2] << 8) | (raw[3] << 16), raw[4], raw[5])


def make_test_firmware(size: int = 8192, build_id: int = 0x2001, seed: int = 1,
                       magic: bytes = b"CSR-dfu2") -> bytes:
    """Deterministisches Test-Image: Magic, ``MOCKFW``, Build-ID (LE16),
    danach Pseudozufall.  Der Simulator übernimmt die Build-ID nach der
    Installation (BCCMD BUILDID liefert dann den neuen Wert)."""
    head = magic + MOCK_FW_TAG + struct.pack("<H", build_id & 0xFFFF)
    if size < len(head):
        raise ValueError(f"Image muss mindestens {len(head)} Byte haben")
    return head + random.Random(seed).randbytes(size - len(head))


def _build_id_from_test_image(image: bytes) -> int | None:
    off = len(b"CSR-dfu2")
    if image[off:off + len(MOCK_FW_TAG)] == MOCK_FW_TAG and len(image) >= off + len(MOCK_FW_TAG) + 2:
        return struct.unpack_from("<H", image, off + len(MOCK_FW_TAG))[0]
    return None


def default_image_validator(dev: "MockCsrDevice", image: bytes) -> int:
    """Standardprüfung bei der Manifestation: nicht leer, ggf. CSR-Magic."""
    if not image:
        return DfuStatus.ERR_NOTDONE
    if dev.config.require_csr_magic and not image.startswith(CSR_DFU_MAGIC_PREFIX):
        return DfuStatus.ERR_FILE
    return DfuStatus.OK


# ===========================================================================
# 5. PS-STORE
# ===========================================================================

class PsStoreSim:
    """Persistent Store mit vier Ebenen (RAM, I, F, ROM) als Dicts key → [uint16].

    Lesen sucht in :data:`PS_READ_ORDER` (eingeschränkt auf die Bits in
    ``stores``; 0 = alle).  Schreiben geht in den obersten beschreibbaren
    Store der Maske (RAM vor I vor F); 0 = ``default_write``.  ROM ist
    schreibgeschützt.  Beim Power-on/Chip-Reset wird PSRAM geleert.
    """

    def __init__(self, factory: dict | None = None, implementation: dict | None = None,
                 rom: dict | None = None, default_write: int = PsStores.PSI):
        self.stores: dict[PsStores, dict[int, list[int]]] = {
            PsStores.PSRAM: {},
            PsStores.PSI: {k: list(v) for k, v in (implementation or {}).items()},
            PsStores.PSF: {k: list(v) for k, v in (factory or {}).items()},
            PsStores.PSROM: {k: list(v) for k, v in (rom or {}).items()},
        }
        self.default_write = PsStores(default_write)

    @staticmethod
    def _order(stores: int) -> list[PsStores]:
        stores = int(stores) & 0x000F
        return list(PS_READ_ORDER) if stores == 0 else [s for s in PS_READ_ORDER if stores & s]

    def which(self, key: int, stores: int = 0) -> PsStores | None:
        """Store, aus dem ``read`` den Wert liefern würde."""
        for s in self._order(stores):
            if key in self.stores[s]:
                return s
        return None

    def read(self, key: int, stores: int = 0) -> list[int] | None:
        s = self.which(key, stores)
        return None if s is None else list(self.stores[s][key])

    def write_target(self, stores: int = 0) -> PsStores | None:
        stores = int(stores) & 0x000F
        if stores == 0:
            return self.default_write
        for s in (PsStores.PSRAM, PsStores.PSI, PsStores.PSF):
            if stores & s:
                return s
        return None  # nur ROM gewählt

    def write(self, key: int, words: Iterable[int], stores: int = 0) -> PsStores | None:
        """Schreibt und liefert den Ziel-Store (None = nicht beschreibbar)."""
        target = self.write_target(stores)
        if target is not None:
            self.stores[target][key] = [w & 0xFFFF for w in words]
        return target

    def clear(self, key: int, stores: int = 0) -> bool:
        """Key aus den gewählten Stores (0 = RAM+I) löschen; ROM bleibt."""
        stores = int(stores) & 0x000F or (PsStores.PSRAM | PsStores.PSI)
        hit = False
        for s in (PsStores.PSRAM, PsStores.PSI, PsStores.PSF):
            if stores & s and key in self.stores[s]:
                del self.stores[s][key]
                hit = True
        return hit

    def clear_all(self, stores: int) -> None:
        for s in (PsStores.PSRAM, PsStores.PSI, PsStores.PSF):
            if int(stores) & s:
                self.stores[s].clear()

    def next_key(self, key: int, stores: int = 0) -> int:
        """Kleinster vorhandener Key > ``key`` (0 = keiner mehr)."""
        keys = set()
        for s in self._order(stores):
            keys.update(self.stores[s])
        later = sorted(k for k in keys if k > key)
        return later[0] if later else 0

    def power_cycle(self) -> None:
        self.stores[PsStores.PSRAM].clear()

    # Bequemlichkeit für Tests
    def get(self, key: int, store: int = 0) -> list[int] | None:
        return self.read(key, store)

    def set(self, key: int, words: Iterable[int], store: int = PsStores.PSI) -> None:
        self.stores[PsStores(store)][key] = [w & 0xFFFF for w in words]

    def snapshot(self) -> dict[str, dict[int, list[int]]]:
        return {s.name: {k: list(v) for k, v in sorted(d.items())} for s, d in self.stores.items()}


# ===========================================================================
# 6. FEHLERINJEKTION UND TRANSFERPROTOKOLL
# ===========================================================================

#: Aktionen, die einen Transfer selbst scheitern lassen
TRANSPORT_ACTIONS = ("timeout", "stall", "disconnect", "io_error")
#: alle Aktionen
FAULT_ACTIONS = TRANSPORT_ACTIONS + ("dfu_status", "manifest_status", "bccmd_status",
                                     "drop_bccmd_reply", "mutate_reply")


@dataclass
class FaultContext:
    """Beschreibung eines Vorgangs, gegen die :class:`Fault` prüft."""
    kind: str                         # control | bulk | interrupt | claim | release | detach | attach |
    #                                   reset | set_configuration | set_alt | clear_halt | bccmd | manifest
    endpoint: int | None = None
    bmRequestType: int | None = None
    bRequest: int | None = None
    wValue: int | None = None
    wIndex: int | None = None
    length: int | None = None
    data: bytes | None = None
    route: str | None = None          # std | dfu | hci | vendor | class | -
    dfu_request: int | None = None
    block: int | None = None
    hci_opcode: int | None = None
    varid: int | None = None
    bccmd_type: int | None = None
    seq: int | None = None
    interface: int | None = None
    mode: str | None = None
    state: int | None = None


@dataclass
class Fault:
    """Eine injizierte Störung.

    ``action``:
      * ``timeout`` / ``stall`` / ``disconnect`` / ``io_error`` – der
        passende Vorgang scheitert (``phase="before"``: das Gerät sieht ihn
        nicht; ``"after"``: das Gerät verarbeitet ihn, der Host erhält
        trotzdem den Fehler, z. B. verlorenes ACK).  ``disconnect`` trennt
        das Gerät (danach NO_DEVICE bis :meth:`MockCsrDevice.replug`).
      * ``dfu_status`` – DNLOAD-Block meldet ``status`` (``phase="getstatus"``:
        beim GETSTATUS nach dem Block → dfuERROR; ``"dnload"``: der DNLOAD
        selbst wird gestallt).
      * ``manifest_status`` – Manifestation scheitert mit ``status``.
      * ``bccmd_status`` – BCCMD-Antwort trägt ``status`` (keine Wirkung).
      * ``drop_bccmd_reply`` – BCCMD wird ausgeführt, aber kein Event gesendet.
      * ``mutate_reply`` – Event-Bytes durch ``mutate(bytes) -> bytes`` ersetzen.

    Filter (None = egal): ``kind``, ``endpoint``, ``dfu_request``, ``block``,
    ``varid``, ``hci_opcode``, ``interface``, ``when(ctx) -> bool``.
    ``after``: so viele passende Vorgänge erst durchlassen; ``times``: wie oft
    auslösen (None = immer).
    """
    action: str
    kind: str | None = None
    endpoint: int | None = None
    dfu_request: int | None = None
    block: int | None = None
    varid: int | None = None
    hci_opcode: int | None = None
    interface: int | None = None
    when: Callable[[FaultContext], bool] | None = None
    status: int | None = None
    mutate: Callable[[bytes], bytes] | None = None
    phase: str = "before"
    after: int = 0
    times: int | None = 1
    note: str = ""
    seen: int = 0
    fired: int = 0

    def __post_init__(self):
        if self.action not in FAULT_ACTIONS:
            raise ValueError(f"unbekannte Fault-Aktion {self.action!r}")
        if self.action == "dfu_status" and self.phase == "before":
            self.phase = "getstatus"

    @property
    def exhausted(self) -> bool:
        return self.times is not None and self.fired >= self.times

    def matches(self, ctx: FaultContext) -> bool:
        for attr in ("kind", "endpoint", "dfu_request", "block", "varid", "hci_opcode", "interface"):
            want = getattr(self, attr)
            if want is not None and getattr(ctx, attr) != want:
                return False
        return self.when is None or bool(self.when(ctx))

    def describe(self) -> str:
        parts = [self.action]
        for attr in ("kind", "dfu_request", "block", "varid", "status"):
            v = getattr(self, attr)
            if v is not None:
                parts.append(f"{attr}={v:#x}" if isinstance(v, int) and attr in ("varid",) else f"{attr}={v}")
        if self.note:
            parts.append(self.note)
        return " ".join(parts)


@dataclass
class TransferRecord:
    """Ein Eintrag im Transferprotokoll."""
    index: int
    time: float
    kind: str
    mode_before: str
    state_before: int
    endpoint: int | None = None
    setup: tuple[int, int, int, int, int] | None = None   # bmRequestType, bRequest, wValue, wIndex, wLength
    direction: str | None = None                          # "in" | "out"
    data_out: bytes | None = None
    data_in: bytes | None = None
    timeout_ms: int | None = None
    result: str = "pending"                               # ok | stall | timeout | no_device | busy | …
    error_code: int | None = None
    mode_after: str = ""
    state_after: int = -1
    note: str = ""
    fault: str | None = None

    @property
    def ok(self) -> bool:
        return self.result == "ok"

    def __str__(self) -> str:
        st_b = DFU_STATE_NAMES.get(self.state_before, str(self.state_before))
        st_a = DFU_STATE_NAMES.get(self.state_after, str(self.state_after))
        head = f"#{self.index:04d} t={self.time:9.4f} {self.kind:<9}"
        if self.setup is not None:
            rt, rq, val, idx, ln = self.setup
            head += f" {rt:02x} {rq:02x} {val:04x} {idx:04x} len={ln}"
        elif self.endpoint is not None:
            head += f" ep=0x{self.endpoint:02x}"
            if self.data_out is not None:
                head += f" len={len(self.data_out)}"
        if self.data_in is not None:
            head += f" ←{len(self.data_in)}B"
        trans = st_b if (st_b == st_a and self.mode_before == self.mode_after) else f"{st_b}→{st_a}"
        text = f"{head} {self.result} [{self.mode_before}:{trans}]"
        if self.note:
            text += f" {self.note}"
        if self.fault:
            text += f" <FAULT {self.fault}>"
        return text


# ===========================================================================
# 7. GERÄTEINFO (Ersatz für usbcore.Device) UND DESKRIPTOR-SPEZIFIKATION
# ===========================================================================

@dataclass
class _IfaceSpec:
    number: int
    alt: int
    cls: int
    subclass: int
    protocol: int
    endpoints: list[tuple[int, int, int, int]]   # (Adresse, Attribute, wMaxPacketSize, bInterval)
    extra: bytes = b""
    i_interface: int = 0


@dataclass(frozen=True)
class _SimpleDeviceDescriptor:
    """Ersatz für usbcore.DeviceDescriptor (gleiche Feldnamen)."""
    bcd_usb: int
    device_class: int
    device_subclass: int
    device_protocol: int
    max_packet_size0: int
    vendor_id: int
    product_id: int
    bcd_device: int
    i_manufacturer: int
    i_product: int
    i_serial_number: int
    num_configurations: int


class MockDeviceInfo:
    """Momentaufnahme einer Enumeration – verhält sich wie
    :class:`sdm_linux.usbcore.Device` (unoffenes Gerät)."""

    def __init__(self, dev: "MockCsrDevice"):
        self._dev = dev
        self.generation = dev.generation
        self.descriptor = dev._device_descriptor_obj()
        self.bus = dev.config.bus_number
        self.address = dev.address
        self.port_numbers = tuple(dev.config.port_numbers)
        self.speed = 2  # Full-Speed
        self._config = dev._config_descriptor_obj()
        self._drivers = dict(dev.kernel_drivers)
        self._strings = {"manufacturer": dev.config.manufacturer, "product": dev._product_string(),
                         "serial": dev.config.serial_number}
        self.closed = False

    vendor_id = property(lambda self: self.descriptor.vendor_id)
    product_id = property(lambda self: self.descriptor.product_id)

    @property
    def port_path(self) -> str:
        return f"{self.bus}-" + ".".join(str(p) for p in self.port_numbers) if self.port_numbers else f"usb{self.bus}"

    @property
    def mock(self) -> "MockCsrDevice":
        return self._dev

    def config_descriptor(self, index: int = 0):
        if index != 0:
            raise default_error_factory(LIBUSB_ERROR_NOT_FOUND, "config_descriptor", "nur Konfiguration 0")
        return self._config

    def active_config_descriptor(self):
        return self._config

    def config_descriptors(self) -> list:
        return [self._config]

    def max_packet_size(self, endpoint: int) -> int:
        for spec in self._dev._interface_specs():
            for addr, _attr, mps, _iv in spec.endpoints:
                if addr == endpoint:
                    return mps
        raise default_error_factory(LIBUSB_ERROR_NOT_FOUND, "max_packet_size", f"EP 0x{endpoint:02x}")

    def cached_strings(self) -> dict[str, str | None]:
        return dict(self._strings)

    def interface_drivers(self) -> dict[int, str | None]:
        return {spec.number: self._drivers.get(spec.number) for spec in self._dev._interface_specs()
                if spec.alt == 0}

    def open(self) -> "MockCsrDevice":
        """Öffnet das Gerät, sofern diese Enumeration noch aktuell ist."""
        return self._dev._open_from_info(self)

    def close(self) -> None:
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __repr__(self) -> str:
        return (f"<MockDeviceInfo {self.vendor_id:04x}:{self.product_id:04x} bus={self.bus:03d} "
                f"addr={self.address:03d} gen={self.generation}>")


# ===========================================================================
# 8. DER SIMULATOR
# ===========================================================================

@dataclass
class _Download:
    blocks: list[tuple[int, bytes]] = field(default_factory=list)
    next_block: int = 0
    size: int = 0
    short_block_seen: bool = False

    def image(self) -> bytes:
        return b"".join(d for _b, d in self.blocks)


@dataclass
class _PendingBlock:
    block: int
    data: bytes
    replace: bool
    error: int | None
    first: bool


@dataclass
class _VarHandler:
    name: str
    get: Callable | None
    set: Callable | None


class MockCsrDevice:
    """Simuliertes CSR-BlueCore-Gerät mit der Schnittstelle von
    :class:`sdm_linux.usbcore.DeviceHandle`.

    Wichtige Attribute (lesbar und in Tests auch setzbar):

    ``mode`` ("runtime"/"dfu"), ``dfu_state``, ``dfu_status``,
    ``idProduct``/``idVendor``, ``connected``, ``firmware`` (installiertes
    Image), ``firmware_valid``, ``build_id``, ``update_count``, ``ps``
    (:class:`PsStoreSim`), ``claimed``, ``kernel_drivers``, ``log``,
    ``warnings``, ``faults``, ``bccmd_seqs``.
    """

    def __init__(self, config: MockConfig | None = None, *, clock=None,
                 error_factory: Callable[..., Exception] | None = None, **overrides):
        cfg = config or MockConfig()
        if overrides:
            cfg = dataclasses.replace(cfg, **overrides)
        self.config = cfg
        self.clock = clock or RealClock()
        self.error_factory = error_factory or default_error_factory
        self._lock = threading.RLock()

        self.log: list[TransferRecord] = []
        self.warnings: list[str] = []
        self.faults: list[Fault] = []
        self.on_transfer: Callable[[TransferRecord], None] | None = None

        # Physik / Handle
        self.connected = True
        self._stale = False
        self._closed = False
        self.halted = False
        self.generation = 0
        self.address = 4
        self._present_at = 0.0
        self.auto_detach = False
        self._auto_detached: set[int] = set()
        self._detached_drivers: dict[int, str] = {}

        # Firmware
        fw = cfg.initial_firmware if cfg.initial_firmware is not None else make_test_firmware(
            cfg.initial_firmware_size, cfg.build_id)
        self.firmware = bytes(fw)
        self.firmware_valid = True
        self.firmware_version = cfg.firmware_version
        self.build_id = cfg.build_id
        self.update_count = 0
        self.last_installed_image: bytes | None = None

        # PS / BCCMD
        self.ps = PsStoreSim(cfg.initial_ps_factory, cfg.initial_ps_implementation, cfg.initial_ps_rom,
                             cfg.ps_default_write_store)
        self._varids: dict[int, _VarHandler] = {}
        self._install_default_varids()
        self._frag: dict[int, bytearray] = {}
        self.last_bccmd_seq: int | None = None
        self.bccmd_seqs: list[int] = []
        self.bccmd_requests: list[BccmdPdu] = []

        # Warteschlangen / Erweiterungen
        self._int_queue: collections.deque[bytes] = collections.deque()
        self._bulk_in_queue: collections.deque[bytes] = collections.deque()
        self.acl_out: list[bytes] = []
        self._control_handlers: list[Callable] = []
        self._post_ops: list[Callable[[], None]] = []
        self._op_note: list[str] = []

        self._enumerate(RUNTIME if self.firmware_valid else DFU)
        self._present_at = self.clock.time()     # beim Start sofort sichtbar
        self._stale = False

    # ------------------------------------------------------------------
    # Darstellung / Komfort
    # ------------------------------------------------------------------

    def __repr__(self) -> str:
        return (f"<MockCsrDevice {self.idVendor:04x}:{self.idProduct:04x} {self.mode} "
                f"{self.state_name} status={DfuStatus(self.dfu_status).name} "
                f"{'connected' if self.connected else 'unplugged'}{' stale' if self._stale else ''}>")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @property
    def state_name(self) -> str:
        return DFU_STATE_NAMES.get(self.dfu_state, str(self.dfu_state))

    @property
    def idVendor(self) -> int:
        return self.config.vendor_id

    vid = idVendor

    @property
    def pid(self) -> int:
        return self.idProduct

    @property
    def bcdDevice(self) -> int:
        return self.config.bcd_device_runtime if self.mode == RUNTIME else self.config.bcd_device_dfu

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def stale(self) -> bool:
        return self._stale

    @property
    def device(self) -> MockDeviceInfo:
        """Wie ``DeviceHandle.device``: Info zur aktuellen Enumeration."""
        return MockDeviceInfo(self)

    @property
    def dfu_interface(self) -> int | None:
        return self.config.runtime_dfu_interface if self.mode == RUNTIME else self.config.dfu_mode_interface

    @property
    def received_image(self) -> bytes:
        """Bisher empfangene (bestätigte) Download-Daten."""
        return self._dl.image() if self._dl else b""

    def sleep(self, seconds: float) -> None:
        self.clock.sleep(seconds)

    def snapshot(self) -> dict[str, Any]:
        return {
            "mode": self.mode, "pid": self.idProduct, "state": self.state_name,
            "status": DfuStatus(self.dfu_status).name, "connected": self.connected, "stale": self._stale,
            "firmware_valid": self.firmware_valid, "build_id": self.build_id,
            "update_count": self.update_count, "received": len(self.received_image),
            "claimed": sorted(self.claimed), "kernel_drivers": dict(self.kernel_drivers),
        }

    def log_text(self, last: int | None = None) -> str:
        recs = self.log if last is None else self.log[-last:]
        return "\n".join(str(r) for r in recs)

    def find_log(self, kind: str | None = None, note_contains: str | None = None,
                 result: str | None = None) -> list[TransferRecord]:
        return [r for r in self.log
                if (kind is None or r.kind == kind)
                and (note_contains is None or note_contains in r.note)
                and (result is None or r.result == result)]

    def dfu_log(self, request: int | None = None) -> list[TransferRecord]:
        """Alle DFU-Requests (optional nur ``request``)."""
        name = None if request is None else f"DFU_{DfuRequest(request).name}"
        return [r for r in self.log if r.note.startswith("DFU_") and (name is None or r.note.startswith(name))]

    def clear_log(self) -> None:
        self.log.clear()
        self.warnings.clear()

    def warn(self, text: str) -> None:
        self.warnings.append(text)
        self._op_note.append(f"WARN: {text}")

    # ------------------------------------------------------------------
    # Fehlerinjektion
    # ------------------------------------------------------------------

    def inject(self, fault: Fault) -> Fault:
        with self._lock:
            self.faults.append(fault)
            return fault

    def clear_faults(self) -> None:
        self.faults.clear()

    def fail_block(self, block: int, status: int = DfuStatus.ERR_TARGET, *, phase: str = "getstatus",
                   times: int | None = 1) -> Fault:
        """DNLOAD-Block ``block`` meldet ``status`` → dfuERROR."""
        return self.inject(Fault("dfu_status", kind="control", dfu_request=DfuRequest.DNLOAD, block=block,
                                 status=status, phase=phase, times=times))

    def fail_manifest(self, status: int = DfuStatus.ERR_VERIFY) -> Fault:
        return self.inject(Fault("manifest_status", kind="manifest", status=status))

    def timeout_on(self, *, kind: str | None = "control", phase: str = "before", times: int | None = 1,
                   after: int = 0, **filters) -> Fault:
        """Nächste(n) passende(n) Vorgang mit LIBUSB_ERROR_TIMEOUT scheitern lassen.
        Filter: ``dfu_request``, ``block``, ``varid``, ``endpoint``, ``when`` …"""
        return self.inject(Fault("timeout", kind=kind, phase=phase, times=times, after=after, **filters))

    def stall_on(self, *, kind: str | None = "control", phase: str = "before", times: int | None = 1,
                 after: int = 0, **filters) -> Fault:
        return self.inject(Fault("stall", kind=kind, phase=phase, times=times, after=after, **filters))

    def io_error_on(self, *, kind: str | None = "control", phase: str = "before", times: int | None = 1,
                    after: int = 0, **filters) -> Fault:
        return self.inject(Fault("io_error", kind=kind, phase=phase, times=times, after=after, **filters))

    def disconnect_on(self, *, kind: str | None = None, phase: str = "before", after: int = 0,
                      **filters) -> Fault:
        """Gerät beim passenden Vorgang trennen (z. B. ``block=7`` während DNLOAD)."""
        return self.inject(Fault("disconnect", kind=kind, phase=phase, after=after, **filters))

    def disconnect_after_transfers(self, n: int) -> Fault:
        """Nach ``n`` weiteren Transfers (control/bulk/interrupt) trennen."""
        return self.inject(Fault("disconnect", when=lambda c: c.kind in ("control", "bulk", "interrupt"),
                                 after=n, note=f"nach {n} Transfers"))

    def force_bccmd_status(self, status: int, *, varid: int | None = None, times: int | None = 1) -> Fault:
        return self.inject(Fault("bccmd_status", kind="bccmd", varid=varid, status=status, times=times))

    def drop_bccmd_reply(self, *, varid: int | None = None, times: int | None = 1) -> Fault:
        return self.inject(Fault("drop_bccmd_reply", kind="bccmd", varid=varid, times=times))

    def mutate_bccmd_reply(self, mutate: Callable[[bytes], bytes], *, varid: int | None = None,
                           times: int | None = 1) -> Fault:
        return self.inject(Fault("mutate_reply", kind="bccmd", varid=varid, mutate=mutate, times=times))

    def _take_fault(self, actions: Iterable[str], ctx: FaultContext, phase: str | None = None) -> Fault | None:
        actions = tuple(actions)
        for f in self.faults:
            if f.action not in actions or f.exhausted:
                continue
            if phase is not None and f.phase != phase:
                continue
            if not f.matches(ctx):
                continue
            f.seen += 1
            if f.seen <= f.after:
                continue
            f.fired += 1
            return f
        return None

    # ------------------------------------------------------------------
    # Erweiterungspunkte
    # ------------------------------------------------------------------

    def register_varid(self, varid: int, get: Callable | None = None, set: Callable | None = None,
                       name: str | None = None) -> None:
        """Eigene BCCMD-Variable.  ``get(dev, pdu)``/``set(dev, pdu)`` liefern
        ``int`` (uint16-Wert), ``bytes`` (Nutzdaten) oder ``(status, bytes)``."""
        self._varids[varid] = _VarHandler(name or f"0x{varid:04x}", get, set)

    def register_control_handler(self, handler: Callable[["MockCsrDevice", FaultContext], Any]) -> None:
        """Handler für Control-Transfers, die vor der Standardverarbeitung
        gefragt werden.  Rückgabe ``NotImplemented`` = weiterreichen; sonst
        ``bytes`` (IN) bzw. ``int`` (OUT).  Für STALL: ``dev.stall("Grund")``."""
        self._control_handlers.append(handler)

    def queue_event(self, data: bytes) -> None:
        """Beliebige Bytes in die Interrupt-IN-Warteschlange legen."""
        self._queue_event(bytes(data))

    def queue_bulk_in(self, data: bytes) -> None:
        self._bulk_in_queue.append(bytes(data))

    def stall(self, why: str = "") -> None:
        self._raise(LIBUSB_ERROR_PIPE, "control_transfer", why or "STALL")

    # ------------------------------------------------------------------
    # Physische Ereignisse (vom Test ausgelöst)
    # ------------------------------------------------------------------

    def unplug(self) -> None:
        """Gerät abziehen."""
        with self._lock:
            self._tick()
            self.connected = False
            self._stale = True
            self._record_event("unplug", "Gerät abgezogen")

    def replug(self) -> "MockCsrDevice":
        """Gerät wieder anstecken (Power-on-Reset).  Bei ``reset_behavior=
        "inplace"`` bleibt das Objekt sofort benutzbar, sonst ``reopen()``."""
        with self._lock:
            self.connected = True
            mode, kw = self._boot_target(power_on=True)
            self.ps.power_cycle()
            self._op_note = []
            self._reenumerate(mode, "Power-on (replug)", physical=True, **kw)
            if self.config.reset_behavior == "inplace":
                self._stale = False
            self._record_event("replug", f"angesteckt → {mode} PID 0x{self.idProduct:04x}")
            return self

    def power_cycle(self) -> "MockCsrDevice":
        self.unplug()
        return self.replug()

    def reopen(self) -> "MockCsrDevice":
        """Neues Handle auf dieselbe Simulation (nach Re-Enumeration)."""
        with self._lock:
            if not self.connected:
                self._raise(LIBUSB_ERROR_NO_DEVICE, "libusb_open", "Gerät nicht angeschlossen")
            if self.clock.time() < self._present_at:
                self._raise(LIBUSB_ERROR_NO_DEVICE, "libusb_open", "Gerät enumeriert noch")
            self._stale = False
            self._closed = False
            self.claimed = set()
            self._auto_detached = set()
            self.auto_detach = False
            self._record_event("open", f"geöffnet ({self.mode}, PID 0x{self.idProduct:04x})")
            return self

    def _open_from_info(self, info: MockDeviceInfo) -> "MockCsrDevice":
        if info.generation != self.generation:
            self._raise(LIBUSB_ERROR_NO_DEVICE, "libusb_open", "Enumeration veraltet")
        return self.reopen()

    def present(self) -> bool:
        """Ist das Gerät gerade am (simulierten) Bus sichtbar?"""
        return self.connected and self.clock.time() >= self._present_at

    # ------------------------------------------------------------------
    # Interne Zustandsverwaltung
    # ------------------------------------------------------------------

    def _raise(self, code: int, function: str, description: str = "") -> None:
        raise self.error_factory(code, function, description)

    def _pid_for(self, mode: str) -> int:
        cfg = self.config
        if mode == RUNTIME or cfg.dfu_product_id is None:
            return cfg.runtime_product_id
        return cfg.dfu_product_id

    def _enumerate(self, mode: str, *, dfu_state: int | None = None, dfu_status: int = DfuStatus.OK,
                   fresh: bool = True) -> None:
        """Gerätezustand nach (Re-)Enumeration.  ``fresh``: neue Adresse/Generation
        (echte Neuanmeldung); sonst Reset mit gleichen Deskriptoren."""
        cfg = self.config
        self.mode = mode
        self.idProduct = self._pid_for(mode)
        if mode == RUNTIME:
            self.dfu_state = DfuState.APP_IDLE
            self.kernel_drivers = dict(cfg.kernel_drivers_runtime)
        else:
            self.dfu_state = DfuState.DFU_IDLE if dfu_state is None else dfu_state
            self.kernel_drivers = dict(cfg.kernel_drivers_dfu)
        self.dfu_status = dfu_status
        self.claimed: set[int] = set()
        self._auto_detached = set()
        self._detached_drivers = {}
        self.alt_settings: dict[int, int] = {}
        self.configuration = 1
        self._int_queue.clear()
        self._bulk_in_queue.clear()
        self._frag.clear()
        self.halted = False
        self._dl: _Download | None = None
        self._pending: _PendingBlock | None = None
        self._busy_left = 0
        self._busy_until = 0.0
        self._manifest_phase: str | None = None      # None | pending | running | done
        self._upload_offset = 0
        self._detach_deadline: float | None = None
        if fresh:
            self.generation += 1
            self.address = (self.address % 126) + 1
            self._present_at = self.clock.time() + cfg.reenumerate_delay_ms / 1000.0

    def _reenumerate(self, mode: str, reason: str, *, physical: bool = False, **kw) -> bool:
        """Neu enumerieren; liefert True, wenn das Handle dadurch ungültig wird.

        Ändern sich Modus/PID nicht und war es kein physisches Neuanmelden
        (z. B. USB-Reset im dfuERROR), bleiben Adresse, Claims und gelöste
        Treiber erhalten – wie bei libusb_reset_device ohne Deskriptoränderung."""
        changed = (self.mode, self.idProduct) != (mode, self._pid_for(mode))
        fresh = physical or changed
        keep = None if fresh else (set(self.claimed), dict(self.kernel_drivers),
                                   dict(self._detached_drivers), set(self._auto_detached))
        self._enumerate(mode, fresh=fresh, **kw)
        if keep is not None:
            self.claimed, self.kernel_drivers, self._detached_drivers, self._auto_detached = keep
        stale = self.config.reset_behavior == "reenumerate" and fresh
        if stale:
            self._stale = True
        self._op_note.append(f"re-enumeration ({reason}) → {mode} PID 0x{self.idProduct:04x}"
                             + (" [Handle ungültig]" if stale else ""))
        return stale

    def _boot_target(self, power_on: bool = False) -> tuple[str, dict]:
        """Modus nach Reset/Power-on gemäß Firmwarezustand [Spec A.2.3ff]."""
        if self.firmware_valid:
            return RUNTIME, {}
        return DFU, {"dfu_state": DfuState.DFU_ERROR, "dfu_status": DfuStatus.ERR_FIRMWARE}

    def _poll_due(self) -> bool:
        tol = self.config.poll_tolerance_ms / 1000.0
        return self.clock.time() + tol >= self._busy_until

    def _tick(self, force: bool = False) -> None:
        """Zeitgesteuerte Übergänge nachholen (Detach-Timer, DNBUSY, MANIFEST)."""
        now = self.clock.time()
        if self.dfu_state == DfuState.APP_DETACH and self._detach_deadline is not None and now > self._detach_deadline:
            self.dfu_state = DfuState.APP_IDLE
            self._detach_deadline = None
            self._op_note.append("Detach-Timer abgelaufen → appIDLE")
        if self.dfu_state == DfuState.DFU_DNBUSY and (force or self._poll_due()):
            self.dfu_state = DfuState.DFU_DNLOAD_SYNC
        if self.dfu_state == DfuState.DFU_MANIFEST and (force or self._poll_due()):
            self._finish_manifest()

    def _finish_manifest(self) -> None:
        self._install_image(self._dl.image() if self._dl else b"")
        self._manifest_phase = "done"
        attrs = self.config.dfu_attributes
        if attrs & DFU_ATTR_MANIFESTATION_TOLERANT:
            self.dfu_state = DfuState.DFU_MANIFEST_SYNC
        else:
            self.dfu_state = DfuState.DFU_MANIFEST_WAIT_RESET
            if attrs & DFU_ATTR_WILL_DETACH:
                self._post_ops.append(lambda: self._reenumerate(RUNTIME, "WillDetach nach Manifestation",
                                                                physical=True))

    def _install_image(self, image: bytes) -> None:
        cfg = self.config
        self.firmware = bytes(image)
        self.last_installed_image = bytes(image)
        self.firmware_valid = True
        self.update_count += 1
        parser = cfg.build_id_from_image or _build_id_from_test_image
        bid = parser(image)
        if bid is not None:
            self.build_id = bid
        self.firmware_version = f"img-{zlib.crc32(image):08x}"
        self._op_note.append(f"Firmware installiert ({len(image)} B, build_id=0x{self.build_id:04x})")
        if cfg.on_firmware_installed:
            cfg.on_firmware_installed(self, image)

    def _validate_image(self, image: bytes) -> int:
        f = self._take_fault(("manifest_status",), FaultContext(kind="manifest", mode=self.mode,
                                                                state=self.dfu_state, length=len(image)))
        if f is not None:
            return int(f.status if f.status is not None else DfuStatus.ERR_VERIFY)
        validator = self.config.image_validator or default_image_validator
        return int(validator(self, image))

    def _disconnect(self, why: str) -> None:
        self._tick()
        self.connected = False
        self._stale = True
        self._op_note.append(f"Gerät getrennt ({why})")

    # ------------------------------------------------------------------
    # Gemeinsamer Rahmen für alle Vorgänge
    # ------------------------------------------------------------------

    def _check_handle(self, function: str) -> None:
        if not self.connected:
            self._raise(LIBUSB_ERROR_NO_DEVICE, function, "Gerät getrennt")
        if self._stale:
            self._raise(LIBUSB_ERROR_NO_DEVICE, function, "Handle nach Re-Enumeration ungültig – neu öffnen")
        if self._closed:
            self._raise(LIBUSB_ERROR_INVALID_PARAM, function, "Handle ist bereits geschlossen")

    def _record_event(self, kind: str, note: str) -> None:
        rec = TransferRecord(len(self.log), self.clock.time(), kind, self.mode, self.dfu_state,
                             result="ok", mode_after=self.mode, state_after=self.dfu_state, note=note)
        self.log.append(rec)
        if self.on_transfer:
            self.on_transfer(rec)

    def _op(self, ctx: FaultContext, function: str, fn: Callable[[], Any], *, note: str = "",
            data_out: bytes | None = None, timeout: int | None = None, setup=None, direction=None):
        with self._lock:
            ctx.mode, ctx.state = self.mode, self.dfu_state
            rec = TransferRecord(len(self.log), self.clock.time(), ctx.kind, self.mode, self.dfu_state,
                                 endpoint=ctx.endpoint, setup=setup, direction=direction,
                                 data_out=data_out, timeout_ms=timeout, note=note)
            self._op_note = []
            try:
                self._check_handle(function)
                self._apply_transport_fault(ctx, "before", rec, function)
                result = fn()
                self._apply_transport_fault(ctx, "after", rec, function)
                rec.result = "ok"
                if isinstance(result, (bytes, bytearray)):
                    rec.data_in = bytes(result)
                return result
            except Exception as exc:
                code = getattr(exc, "code", None)
                rec.error_code = code
                rec.result = RESULT_NAMES.get(code, type(exc).__name__)
                raise
            finally:
                posts, self._post_ops = self._post_ops, []
                for post in posts:
                    post()
                rec.mode_after, rec.state_after = self.mode, self.dfu_state
                if self._op_note:
                    rec.note = (rec.note + " | " if rec.note else "") + " | ".join(self._op_note)
                self.log.append(rec)
                if self.on_transfer:
                    self.on_transfer(rec)

    def _apply_transport_fault(self, ctx: FaultContext, phase: str, rec: TransferRecord, function: str) -> None:
        f = self._take_fault(TRANSPORT_ACTIONS, ctx, phase)
        if f is None:
            return
        rec.fault = f.describe()
        if f.action == "timeout":
            self._wait(rec.timeout_ms)
            self._raise(LIBUSB_ERROR_TIMEOUT, function, "injizierter Timeout")
        if f.action == "stall":
            self._raise(LIBUSB_ERROR_PIPE, function, "injizierter STALL")
        if f.action == "io_error":
            self._raise(LIBUSB_ERROR_IO, function, "injizierter I/O-Fehler")
        if f.action == "disconnect":
            self._disconnect(f.note or "injiziert")
            self._raise(LIBUSB_ERROR_NO_DEVICE, function, "Gerät getrennt (injiziert)")

    def _wait(self, timeout_ms: int | None) -> None:
        """Bei VirtualClock die Zeit um den Timeout vorrücken (Echtzeit: nicht warten)."""
        if isinstance(self.clock, VirtualClock) and timeout_ms:
            self.clock.sleep(timeout_ms / 1000.0)

    def _check_interface_access(self, iface: int, function: str) -> None:
        """Wie usbfs: geclaimt → ok; Kerneltreiber aktiv → BUSY; sonst Auto-Claim."""
        if iface in self.claimed:
            return
        if iface in self.kernel_drivers:
            self._raise(LIBUSB_ERROR_BUSY, function,
                        f"Interface {iface} gehört Kerneltreiber {self.kernel_drivers[iface]}")
        if self.config.strict_claim:
            self._raise(LIBUSB_ERROR_IO, function, f"Interface {iface} nicht geclaimt")
        self.warn(f"Interface {iface} ohne claim_interface benutzt (usbfs-Auto-Claim)")
        self.claimed.add(iface)

    # ------------------------------------------------------------------
    # usbcore.DeviceHandle-Schnittstelle: Verwaltung
    # ------------------------------------------------------------------

    def close(self) -> None:
        """Interfaces freigeben, gelöste Treiber wieder anbinden (wie usbcore)."""
        with self._lock:
            if self._closed:
                return
            if self.connected and not self._stale:
                for iface in list(self._detached_drivers):
                    if iface not in self.kernel_drivers:
                        self.kernel_drivers[iface] = self._detached_drivers.pop(iface)
            self.claimed = set()
            self._closed = True
            self._record_event("close", "Handle geschlossen")

    def _iface_numbers(self) -> set[int]:
        return {s.number for s in self._interface_specs()}

    def _require_iface(self, iface: int, function: str) -> None:
        if iface not in self._iface_numbers():
            self._raise(LIBUSB_ERROR_NOT_FOUND, function, f"Interface {iface} existiert nicht ({self.mode})")

    def get_configuration(self) -> int:
        return self._op(FaultContext(kind="get_configuration"), "libusb_get_configuration",
                        lambda: self.configuration)

    def set_configuration(self, value: int) -> None:
        def fn():
            if value not in (0, 1):
                self._raise(LIBUSB_ERROR_NOT_FOUND, "libusb_set_configuration", f"Konfiguration {value}")
            if self.claimed:
                self._raise(LIBUSB_ERROR_BUSY, "libusb_set_configuration", "Interfaces geclaimt")
            if self.kernel_drivers:
                self._raise(LIBUSB_ERROR_BUSY, "libusb_set_configuration",
                            f"Kerneltreiber aktiv: {self.kernel_drivers}")
            self.configuration = value
            self.alt_settings.clear()
        self._op(FaultContext(kind="set_configuration"), "libusb_set_configuration", fn, note=f"config={value}")

    def kernel_driver_active(self, interface: int) -> bool:
        def fn():
            self._require_iface(interface, "libusb_kernel_driver_active")
            return interface in self.kernel_drivers
        return self._op(FaultContext(kind="kernel_driver_active", interface=interface),
                        "libusb_kernel_driver_active", fn, note=f"iface={interface}")

    def detach_kernel_driver(self, interface: int) -> bool:
        """Wie usbcore: True = gelöst, False = keiner gebunden."""
        def fn():
            self._require_iface(interface, "libusb_detach_kernel_driver")
            if interface not in self.kernel_drivers:
                return False
            self._detached_drivers[interface] = self.kernel_drivers.pop(interface)
            return True
        return self._op(FaultContext(kind="detach", interface=interface), "libusb_detach_kernel_driver", fn,
                        note=f"iface={interface}")

    def attach_kernel_driver(self, interface: int) -> None:
        def fn():
            self._require_iface(interface, "libusb_attach_kernel_driver")
            if interface in self.kernel_drivers:
                return  # usbcore ignoriert BUSY (schon gebunden)
            if interface in self.claimed:
                return  # libusb: BUSY, usbcore ignoriert das
            drv = self._detached_drivers.pop(interface, None)
            if drv is None:
                default = (self.config.kernel_drivers_runtime if self.mode == RUNTIME
                           else self.config.kernel_drivers_dfu)
                drv = default.get(interface)
            if drv is None:
                self._raise(LIBUSB_ERROR_NOT_FOUND, "libusb_attach_kernel_driver", "kein Treiber für Interface")
            self.kernel_drivers[interface] = drv
        self._op(FaultContext(kind="attach", interface=interface), "libusb_attach_kernel_driver", fn,
                 note=f"iface={interface}")

    def set_auto_detach_kernel_driver(self, enable: bool = True) -> None:
        def fn():
            self.auto_detach = bool(enable)
        self._op(FaultContext(kind="auto_detach"), "libusb_set_auto_detach_kernel_driver", fn,
                 note=f"enable={bool(enable)}")

    def claim_interface(self, interface: int) -> None:
        def fn():
            self._require_iface(interface, "libusb_claim_interface")
            if interface in self.kernel_drivers:
                if not self.auto_detach:
                    self._raise(LIBUSB_ERROR_BUSY, "libusb_claim_interface",
                                f"Kerneltreiber {self.kernel_drivers[interface]} gebunden")
                self._detached_drivers[interface] = self.kernel_drivers.pop(interface)
                self._auto_detached.add(interface)
            self.claimed.add(interface)
        self._op(FaultContext(kind="claim", interface=interface), "libusb_claim_interface", fn,
                 note=f"iface={interface}")

    def release_interface(self, interface: int) -> None:
        def fn():
            if interface not in self.claimed:
                self._raise(LIBUSB_ERROR_NOT_FOUND, "libusb_release_interface", "nicht geclaimt")
            self.claimed.discard(interface)
            self.alt_settings.pop(interface, None)
            if interface in self._auto_detached:
                self._auto_detached.discard(interface)
                drv = self._detached_drivers.pop(interface, None)
                if drv:
                    self.kernel_drivers[interface] = drv
        self._op(FaultContext(kind="release", interface=interface), "libusb_release_interface", fn,
                 note=f"iface={interface}")

    @contextlib.contextmanager
    def claimed_interface(self, interface: int, *, detach_kernel_driver: bool = True,
                          reattach: bool = True) -> Iterator["MockCsrDevice"]:
        """Wie usbcore.DeviceHandle.claimed_interface."""
        detached = self.detach_kernel_driver(interface) if detach_kernel_driver else False
        try:
            self.claim_interface(interface)
            try:
                yield self
            finally:
                with contextlib.suppress(USBNoDeviceError):
                    if not self.closed:
                        self.release_interface(interface)
        finally:
            if detached and not self.closed and reattach:
                with contextlib.suppress(USBError):
                    self.attach_kernel_driver(interface)

    def set_interface_alt_setting(self, interface: int, alt_setting: int) -> None:
        def fn():
            if interface not in self.claimed:
                self._raise(LIBUSB_ERROR_NOT_FOUND, "libusb_set_interface_alt_setting", "nicht geclaimt")
            n_alts = (self.config.sco_alt_settings
                      if self.mode == RUNTIME and interface == self.config.sco_interface else 1)
            if not 0 <= alt_setting < n_alts:
                self._raise(LIBUSB_ERROR_NOT_FOUND, "libusb_set_interface_alt_setting", f"Alt {alt_setting}")
            self.alt_settings[interface] = alt_setting
        self._op(FaultContext(kind="set_alt", interface=interface), "libusb_set_interface_alt_setting", fn,
                 note=f"iface={interface} alt={alt_setting}")

    def clear_halt(self, endpoint: int) -> None:
        def fn():
            if self._endpoint_iface(endpoint) is None:
                self._raise(LIBUSB_ERROR_NOT_FOUND, "libusb_clear_halt", f"EP 0x{endpoint:02x}")
        self._op(FaultContext(kind="clear_halt", endpoint=endpoint), "libusb_clear_halt", fn)

    def reset(self) -> None:
        """USB-Port-Reset.  Wie usbcore: wirft ``USBNotFoundError``, wenn das
        Gerät dabei mit anderen Deskriptoren neu enumeriert (Handle ungültig)."""
        def fn():
            self._tick(force=not self.config.enforce_poll_timeout)
            if self._usb_reset():
                self._raise(LIBUSB_ERROR_NOT_FOUND, "libusb_reset_device", "Gerät neu enumeriert")
        self._op(FaultContext(kind="reset"), "libusb_reset_device", fn, note="USB-Reset")

    def _usb_reset(self) -> bool:
        """USB-Reset gemäß DFU-Zustandsautomat; True = Handle ungültig."""
        cfg = self.config
        if self.mode == RUNTIME:
            if self.dfu_state == DfuState.APP_DETACH:
                return self._reenumerate(DFU, "USB-Reset in appDETACH")
            # gewöhnlicher Reset im Laufzeitmodus: Gerät bleibt, Claims bleiben (libusb)
            self.dfu_state = DfuState.APP_IDLE
            self._int_queue.clear()
            self._frag.clear()
            self.halted = False
            return False
        # DFU-Modus
        if self.dfu_state == DfuState.DFU_MANIFEST and self._manifest_phase == "running":
            self._op_note.append("Reset während Manifestation → Firmware unvollständig")
            self.firmware_valid = False
        elif (cfg.implicit_manifest_on_reset and self._manifest_phase in (None, "pending")
              and self._dl is not None and self._dl.blocks):
            implicit = (self.dfu_state == DfuState.DFU_MANIFEST_SYNC or
                        (self.dfu_state == DfuState.DFU_DNLOAD_IDLE and self._dl.short_block_seen))
            if implicit:
                image = self._dl.image()
                status = self._validate_image(image)
                if status == DfuStatus.OK:
                    self._install_image(image)
                    self._op_note.append("implizite Manifestation beim Reset")
                else:
                    self.firmware_valid = False
                    self._op_note.append(f"implizite Manifestation fehlgeschlagen ({DfuStatus(status).name})")
        mode, kw = self._boot_target()
        return self._reenumerate(mode, f"USB-Reset in {DFU_STATE_NAMES[self.dfu_state]}", **kw)

    # ------------------------------------------------------------------
    # usbcore.DeviceHandle-Schnittstelle: Transfers
    # ------------------------------------------------------------------

    def control_transfer(self, request_type: int, request: int, value: int = 0, index: int = 0,
                         data_or_length: bytes | bytearray | memoryview | int | None = None,
                         timeout: int = 1000) -> bytes | int:
        """Control-Transfer (Semantik wie usbcore): IN → ``bytes``, OUT → Anzahl Bytes."""
        for name, v, hi in (("request_type", request_type, 0xFF), ("request", request, 0xFF),
                            ("value", value, 0xFFFF), ("index", index, 0xFFFF)):
            if not 0 <= int(v) <= hi:
                self._raise(LIBUSB_ERROR_INVALID_PARAM, "control_transfer", f"{name}=0x{int(v):x}")
        d_in = bool(request_type & USB_DIR_IN)
        if d_in:
            length = 0 if data_or_length is None else (
                int(data_or_length) if isinstance(data_or_length, int) else len(data_or_length))
            data = None
        else:
            if isinstance(data_or_length, int):
                self._raise(LIBUSB_ERROR_INVALID_PARAM, "control_transfer",
                            "OUT-Transfer erwartet Daten (bytes), keine Länge")
            data = b"" if data_or_length is None else bytes(data_or_length)
            length = len(data)
        if not 0 <= length <= 0xFFFF:
            self._raise(LIBUSB_ERROR_INVALID_PARAM, "control_transfer", f"Länge {length}")
        ctx = self._classify_control(request_type, request, value, index, length, data)
        return self._op(ctx, "libusb_control_transfer",
                        lambda: self._do_control(ctx, request_type, request, value, index, length, data),
                        note=self._describe_control(ctx), data_out=data, timeout=timeout,
                        setup=(request_type, request, value, index, length), direction="in" if d_in else "out")

    def bulk_transfer(self, endpoint: int, data_or_length: bytes | bytearray | memoryview | int,
                      timeout: int = 1000) -> bytes | int:
        return self._ep_transfer("bulk", endpoint, data_or_length, timeout)

    def interrupt_transfer(self, endpoint: int, data_or_length: bytes | bytearray | memoryview | int,
                           timeout: int = 1000) -> bytes | int:
        return self._ep_transfer("interrupt", endpoint, data_or_length, timeout)

    def _ep_transfer(self, kind: str, endpoint: int, data_or_length, timeout: int):
        fname = f"libusb_{kind}_transfer"
        d_in = bool(endpoint & USB_DIR_IN)
        if d_in:
            if not isinstance(data_or_length, int):
                self._raise(LIBUSB_ERROR_INVALID_PARAM, fname, "IN-Transfer erwartet eine Länge (int)")
            if data_or_length < 0:
                self._raise(LIBUSB_ERROR_INVALID_PARAM, fname, "negative Länge")
            data, length = None, int(data_or_length)
        else:
            if isinstance(data_or_length, int):
                self._raise(LIBUSB_ERROR_INVALID_PARAM, fname, "OUT-Transfer erwartet Daten (bytes), keine Länge")
            data = bytes(data_or_length or b"")
            length = len(data)
        ctx = FaultContext(kind=kind, endpoint=endpoint, length=length, data=data,
                           interface=self._endpoint_iface(endpoint))

        def fn():
            want = USB_EP_INTERRUPT if kind == "interrupt" else USB_EP_BULK
            iface = self._endpoint_iface(endpoint, want)
            if iface is None:
                self._raise(LIBUSB_ERROR_NOT_FOUND, fname, f"kein {kind}-EP 0x{endpoint:02x} im Modus {self.mode}")
            self._check_interface_access(iface, fname)
            if kind == "interrupt":
                if not d_in:
                    return len(data)
                return self._read_queue(self._int_queue, length, timeout, fname, self.config.interrupt_chunk)
            if d_in:
                return self._read_queue(self._bulk_in_queue, length, timeout, fname, None)
            self.acl_out.append(data)
            return len(data)

        note = ""
        if d_in and kind == "interrupt":
            note = "Event lesen"
        return self._op(ctx, fname, fn, note=note, data_out=data, timeout=timeout,
                        direction="in" if d_in else "out")

    def _read_queue(self, queue: collections.deque, length: int, timeout: int, fname: str,
                    chunk: int | None) -> bytes:
        if not queue:
            self._wait(timeout)
            self._raise(LIBUSB_ERROR_TIMEOUT, fname, "keine Daten")
        head = queue[0]
        limit = length if chunk is None else min(length, chunk)
        if len(head) <= limit:
            queue.popleft()
            out = head
        else:
            queue[0] = head[limit:]
            out = head[:limit]
        if queue is self._int_queue:
            self._op_note.append(self._describe_event_bytes(out))
        return out

    # ------------------------------------------------------------------
    # Deskriptoren
    # ------------------------------------------------------------------

    def _product_string(self) -> str:
        return self.config.product_runtime if self.mode == RUNTIME else self.config.product_dfu

    def _dfu_functional_descriptor(self) -> bytes:
        c = self.config
        return struct.pack("<BBBHHH", 9, USB_DT_DFU_FUNCTIONAL, c.dfu_attributes & 0xFF,
                           c.detach_timeout_ms, c.transfer_size, c.bcd_dfu)

    def _interface_specs(self) -> list[_IfaceSpec]:
        c = self.config
        if self.mode == DFU:
            return [_IfaceSpec(c.dfu_mode_interface, 0, DFU_IFACE_CLASS, DFU_IFACE_SUBCLASS,
                               c.dfu_mode_protocol, [], self._dfu_functional_descriptor())]
        specs = [_IfaceSpec(c.hci_interface, 0, 0xE0, 0x01, 0x01, [
            (c.ep_hci_event, USB_EP_INTERRUPT, c.hci_event_max_packet, 1),
            (c.ep_acl_in, USB_EP_BULK, 64, 0),
            (c.ep_acl_out, USB_EP_BULK, 64, 0),
        ])]
        if c.sco_interface is not None:
            sco_sizes = [0, 9, 17, 25, 33, 49, 63, 63]
            for alt in range(c.sco_alt_settings):
                mps = sco_sizes[alt] if alt < len(sco_sizes) else 63
                specs.append(_IfaceSpec(c.sco_interface, alt, 0xE0, 0x01, 0x01, [
                    (c.ep_sco_in, USB_EP_ISO, mps, 1), (c.ep_sco_out, USB_EP_ISO, mps, 1)]))
        if c.runtime_dfu_interface is not None:
            specs.append(_IfaceSpec(c.runtime_dfu_interface, 0, DFU_IFACE_CLASS, DFU_IFACE_SUBCLASS,
                                    c.runtime_dfu_protocol, [], self._dfu_functional_descriptor()))
        return specs

    def _endpoint_iface(self, endpoint: int, transfer_type: int | None = None) -> int | None:
        for spec in self._interface_specs():
            for addr, attr, _mps, _iv in spec.endpoints:
                if addr == endpoint and (transfer_type is None or (attr & 0x03) == transfer_type):
                    return spec.number
        return None

    def device_descriptor_bytes(self) -> bytes:
        c = self.config
        cls, sub, proto = c.runtime_device_class if self.mode == RUNTIME else c.dfu_device_class
        return struct.pack("<BBHBBBBHHHBBBB", 18, USB_DT_DEVICE, c.bcd_usb, cls, sub, proto,
                           c.max_packet_size0, c.vendor_id, self.idProduct, self.bcdDevice, 1, 2, 3, 1)

    def config_descriptor_bytes(self) -> bytes:
        body = b""
        for spec in self._interface_specs():
            body += struct.pack("<BBBBBBBBB", 9, USB_DT_INTERFACE, spec.number, spec.alt, len(spec.endpoints),
                                spec.cls, spec.subclass, spec.protocol, spec.i_interface)
            body += spec.extra
            for addr, attr, mps, iv in spec.endpoints:
                body += struct.pack("<BBBBHB", 7, USB_DT_ENDPOINT, addr, attr, mps, iv)
        n_if = len(self._iface_numbers())
        return struct.pack("<BBHBBBBB", 9, USB_DT_CONFIG, 9 + len(body), n_if, 1, 0, 0x80, 50) + body

    def _string_descriptor(self, index: int) -> bytes | None:
        if index == 0:
            return bytes([4, USB_DT_STRING]) + struct.pack("<H", 0x0409)
        table = {1: self.config.manufacturer, 2: self._product_string(), 3: self.config.serial_number}
        text = table.get(index)
        if text is None:
            return None
        raw = text.encode("utf-16-le")[:252]
        return bytes([2 + len(raw), USB_DT_STRING]) + raw

    def _device_descriptor_obj(self):
        c = self.config
        cls, sub, proto = c.runtime_device_class if self.mode == RUNTIME else c.dfu_device_class
        kind = _usbcore.DeviceDescriptor if _usbcore is not None else _SimpleDeviceDescriptor
        return kind(c.bcd_usb, cls, sub, proto, c.max_packet_size0, c.vendor_id, self.idProduct,
                    self.bcdDevice, 1, 2, 3, 1)

    def _config_descriptor_obj(self):
        """Strukturierter Konfigurationsdeskriptor (usbcore-Klassen, falls vorhanden)."""
        if _usbcore is None:
            return self.config_descriptor_bytes()
        by_num: dict[int, list] = {}
        for spec in self._interface_specs():
            eps = tuple(_usbcore.EndpointDescriptor(a, at, m, iv) for a, at, m, iv in spec.endpoints)
            by_num.setdefault(spec.number, []).append(_usbcore.InterfaceDescriptor(
                spec.number, spec.alt, spec.cls, spec.subclass, spec.protocol, spec.i_interface, eps, spec.extra))
        ifaces = tuple(tuple(by_num[n]) for n in sorted(by_num))
        raw = self.config_descriptor_bytes()
        return _usbcore.ConfigDescriptor(1, len(raw), len(ifaces), 0, 0x80, 50, ifaces)

    # Bequemlichkeitsmethoden wie usbcore.DeviceHandle
    def get_descriptor(self, desc_type: int, index: int = 0, langid: int = 0, length: int = 255, *,
                       recipient: int = USB_RECIP_DEVICE, timeout: int = 1000) -> bytes:
        return self.control_transfer(USB_DIR_IN | USB_TYPE_STANDARD | recipient, USB_REQ_GET_DESCRIPTOR,
                                     ((desc_type & 0xFF) << 8) | (index & 0xFF), langid, length, timeout)

    def languages(self) -> list[int]:
        data = self.get_descriptor(USB_DT_STRING, 0)
        return [int.from_bytes(data[i:i + 2], "little") for i in range(2, min(data[0], len(data)) - 1, 2)]

    def get_string_descriptor(self, index: int, langid: int | None = None) -> str | None:
        if not index:
            return None
        data = self.get_descriptor(USB_DT_STRING, index, 0x0409 if langid is None else langid)
        return data[2:min(data[0], len(data))].decode("utf-16-le", "replace")

    def get_string_descriptor_ascii(self, index: int) -> str | None:
        s = self.get_string_descriptor(index)
        return None if s is None else s.encode("ascii", "replace").decode("ascii")

    manufacturer = property(lambda self: self.get_string_descriptor(1))
    product = property(lambda self: self.get_string_descriptor(2))
    serial_number = property(lambda self: self.get_string_descriptor(3))

    # ------------------------------------------------------------------
    # Control-Transfers: Klassifikation und Verteilung
    # ------------------------------------------------------------------

    def _classify_control(self, rt: int, rq: int, val: int, idx: int, length: int, data: bytes | None) -> FaultContext:
        ctx = FaultContext(kind="control", endpoint=0, bmRequestType=rt, bRequest=rq, wValue=val, wIndex=idx,
                           length=length, data=data, route="-")
        rtype, recip, d_in = rt & USB_TYPE_MASK, rt & USB_RECIP_MASK, bool(rt & USB_DIR_IN)
        if rtype == USB_TYPE_STANDARD:
            ctx.route = "std"
        elif rtype == USB_TYPE_CLASS:
            if recip == USB_RECIP_INTERFACE and idx == self.dfu_interface:
                ctx.route = "dfu"
                ctx.interface = idx
                ctx.dfu_request = rq
                if rq == DfuRequest.DNLOAD:
                    ctx.block = val
            elif (self.mode == RUNTIME and not d_in and rq == HCI_REQ_COMMAND and
                  (recip == USB_RECIP_DEVICE or (recip == USB_RECIP_INTERFACE and idx == self.config.hci_interface))):
                ctx.route = "hci"
                ctx.interface = self.config.hci_interface if recip == USB_RECIP_INTERFACE else None
                if data and len(data) >= 3:
                    ctx.hci_opcode = data[0] | (data[1] << 8)
                    if ctx.hci_opcode == HCI_OPCODE_CSR_VENDOR and len(data) >= 4 + 2 * BCCMD_HEADER_WORDS \
                            and data[3] & CSR_DESC_FIRST and (data[3] & CSR_DESC_CHANNEL_MASK) == CSR_CHANNEL_BCCMD:
                        t, _ln, seq, varid, _st = struct.unpack_from("<5H", data, 4)
                        ctx.bccmd_type, ctx.seq, ctx.varid = t, seq, varid
            else:
                ctx.route = "class"
                if recip == USB_RECIP_INTERFACE:
                    ctx.interface = idx
        elif rtype == USB_TYPE_VENDOR:
            ctx.route = "vendor"
        return ctx

    def _describe_control(self, ctx: FaultContext) -> str:
        if ctx.route == "dfu":
            try:
                name = f"DFU_{DfuRequest(ctx.dfu_request).name}"
            except ValueError:
                name = f"DFU_REQ{ctx.dfu_request}"
            if ctx.dfu_request == DfuRequest.DNLOAD:
                return f"{name} block={ctx.wValue} len={ctx.length}"
            if ctx.dfu_request == DfuRequest.DETACH:
                return f"{name} timeout={ctx.wValue}ms"
            if ctx.dfu_request == DfuRequest.UPLOAD:
                return f"{name} block={ctx.wValue} len={ctx.length}"
            return name
        if ctx.route == "hci":
            if ctx.varid is not None:
                try:
                    tname = BccmdType(ctx.bccmd_type).name
                except ValueError:
                    tname = f"type{ctx.bccmd_type}"
                text = f"BCCMD {tname} varid=0x{ctx.varid:04x}({_varid_name(ctx.varid)}) seq={ctx.seq}"
                if ctx.varid == Varid.PS and ctx.data and len(ctx.data) >= 4 + 10 + 6:
                    key, ln, stores = struct.unpack_from("<3H", ctx.data, 14)
                    text += f" key=0x{key:04x} len={ln} stores=0x{stores:04x}"
                return text
            if ctx.hci_opcode is not None:
                return f"HCI cmd 0x{ctx.hci_opcode:04x}"
            return "HCI cmd (zu kurz)"
        if ctx.route == "std":
            if ctx.bRequest == USB_REQ_GET_DESCRIPTOR:
                return f"GET_DESCRIPTOR type={ctx.wValue >> 8} idx={ctx.wValue & 0xFF}"
            return f"STD req={ctx.bRequest}"
        if ctx.route == "vendor":
            return f"VENDOR req={ctx.bRequest} val=0x{ctx.wValue:04x}"
        return f"{ctx.route} req={ctx.bRequest}"

    def _do_control(self, ctx: FaultContext, rt: int, rq: int, val: int, idx: int, length: int,
                    data: bytes | None):
        for handler in self._control_handlers:
            res = handler(self, ctx)
            if res is not NotImplemented:
                return res
        if ctx.route == "std":
            return self._std_request(rt, rq, val, idx, length, data)
        if ctx.route == "dfu":
            self._check_interface_access(idx, "libusb_control_transfer")
            return self._dfu_request(ctx, rt, rq, val, length, data)
        if ctx.route == "hci":
            if ctx.interface is not None:
                self._check_interface_access(ctx.interface, "libusb_control_transfer")
            return self._hci_command(data or b"")
        if ctx.route == "vendor" and (rt, rq, val, idx) in self.config.vendor_requests_ok:
            return b"" if rt & USB_DIR_IN else len(data or b"")
        self._raise(LIBUSB_ERROR_PIPE, "libusb_control_transfer", f"Request nicht unterstützt ({ctx.route})")

    def _std_request(self, rt, rq, val, idx, length, data):
        d_in = bool(rt & USB_DIR_IN)
        if rq == USB_REQ_GET_DESCRIPTOR and d_in:
            dtype, dindex = val >> 8, val & 0xFF
            if dtype == USB_DT_DEVICE:
                raw = self.device_descriptor_bytes()
            elif dtype == USB_DT_CONFIG and dindex == 0:
                raw = self.config_descriptor_bytes()
            elif dtype == USB_DT_STRING:
                raw = self._string_descriptor(dindex)
            elif dtype == USB_DT_DFU_FUNCTIONAL:
                raw = self._dfu_functional_descriptor()
            else:
                raw = None
            if raw is None:
                self._raise(LIBUSB_ERROR_PIPE, "libusb_control_transfer", "Deskriptor nicht vorhanden")
            return raw[:length]
        if rq == USB_REQ_GET_STATUS and d_in:
            return b"\0\0"[:length]
        if rq == USB_REQ_GET_CONFIGURATION and d_in:
            return bytes([self.configuration])[:length]
        if rq == USB_REQ_GET_INTERFACE and d_in:
            return bytes([self.alt_settings.get(idx, 0)])[:length]
        if not d_in and rq in (USB_REQ_SET_CONFIGURATION, USB_REQ_SET_INTERFACE, USB_REQ_CLEAR_FEATURE,
                               USB_REQ_SET_FEATURE):
            return len(data or b"")
        self._raise(LIBUSB_ERROR_PIPE, "libusb_control_transfer", "Standard-Request nicht unterstützt")

    # ------------------------------------------------------------------
    # DFU-Zustandsautomat
    # ------------------------------------------------------------------

    def _status_bytes(self, poll_ms: int, length: int) -> bytes:
        poll_ms = max(0, min(int(poll_ms), 0xFFFFFF))
        raw = bytes([int(self.dfu_status) & 0xFF, poll_ms & 0xFF, (poll_ms >> 8) & 0xFF, (poll_ms >> 16) & 0xFF,
                     int(self.dfu_state) & 0xFF, self.config.status_istring & 0xFF])
        if length != DFU_STATUS_LEN:
            self.warn(f"DFU_GETSTATUS mit wLength={length} (erwartet 6)")
        self._op_note.append(f"→ status={DfuStatus(self.dfu_status).name} state={self.state_name} poll={poll_ms}ms")
        return raw[:length]

    def _dfu_stall(self, why: str) -> None:
        """STALL gemäß Spec: im Laufzeitmodus → appIDLE, im DFU-Modus → dfuERROR."""
        if self.mode == RUNTIME:
            self.dfu_state = DfuState.APP_IDLE
            self._detach_deadline = None
        else:
            if self.dfu_status == DfuStatus.OK:
                self.dfu_status = DfuStatus.ERR_STALLEDPKT
            self.dfu_state = DfuState.DFU_ERROR
            self._pending = None
        self._op_note.append(f"STALL: {why}")
        self._raise(LIBUSB_ERROR_PIPE, "libusb_control_transfer", f"DFU-STALL: {why}")

    def _dfu_request(self, ctx: FaultContext, rt: int, rq: int, val: int, length: int, data: bytes | None):
        cfg = self.config
        self._tick(force=not cfg.enforce_poll_timeout)
        d_in = bool(rt & USB_DIR_IN)
        try:
            req = DfuRequest(rq)
        except ValueError:
            self._dfu_stall(f"unbekannter DFU-Request {rq}")
        if d_in != (req in DFU_IN_REQUESTS):
            self._dfu_stall(f"{req.name} mit falscher Richtung")
        if self.mode == RUNTIME:
            return self._dfu_runtime(req, val, length)

        st = self.dfu_state
        if st == DfuState.DFU_DNBUSY:
            self._dfu_stall(f"{req.name} in dfuDNBUSY vor Ablauf von bwPollTimeout")
        if st == DfuState.DFU_MANIFEST:
            self._dfu_stall(f"{req.name} in dfuMANIFEST vor Ablauf von bwPollTimeout")
        if st == DfuState.DFU_MANIFEST_WAIT_RESET:
            return self._dfu_wait_reset(req, length)

        if req == DfuRequest.GETSTATUS:
            return self._dfu_getstatus(length)
        if req == DfuRequest.GETSTATE:
            return bytes([int(st)])[:length]
        if req == DfuRequest.DNLOAD:
            return self._dfu_dnload(ctx, val, data or b"")
        if req == DfuRequest.UPLOAD:
            return self._dfu_upload(val, length)
        if req == DfuRequest.CLRSTATUS:
            if st != DfuState.DFU_ERROR:
                self._dfu_stall(f"CLRSTATUS in {self.state_name}")
            self.dfu_status = DfuStatus.OK
            self.dfu_state = DfuState.DFU_IDLE
            self._reset_transfer_context()
            return 0
        if req == DfuRequest.ABORT:
            if st not in (DfuState.DFU_IDLE, DfuState.DFU_DNLOAD_IDLE, DfuState.DFU_UPLOAD_IDLE):
                self._dfu_stall(f"ABORT in {self.state_name}")
            self.dfu_state = DfuState.DFU_IDLE
            self._reset_transfer_context()
            return 0
        # DETACH im DFU-Modus: kein Übergang definiert
        self._dfu_stall(f"{req.name} in {self.state_name}")

    def _reset_transfer_context(self) -> None:
        self._dl = None
        self._pending = None
        self._busy_left = 0
        self._manifest_phase = None
        self._upload_offset = 0

    def _dfu_runtime(self, req: DfuRequest, val: int, length: int):
        cfg = self.config
        if req in (DfuRequest.GETSTATUS, DfuRequest.GETSTATE):
            if self.dfu_state == DfuState.APP_IDLE and not cfg.runtime_getstatus_supported:
                self._dfu_stall(f"{req.name} im appIDLE nicht unterstützt")
            if req == DfuRequest.GETSTATUS:
                return self._status_bytes(0, length)
            return bytes([int(self.dfu_state)])[:length]
        if req == DfuRequest.DETACH and self.dfu_state == DfuState.APP_IDLE:
            if val > cfg.detach_timeout_ms:
                self.warn(f"DETACH wTimeout={val} > wDetachTimeOut={cfg.detach_timeout_ms}")
            timeout = min(val or cfg.detach_timeout_ms, cfg.detach_timeout_ms)
            self.dfu_state = DfuState.APP_DETACH
            self._detach_deadline = self.clock.time() + timeout / 1000.0
            if cfg.dfu_attributes & DFU_ATTR_WILL_DETACH:
                self._post_ops.append(lambda: self._reenumerate(DFU, "WillDetach", physical=True))
            return 0
        self._dfu_stall(f"{req.name} im Laufzeitmodus ({self.state_name})")

    def _dfu_wait_reset(self, req: DfuRequest, length: int):
        behavior = self.config.wait_reset_behavior
        if behavior == "stall":
            self._op_note.append("dfuMANIFEST-WAIT-RESET: STALL")
            self._raise(LIBUSB_ERROR_PIPE, "libusb_control_transfer", "Gerät wartet auf Reset")
        if behavior == "timeout" or req not in (DfuRequest.GETSTATUS, DfuRequest.GETSTATE):
            self._op_note.append("dfuMANIFEST-WAIT-RESET: keine Reaktion")
            self._raise(LIBUSB_ERROR_TIMEOUT, "libusb_control_transfer", "Gerät wartet auf Reset")
        if req == DfuRequest.GETSTATUS:
            return self._status_bytes(0, length)
        return bytes([int(self.dfu_state)])[:length]

    def _dfu_getstatus(self, length: int) -> bytes:
        cfg = self.config
        st = self.dfu_state
        if st == DfuState.DFU_DNLOAD_SYNC:
            p = self._pending
            if p is None:  # sollte nicht vorkommen
                self.dfu_state = DfuState.DFU_DNLOAD_IDLE
                return self._status_bytes(cfg.idle_poll_timeout_ms, length)
            if self._busy_left > 0:
                self._busy_left -= 1
                poll = cfg.dnload_poll_timeout_ms + (cfg.erase_poll_timeout_ms if p.first else 0)
                self.dfu_state = DfuState.DFU_DNBUSY
                self._busy_until = self.clock.time() + poll / 1000.0
                return self._status_bytes(poll, length)
            # Block fertig "programmiert"
            self._pending = None
            if p.error is not None:
                self.dfu_status = p.error
                self.dfu_state = DfuState.DFU_ERROR
                self._op_note.append(f"Block {p.block} abgelehnt: {DfuStatus(p.error).name}")
                return self._status_bytes(0, length)
            self._commit_block(p)
            self.dfu_state = DfuState.DFU_DNLOAD_IDLE
            return self._status_bytes(cfg.idle_poll_timeout_ms, length)
        if st == DfuState.DFU_MANIFEST_SYNC:
            if self._manifest_phase == "done":   # manifestation-tolerant: zurück nach dfuIDLE
                self.dfu_state = DfuState.DFU_IDLE
                self._reset_transfer_context()
                return self._status_bytes(0, length)
            image = self._dl.image() if self._dl else b""
            status = self._validate_image(image)
            if status != DfuStatus.OK:
                self.dfu_status = status
                self.dfu_state = DfuState.DFU_ERROR
                self.firmware_valid = False
                self._op_note.append(f"Manifestation abgelehnt: {DfuStatus(status).name}")
                return self._status_bytes(0, length)
            self._manifest_phase = "running"
            self.dfu_state = DfuState.DFU_MANIFEST
            self._busy_until = self.clock.time() + cfg.manifest_poll_timeout_ms / 1000.0
            return self._status_bytes(cfg.manifest_poll_timeout_ms, length)
        # dfuIDLE, dfuDNLOAD-IDLE, dfuUPLOAD-IDLE, dfuERROR: nur melden
        return self._status_bytes(cfg.idle_poll_timeout_ms if st != DfuState.DFU_ERROR else 0, length)

    def _commit_block(self, p: _PendingBlock) -> None:
        cfg = self.config
        dl = self._dl
        if p.replace and dl.blocks:
            _b, old = dl.blocks.pop()
            dl.size -= len(old)
            self._op_note.append(f"Block {p.block} erneut empfangen (ersetzt)")
        dl.blocks.append((p.block, p.data))
        dl.size += len(p.data)
        dl.next_block = (p.block + 1) & 0xFFFF
        if len(p.data) < cfg.transfer_size:
            dl.short_block_seen = True
        if p.first and cfg.erase_on_first_block and self.firmware_valid:
            self.firmware_valid = False
            self._op_note.append("Flash gelöscht – alte Firmware ungültig")

    def _dfu_dnload(self, ctx: FaultContext, block: int, data: bytes) -> int:
        cfg = self.config
        st = self.dfu_state
        if st not in (DfuState.DFU_IDLE, DfuState.DFU_DNLOAD_IDLE):
            self._dfu_stall(f"DNLOAD in {self.state_name}")
        if not cfg.dfu_attributes & DFU_ATTR_CAN_DNLOAD:
            self._dfu_stall("bitCanDnload = 0")
        if not data:
            if st == DfuState.DFU_IDLE:
                self._dfu_stall("0-Byte-DNLOAD in dfuIDLE")
            image = self._dl.image() if self._dl else b""
            check = cfg.download_complete_check
            if check is not None and not check(self, image):
                self.dfu_status = DfuStatus.ERR_NOTDONE
                self._dfu_stall("0-Byte-DNLOAD, Gerät hält Download für unvollständig")
            self.dfu_state = DfuState.DFU_MANIFEST_SYNC
            self._manifest_phase = "pending"
            self._op_note.append(f"Download-Ende ({len(image)} B) → Manifestation anstehend")
            return 0
        if len(data) > cfg.transfer_size:
            self._dfu_stall(f"Block {len(data)} B > wTransferSize {cfg.transfer_size}")
        first_of_session = False
        if st == DfuState.DFU_IDLE or self._dl is None:
            self._dl = _Download(next_block=cfg.first_block_number)
        dl = self._dl
        replace = False
        error: int | None = None
        if cfg.check_block_sequence:
            if block == dl.next_block:
                pass
            elif cfg.allow_block_retransmit and dl.blocks and block == dl.blocks[-1][0]:
                replace = True
            else:
                error = cfg.sequence_error_status
                self._op_note.append(f"Blocknummer {block} unerwartet (erwartet {dl.next_block})")
        if not dl.blocks or (replace and len(dl.blocks) == 1):
            first_of_session = True
        projected = dl.size - (len(dl.blocks[-1][1]) if replace else 0) + len(data)
        if error is None and projected > cfg.max_image_size:
            error = DfuStatus.ERR_ADDRESS
            self._op_note.append(f"Image > max_image_size ({projected} B)")
        f = self._take_fault(("dfu_status",), ctx, "dnload")
        if f is not None:
            self.dfu_status = int(f.status if f.status is not None else DfuStatus.ERR_UNKNOWN)
            self._dfu_stall(f"injizierter DFU-Status {DfuStatus(self.dfu_status).name} bei Block {block}")
        f = self._take_fault(("dfu_status",), ctx, "getstatus")
        if f is not None:
            error = int(f.status if f.status is not None else DfuStatus.ERR_UNKNOWN)
            self._op_note.append(f"FAULT: Block {block} wird {DfuStatus(error).name} melden")
        self._pending = _PendingBlock(block, bytes(data), replace, error, first_of_session)
        self._busy_left = max(0, cfg.dnload_busy_polls)
        self.dfu_state = DfuState.DFU_DNLOAD_SYNC
        return len(data)

    def _upload_source(self) -> bytes:
        if not self.firmware_valid and self._dl is not None:
            return self._dl.image()
        return self.firmware

    def _dfu_upload(self, block: int, length: int) -> bytes:
        cfg = self.config
        st = self.dfu_state
        if st not in (DfuState.DFU_IDLE, DfuState.DFU_UPLOAD_IDLE):
            self._dfu_stall(f"UPLOAD in {self.state_name}")
        if not cfg.dfu_attributes & DFU_ATTR_CAN_UPLOAD:
            self._dfu_stall("bitCanUpload = 0")
        if length == 0 or length > cfg.transfer_size:
            self._dfu_stall(f"UPLOAD wLength={length} ungültig")
        if st == DfuState.DFU_IDLE:
            self._upload_offset = 0
        src = self._upload_source()
        chunk = src[self._upload_offset:self._upload_offset + length]
        self._upload_offset += len(chunk)
        if len(chunk) < length:
            self.dfu_state = DfuState.DFU_IDLE
            self._upload_offset = 0
            self._op_note.append("kurzer Frame → Upload beendet")
        else:
            self.dfu_state = DfuState.DFU_UPLOAD_IDLE
        return chunk

    # ------------------------------------------------------------------
    # HCI / BCCMD
    # ------------------------------------------------------------------

    def _queue_event(self, ev: bytes) -> None:
        iface = self.config.hci_interface
        if iface not in self.claimed and iface in self.kernel_drivers:
            self.warn(f"Event vom Kerneltreiber {self.kernel_drivers[iface]} verschluckt "
                      f"(Interface {iface} nicht gelöst/geclaimt)")
            return
        self._int_queue.append(bytes(ev))

    def _hci_command(self, data: bytes) -> int:
        if len(data) < 3:
            self._op_note.append("HCI-Kommando zu kurz – verworfen")
            return len(data)
        opcode, plen = struct.unpack_from("<HB", data)
        params = data[3:]
        if len(params) != plen:
            self._op_note.append(f"HCI-plen {plen} ≠ {len(params)} Byte – verworfen")
            return len(data)
        if self.halted:
            self._op_note.append("Chip angehalten – Kommando ignoriert")
            return len(data)
        if opcode == HCI_OPCODE_CSR_VENDOR:
            self._csr_vendor(params)
        else:
            self._std_hci(opcode, params)
        return len(data)

    def _std_hci(self, opcode: int, params: bytes) -> None:
        cfg = self.config

        def complete(ret: bytes) -> None:
            body = struct.pack("<BH", 1, opcode) + ret
            self._queue_event(bytes([HCI_EVT_CMD_COMPLETE, len(body)]) + body)

        if opcode == HCI_OP_RESET:
            self._frag.clear()
            complete(b"\x00")
        elif opcode == HCI_OP_READ_LOCAL_VERSION:
            complete(struct.pack("<BBHBHH", 0, cfg.hci_version, cfg.hci_revision, cfg.lmp_version,
                                 cfg.manufacturer_id, self.build_id))
        elif opcode == HCI_OP_READ_BD_ADDR:
            addr = bytes(int(x, 16) for x in reversed(cfg.bd_addr.split(":")))
            complete(b"\x00" + addr)
        elif opcode == HCI_OP_READ_LOCAL_NAME:
            complete(b"\x00" + cfg.local_name.encode("utf-8")[:247].ljust(248, b"\0"))
        else:
            body = struct.pack("<BBH", HCI_ERR_UNKNOWN_COMMAND, 1, opcode)
            self._queue_event(bytes([HCI_EVT_CMD_STATUS, len(body)]) + body)
            self._op_note.append(f"unbekanntes HCI-Kommando 0x{opcode:04x}")

    def _csr_vendor(self, params: bytes) -> None:
        if not params:
            self._op_note.append("CSR-Vendor-Kommando ohne Kanalbyte – verworfen")
            return
        desc, payload = params[0], params[1:]
        channel = desc & CSR_DESC_CHANNEL_MASK
        if desc & CSR_DESC_FIRST:
            self._frag[channel] = bytearray(payload)
        elif channel in self._frag:
            self._frag[channel] += payload
        else:
            self._op_note.append(f"Folgefragment ohne Anfang (Kanal {channel}) – verworfen")
            return
        if not desc & CSR_DESC_LAST:
            self._op_note.append(f"Fragment gepuffert (Kanal {channel}, {len(self._frag[channel])} B)")
            return
        pdu = bytes(self._frag.pop(channel))
        if channel == CSR_CHANNEL_BCCMD:
            self._bccmd(pdu)
        else:
            self._op_note.append(f"CSR-Kanal {channel} nicht simuliert – keine Antwort")

    def _send_bccmd_reply(self, pdu: bytes, ctx: FaultContext) -> None:
        if self._take_fault(("drop_bccmd_reply",), ctx) is not None:
            self._op_note.append("FAULT: BCCMD-Antwort unterdrückt")
            return
        frags = [pdu[i:i + CSR_MAX_FRAGMENT] for i in range(0, len(pdu), CSR_MAX_FRAGMENT)] or [b""]
        events = []
        for i, frag in enumerate(frags):
            desc = CSR_CHANNEL_BCCMD | (CSR_DESC_FIRST if i == 0 else 0) | (CSR_DESC_LAST if i == len(frags) - 1 else 0)
            body = bytes([desc]) + frag
            events.append(bytes([HCI_EVT_VENDOR, len(body)]) + body)
        f = self._take_fault(("mutate_reply",), ctx)
        if f is not None and f.mutate is not None:
            events = [f.mutate(ev) for ev in events]
            self._op_note.append("FAULT: BCCMD-Antwort verändert")
        for ev in events:
            self._queue_event(ev)

    def _bccmd(self, raw: bytes) -> None:
        cfg = self.config
        if len(raw) < 2 * BCCMD_HEADER_WORDS:
            self._op_note.append(f"BCCMD-PDU zu kurz ({len(raw)} B) – verworfen")
            return
        pdu = parse_bccmd_pdu(raw)
        self.bccmd_requests.append(pdu)
        ctx = FaultContext(kind="bccmd", varid=pdu.varid, bccmd_type=pdu.type, seq=pdu.seq,
                           data=raw, mode=self.mode, state=self.dfu_state)
        # Sequenznummern
        if cfg.bccmd_strict_seq and self.last_bccmd_seq is not None and pdu.seq != (self.last_bccmd_seq + 1) & 0xFFFF:
            self.warn(f"BCCMD seqno {pdu.seq} folgt nicht auf {self.last_bccmd_seq}")
        self.last_bccmd_seq = pdu.seq
        self.bccmd_seqs.append(pdu.seq)

        status, out_payload, no_reply = self._bccmd_dispatch(pdu)
        f = self._take_fault(("bccmd_status",), ctx)
        if f is not None:
            status = int(f.status if f.status is not None else BccmdStatus.ERROR)
            self._op_note.append(f"FAULT: BCCMD-Status {status}")
        # Antwort hat dieselbe Länge wie die Anfrage
        req_payload_len = len(pdu.payload)
        out_payload = bytes(out_payload)[:req_payload_len].ljust(req_payload_len, b"\0")
        try:
            sname = BccmdStatus(status).name
        except ValueError:
            sname = str(status)
        self._op_note.append(f"→ BCCMD status={sname}")
        if no_reply and not cfg.bccmd_reply_to_reset:
            return
        resp = struct.pack("<5H", BccmdType.GETRESP, pdu.length, pdu.seq, pdu.varid, status) + out_payload
        self._send_bccmd_reply(resp, ctx)

    def _bccmd_dispatch(self, pdu: BccmdPdu) -> tuple[int, bytes, bool]:
        cfg = self.config
        if pdu.type not in (BccmdType.GETREQ, BccmdType.SETREQ):
            return BccmdStatus.BAD_REQ, pdu.payload, False
        if pdu.length * 2 != 2 * BCCMD_HEADER_WORDS + len(pdu.payload):
            return BccmdStatus.BAD_REQ, pdu.payload, False
        if pdu.length > cfg.bccmd_max_pdu_words:
            return BccmdStatus.TOO_BIG, pdu.payload, False
        handler = self._varids.get(pdu.varid)
        if handler is None:
            return BccmdStatus.NO_SUCH_VARID, pdu.payload, False
        fn = handler.get if pdu.type == BccmdType.GETREQ else handler.set
        if fn is None:
            return (BccmdStatus.WRITE_ONLY if pdu.type == BccmdType.GETREQ else BccmdStatus.READ_ONLY), pdu.payload, False
        res = fn(self, pdu)
        no_reply = pdu.varid in BCCMD_NO_REPLY_VARIDS
        if isinstance(res, int):
            return BccmdStatus.OK, struct.pack("<H", res & 0xFFFF), no_reply
        if isinstance(res, (bytes, bytearray)):
            return BccmdStatus.OK, bytes(res), no_reply
        status, payload = res
        return int(status), bytes(payload), no_reply

    # --- Standard-Varids ---------------------------------------------------

    def _install_default_varids(self) -> None:
        r = self.register_varid

        def u16(getter):
            return lambda dev, pdu: getter(dev) & 0xFFFF

        r(Varid.BUILDID, get=u16(lambda d: d.build_id), name="BUILDID")
        r(Varid.BUILDID_LOADER, get=u16(lambda d: d.config.build_id_loader), name="BUILDID_LOADER")
        r(Varid.CHIPVER, get=u16(lambda d: d.config.chip_version), name="CHIPVER")
        r(Varid.CHIPREV, get=u16(lambda d: d.config.chip_revision), name="CHIPREV")
        r(Varid.CHIPANAREV, get=u16(lambda d: d.config.chip_ana_revision), name="CHIPANAREV")
        r(Varid.INTERFACE_VERSION, get=u16(lambda d: d.config.interface_version), name="INTERFACE_VERSION")
        r(Varid.BC01_STATUS, get=u16(lambda d: 0), name="BC01_STATUS")
        r(Varid.MAX_CRYPT_KEY_LENGTH, get=u16(lambda d: 16), name="MAX_CRYPT_KEY_LENGTH")
        r(Varid.RAND, get=lambda d, p: random.getrandbits(16), name="RAND")
        r(Varid.BT_CLOCK, get=MockCsrDevice._get_bt_clock, name="BT_CLOCK")
        r(Varid.READ_BUILD_NAME, get=MockCsrDevice._get_build_name, name="READ_BUILD_NAME")
        r(Varid.PS, get=MockCsrDevice._ps_get, set=MockCsrDevice._ps_set, name="PS")
        r(Varid.PS_SIZE, get=MockCsrDevice._ps_size, name="PS_SIZE")
        r(Varid.PS_NEXT, get=MockCsrDevice._ps_next, name="PS_NEXT")
        r(Varid.PS_MEMORY_TYPE, get=lambda d, p: (BccmdStatus.OK, p.payload[:2] + struct.pack("<H", 0)),
          name="PS_MEMORY_TYPE")  # 0 = Flash [BlueZ bccmd]
        r(Varid.PS_CLR, set=MockCsrDevice._ps_clr, name="PS_CLR")
        r(Varid.PS_CLR_STORES, set=MockCsrDevice._ps_clr_stores, name="PS_CLR_STORES")
        r(Varid.PS_CLR_ALL, set=MockCsrDevice._ps_clr_all, name="PS_CLR_ALL")
        r(Varid.PS_CLR_ALL_STORES, set=MockCsrDevice._ps_clr_all_stores, name="PS_CLR_ALL_STORES")
        r(Varid.PS_FACTORY_SET, set=MockCsrDevice._ps_factory_set, name="PS_FACTORY_SET")
        r(Varid.PS_FACTORY_RESTORE, set=MockCsrDevice._ps_factory_restore, name="PS_FACTORY_RESTORE")
        r(Varid.PS_FACTORY_RESTORE_ALL, set=MockCsrDevice._ps_factory_restore, name="PS_FACTORY_RESTORE_ALL")
        r(Varid.COLD_RESET, set=lambda d, p: d._schedule_chip_reset("cold"), name="COLD_RESET")
        r(Varid.WARM_RESET, set=lambda d, p: d._schedule_chip_reset("warm"), name="WARM_RESET")
        r(Varid.COLD_HALT, set=MockCsrDevice._halt, name="COLD_HALT")
        r(Varid.WARM_HALT, set=MockCsrDevice._halt, name="WARM_HALT")
        for v in (Varid.ENABLE_TX, Varid.DISABLE_TX, Varid.KILL_VM_APPLICATION, Varid.INIT_BT_STACK,
                  Varid.ACTIVATE_BT_STACK, Varid.RECAL, Varid.HOPPING_ON, Varid.CANCEL_PAGE,
                  Varid.MAP_SCO_PCM):
            r(v, set=lambda d, p: (BccmdStatus.OK, p.payload), name=Varid(v).name)

    def _get_bt_clock(self, pdu: BccmdPdu):
        ticks = int(self.clock.time() * 3200) & 0x0FFFFFFF   # 312,5 µs
        return BccmdStatus.OK, struct.pack("<HH", ticks >> 16, ticks & 0xFFFF)   # oberes Wort zuerst [BlueZ]

    def _get_build_name(self, pdu: BccmdPdu):
        name = self.config.build_name.encode("ascii", "replace")
        return BccmdStatus.OK, name   # [Annahme] Layout unbelegt: ASCII ab Nutzdatenbeginn

    def _ps_get(self, pdu: BccmdPdu):
        cfg = self.config
        w = pdu.words()
        if len(w) < 3:
            return BccmdStatus.BAD_REQ, pdu.payload
        key, length, stores = w[0], w[1], w[2]
        value = self.ps.read(key, stores)
        if value is None:
            return cfg.ps_missing_key_status, pdu.payload
        if len(value) > length:
            return cfg.ps_short_read_status, words_to_bytes([key, len(value), stores] + value[:length])
        return BccmdStatus.OK, words_to_bytes([key, len(value), stores] + value)

    def _ps_set(self, pdu: BccmdPdu):
        cfg = self.config
        w = pdu.words()
        if len(w) < 3:
            return BccmdStatus.BAD_REQ, pdu.payload
        key, length, stores = w[0], w[1], w[2]
        value = w[3:3 + length]
        if len(value) < length:
            return BccmdStatus.BAD_REQ, pdu.payload
        if length > cfg.ps_max_key_words:
            return BccmdStatus.TOO_BIG, pdu.payload
        if key in cfg.ps_read_only_keys:
            return cfg.ps_read_only_status, pdu.payload
        target = self.ps.write(key, value, stores)
        if target is None:
            return cfg.ps_read_only_status, pdu.payload
        self._op_note.append(f"PS 0x{key:04x} ← {length} Wörter in {target.name}")
        return BccmdStatus.OK, pdu.payload

    def _ps_size(self, pdu: BccmdPdu):
        w = pdu.words()
        if len(w) < 2:
            return BccmdStatus.BAD_REQ, pdu.payload
        key, stores = w[0], w[1]
        value = self.ps.read(key, stores)
        if value is None:
            return self.config.ps_missing_key_status, pdu.payload
        return BccmdStatus.OK, struct.pack("<HH", key, len(value))   # Länge in Wörtern an Stelle von stores [BlueZ]

    def _ps_next(self, pdu: BccmdPdu):
        w = pdu.words()
        if len(w) < 2:
            return BccmdStatus.BAD_REQ, pdu.payload
        key, stores = w[0], w[1]
        return BccmdStatus.OK, struct.pack("<HHH", key, stores, self.ps.next_key(key, stores))

    def _ps_clr(self, pdu: BccmdPdu):
        w = pdu.words()
        self.ps.clear(w[0] if w else 0, self.config.ps_clr_stores)
        return BccmdStatus.OK, pdu.payload

    def _ps_clr_stores(self, pdu: BccmdPdu):
        w = pdu.words()
        if len(w) < 2:
            return BccmdStatus.BAD_REQ, pdu.payload
        self.ps.clear(w[0], w[1])
        return BccmdStatus.OK, pdu.payload

    def _ps_clr_all(self, pdu: BccmdPdu):
        self.ps.clear_all(self.config.ps_clr_stores)
        return BccmdStatus.OK, pdu.payload

    def _ps_clr_all_stores(self, pdu: BccmdPdu):
        w = pdu.words()
        self.ps.clear_all(w[0] if w else 0)
        return BccmdStatus.OK, pdu.payload

    def _ps_factory_set(self, pdu: BccmdPdu):
        # [Annahme] PSI-Inhalt wird zu Werkseinstellungen (PSF)
        self.ps.stores[PsStores.PSF].update({k: list(v) for k, v in self.ps.stores[PsStores.PSI].items()})
        return BccmdStatus.OK, pdu.payload

    def _ps_factory_restore(self, pdu: BccmdPdu):
        # [Annahme] PSI und PSRAM löschen → PSF/ROM gelten wieder
        self.ps.clear_all(PsStores.PSI | PsStores.PSRAM)
        return BccmdStatus.OK, pdu.payload

    def _halt(self, pdu: BccmdPdu):
        self.halted = True
        self._op_note.append("Chip angehalten")
        return BccmdStatus.OK, pdu.payload

    def _schedule_chip_reset(self, kind: str):
        self._post_ops.append(lambda: self._chip_reset(kind))
        return BccmdStatus.OK, b""

    def _chip_reset(self, kind: str) -> None:
        """BCCMD-Cold/Warm-Reset: Chip startet neu, Gerät meldet sich neu an."""
        self.ps.power_cycle()
        hook = self.config.enter_dfu_on_chip_reset
        to_dfu = hook(self) if callable(hook) else bool(hook)
        if to_dfu:
            self._reenumerate(DFU, f"BCCMD-{kind}-Reset → DFU", physical=True)
        else:
            mode, kw = self._boot_target()
            self._reenumerate(mode, f"BCCMD-{kind}-Reset", physical=True, **kw)

    # ------------------------------------------------------------------
    # Protokoll-Hilfen
    # ------------------------------------------------------------------

    def _describe_event_bytes(self, ev: bytes) -> str:
        if len(ev) < 2:
            return f"Event-Stück {len(ev)} B"
        code = ev[0]
        if code == HCI_EVT_VENDOR and len(ev) >= 3 + 10 and ev[2] & CSR_DESC_FIRST:
            t, _ln, seq, varid, status = struct.unpack_from("<5H", ev, 3)
            return f"← Vendor-Event BCCMD type={t} varid=0x{varid:04x} seq={seq} status={status}"
        if code == HCI_EVT_CMD_COMPLETE and len(ev) >= 5:
            return f"← Command Complete 0x{ev[3] | (ev[4] << 8):04x}"
        if code == HCI_EVT_CMD_STATUS and len(ev) >= 6:
            return f"← Command Status 0x{ev[4] | (ev[5] << 8):04x} status={ev[2]}"
        return f"← Event 0x{code:02x} ({len(ev)} B)"


def _varid_name(varid: int) -> str:
    try:
        return Varid(varid).name
    except ValueError:
        return "?"


# ===========================================================================
# 9. BUS (Ersatz für usbcore.Context)
# ===========================================================================

class MockUsbBus:
    """Minimaler Ersatz für :class:`sdm_linux.usbcore.Context` mit simulierten
    Geräten.  Warten benutzt die Uhr des ersten Geräts (VirtualClock → sofort)."""

    def __init__(self, *devices: MockCsrDevice, clock=None):
        self.mock_devices: list[MockCsrDevice] = list(devices)
        self.clock = clock or (devices[0].clock if devices else RealClock())
        self.closed = False

    def add(self, dev: MockCsrDevice) -> None:
        self.mock_devices.append(dev)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        self.closed = True

    def devices(self) -> list[MockDeviceInfo]:
        return [MockDeviceInfo(d) for d in self.mock_devices if d.present()]

    def find(self, vid: int | None = None, pid: int | Iterable[int] | None = None, *,
             predicate: Callable[[MockDeviceInfo], bool] | None = None) -> list[MockDeviceInfo]:
        pids = None if pid is None else ({pid} if isinstance(pid, int) else set(pid))
        return [i for i in self.devices()
                if (vid is None or i.vendor_id == vid) and (pids is None or i.product_id in pids)
                and (predicate is None or predicate(i))]

    def find_one(self, vid: int | None = None, pid: int | Iterable[int] | None = None, **kw) -> MockDeviceInfo:
        found = self.find(vid, pid, **kw)
        if not found:
            raise default_error_factory(LIBUSB_ERROR_NOT_FOUND, "find_one", "kein passendes Gerät")
        return found[0]

    def open_device(self, vid: int, pid: int | Iterable[int] | None = None) -> MockCsrDevice:
        return self.find_one(vid, pid).open()

    def wait_for_device(self, vid: int, pid: int | Iterable[int] | None = None, *, timeout: float = 10.0,
                        interval: float = 0.25, ignore: Iterable = (), port_path: str | None = None,
                        predicate: Callable[[MockDeviceInfo], bool] | None = None) -> MockDeviceInfo:
        ignored = set()
        for x in ignore:
            ignored.add((x.bus, x.address) if hasattr(x, "bus") else tuple(x))
        deadline = self.clock.time() + max(0.0, timeout)
        while True:
            for info in self.find(vid, pid, predicate=predicate):
                if (info.bus, info.address) not in ignored and (port_path is None or info.port_path == port_path):
                    return info
            remaining = deadline - self.clock.time()
            if remaining <= 0:
                raise DeviceWaitTimeout(f"Gerät {vid:04x}:{pid} nicht aufgetaucht")
            self.clock.sleep(min(interval, remaining))

    def wait_for_device_gone(self, device, *, timeout: float = 10.0, interval: float = 0.1) -> None:
        target = (device.bus, device.address) if hasattr(device, "bus") else tuple(device)
        deadline = self.clock.time() + max(0.0, timeout)
        while True:
            if all((i.bus, i.address) != target for i in self.devices()):
                return
            remaining = deadline - self.clock.time()
            if remaining <= 0:
                raise DeviceWaitTimeout(f"Gerät {target} noch vorhanden")
            self.clock.sleep(min(interval, remaining))


# ===========================================================================
# 10. HID-WEG DES 30K  (research/exe-30k-flow.md §2–§6, Update-Thread FUN_00722170)
# ===========================================================================
#
# Beobachtet [RE]: Output-Report 1023 Byte inkl. Report-ID 0x01
#   [0]=0x01 [1]=Opcode [2]=Param bzw. len_hi [3]=len_lo [4..]=Daten, Rest 0.
# Input-Report 67 Byte; Host setzt in[2]=0xFF vor, liest solange in[2]==1
# (busy), Erfolg ⇔ in[2]==0; Daten ab in[3].
#
# Belegter Ablauf (§4, Schritte 1–23), so wie ihn der Simulator erwartet:
#   App 0x3110:  01 50                → zweites HID-Gerät 0x3120 erscheint
#   Sub 0x3120:  01 01 (Version in[3..7]), 01 05 00,
#                Sektion 2 in 58-B-Blöcken 01 06 len_be16 data;
#                ab Sub-Version 1.0.2.1 nach jedem Block 01 5A 00 02 crc_lo crc_hi
#                (CRC-16/XMODEM des Blocks; Fehler → Block erneut),
#                am Ende 01 5B 00 02 crc_lo crc_hi (Gesamt-CRC; Fehler → Sektion
#                neu ohne erneutes 01 05, max. 6 Durchläufe);
#                01 07, dann App 01 52, Sub 01 08 00 (Reset des Sub-Geräts)
#   App:         01 53, 01 50, 0x3120 nur öffnen/schließen,
#                je Sektion 0/1: 01 05 <id>, Blöcke ≤ 1019 B, 01 07;
#                01 08 00 wenn eine Sektion Typ 0 war (App-Neustart, Host wartet 65 s)
#   neue App:    01 59 <lang>, 01 01
# Was das zweite Gerät 0x3120 ist (Bootloader eines zweiten Chips, Mesh-Modul …),
# ist offen (§9).  Im Simulator heißt der Kanal "sub" (früher "bl").

HID_REPORT_ID = 0x01              # [RE] erstes Byte aller Output-Reports
HID_OUTPUT_REPORT_LEN = 1023      # [RE] WriteFile(…, 0x3FF)
HID_INPUT_REPORT_LEN = 67         # [RE] ReadFile(…, 0x43)
HID_STATUS_OFFSET = 2             # [RE] Statusbyte in[2]
HID_DATA_OFFSET = 3               # [RE] Antwortdaten ab in[3]
HID_STATUS_OK = 0x00              # [RE]
HID_STATUS_BUSY = 0x01            # [RE] "erneut lesen"
HID_STATUS_PRESET = 0xFF          # [RE] vom Host vorbelegt
HID_BLOCK_HEADER = 4              # Report-ID, Opcode, len_hi, len_lo
HID_APP = "app"                   # App-HID 0x3110 (H_app)
HID_SUB = "sub"                   # zweites HID-Gerät 0x3120 (H_sub)
HID_BL = HID_SUB                  # alter Name (Kompatibilität)
HID_CRC_MIN_VERSION = (1, 0, 2, 1)  # [RE] @0x722f36: ab dieser Sub-Version 0x5A/0x5B


class HidOp(enum.IntEnum):
    """Opcodes (Byte [1] des Output-Reports) [RE] §6."""
    VERSION = 0x01        # Antwort: 5 Versionsbytes ab in[3]
    START_IMAGE = 0x05    # 01 05 <id>: Sektion beginnen (Sub: id 0, App: sec.ident)
    BLOCK = 0x06          # 01 06 len_hi len_lo Daten (Sub ≤ 58, App ≤ 1019 Byte)
    END_IMAGE = 0x07      # Sektion abschließen
    RESET = 0x08          # 01 08 00: Commit + Neustart des angesprochenen Geräts
    ENTER_UPDATE = 0x50   # an App: "Bridge an", danach erscheint 0x3120
    APP_END = 0x52        # an App nach Sub-07, vor Sub-08 (Ergebnis ignoriert, Bedeutung offen)
    APP_RESUME = 0x53     # an App vor erneutem 0x50 (Ergebnis ignoriert, Bedeutung offen)
    LANGUAGE = 0x59       # 01 59 <lang>: Sprache der Ansagen (bei Fehler 01 59 00)
    BLOCK_CRC = 0x5A      # 01 5A 00 02 lo hi: CRC-16/XMODEM des letzten Blocks ("Write CRC Check")
    TOTAL_CRC = 0x5B      # 01 5B 00 02 lo hi: CRC über die ganze Sektion ("Verify All")
    FINISH = 0x59         # alter Name für LANGUAGE (Alias)


HID_APP_ONLY_OPS = frozenset({HidOp.ENTER_UPDATE, HidOp.APP_END, HidOp.APP_RESUME, HidOp.LANGUAGE})
HID_SUB_ONLY_OPS = frozenset({HidOp.BLOCK_CRC, HidOp.TOTAL_CRC})   # [RE] nur an H_sub beobachtet
MOCK_HID_TAG = b"MOCKHID"


def crc16_xmodem(data: bytes, crc: int = 0) -> int:
    """CRC-16/XMODEM (Poly 0x1021, Init 0, ohne Reflexion/Final-XOR) [RE]
    Tabelle @0x86c010 ``0000 1021 2042 3063``.  Eigene Umsetzung (nicht aus
    sdm_linux), damit der Simulator den Host unabhängig prüft."""
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def hid_version_cmp(v: Iterable[int], ref: Iterable[int]) -> int:
    """Versionsvergleich FUN_007571a0 mode 0 [RE] §5: (Major, Minor) zuerst,
    dann Art (Wert 1 sortiert unter allen anderen), dann Build → -1/0/+1."""
    a, b, c, d = (list(v) + [0, 0, 0, 0])[:4]
    e, f, g, h = (list(ref) + [0, 0, 0, 0])[:4]

    def sgn(x, y):
        return (x > y) - (x < y)

    def kind(x):
        return -1 if x == 1 else x

    return sgn(a, e) or sgn(b, f) or sgn(kind(c), kind(g)) or sgn(d, h)


@dataclass
class HidSection:
    """Vom Simulator empfangene (``completed``) bzw. installierte Sektion."""
    channel: str
    ident: int                 # Parameter von 01 05
    data: bytes
    crc: int                   # CRC-16/XMODEM über die gespeicherten Daten
    host_crc: int | None       # vom Host per 0x5B gemeldete Gesamt-CRC (None: Altpfad / App)
    blocks: int                # angenommene Blöcke im letzten Durchlauf
    restarts: int = 0          # Durchläufe, die nach Gesamt-CRC-Fehler verworfen wurden
    block_crc_errors: int = 0  # verworfene Blöcke (0x5A falsch)


def make_hid_test_image(image_id: int = 0, size: int = 4096, version: bytes = b"\x01\x00\x04\x00\x00",
                        seed: int = 2) -> bytes:
    """Test-Image für den HID-Weg: ``MOCKHID``, Image-ID, 5 Versionsbytes,
    danach Pseudozufall.  Nach der Installation meldet 0x01 diese Version."""
    head = MOCK_HID_TAG + bytes([image_id & 0xFF]) + bytes(version[:5]).ljust(5, b"\0")
    if size < len(head):
        raise ValueError(f"Image muss mindestens {len(head)} Byte haben")
    return head + random.Random(seed).randbytes(size - len(head))


def _version_from_hid_images(images: dict[int, bytes]) -> bytes | None:
    for _id, img in sorted(images.items()):
        img = img.data if isinstance(img, HidSection) else img
        if img.startswith(MOCK_HID_TAG) and len(img) >= len(MOCK_HID_TAG) + 6:
            off = len(MOCK_HID_TAG) + 1
            return bytes(img[off:off + 5])
    return None


@dataclass
class MockHidConfig:
    """Anpassbare Werte des HID-Simulators (Markierung wie bei MockConfig).

    Die Namen ``bootloader_*``/``*_bl`` sind historisch; gemeint ist das zweite
    HID-Gerät 0x3120 (Kanal ``"sub"``), dessen Rolle offen ist (§9)."""
    vendor_id: int = 0x092B
    app_product_id: int = 0x3110            # [RE] HID-PID "30K"
    bootloader_product_id: int = 0x3120     # [RE] zweites HID-Gerät nach 01 50
    name_app: str = "Sena 30K (Mock HID)"
    name_bootloader: str = "Sena 30K second device (Mock HID)"
    report_id: int = HID_REPORT_ID
    input_report_id: int = 0x01             # [Annahme] Report-ID der Input-Reports (§9 offen)
    echo_opcode: bool = True                # [Annahme] in[1] = Opcode des Kommandos (§9 offen)
    output_report_len: int = HID_OUTPUT_REPORT_LEN
    input_report_len: int = HID_INPUT_REPORT_LEN
    strict_report_len: bool = False         # True: andere Write-Länge → OSError(EINVAL), sonst Warnung
    app_version: bytes = bytes([3, 5, 0, 0, 0])          # [Annahme] App-FW 3.5 (30K_v3.5-build0.img)
    bootloader_version: bytes = bytes([1, 0, 3, 0, 0])   # [Annahme] ≥ 1.0.2.1 → CRC-Pfad
    max_block_app: int = 1019               # [RE] 0x3FB Datenbytes je Report an H_app
    max_block_bl: int = 58                  # [RE] 0x3A Datenbytes je Report an H_sub
    error_status: int = 0x02                # [Annahme] Fehlerstatus (≠ 0, ≠ 1)
    unknown_opcode_status: int = 0x02       # [Annahme]
    crc_error_status: int = 0x02            # [Annahme] Antwort auf falsche 0x5A/0x5B-CRC
    #: None: Sub-Gerät prüft 0x5A/0x5B genau dann, wenn seine Version ≥ 1.0.2.1
    #: ist (spiegelt die Host-Entscheidung @0x722f36) [Annahme]; True/False erzwingt.
    sub_block_crc: bool | None = None
    #: Byte-Reihenfolge der CRC in 0x5A/0x5B: "le" (so sendet die EXE [RE]),
    #: "be" oder "both" – was das Gerät erwartet, ist offen (§9).
    crc_byte_order: str = "le"
    #: [Annahme] CRC-Modus: 0x07 nur nach erfolgreichem 0x5B (sonst Fehlerstatus)
    require_total_crc: bool = True
    #: [Annahme] falsche Gesamt-CRC verwirft die Sektion (Host sendet sie ohne
    #: neues 01 05 von vorn).  False: Daten bleiben, Neusendung hängt an.
    reset_on_total_crc_error: bool = True
    #: Opcode → Anzahl Busy-Antworten (Status 1) vor der eigentlichen Antwort
    busy_reads: dict[int, int] = field(default_factory=dict)
    #: [RE, abgeleitet] H_app bleibt nach 0x50 benutzbar (der Thread schickt
    #: 0x52/0x53/0x50 und die App-Sektionen an H_app, während 0x3120 existiert).
    #: False: 0x50 lässt 0x3110 verschwinden (reiner PID-Wechsel).
    bootloader_coexists: bool = True
    bootloader_delay_s: float = 1.0         # 0x50 → 0x3120 sichtbar [Annahme]; Host: 3 s + ≤100×1 s
    reset_delay_s: float = 0.2              # 0x08 → Gerät verschwindet [Annahme]
    app_reboot_s: float = 20.0              # Neustart nach 0x08 an H_app [Annahme]; Host wartet 65 s
    reset_sends_reply: bool = True          # [Annahme] 0x08 wird noch quittiert (Host erwartet Status)
    #: [Annahme] 0x53 ("Bridge aus") lässt ein noch sichtbares 0x3120 verschwinden
    bridge_off_removes_sub: bool = True
    no_reply_opcodes: frozenset[int] = frozenset()       # [Annahme] Opcodes ohne Antwort
    #: [Annahme] Start dieser App-Sektionen löscht die App-Firmware, bis sie fertig sind
    critical_image_ids: frozenset[int] = frozenset({0})
    #: (channel, image_id, data) -> Status (0 = ok); None = alles ok
    image_validator: Callable[[str, int, bytes], int] | None = None
    #: installierte App-Sektionen {id: data} → neue 5 Versionsbytes (None = unverändert)
    version_from_images: Callable[[dict[int, bytes]], bytes | None] | None = None
    #: dasselbe für das Sub-Gerät
    sub_version_from_images: Callable[[dict[int, bytes]], bytes | None] | None = None
    finish_accepts: frozenset[int] | None = None          # erlaubte 0x59-Parameter (None = alle)


@dataclass
class HidFault:
    """Störung im HID-Simulator.

    ``action``:

    * ``busy`` – ``count`` Busy-Antworten (None = endlos), danach die echte Antwort
    * ``status`` – Endstatus ``status``.  Ein Status ≠ 0 heißt: das Gerät hat
      das Kommando *abgelehnt* (keine Zustandsänderung; 0x5A verwirft den
      Block, 0x5B die Sektion, wie bei einer echten CRC-Abweichung)
    * ``no_reply`` – Kommando wird ausgeführt, Antwort fehlt (read → None)
    * ``short_reply`` – Antwort nur 2 Byte (Status bleibt 0xFF)
    * ``disconnect`` – Gerät weg; ``phase="before"``: Write scheitert mit
      ENODEV, ``"after"``: Kommando wird noch ausgeführt
    * ``write_error`` – OSError EIO beim Schreiben
    * ``corrupt_block`` – (0x06) ein Datenbyte kommt verfälscht an → die
      Block-CRC 0x5A stimmt nicht
    * ``corrupt_flash`` – (0x06) Block wird korrekt empfangen, aber verfälscht
      gespeichert → erst die Gesamt-CRC 0x5B stimmt nicht

    Filter: ``opcode``, ``channel`` ("app"/"sub"), ``image`` (Sektions-ID),
    ``block`` (0-basierter Index des Blocks in der Sektion; bei 0x06 und 0x5A
    ist das der Block, um den es geht – eine Wiederholung hat denselben
    Index), ``attempt`` (Durchlauf der Sektion, ab 1), ``when(ctx)``.
    ``after``: erst ab dem (after+1)-ten Treffer; ``times``: wie oft (None = immer).
    """
    action: str
    opcode: int | None = None
    channel: str | None = None
    image: int | None = None
    block: int | None = None
    attempt: int | None = None
    status: int | None = None
    count: int | None = None
    phase: str = "before"
    when: Callable[[dict], bool] | None = None
    after: int = 0
    times: int | None = 1
    seen: int = 0
    fired: int = 0

    ACTIONS = ("busy", "status", "no_reply", "short_reply", "disconnect", "write_error",
               "corrupt_block", "corrupt_flash")

    def __post_init__(self):
        if self.action not in self.ACTIONS:
            raise ValueError(f"unbekannte HID-Fault-Aktion {self.action!r}")
        if self.channel == "bl":
            self.channel = HID_SUB

    def matches(self, ctx: dict) -> bool:
        for attr in ("opcode", "channel", "image", "block", "attempt"):
            want = getattr(self, attr)
            if want is not None and ctx.get(attr) != want:
                return False
        return self.when is None or bool(self.when(ctx))


@dataclass
class HidRecord:
    index: int
    time: float
    channel: str | None
    op: str                  # write | read | event
    pid: int | None
    data: bytes | None
    result: str
    note: str = ""

    def __str__(self) -> str:
        ch = self.channel or "-"
        pid = f"{self.pid:04x}" if self.pid is not None else "----"
        head = f"#{self.index:04d} t={self.time:9.3f} {self.op:<5} {ch:<3} pid={pid}"
        if self.data is not None:
            head += f" {self.data[:8].hex()}{'…' if len(self.data) > 8 else ''} ({len(self.data)} B)"
        return f"{head} {self.result}" + (f" {self.note}" if self.note else "")


@dataclass(frozen=True)
class MockHidrawInfo:
    """Ersatz für :class:`sdm_linux.hidraw.HidrawInfo` (gleiche Felder) + ``open()``."""
    devnode: str
    sysfs_path: str
    bustype: int
    vendor_id: int
    product_id: int
    name: str
    phys: str
    uniq: str
    driver: str | None
    usb_interface: int | None
    usb_port_path: str | None
    _sim: Any = field(default=None, repr=False, compare=False)
    _channel: str = field(default=HID_APP, repr=False, compare=False)
    _generation: int = field(default=0, repr=False, compare=False)

    bus_name = property(lambda self: "USB")
    accessible = property(lambda self: True)

    def report_descriptor(self) -> bytes | None:
        return _MOCK_HID_REPORT_DESCRIPTOR

    def open(self) -> "MockHidHandle":
        return self._sim._open_channel(self._channel, self._generation, self.devnode)


# Vendor-Collection UsagePage 0xFF00 / Usage 0x01 [RE], Input 66 B + Output 1022 B
# hinter Report-ID 1.  Nur zur Darstellung; die Längen folgen den beobachteten
# Puffergrößen (67/1023 inkl. Report-ID).
_MOCK_HID_REPORT_DESCRIPTOR = bytes([
    0x06, 0x00, 0xFF,        # Usage Page (Vendor 0xFF00)
    0x09, 0x01,              # Usage (1)
    0xA1, 0x01,              # Collection (Application)
    0x85, 0x01,              #   Report ID (1)
    0x15, 0x00, 0x26, 0xFF, 0x00, 0x75, 0x08,   # Logical 0..255, Size 8
    0x95, 0x42, 0x09, 0x01, 0x81, 0x02,         #   Report Count 66, Input
    0x96, 0xFE, 0x03, 0x09, 0x01, 0x91, 0x02,   #   Report Count 1022, Output
    0xC0,                    # End Collection
])


class MockHidHandle:
    """Geöffneter simulierter hidraw-Knoten (Schnittstelle wie
    :class:`sdm_linux.hidraw.HidrawDevice`: ``write``, ``read``, ``close`` …)."""

    def __init__(self, sim: "MockHid30k", channel: str, generation: int, path: str):
        self._sim = sim
        self.channel = channel
        self.generation = generation
        self.path = path
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __repr__(self) -> str:
        return f"<MockHidHandle {self.path} {self.channel} gen={self.generation}{' closed' if self._closed else ''}>"

    def fileno(self) -> int:
        raise OSError(errno.EBADF, "Simulator hat keinen Dateideskriptor")

    def get_raw_info(self) -> tuple[int, int, int]:
        self._sim._check_handle(self)
        return 0x03, self._sim.config.vendor_id, self._sim._channel_pid(self.channel)

    def get_raw_name(self) -> str:
        self._sim._check_handle(self)
        cfg = self._sim.config
        return cfg.name_app if self.channel == HID_APP else cfg.name_bootloader

    def get_raw_phys(self) -> str:
        return "usb-mock-1/input0"

    def get_raw_uniq(self) -> str:
        return ""

    def get_report_descriptor(self) -> bytes:
        self._sim._check_handle(self)
        return _MOCK_HID_REPORT_DESCRIPTOR

    def write(self, data: bytes) -> int:
        """Output-Report senden (``data[0]`` = Report-ID)."""
        return self._sim._write(self, bytes(data))

    def read(self, size: int = 64, timeout: float | None = None) -> bytes | None:
        """Input-Report lesen; bei Zeitüberschreitung ``None`` (wie hidraw)."""
        return self._sim._read(self, size, timeout)


class MockHid30k:
    """Simulierter Sena 30K auf dem HID-Weg (App 0x3110 + zweites Gerät 0x3120).

    Ersatz für ``hidraw.find_hidraw`` ist :meth:`find_hidraw`; geöffnet wird
    über ``info.open()`` oder :meth:`open` (PID).  :meth:`open` passt direkt
    als ``opener`` für ``sdm_linux.hid30k.run_update`` (fehlt das Gerät:
    ``OSError(ENOENT)``, der Host versucht es dann erneut).

    Wichtige Attribute: ``app_present``/``sub_present``, ``update_mode``,
    ``app_version``, ``sub_version``, ``completed`` (abgeschlossene, noch
    nicht installierte Sektionen je Kanal, :class:`HidSection`),
    ``installed`` (nach dem Reset installierte Sektionen je Kanal),
    ``installed_app_images``/``installed_sub_images`` (nur Daten),
    ``app_firmware_valid``, ``language_codes``, ``commands`` (alle
    empfangenen Kommandos), ``handles`` (alle geöffneten Handles), ``log``.
    """

    def __init__(self, config: MockHidConfig | None = None, *, clock=None, **overrides):
        cfg = config or MockHidConfig()
        if overrides:
            cfg = dataclasses.replace(cfg, **overrides)
        if cfg.crc_byte_order not in ("le", "be", "both"):
            raise ValueError(f"crc_byte_order {cfg.crc_byte_order!r} (erlaubt: le, be, both)")
        self.config = cfg
        self.clock = clock or RealClock()
        self._lock = threading.RLock()
        self.log: list[HidRecord] = []
        self.warnings: list[str] = []
        self.faults: list[HidFault] = []
        self.commands: list[tuple[str, int, bytes]] = []   # (Kanal, Opcode, Report)
        self.handles: list[MockHidHandle] = []
        self.connected = True
        self.app_present = True
        self.bl_present = False
        self.gen = {HID_APP: 1, HID_SUB: 0}
        self.update_mode = False
        self.app_version = bytes(cfg.app_version)
        self.bl_version = bytes(cfg.bootloader_version)
        self.app_firmware_valid = True
        self.installed: dict[str, dict[int, HidSection]] = {HID_APP: {}, HID_SUB: {}}
        self.completed: dict[str, dict[int, HidSection]] = {HID_APP: {}, HID_SUB: {}}
        self.finish_params: list[int] = []
        self.reboots = 0
        self.sub_resets = 0
        self._erased: set[int] = set()
        self._session: dict[str, dict | None] = {HID_APP: None, HID_SUB: None}
        self._queues: dict[str, collections.deque] = {HID_APP: collections.deque(), HID_SUB: collections.deque()}
        self._events: list[tuple[float, int, Callable[[], None], str]] = []
        self._event_seq = 0
        self._sched_base: float | None = None   # Fälligkeitszeit des gerade laufenden Ereignisses

    # -- Namen für das zweite Gerät ("sub"; alte Namen "bl"/"bootloader") ----

    @property
    def sub_present(self) -> bool:
        return self.bl_present

    @property
    def sub_version(self) -> bytes:
        return self.bl_version

    @property
    def installed_app_images(self) -> dict[int, bytes]:
        return {k: s.data for k, s in self.installed[HID_APP].items()}

    @property
    def installed_sub_images(self) -> dict[int, bytes]:
        return {k: s.data for k, s in self.installed[HID_SUB].items()}

    installed_bl_images = installed_sub_images

    @property
    def language_codes(self) -> list[int]:
        """Parameter aller empfangenen ``01 59``-Kommandos."""
        return self.finish_params

    def sub_crc_active(self) -> bool:
        """Prüft das Sub-Gerät gerade 0x5A/0x5B (Blöcke erst nach 0x5A übernommen)?"""
        cfg = self.config
        if cfg.sub_block_crc is not None:
            return cfg.sub_block_crc
        return hid_version_cmp(self.bl_version, HID_CRC_MIN_VERSION) >= 0

    def opcodes(self, channel: str | None = None) -> list[int]:
        """Opcodes aller empfangenen Kommandos (optional nur eines Kanals)."""
        if channel == "bl":
            channel = HID_SUB
        return [op for ch, op, _r in self.commands if channel is None or ch == channel]

    # -- Darstellung ---------------------------------------------------------

    def __repr__(self) -> str:
        return (f"<MockHid30k app={'on' if self.app_present else 'off'} sub={'on' if self.bl_present else 'off'} "
                f"update_mode={self.update_mode} version={self.app_version.hex()}>")

    def log_text(self, last: int | None = None) -> str:
        recs = self.log if last is None else self.log[-last:]
        return "\n".join(str(r) for r in recs)

    def warn(self, text: str) -> None:
        self.warnings.append(text)

    def _rec(self, channel, op, data, result, note="") -> HidRecord:
        rec = HidRecord(len(self.log), self.clock.time(), channel, op,
                        None if channel is None else self._channel_pid(channel), data, result, note)
        self.log.append(rec)
        return rec

    # -- Fehlerinjektion -----------------------------------------------------

    def inject(self, fault: HidFault) -> HidFault:
        self.faults.append(fault)
        return fault

    def busy_on(self, opcode: int | None = None, *, count: int | None = None, **filters) -> HidFault:
        """Busy-Schleife: ``count`` Antworten mit Status 1 (None = endlos)."""
        return self.inject(HidFault("busy", opcode=opcode, count=count, **filters))

    def fail_status(self, opcode: int | None = None, status: int = 0x02, **filters) -> HidFault:
        """Falscher Endstatus (= Kommando abgelehnt) für das passende Kommando."""
        return self.inject(HidFault("status", opcode=opcode, status=status, **filters))

    def drop_reply(self, opcode: int | None = None, **filters) -> HidFault:
        return self.inject(HidFault("no_reply", opcode=opcode, **filters))

    def short_reply(self, opcode: int | None = None, **filters) -> HidFault:
        return self.inject(HidFault("short_reply", opcode=opcode, **filters))

    def disconnect_on(self, opcode: int | None = None, *, phase: str = "before", **filters) -> HidFault:
        return self.inject(HidFault("disconnect", opcode=opcode, phase=phase, **filters))

    def write_error_on(self, opcode: int | None = None, **filters) -> HidFault:
        return self.inject(HidFault("write_error", opcode=opcode, **filters))

    def corrupt_block(self, block: int | None = None, **filters) -> HidFault:
        """Block kommt verfälscht an → 0x5A meldet CRC-Fehler, Host wiederholt."""
        filters.setdefault("channel", HID_SUB)
        return self.inject(HidFault("corrupt_block", opcode=HidOp.BLOCK, block=block, **filters))

    def corrupt_flash(self, block: int | None = None, **filters) -> HidFault:
        """Block wird verfälscht gespeichert → erst 0x5B meldet den Fehler."""
        filters.setdefault("channel", HID_SUB)
        return self.inject(HidFault("corrupt_flash", opcode=HidOp.BLOCK, block=block, **filters))

    def _take(self, actions: tuple[str, ...], ctx: dict, phase: str | None = None) -> HidFault | None:
        for f in self.faults:
            if f.action not in actions or (f.times is not None and f.fired >= f.times):
                continue
            if phase is not None and f.action in ("disconnect", "write_error") and f.phase != phase:
                continue
            if not f.matches(ctx):
                continue
            f.seen += 1
            if f.seen <= f.after:
                continue
            f.fired += 1
            return f
        return None

    # -- Zeitplan ------------------------------------------------------------

    def _schedule(self, delay_s: float, fn: Callable[[], None], what: str) -> None:
        # Folgeereignisse zählen ab der Fälligkeit des auslösenden Ereignisses,
        # nicht ab dem (späteren) Zeitpunkt, an dem _tick es nachholt.
        base = self._sched_base if self._sched_base is not None else self.clock.time()
        self._event_seq += 1
        self._events.append((base + max(0.0, delay_s), self._event_seq, fn, what))
        self._events.sort(key=lambda e: (e[0], e[1]))

    def _tick(self) -> None:
        now = self.clock.time()
        while self._events and self._events[0][0] <= now:
            due, _s, fn, what = self._events.pop(0)
            self._sched_base = due
            try:
                fn()
            finally:
                self._sched_base = None
            rec = self._rec(None, "event", None, "ok", what)
            rec.time = due

    # -- Sichtbarkeit / Öffnen -----------------------------------------------

    def _channel_pid(self, channel: str) -> int:
        return self.config.app_product_id if channel == HID_APP else self.config.bootloader_product_id

    def _present(self, channel: str) -> bool:
        return self.connected and (self.app_present if channel == HID_APP else self.bl_present)

    def find_hidraw(self, vid: int | None = None, pid: int | None = None) -> list[MockHidrawInfo]:
        """Ersatz für :func:`sdm_linux.hidraw.find_hidraw`."""
        with self._lock:
            self._tick()
            out = []
            for n, ch in enumerate((HID_APP, HID_SUB)):
                if not self._present(ch):
                    continue
                v, p = self.config.vendor_id, self._channel_pid(ch)
                if (vid is not None and v != vid) or (pid is not None and p != pid):
                    continue
                name = self.config.name_app if ch == HID_APP else self.config.name_bootloader
                node = f"mockhidraw{n}"
                out.append(MockHidrawInfo(f"/dev/{node}", f"/sys/devices/mock/{node}", 0x03, v, p, name,
                                          "usb-mock-1/input0", "", "hid-generic", 0, "1-2",
                                          _sim=self, _channel=ch, _generation=self.gen[ch]))
            return out

    def present_pids(self) -> list[int]:
        return [i.product_id for i in self.find_hidraw()]

    def open(self, pid: int) -> MockHidHandle:
        """HID-Gerät mit dieser PID öffnen; fehlt es: ``OSError(ENOENT)``."""
        found = self.find_hidraw(pid=pid)
        if not found:
            raise OSError(errno.ENOENT, f"kein HID-Gerät mit PID 0x{pid:04x}")
        return found[0].open()

    def _open_channel(self, channel: str, generation: int, path: str) -> MockHidHandle:
        with self._lock:
            self._tick()
            if not self._present(channel) or self.gen[channel] != generation:
                raise OSError(errno.ENOENT, f"{path}: Gerät nicht (mehr) vorhanden")
            self._rec(channel, "event", None, "ok", f"geöffnet {path}")
            h = MockHidHandle(self, channel, generation, path)
            self.handles.append(h)
            return h

    def open_handles(self) -> list[MockHidHandle]:
        return [h for h in self.handles if not h.closed]

    def _check_handle(self, h: MockHidHandle) -> None:
        if h.closed:
            raise ValueError(f"{h.path} ist geschlossen")
        self._tick()
        if not self._present(h.channel) or self.gen[h.channel] != h.generation:
            raise OSError(errno.ENODEV, f"{h.path}: Gerät getrennt")

    # -- Physische Ereignisse --------------------------------------------------

    def _vanish(self, channel: str) -> None:
        if channel == HID_APP:
            self.app_present = False
        else:
            self.bl_present = False
        self.gen[channel] += 1
        self._queues[channel].clear()

    def _appear(self, channel: str) -> None:
        if channel == HID_APP:
            self.app_present = True
        else:
            self.bl_present = True
        self.gen[channel] += 1
        self._queues[channel].clear()

    def unplug(self) -> None:
        with self._lock:
            self.connected = False
            for ch in (HID_APP, HID_SUB):
                if self._present_raw(ch):
                    self._vanish(ch)
            self.app_present = self.bl_present = False
            self._events.clear()
            self._session = {HID_APP: None, HID_SUB: None}
            self._rec(None, "event", None, "ok", "abgezogen")

    def _present_raw(self, channel: str) -> bool:
        return self.app_present if channel == HID_APP else self.bl_present

    def replug(self) -> "MockHid30k":
        """Wieder anstecken.  App-Firmware gültig → 0x3110, sonst nur das
        zweite Gerät 0x3120 (Wiederherstellungsmodus) [Annahme]."""
        with self._lock:
            self.connected = True
            self.update_mode = False
            self._appear(HID_APP if self.app_firmware_valid else HID_SUB)
            self._rec(None, "event", None, "ok",
                      "angesteckt → " + ("App" if self.app_firmware_valid else "nur 0x3120 (App-FW ungültig)"))
            return self

    # -- Schreiben / Lesen -----------------------------------------------------

    def _write(self, h: MockHidHandle, data: bytes) -> int:
        cfg = self.config
        with self._lock:
            if not data:
                raise ValueError("Report darf nicht leer sein (erstes Byte = Report-ID)")
            try:
                self._check_handle(h)
            except OSError:
                self._rec(h.channel, "write", data, "ENODEV")
                raise
            ch = h.channel
            op = data[1] if len(data) > 1 else None
            sess = self._session[ch]
            ctx = {"channel": ch, "opcode": op,
                   "image": data[2] if op == HidOp.START_IMAGE and len(data) > 2 else (sess or {}).get("id"),
                   "block": sess["blocks"] if (sess and op in (HidOp.BLOCK, HidOp.BLOCK_CRC)) else None,
                   "attempt": sess["restarts"] + 1 if sess else None,
                   "report": data}
            f = self._take(("write_error", "disconnect"), ctx, "before")
            if f is not None:
                if f.action == "disconnect":
                    self.unplug()
                    self._rec(ch, "write", data, "ENODEV", "FAULT: getrennt vor dem Kommando")
                    raise OSError(errno.ENODEV, f"{h.path}: Gerät getrennt")
                self._rec(ch, "write", data, "EIO", "FAULT: Schreibfehler")
                raise OSError(errno.EIO, f"{h.path}: Ein-/Ausgabefehler (injiziert)")
            if data[0] != cfg.report_id:
                self._rec(ch, "write", data, "EPIPE", f"Report-ID 0x{data[0]:02x} unbekannt")
                raise OSError(errno.EPIPE, f"{h.path}: Report-ID 0x{data[0]:02x} wird nicht unterstützt")
            if len(data) != cfg.output_report_len:
                if cfg.strict_report_len:
                    self._rec(ch, "write", data, "EINVAL", "falsche Reportlänge")
                    raise OSError(errno.EINVAL, f"{h.path}: Report muss {cfg.output_report_len} Byte haben")
                self.warn(f"Output-Report mit {len(data)} statt {cfg.output_report_len} Byte")
            note = self._process(ch, data, ctx)
            self._rec(ch, "write", data, "ok", note)
            f = self._take(("disconnect",), ctx, "after")
            if f is not None:
                self.unplug()
                self._rec(ch, "event", None, "ok", "FAULT: getrennt nach dem Kommando")
            return len(data)

    def _read(self, h: MockHidHandle, size: int, timeout: float | None) -> bytes | None:
        with self._lock:
            try:
                self._check_handle(h)
            except OSError:
                self._rec(h.channel, "read", None, "ENODEV")
                raise
            q = self._queues[h.channel]
            if not q:
                if timeout is None:
                    self._rec(h.channel, "read", None, "blocked", "blockierendes read ohne Daten")
                    raise TimeoutError("blockierendes read(): der Simulator hat keine Daten (Host würde hängen)")
                if isinstance(self.clock, VirtualClock):
                    self.clock.sleep(timeout)
                self._rec(h.channel, "read", None, "timeout")
                return None
            entry = q[0]
            report, remaining = entry
            if remaining is None:
                pass                      # endlos wiederholen (Busy-Schleife)
            elif remaining <= 1:
                q.popleft()
            else:
                entry[1] = remaining - 1
            out = report[:size]
            st = out[HID_STATUS_OFFSET] if len(out) > HID_STATUS_OFFSET else None
            self._rec(h.channel, "read", out, "ok", f"status={'-' if st is None else st}")
            return out

    def _reply(self, channel: str, op: int | None, status: int, data: bytes = b"", *, busy: int | None = 0,
               short: bool = False) -> None:
        cfg = self.config
        q = self._queues[channel]

        def report(st: int, payload: bytes) -> bytes:
            r = bytearray(cfg.input_report_len)
            r[0] = cfg.input_report_id
            if cfg.echo_opcode and op is not None:
                r[1] = op & 0xFF
            r[HID_STATUS_OFFSET] = st & 0xFF
            payload = payload[:cfg.input_report_len - HID_DATA_OFFSET]
            r[HID_DATA_OFFSET:HID_DATA_OFFSET + len(payload)] = payload
            return bytes(r)

        if busy is None:
            q.append([report(HID_STATUS_BUSY, b""), None])
            return
        if busy > 0:
            q.append([report(HID_STATUS_BUSY, b""), busy])
        final = report(status, data)
        q.append([final[:2] if short else final, 1])

    # -- Sektionen -------------------------------------------------------------

    @staticmethod
    def _new_session(ident: int) -> dict:
        return {"id": ident, "data": bytearray(), "blocks": 0, "pending": None,
                "crc_seen": False, "verified_crc": None, "restarts": 0, "block_crc_errors": 0}

    @staticmethod
    def _commit_block(sess: dict, block: bytes, flash_bad: bool) -> None:
        stored = bytearray(block)
        if flash_bad and stored:
            stored[0] ^= 0x01                 # Schreibfehler im Flash (injiziert)
        sess["data"] += stored
        sess["blocks"] += 1

    def _commit_pending(self, sess: dict, why: str) -> None:
        if sess["pending"] is not None:
            block, flash_bad = sess["pending"]
            sess["pending"] = None
            self.warn(f"Sektion {sess['id']}: Block {sess['blocks']} ohne 0x5A übernommen ({why})")
            self._commit_block(sess, block, flash_bad)

    def _crc_param(self, rep: bytes) -> tuple[int, int] | None:
        """(LE-Wert, BE-Wert) aus ``01 5A/5B 00 02 b0 b1``; None bei falscher Länge."""
        if len(rep) < HID_BLOCK_HEADER + 2 or ((rep[2] << 8) | rep[3]) != 2:
            return None
        b0, b1 = rep[HID_BLOCK_HEADER], rep[HID_BLOCK_HEADER + 1]
        return b0 | (b1 << 8), (b0 << 8) | b1

    def _crc_ok(self, param: tuple[int, int], want: int) -> bool:
        le, be = param
        order = self.config.crc_byte_order
        return (order in ("le", "both") and le == want) or (order in ("be", "both") and be == want)

    # -- Kommandoverarbeitung ------------------------------------------------

    def _process(self, ch: str, rep: bytes, ctx: dict) -> str:
        """Ein Kommando auswerten.  Zustandsänderungen laufen über ``on_ok``
        (nur bei Endstatus 0) bzw. ``on_fail`` (bei Endstatus ≠ 0), damit ein
        injizierter Fehlerstatus wie eine echte Ablehnung wirkt."""
        cfg = self.config
        op = rep[1] if len(rep) > 1 else None
        p2 = rep[2] if len(rep) > 2 else 0
        p3 = rep[3] if len(rep) > 3 else 0
        self.commands.append((ch, -1 if op is None else op, rep))
        status, data, note = HID_STATUS_OK, b"", ""
        on_ok: Callable[[], None] | None = None
        on_fail: Callable[[], None] | None = None
        reply = op is not None and op not in cfg.no_reply_opcodes
        try:
            name = HidOp(op).name if op is not None else "-"
        except ValueError:
            name = f"0x{op:02x}"
        sess = self._session[ch]

        if op is None:
            status, note = cfg.unknown_opcode_status, "Report ohne Opcode"
        elif op in HID_APP_ONLY_OPS and ch != HID_APP:
            status, note = cfg.unknown_opcode_status, f"{name} am Gerät 0x3120 nicht erwartet"
            self.warn(note)
        elif op in HID_SUB_ONLY_OPS and ch != HID_SUB:
            status, note = cfg.unknown_opcode_status, f"{name} an der App nicht erwartet"
            self.warn(note)

        elif op == HidOp.VERSION:
            data = self.app_version if ch == HID_APP else self.bl_version
            note = f"Version {'.'.join(str(b) for b in data)}"

        elif op == HidOp.START_IMAGE:
            def on_ok(ident=p2):
                if self._session[ch] is not None:
                    self.warn(f"{ch}: Sektion {self._session[ch]['id']} nicht abgeschlossen, "
                              f"neue Sektion {ident} begonnen")
                self._session[ch] = self._new_session(ident)
                if ch == HID_APP and ident in cfg.critical_image_ids:
                    self.app_firmware_valid = False
                    self._erased.add(ident)
            note = f"Sektion {p2} beginnen" + (" (App-Firmware wird gelöscht)"
                                              if ch == HID_APP and p2 in cfg.critical_image_ids else "")

        elif op == HidOp.BLOCK:
            ln = (p2 << 8) | p3
            limit = cfg.max_block_app if ch == HID_APP else cfg.max_block_bl
            if sess is None:
                status, note = cfg.error_status, "Block ohne 0x05"
            elif ln == 0 or ln > limit or HID_BLOCK_HEADER + ln > len(rep):
                status, note = cfg.error_status, f"Blocklänge {ln} ungültig (max {limit})"
            else:
                block = bytearray(rep[HID_BLOCK_HEADER:HID_BLOCK_HEADER + ln])
                fc = self._take(("corrupt_block", "corrupt_flash"), ctx)
                if fc is not None and fc.action == "corrupt_block":
                    block[len(block) // 2] ^= 0xFF
                flash_bad = fc is not None and fc.action == "corrupt_flash"
                pending_mode = ch == HID_SUB and self.sub_crc_active()

                def on_ok(block=bytes(block), flash_bad=flash_bad, pending_mode=pending_mode):
                    if pending_mode:
                        self._commit_pending(sess, "nächster Block kam")
                        sess["pending"] = (block, flash_bad)
                    else:
                        self._commit_block(sess, block, flash_bad)
                note = (f"Block {sess['blocks']} ({ln} B"
                        + (", wartet auf 0x5A" if pending_mode else f", gesamt {len(sess['data']) + ln} B")
                        + ")" + (f" <FAULT {fc.action}>" if fc else ""))

        elif op == HidOp.BLOCK_CRC:
            param = self._crc_param(rep)
            if sess is None:
                status, note = cfg.error_status, "0x5A ohne Sektion"
            elif param is None:
                status, note = cfg.error_status, "0x5A: Länge ≠ 2"
            elif sess["pending"] is None:
                status, note = cfg.error_status, "0x5A ohne offenen Block"
                if not self.sub_crc_active():
                    self.warn("0x5A, obwohl das Gerät (Version < 1.0.2.1) keine Block-CRC prüft")
            else:
                sess["crc_seen"] = True
                want = crc16_xmodem(sess["pending"][0])
                if self._crc_ok(param, want):
                    note = f"Block {sess['blocks']}: CRC 0x{want:04x} ok"
                else:
                    status = cfg.crc_error_status
                    note = f"Block {sess['blocks']}: CRC 0x{param[0]:04x} (LE) ≠ 0x{want:04x}"

                def on_ok():
                    block, flash_bad = sess["pending"]
                    sess["pending"] = None
                    self._commit_block(sess, block, flash_bad)

                def on_fail():
                    sess["pending"] = None          # Host sendet denselben Block erneut
                    sess["block_crc_errors"] += 1

        elif op == HidOp.TOTAL_CRC:
            param = self._crc_param(rep)
            if sess is None:
                status, note = cfg.error_status, "0x5B ohne Sektion"
            elif param is None:
                status, note = cfg.error_status, "0x5B: Länge ≠ 2"
            else:
                self._commit_pending(sess, "0x5B kam")
                sess["crc_seen"] = True
                want = crc16_xmodem(bytes(sess["data"]))
                if self._crc_ok(param, want):
                    note = f"Sektion {sess['id']}: Gesamt-CRC 0x{want:04x} ok ({len(sess['data'])} B)"
                else:
                    status = cfg.crc_error_status
                    note = f"Sektion {sess['id']}: Gesamt-CRC 0x{param[0]:04x} (LE) ≠ 0x{want:04x}"

                def on_ok(want=want):
                    sess["verified_crc"] = want

                def on_fail():
                    sess["verified_crc"] = None
                    if cfg.reset_on_total_crc_error:   # Sektion beginnt neu (ohne 01 05)
                        sess["data"] = bytearray()
                        sess["blocks"] = 0
                        sess["restarts"] += 1

        elif op == HidOp.END_IMAGE:
            if sess is None:
                status, note = cfg.error_status, "0x07 ohne Sektion"
            else:
                self._commit_pending(sess, "0x07 kam")
                img = bytes(sess["data"])
                st = cfg.image_validator(ch, sess["id"], img) if cfg.image_validator else HID_STATUS_OK
                if st != HID_STATUS_OK:
                    status, note = st, f"Sektion {sess['id']} abgelehnt (Status {st})"
                elif (ch == HID_SUB and sess["crc_seen"] and cfg.require_total_crc
                      and sess["verified_crc"] is None):
                    status, note = cfg.error_status, f"Sektion {sess['id']}: 0x07 ohne gültige Gesamt-CRC"
                else:
                    note = f"Sektion {sess['id']} fertig ({len(img)} B)"

                def on_ok(img=img):
                    self.completed[ch][sess["id"]] = HidSection(
                        ch, sess["id"], img, crc16_xmodem(img), sess["verified_crc"], sess["blocks"],
                        sess["restarts"], sess["block_crc_errors"])
                    if ch == HID_APP:
                        self._erased.discard(sess["id"])
                        self.app_firmware_valid = not self._erased
                    self._session[ch] = None

                def on_fail():
                    self._session[ch] = None

        elif op == HidOp.RESET:
            reply = reply and cfg.reset_sends_reply
            if sess is not None:
                self.warn(f"{ch}: Reset mit offener Sektion {sess['id']}")

            def on_ok():
                self._schedule_reset(ch)
            note = f"Commit + Reset in {cfg.reset_delay_s} s"

        elif op == HidOp.ENTER_UPDATE:
            def on_ok():
                self.update_mode = True
                if not cfg.bootloader_coexists:
                    self._schedule(cfg.reset_delay_s, lambda: self._vanish(HID_APP), "App verschwindet (PID-Wechsel)")
                if not self.bl_present:
                    self._schedule(cfg.bootloader_delay_s, lambda: self._appear(HID_SUB), "0x3120 erscheint")
            note = "Bridge an"

        elif op == HidOp.APP_END:
            note = "APP_END 0x52 (ohne simulierte Wirkung)"

        elif op == HidOp.APP_RESUME:
            def on_ok():
                self.update_mode = False
                if cfg.bridge_off_removes_sub and self.bl_present:
                    self._schedule(cfg.reset_delay_s, lambda: self._vanish(HID_SUB), "0x3120 verschwindet (0x53)")
            note = "Bridge aus"

        elif op == HidOp.LANGUAGE:
            self.finish_params.append(p2)
            if cfg.finish_accepts is not None and p2 not in cfg.finish_accepts:
                status, note = cfg.error_status, f"Sprache {p2} abgelehnt"
            else:
                note = f"Sprache {p2}"

        else:
            status, note = cfg.unknown_opcode_status, f"unbekannter Opcode 0x{op:02x}"
            self.warn(note)

        busy: int | None = cfg.busy_reads.get(op, 0) if op is not None else 0
        short = drop = False
        if reply:
            f = self._take(("busy", "status", "no_reply", "short_reply"), ctx)
            if f is not None:
                note += f" <FAULT {f.action}>"
                if f.action == "busy":
                    busy = f.count
                elif f.action == "status":
                    status = HID_STATUS_OK if f.status is None else f.status
                elif f.action == "no_reply":
                    drop = True
                elif f.action == "short_reply":
                    short = True
        if status == HID_STATUS_OK:
            if on_ok is not None:
                on_ok()
        elif on_fail is not None:
            on_fail()
        if not reply:
            return f"{name}: {note} (keine Antwort)"
        if drop:
            return f"{name}: {note}"
        self._reply(ch, op, status, data, busy=busy, short=short)
        return f"{name}: {note} → status {status}"

    def _schedule_reset(self, ch: str) -> None:
        cfg = self.config
        if ch == HID_SUB:
            def sub_reset():
                self._vanish(HID_SUB)
                self.sub_resets += 1
                if self.completed[HID_SUB]:
                    self.installed[HID_SUB].update(self.completed[HID_SUB])
                    v = (cfg.sub_version_from_images or _version_from_hid_images)(
                        {k: s.data for k, s in self.completed[HID_SUB].items()})
                    if v is not None:
                        self.bl_version = bytes(v)
                    self.completed[HID_SUB] = {}
                self._session[HID_SUB] = None
                if not cfg.bootloader_coexists and not self.app_present:
                    self._schedule(cfg.bootloader_delay_s, lambda: self._appear(HID_APP), "App kehrt zurück")
            self._schedule(cfg.reset_delay_s, sub_reset, "Reset 0x3120")
            return

        def app_down():
            if self.app_present:
                self._vanish(HID_APP)
            if self.bl_present:
                self._vanish(HID_SUB)
            self._session = {HID_APP: None, HID_SUB: None}
            self.update_mode = False
            self._schedule(cfg.app_reboot_s, app_up, "App-Neustart abgeschlossen")

        def app_up():
            self.reboots += 1
            if self.completed[HID_APP]:
                self.installed[HID_APP].update(self.completed[HID_APP])
                v = (cfg.version_from_images or _version_from_hid_images)(self.installed_app_images)
                if v is not None:
                    self.app_version = bytes(v)
                self.completed[HID_APP] = {}
            if self.app_firmware_valid:
                self._appear(HID_APP)
            else:
                self._appear(HID_SUB)   # Wiederherstellungsmodus [Annahme]

        self._schedule(cfg.reset_delay_s, app_down, "App-Reset")
