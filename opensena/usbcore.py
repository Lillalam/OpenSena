"""Schlanke ctypes-Bindung an die systemweite libusb-1.0.

Nur Python-Standardbibliothek + ``libusb-1.0.so.0`` (Arch/CachyOS: Paket
``libusb``).  Die Bindung deckt genau das ab, was opensena braucht:

* :class:`Context` – libusb-Kontext (Kontextmanager), Geräteliste, Suche,
  Warten auf (Re-)Enumeration (z. B. nach einem DFU-Reset).
* :class:`Device` – ein enumeriertes Gerät (ohne es zu öffnen): Bus/Adresse,
  Port-Pfad, Geschwindigkeit, Geräte-/Konfigurationsdeskriptoren,
  zwischengespeicherte Strings, gebundene Kernel-Treiber (über sysfs).
* :class:`DeviceHandle` – ein geöffnetes Gerät (Kontextmanager):
  String-Deskriptoren, Kernel-Treiber lösen/wieder anbinden, Interfaces
  claimen/freigeben, Alt-Setting, ``control_transfer``, ``bulk_transfer``,
  ``interrupt_transfer``, Reset.
* Fehler werden als :class:`USBError` (bzw. Unterklassen wie
  :class:`USBTimeoutError`, :class:`USBAccessError`, …) mit dem
  libusb-Fehlernamen (``LIBUSB_ERROR_TIMEOUT`` …) geworfen.

Timeouts der Transfers sind – wie bei libusb – Millisekunden (``0`` =
unbegrenzt).  Timeouts der Warte-Funktionen sind Sekunden (``float``).

Beispiel (rein lesend)::

    from opensena import usbcore
    with usbcore.Context() as ctx:
        for dev in ctx.devices():
            print(dev)
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import glob
import logging
import os
import threading
import time
import weakref
from ctypes import (
    POINTER,
    Structure,
    byref,
    c_char_p,
    c_int,
    c_ssize_t,
    c_ubyte,
    c_uint,
    c_uint8,
    c_uint16,
    c_uint32,
    c_void_p,
)
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator, Sequence

__all__ = [
    # Fehler
    "USBError", "USBIOError", "USBInvalidParamError", "USBAccessError",
    "USBNoDeviceError", "USBNotFoundError", "USBBusyError", "USBTimeoutError",
    "USBOverflowError", "USBPipeError", "USBInterruptedError", "USBNoMemError",
    "USBNotSupportedError", "USBOtherError", "LibUSBUnavailable",
    "DeviceWaitTimeout", "error_name",
    # Bibliothek
    "get_lib", "libusb_version", "has_capability",
    # Deskriptoren
    "DeviceDescriptor", "ConfigDescriptor", "InterfaceDescriptor",
    "EndpointDescriptor", "class_name", "bcd_to_str",
    # Objekte
    "Context", "Device", "DeviceHandle",
    # Hilfsfunktionen
    "wait_for_device", "wait_for_device_gone", "list_devices",
]

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Konstanten
# ---------------------------------------------------------------------------

LIBUSB_SUCCESS = 0
LIBUSB_ERROR_IO = -1
LIBUSB_ERROR_INVALID_PARAM = -2
LIBUSB_ERROR_ACCESS = -3
LIBUSB_ERROR_NO_DEVICE = -4
LIBUSB_ERROR_NOT_FOUND = -5
LIBUSB_ERROR_BUSY = -6
LIBUSB_ERROR_TIMEOUT = -7
LIBUSB_ERROR_OVERFLOW = -8
LIBUSB_ERROR_PIPE = -9
LIBUSB_ERROR_INTERRUPTED = -10
LIBUSB_ERROR_NO_MEM = -11
LIBUSB_ERROR_NOT_SUPPORTED = -12
LIBUSB_ERROR_OTHER = -99

ERROR_NAMES: dict[int, str] = {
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
    LIBUSB_ERROR_INTERRUPTED: "LIBUSB_ERROR_INTERRUPTED",
    LIBUSB_ERROR_NO_MEM: "LIBUSB_ERROR_NO_MEM",
    LIBUSB_ERROR_NOT_SUPPORTED: "LIBUSB_ERROR_NOT_SUPPORTED",
    LIBUSB_ERROR_OTHER: "LIBUSB_ERROR_OTHER",
}

ERROR_DESCRIPTIONS: dict[int, str] = {
    LIBUSB_ERROR_IO: "Ein-/Ausgabefehler",
    LIBUSB_ERROR_INVALID_PARAM: "ungültiger Parameter",
    LIBUSB_ERROR_ACCESS: "Zugriff verweigert – udev-Regel installiert? Siehe README",
    LIBUSB_ERROR_NO_DEVICE: "Gerät nicht (mehr) vorhanden",
    LIBUSB_ERROR_NOT_FOUND: "nicht gefunden",
    LIBUSB_ERROR_BUSY: "Ressource belegt (Interface von anderem Treiber/Prozess beansprucht?)",
    LIBUSB_ERROR_TIMEOUT: "Zeitüberschreitung",
    LIBUSB_ERROR_OVERFLOW: "Überlauf (Gerät lieferte mehr Daten als erwartet)",
    LIBUSB_ERROR_PIPE: "Pipe-Fehler (Endpoint gestallt / Anfrage nicht unterstützt)",
    LIBUSB_ERROR_INTERRUPTED: "Systemaufruf unterbrochen",
    LIBUSB_ERROR_NO_MEM: "kein Speicher",
    LIBUSB_ERROR_NOT_SUPPORTED: "auf dieser Plattform nicht unterstützt",
    LIBUSB_ERROR_OTHER: "sonstiger Fehler",
}

# Richtung / Request-Typen (bmRequestType)
ENDPOINT_IN = 0x80
ENDPOINT_OUT = 0x00
ENDPOINT_DIR_MASK = 0x80
ENDPOINT_ADDRESS_MASK = 0x0F

REQUEST_TYPE_STANDARD = 0x00 << 5
REQUEST_TYPE_CLASS = 0x01 << 5
REQUEST_TYPE_VENDOR = 0x02 << 5
REQUEST_TYPE_RESERVED = 0x03 << 5

RECIPIENT_DEVICE = 0x00
RECIPIENT_INTERFACE = 0x01
RECIPIENT_ENDPOINT = 0x02
RECIPIENT_OTHER = 0x03

# Standard-Requests (bRequest)
REQUEST_GET_STATUS = 0x00
REQUEST_CLEAR_FEATURE = 0x01
REQUEST_SET_FEATURE = 0x03
REQUEST_SET_ADDRESS = 0x05
REQUEST_GET_DESCRIPTOR = 0x06
REQUEST_SET_DESCRIPTOR = 0x07
REQUEST_GET_CONFIGURATION = 0x08
REQUEST_SET_CONFIGURATION = 0x09
REQUEST_GET_INTERFACE = 0x0A
REQUEST_SET_INTERFACE = 0x0B
REQUEST_SYNCH_FRAME = 0x0C

# Deskriptor-Typen
DT_DEVICE = 0x01
DT_CONFIG = 0x02
DT_STRING = 0x03
DT_INTERFACE = 0x04
DT_ENDPOINT = 0x05
DT_BOS = 0x0F
DT_HID = 0x21
DT_DFU_FUNCTIONAL = 0x21  # klassenspezifisch, gleicher Wert wie HID
DT_REPORT = 0x22

# Transfer-Typen (bmAttributes & 0x03)
TRANSFER_TYPE_CONTROL = 0
TRANSFER_TYPE_ISOCHRONOUS = 1
TRANSFER_TYPE_BULK = 2
TRANSFER_TYPE_INTERRUPT = 3
TRANSFER_TYPE_NAMES = {0: "control", 1: "isochronous", 2: "bulk", 3: "interrupt"}

# Klassen-Codes
CLASS_PER_INTERFACE = 0x00
CLASS_AUDIO = 0x01
CLASS_COMM = 0x02
CLASS_HID = 0x03
CLASS_PHYSICAL = 0x05
CLASS_IMAGE = 0x06
CLASS_PRINTER = 0x07
CLASS_MASS_STORAGE = 0x08
CLASS_HUB = 0x09
CLASS_DATA = 0x0A
CLASS_SMART_CARD = 0x0B
CLASS_CONTENT_SECURITY = 0x0D
CLASS_VIDEO = 0x0E
CLASS_PERSONAL_HEALTHCARE = 0x0F
CLASS_AUDIO_VIDEO = 0x10
CLASS_BILLBOARD = 0x11
CLASS_TYPE_C_BRIDGE = 0x12
CLASS_DIAGNOSTIC_DEVICE = 0xDC
CLASS_WIRELESS = 0xE0
CLASS_MISCELLANEOUS = 0xEF
CLASS_APPLICATION = 0xFE
CLASS_VENDOR_SPEC = 0xFF

CLASS_NAMES: dict[int, str] = {
    CLASS_PER_INTERFACE: "(pro Interface)",
    CLASS_AUDIO: "Audio",
    CLASS_COMM: "CDC",
    CLASS_HID: "HID",
    CLASS_PHYSICAL: "Physical",
    CLASS_IMAGE: "Image",
    CLASS_PRINTER: "Printer",
    CLASS_MASS_STORAGE: "Mass Storage",
    CLASS_HUB: "Hub",
    CLASS_DATA: "CDC-Data",
    CLASS_SMART_CARD: "Smart Card",
    CLASS_CONTENT_SECURITY: "Content Security",
    CLASS_VIDEO: "Video",
    CLASS_PERSONAL_HEALTHCARE: "Personal Healthcare",
    CLASS_AUDIO_VIDEO: "Audio/Video",
    CLASS_BILLBOARD: "Billboard",
    CLASS_TYPE_C_BRIDGE: "USB-C Bridge",
    CLASS_DIAGNOSTIC_DEVICE: "Diagnostic",
    CLASS_WIRELESS: "Wireless Controller",
    CLASS_MISCELLANEOUS: "Miscellaneous",
    CLASS_APPLICATION: "Application Specific",
    CLASS_VENDOR_SPEC: "Vendor Specific",
}

SPEED_NAMES: dict[int, str] = {
    0: "unbekannt",
    1: "Low (1,5 Mbit/s)",
    2: "Full (12 Mbit/s)",
    3: "High (480 Mbit/s)",
    4: "Super (5 Gbit/s)",
    5: "Super+ (10 Gbit/s)",
    6: "Super+ x2 (20 Gbit/s)",
}

# libusb-Optionen / Log-Level / Capabilities
OPTION_LOG_LEVEL = 0
LOG_LEVEL_NONE = 0
LOG_LEVEL_ERROR = 1
LOG_LEVEL_WARNING = 2
LOG_LEVEL_INFO = 3
LOG_LEVEL_DEBUG = 4

CAP_HAS_CAPABILITY = 0x0000
CAP_HAS_HOTPLUG = 0x0001
CAP_HAS_HID_ACCESS = 0x0100
CAP_SUPPORTS_DETACH_KERNEL_DRIVER = 0x0101

# libusb_device_string_type (libusb >= 1.0.30)
_DEVICE_STRING_MANUFACTURER = 0
_DEVICE_STRING_PRODUCT = 1
_DEVICE_STRING_SERIAL_NUMBER = 2

SYSFS_USB_DEVICES = "/sys/bus/usb/devices"
USBFS_ROOT = "/dev/bus/usb"

# ---------------------------------------------------------------------------
# Fehler
# ---------------------------------------------------------------------------


def error_name(code: int) -> str:
    """libusb-Fehlername zu einem (negativen) Rückgabewert."""
    name = ERROR_NAMES.get(code)
    if name is not None:
        return name
    lib = _lib
    if lib is not None:
        with contextlib.suppress(Exception):
            raw = lib.libusb_error_name(int(code))
            text = raw.decode("ascii", "replace") if raw else ""
            if text.startswith("LIBUSB_"):  # libusb liefert sonst "**UNKNOWN**"
                return text
    return f"LIBUSB_ERROR_UNKNOWN({code})"


class USBError(Exception):
    """Fehler eines libusb-Aufrufs.

    Attribute: ``code`` (libusb-Rückgabewert), ``name`` (z. B.
    ``"LIBUSB_ERROR_TIMEOUT"``), ``function`` (Python-Methode bzw.
    libusb-Funktion), ``description`` (Klartext).  Bei Bulk-/Interrupt-
    Transfers zusätzlich ``transferred`` (Anzahl übertragener Bytes vor dem
    Fehler) und ``data`` (bei IN-Transfers: bis dahin empfangene Bytes).
    """

    def __init__(self, code: int, function: str | None = None, description: str | None = None):
        self.code = int(code)
        self.name = error_name(self.code)
        self.function = function
        self.description = description or ERROR_DESCRIPTIONS.get(self.code, "")
        self.transferred: int = 0
        self.data: bytes = b""
        super().__init__(self.code, self.name)

    def __str__(self) -> str:
        text = self.name
        if self.function:
            text = f"{self.function}: {text}"
        if self.description:
            text = f"{text} ({self.description})"
        return text

    def __reduce__(self):  # pickle-fähig trotz eigener __init__-Signatur
        return (type(self), (self.code, self.function, self.description))

    @staticmethod
    def from_code(code: int, function: str | None = None, description: str | None = None) -> "USBError":
        """Erzeugt die passende Unterklasse zum libusb-Fehlercode."""
        cls = _ERROR_CLASSES.get(int(code), USBError)
        return cls(code, function, description)


class USBIOError(USBError):
    pass


class USBInvalidParamError(USBError, ValueError):
    pass


class USBAccessError(USBError, PermissionError):
    pass


class USBNoDeviceError(USBError):
    pass


class USBNotFoundError(USBError, LookupError):
    pass


class USBBusyError(USBError):
    pass


class USBTimeoutError(USBError, TimeoutError):
    pass


class USBOverflowError(USBError):
    pass


class USBPipeError(USBError):
    pass


class USBInterruptedError(USBError, InterruptedError):
    pass


class USBNoMemError(USBError, MemoryError):
    pass


class USBNotSupportedError(USBError, NotImplementedError):
    pass


class USBOtherError(USBError):
    pass


_ERROR_CLASSES: dict[int, type[USBError]] = {
    LIBUSB_ERROR_IO: USBIOError,
    LIBUSB_ERROR_INVALID_PARAM: USBInvalidParamError,
    LIBUSB_ERROR_ACCESS: USBAccessError,
    LIBUSB_ERROR_NO_DEVICE: USBNoDeviceError,
    LIBUSB_ERROR_NOT_FOUND: USBNotFoundError,
    LIBUSB_ERROR_BUSY: USBBusyError,
    LIBUSB_ERROR_TIMEOUT: USBTimeoutError,
    LIBUSB_ERROR_OVERFLOW: USBOverflowError,
    LIBUSB_ERROR_PIPE: USBPipeError,
    LIBUSB_ERROR_INTERRUPTED: USBInterruptedError,
    LIBUSB_ERROR_NO_MEM: USBNoMemError,
    LIBUSB_ERROR_NOT_SUPPORTED: USBNotSupportedError,
    LIBUSB_ERROR_OTHER: USBOtherError,
}


class LibUSBUnavailable(RuntimeError):
    """libusb-1.0 konnte nicht geladen werden."""


class DeviceWaitTimeout(TimeoutError):
    """Das erwartete Gerät ist innerhalb des Timeouts nicht (wieder) aufgetaucht
    bzw. nicht verschwunden."""


def _check(ret: int, function: str) -> int:
    if ret < 0:
        raise USBError.from_code(ret, function)
    return ret


# ---------------------------------------------------------------------------
# ctypes-Strukturen (libusb.h)
# ---------------------------------------------------------------------------


class _Version(Structure):
    _fields_ = [
        ("major", c_uint16),
        ("minor", c_uint16),
        ("micro", c_uint16),
        ("nano", c_uint16),
        ("rc", c_char_p),
        ("describe", c_char_p),
    ]


class _DeviceDescriptor(Structure):
    _fields_ = [
        ("bLength", c_uint8),
        ("bDescriptorType", c_uint8),
        ("bcdUSB", c_uint16),
        ("bDeviceClass", c_uint8),
        ("bDeviceSubClass", c_uint8),
        ("bDeviceProtocol", c_uint8),
        ("bMaxPacketSize0", c_uint8),
        ("idVendor", c_uint16),
        ("idProduct", c_uint16),
        ("bcdDevice", c_uint16),
        ("iManufacturer", c_uint8),
        ("iProduct", c_uint8),
        ("iSerialNumber", c_uint8),
        ("bNumConfigurations", c_uint8),
    ]


class _EndpointDescriptor(Structure):
    _fields_ = [
        ("bLength", c_uint8),
        ("bDescriptorType", c_uint8),
        ("bEndpointAddress", c_uint8),
        ("bmAttributes", c_uint8),
        ("wMaxPacketSize", c_uint16),
        ("bInterval", c_uint8),
        ("bRefresh", c_uint8),
        ("bSynchAddress", c_uint8),
        ("extra", POINTER(c_ubyte)),
        ("extra_length", c_int),
    ]


class _InterfaceDescriptor(Structure):
    _fields_ = [
        ("bLength", c_uint8),
        ("bDescriptorType", c_uint8),
        ("bInterfaceNumber", c_uint8),
        ("bAlternateSetting", c_uint8),
        ("bNumEndpoints", c_uint8),
        ("bInterfaceClass", c_uint8),
        ("bInterfaceSubClass", c_uint8),
        ("bInterfaceProtocol", c_uint8),
        ("iInterface", c_uint8),
        ("endpoint", POINTER(_EndpointDescriptor)),
        ("extra", POINTER(c_ubyte)),
        ("extra_length", c_int),
    ]


class _Interface(Structure):
    _fields_ = [
        ("altsetting", POINTER(_InterfaceDescriptor)),
        ("num_altsetting", c_int),
    ]


class _ConfigDescriptor(Structure):
    _fields_ = [
        ("bLength", c_uint8),
        ("bDescriptorType", c_uint8),
        ("wTotalLength", c_uint16),
        ("bNumInterfaces", c_uint8),
        ("bConfigurationValue", c_uint8),
        ("iConfiguration", c_uint8),
        ("bmAttributes", c_uint8),
        ("MaxPower", c_uint8),
        ("interface", POINTER(_Interface)),
        ("extra", POINTER(c_ubyte)),
        ("extra_length", c_int),
    ]


# ---------------------------------------------------------------------------
# Bibliothek laden
# ---------------------------------------------------------------------------

_lib: ctypes.CDLL | None = None
_lib_lock = threading.Lock()


def _candidate_library_paths() -> list[str]:
    paths: list[str] = []
    env = os.environ.get("OPENSENA_LIBUSB")
    if env:
        paths.append(env)
    found = ctypes.util.find_library("usb-1.0")
    if found:
        paths.append(found)
    paths += [
        "libusb-1.0.so.0",
        "/usr/lib/libusb-1.0.so.0",
        "/usr/lib64/libusb-1.0.so.0",
        "/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0",
        "/usr/lib/aarch64-linux-gnu/libusb-1.0.so.0",
        "libusb-1.0.so",
    ]
    seen: set[str] = set()
    return [p for p in paths if not (p in seen or seen.add(p))]


def _setup_prototypes(lib: ctypes.CDLL) -> None:
    def proto(name: str, restype, *argtypes, optional: bool = False) -> None:
        try:
            fn = getattr(lib, name)
        except AttributeError:
            if optional:
                return
            raise
        fn.restype = restype
        fn.argtypes = list(argtypes)

    p_cfg = POINTER(_ConfigDescriptor)
    proto("libusb_init", c_int, POINTER(c_void_p))
    proto("libusb_exit", None, c_void_p)
    # libusb_set_option ist variadisch -> keine argtypes setzen
    lib.libusb_set_option.restype = c_int
    proto("libusb_get_version", POINTER(_Version))
    proto("libusb_error_name", c_char_p, c_int)
    proto("libusb_strerror", c_char_p, c_int, optional=True)
    proto("libusb_has_capability", c_int, c_uint32)
    proto("libusb_get_device_list", c_ssize_t, c_void_p, POINTER(POINTER(c_void_p)))
    proto("libusb_free_device_list", None, POINTER(c_void_p), c_int)
    proto("libusb_ref_device", c_void_p, c_void_p)
    proto("libusb_unref_device", None, c_void_p)
    proto("libusb_get_bus_number", c_uint8, c_void_p)
    proto("libusb_get_device_address", c_uint8, c_void_p)
    proto("libusb_get_port_number", c_uint8, c_void_p)
    proto("libusb_get_port_numbers", c_int, c_void_p, POINTER(c_uint8), c_int)
    proto("libusb_get_device_speed", c_int, c_void_p)
    proto("libusb_get_device_descriptor", c_int, c_void_p, POINTER(_DeviceDescriptor))
    proto("libusb_get_active_config_descriptor", c_int, c_void_p, POINTER(p_cfg))
    proto("libusb_get_config_descriptor", c_int, c_void_p, c_uint8, POINTER(p_cfg))
    proto("libusb_free_config_descriptor", None, p_cfg)
    proto("libusb_get_max_packet_size", c_int, c_void_p, c_ubyte)
    proto("libusb_get_device_string", c_int, c_void_p, c_int, c_char_p, c_int, optional=True)
    proto("libusb_open", c_int, c_void_p, POINTER(c_void_p))
    proto("libusb_close", None, c_void_p)
    proto("libusb_get_configuration", c_int, c_void_p, POINTER(c_int))
    proto("libusb_set_configuration", c_int, c_void_p, c_int)
    proto("libusb_claim_interface", c_int, c_void_p, c_int)
    proto("libusb_release_interface", c_int, c_void_p, c_int)
    proto("libusb_set_interface_alt_setting", c_int, c_void_p, c_int, c_int)
    proto("libusb_clear_halt", c_int, c_void_p, c_ubyte)
    proto("libusb_reset_device", c_int, c_void_p)
    proto("libusb_kernel_driver_active", c_int, c_void_p, c_int)
    proto("libusb_detach_kernel_driver", c_int, c_void_p, c_int)
    proto("libusb_attach_kernel_driver", c_int, c_void_p, c_int)
    proto("libusb_set_auto_detach_kernel_driver", c_int, c_void_p, c_int)
    proto(
        "libusb_control_transfer", c_int,
        c_void_p, c_uint8, c_uint8, c_uint16, c_uint16, POINTER(c_ubyte), c_uint16, c_uint,
    )
    proto(
        "libusb_bulk_transfer", c_int,
        c_void_p, c_ubyte, POINTER(c_ubyte), c_int, POINTER(c_int), c_uint,
    )
    proto(
        "libusb_interrupt_transfer", c_int,
        c_void_p, c_ubyte, POINTER(c_ubyte), c_int, POINTER(c_int), c_uint,
    )
    proto("libusb_get_string_descriptor_ascii", c_int, c_void_p, c_uint8, POINTER(c_ubyte), c_int)


def get_lib() -> ctypes.CDLL:
    """Lädt libusb-1.0 (einmalig) und gibt das ``ctypes.CDLL`` zurück.

    Der Pfad kann mit der Umgebungsvariable ``OPENSENA_LIBUSB`` erzwungen werden.
    Wirft :class:`LibUSBUnavailable`, wenn keine passende Bibliothek gefunden
    wird.
    """
    global _lib
    if _lib is not None:
        return _lib
    with _lib_lock:
        if _lib is not None:
            return _lib
        errors: list[str] = []
        for path in _candidate_library_paths():
            try:
                lib = ctypes.CDLL(path)
                _setup_prototypes(lib)
            except (OSError, AttributeError) as exc:
                errors.append(f"{path}: {exc}")
                continue
            _lib = lib
            log.debug("libusb geladen: %s", path)
            return lib
        raise LibUSBUnavailable(
            "libusb-1.0 nicht gefunden (Arch/CachyOS: Paket 'libusb'). Versucht:\n  "
            + "\n  ".join(errors)
        )


def libusb_version() -> tuple[int, int, int, int]:
    """Version der geladenen libusb als ``(major, minor, micro, nano)``."""
    v = get_lib().libusb_get_version().contents
    return (v.major, v.minor, v.micro, v.nano)


def has_capability(capability: int) -> bool:
    """``libusb_has_capability`` (z. B. :data:`CAP_SUPPORTS_DETACH_KERNEL_DRIVER`)."""
    return bool(get_lib().libusb_has_capability(capability))


# ---------------------------------------------------------------------------
# Deskriptor-Datenklassen (unveränderliche Python-Kopien)
# ---------------------------------------------------------------------------


def bcd_to_str(bcd: int) -> str:
    """BCD-Version (z. B. ``0x0210``) als Text ``"2.10"``."""
    return f"{(bcd >> 8) & 0xFF:x}.{bcd & 0xFF:02x}"


def class_name(cls: int, subclass: int | None = None, protocol: int | None = None) -> str:
    """Menschlich lesbarer Name einer USB-Klasse (mit Bluetooth-/DFU-Sonderfällen)."""
    if cls == CLASS_WIRELESS and subclass == 0x01:
        if protocol == 0x01:
            return "Bluetooth (HCI)"
        if protocol == 0x04:
            return "Bluetooth AMP"
        return "Wireless RF"
    if cls == CLASS_APPLICATION and subclass == 0x01:
        if protocol == 0x02:
            return "DFU (DFU-Modus)"
        return "DFU (Runtime)"
    if cls == CLASS_MISCELLANEOUS and subclass == 0x02 and protocol == 0x01:
        return "Miscellaneous (IAD)"
    return CLASS_NAMES.get(cls, f"Klasse 0x{cls:02x}")


def _extra(ptr, length: int) -> bytes:
    if not ptr or length <= 0:
        return b""
    return ctypes.string_at(ptr, length)


@dataclass(frozen=True)
class EndpointDescriptor:
    address: int
    attributes: int
    max_packet_size: int
    interval: int
    refresh: int = 0
    synch_address: int = 0
    extra: bytes = b""

    @property
    def number(self) -> int:
        return self.address & ENDPOINT_ADDRESS_MASK

    @property
    def is_in(self) -> bool:
        return bool(self.address & ENDPOINT_DIR_MASK)

    @property
    def direction(self) -> str:
        return "IN" if self.is_in else "OUT"

    @property
    def transfer_type(self) -> int:
        return self.attributes & 0x03

    @property
    def transfer_type_name(self) -> str:
        return TRANSFER_TYPE_NAMES[self.transfer_type]

    def __str__(self) -> str:
        return (
            f"EP 0x{self.address:02x} {self.direction} {self.transfer_type_name} "
            f"max={self.max_packet_size} int={self.interval}"
        )

    @classmethod
    def _from_c(cls, c: _EndpointDescriptor) -> "EndpointDescriptor":
        return cls(
            address=c.bEndpointAddress,
            attributes=c.bmAttributes,
            max_packet_size=c.wMaxPacketSize,
            interval=c.bInterval,
            refresh=c.bRefresh,
            synch_address=c.bSynchAddress,
            extra=_extra(c.extra, c.extra_length),
        )


@dataclass(frozen=True)
class InterfaceDescriptor:
    number: int
    alt_setting: int
    interface_class: int
    interface_subclass: int
    interface_protocol: int
    i_interface: int
    endpoints: tuple[EndpointDescriptor, ...]
    extra: bytes = b""

    @property
    def class_name(self) -> str:
        return class_name(self.interface_class, self.interface_subclass, self.interface_protocol)

    @property
    def class_triple(self) -> str:
        return f"{self.interface_class:02x}/{self.interface_subclass:02x}/{self.interface_protocol:02x}"

    @property
    def is_bluetooth(self) -> bool:
        return self.interface_class == CLASS_WIRELESS and self.interface_subclass == 0x01

    @property
    def is_dfu(self) -> bool:
        return self.interface_class == CLASS_APPLICATION and self.interface_subclass == 0x01

    @property
    def is_hid(self) -> bool:
        return self.interface_class == CLASS_HID

    def __str__(self) -> str:
        return f"IF {self.number} alt {self.alt_setting} {self.class_triple} {self.class_name}"

    @classmethod
    def _from_c(cls, c: _InterfaceDescriptor) -> "InterfaceDescriptor":
        eps = tuple(EndpointDescriptor._from_c(c.endpoint[i]) for i in range(c.bNumEndpoints))
        return cls(
            number=c.bInterfaceNumber,
            alt_setting=c.bAlternateSetting,
            interface_class=c.bInterfaceClass,
            interface_subclass=c.bInterfaceSubClass,
            interface_protocol=c.bInterfaceProtocol,
            i_interface=c.iInterface,
            endpoints=eps,
            extra=_extra(c.extra, c.extra_length),
        )


@dataclass(frozen=True)
class ConfigDescriptor:
    value: int
    total_length: int
    num_interfaces: int
    i_configuration: int
    attributes: int
    max_power_raw: int
    #: ``interfaces[i]`` ist das Tupel aller Alt-Settings von Interface ``i``.
    interfaces: tuple[tuple[InterfaceDescriptor, ...], ...]
    extra: bytes = b""

    @property
    def self_powered(self) -> bool:
        return bool(self.attributes & 0x40)

    @property
    def remote_wakeup(self) -> bool:
        return bool(self.attributes & 0x20)

    def max_power_ma(self, speed: int = 2) -> int:
        """Maximale Stromaufnahme in mA (Einheit 2 mA, bei SuperSpeed 8 mA)."""
        return self.max_power_raw * (8 if speed >= 4 else 2)

    def altsettings(self) -> Iterator[InterfaceDescriptor]:
        """Alle Interface-Deskriptoren (alle Alt-Settings) der Konfiguration."""
        for alts in self.interfaces:
            yield from alts

    def find_interfaces(
        self, interface_class: int | None = None, subclass: int | None = None, protocol: int | None = None
    ) -> list[InterfaceDescriptor]:
        return [
            d for d in self.altsettings()
            if (interface_class is None or d.interface_class == interface_class)
            and (subclass is None or d.interface_subclass == subclass)
            and (protocol is None or d.interface_protocol == protocol)
        ]

    @classmethod
    def _from_c(cls, c: _ConfigDescriptor) -> "ConfigDescriptor":
        interfaces = []
        for i in range(c.bNumInterfaces):
            itf = c.interface[i]
            interfaces.append(
                tuple(InterfaceDescriptor._from_c(itf.altsetting[a]) for a in range(itf.num_altsetting))
            )
        return cls(
            value=c.bConfigurationValue,
            total_length=c.wTotalLength,
            num_interfaces=c.bNumInterfaces,
            i_configuration=c.iConfiguration,
            attributes=c.bmAttributes,
            max_power_raw=c.MaxPower,
            interfaces=tuple(interfaces),
            extra=_extra(c.extra, c.extra_length),
        )


@dataclass(frozen=True)
class DeviceDescriptor:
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

    @property
    def usb_version(self) -> str:
        return bcd_to_str(self.bcd_usb)

    @property
    def device_version(self) -> str:
        return bcd_to_str(self.bcd_device)

    @property
    def class_name(self) -> str:
        return class_name(self.device_class, self.device_subclass, self.device_protocol)

    @classmethod
    def _from_c(cls, c: _DeviceDescriptor) -> "DeviceDescriptor":
        return cls(
            bcd_usb=c.bcdUSB,
            device_class=c.bDeviceClass,
            device_subclass=c.bDeviceSubClass,
            device_protocol=c.bDeviceProtocol,
            max_packet_size0=c.bMaxPacketSize0,
            vendor_id=c.idVendor,
            product_id=c.idProduct,
            bcd_device=c.bcdDevice,
            i_manufacturer=c.iManufacturer,
            i_product=c.iProduct,
            i_serial_number=c.iSerialNumber,
            num_configurations=c.bNumConfigurations,
        )


# ---------------------------------------------------------------------------
# sysfs-Helfer
# ---------------------------------------------------------------------------


def _read_sysfs(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Kontext
# ---------------------------------------------------------------------------


class Context:
    """libusb-Kontext.  Als Kontextmanager verwenden::

        with Context() as ctx:
            devs = ctx.find(0x092B, 0x3111)

    ``debug`` setzt den libusb-Log-Level (0–4, siehe ``LOG_LEVEL_*``); ohne
    Angabe gilt die Umgebungsvariable ``LIBUSB_DEBUG``.
    """

    def __init__(self, debug: int | None = None):
        self._lib = get_lib()
        ptr = c_void_p()
        _check(self._lib.libusb_init(byref(ptr)), "libusb_init")
        self._ptr: c_void_p | None = ptr
        self._devices: weakref.WeakSet[Device] = weakref.WeakSet()
        self._handles: weakref.WeakSet[DeviceHandle] = weakref.WeakSet()
        self._lock = threading.RLock()
        if debug is not None:
            self.set_debug(debug)

    # -- Lebenszyklus -----------------------------------------------------

    @property
    def closed(self) -> bool:
        return self._ptr is None

    def _require_open(self) -> c_void_p:
        if self._ptr is None:
            raise USBError(LIBUSB_ERROR_INVALID_PARAM, "Context", "Kontext ist bereits geschlossen")
        return self._ptr

    def set_debug(self, level: int) -> None:
        """libusb-Log-Level setzen (0 = aus … 4 = debug)."""
        _check(
            self._lib.libusb_set_option(self._require_open(), c_int(OPTION_LOG_LEVEL), c_int(int(level))),
            "libusb_set_option",
        )

    def close(self) -> None:
        """Schließt alle offenen Handles, gibt alle Geräte frei und beendet libusb."""
        with self._lock:
            if self._ptr is None:
                return
            for handle in list(self._handles):
                with contextlib.suppress(Exception):
                    handle.close()
            for dev in list(self._devices):
                with contextlib.suppress(Exception):
                    dev.close()
            self._lib.libusb_exit(self._ptr)
            self._ptr = None

    def __enter__(self) -> "Context":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.close()

    # -- Enumeration ------------------------------------------------------

    def devices(self) -> list["Device"]:
        """Alle aktuell angeschlossenen USB-Geräte (ohne sie zu öffnen)."""
        ptr = self._require_open()
        lst = POINTER(c_void_p)()
        n = _check(self._lib.libusb_get_device_list(ptr, byref(lst)), "libusb_get_device_list")
        try:
            result = []
            for i in range(n):
                raw = lst[i]
                if not raw:
                    continue
                try:
                    result.append(Device(self, raw))
                except USBError as exc:  # Gerät während der Enumeration verschwunden o. ä.
                    log.debug("Gerät übersprungen: %s", exc)
            return result
        finally:
            self._lib.libusb_free_device_list(lst, 1)

    def find(
        self,
        vid: int | None = None,
        pid: int | Iterable[int] | None = None,
        *,
        predicate: Callable[["Device"], bool] | None = None,
    ) -> list["Device"]:
        """Geräte nach VID und PID (einzeln oder Menge) filtern."""
        pids = _pid_set(pid)
        out: list[Device] = []
        for dev in self.devices():
            if vid is not None and dev.vendor_id != vid:
                dev.close()
                continue
            if pids is not None and dev.product_id not in pids:
                dev.close()
                continue
            if predicate is not None and not predicate(dev):
                dev.close()
                continue
            out.append(dev)
        return out

    def find_one(self, vid: int | None = None, pid: int | Iterable[int] | None = None, **kw) -> "Device":
        """Wie :meth:`find`, aber genau ein Gerät; sonst :class:`USBNotFoundError`."""
        found = self.find(vid, pid, **kw)
        if not found:
            raise USBNotFoundError(
                LIBUSB_ERROR_NOT_FOUND, "find_one", f"kein Gerät {_fmt_ids(vid, pid)} angeschlossen"
            )
        for extra in found[1:]:
            extra.close()
        return found[0]

    def open_device(self, vid: int, pid: int | Iterable[int] | None = None) -> "DeviceHandle":
        """Erstes passendes Gerät öffnen."""
        dev = self.find_one(vid, pid)
        try:
            return dev.open()
        finally:
            dev.close()

    def wait_for_device(
        self,
        vid: int,
        pid: int | Iterable[int] | None = None,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
        ignore: Iterable["Device | tuple[int, int]"] = (),
        port_path: str | None = None,
        predicate: Callable[["Device"], bool] | None = None,
    ) -> "Device":
        """Wartet (Polling), bis ein Gerät mit VID/PID (wieder) auftaucht.

        * ``pid`` darf eine Menge sein (z. B. Normal- und DFU-PID).
        * ``ignore``: Geräte bzw. ``(bus, adresse)``-Paare, die nicht zählen –
          typischerweise die alte Instanz vor einem Reset, damit wirklich auf
          die Re-Enumeration gewartet wird.
        * ``port_path``: nur Geräte am selben physischen Port (z. B. ``"1-2.3"``).

        Gibt das gefundene :class:`Device` zurück oder wirft
        :class:`DeviceWaitTimeout`.
        """
        ignored = {_bus_addr(x) for x in ignore}
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            for dev in self.find(vid, pid, predicate=predicate):
                ok = (dev.bus, dev.address) not in ignored and (
                    port_path is None or dev.port_path == port_path
                )
                if ok:
                    return dev
                dev.close()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DeviceWaitTimeout(
                    f"Gerät {_fmt_ids(vid, pid)} ist nach {timeout:.1f} s nicht aufgetaucht"
                )
            time.sleep(min(interval, remaining))

    def wait_for_device_gone(
        self,
        device: "Device | tuple[int, int]",
        *,
        timeout: float = 10.0,
        interval: float = 0.1,
    ) -> None:
        """Wartet, bis das Gerät (Bus/Adresse) vom Bus verschwunden ist
        (z. B. nach DFU_DETACH bzw. USB-Reset)."""
        target = _bus_addr(device)
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            present = False
            for dev in self.devices():
                if (dev.bus, dev.address) == target:
                    present = True
                dev.close()
            if not present:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DeviceWaitTimeout(
                    f"Gerät Bus {target[0]:03d} Adresse {target[1]:03d} ist nach {timeout:.1f} s noch da"
                )
            time.sleep(min(interval, remaining))


def _pid_set(pid: int | Iterable[int] | None) -> set[int] | None:
    if pid is None:
        return None
    if isinstance(pid, int):
        return {pid}
    return {int(p) for p in pid}


def _fmt_ids(vid: int | None, pid: int | Iterable[int] | None) -> str:
    v = "*" if vid is None else f"{vid:04x}"
    pids = _pid_set(pid)
    if pids is None:
        p = "*"
    else:
        p = "|".join(f"{x:04x}" for x in sorted(pids))
    return f"{v}:{p}"


def _bus_addr(x: "Device | tuple[int, int]") -> tuple[int, int]:
    if isinstance(x, Device):
        return (x.bus, x.address)
    bus, addr = x
    return (int(bus), int(addr))


# ---------------------------------------------------------------------------
# Gerät (nicht geöffnet)
# ---------------------------------------------------------------------------


class Device:
    """Ein enumeriertes USB-Gerät.  Hält eine libusb-Referenz, die mit
    :meth:`close` (oder spätestens beim Schließen des Kontexts) freigegeben
    wird.  Alle Basisdaten werden beim Erzeugen kopiert, sodass sie auch nach
    :meth:`close` noch lesbar sind."""

    def __init__(self, context: Context, raw_ptr: int | c_void_p):
        self._ctx = context
        self._lib = context._lib
        raw = raw_ptr.value if isinstance(raw_ptr, c_void_p) else raw_ptr
        self._ptr: int | None = self._lib.libusb_ref_device(raw)
        try:
            desc = _DeviceDescriptor()
            _check(self._lib.libusb_get_device_descriptor(self._ptr, byref(desc)),
                   "libusb_get_device_descriptor")
            self.descriptor = DeviceDescriptor._from_c(desc)
            self.bus: int = self._lib.libusb_get_bus_number(self._ptr)
            self.address: int = self._lib.libusb_get_device_address(self._ptr)
            ports = (c_uint8 * 8)()
            n = self._lib.libusb_get_port_numbers(self._ptr, ports, 8)
            self.port_numbers: tuple[int, ...] = tuple(ports[:n]) if n > 0 else ()
            self.speed: int = self._lib.libusb_get_device_speed(self._ptr)
        except Exception:
            self._lib.libusb_unref_device(self._ptr)
            self._ptr = None
            raise
        context._devices.add(self)

    # -- Basisdaten -------------------------------------------------------

    @property
    def vendor_id(self) -> int:
        return self.descriptor.vendor_id

    @property
    def product_id(self) -> int:
        return self.descriptor.product_id

    @property
    def port_path(self) -> str:
        """Physischer Port wie in sysfs (``"1-2.3"``; Root-Hub: ``"usb1"``)."""
        if not self.port_numbers:
            return f"usb{self.bus}"
        return f"{self.bus}-" + ".".join(str(p) for p in self.port_numbers)

    @property
    def speed_name(self) -> str:
        return SPEED_NAMES.get(self.speed, f"unbekannt ({self.speed})")

    @property
    def sysfs_path(self) -> str | None:
        """sysfs-Verzeichnis des Geräts (``/sys/bus/usb/devices/1-2``) oder None."""
        path = os.path.join(SYSFS_USB_DEVICES, self.port_path)
        return path if os.path.isdir(path) else None

    @property
    def usbfs_path(self) -> str:
        """Gerätedatei unter ``/dev/bus/usb``."""
        return os.path.join(USBFS_ROOT, f"{self.bus:03d}", f"{self.address:03d}")

    def has_write_access(self) -> bool:
        """True, wenn der aktuelle Nutzer die usbfs-Gerätedatei schreibend öffnen
        darf (Voraussetzung für :meth:`open`)."""
        return os.access(self.usbfs_path, os.R_OK | os.W_OK)

    @property
    def closed(self) -> bool:
        return self._ptr is None

    def _require_ptr(self) -> int:
        if self._ptr is None or self._ctx.closed:
            raise USBError(LIBUSB_ERROR_INVALID_PARAM, "Device", "Gerätereferenz bereits freigegeben")
        return self._ptr

    def close(self) -> None:
        """libusb-Referenz freigeben (idempotent)."""
        ptr, self._ptr = self._ptr, None
        if ptr is not None and not self._ctx.closed:
            self._lib.libusb_unref_device(ptr)

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.close()

    def __enter__(self) -> "Device":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __repr__(self) -> str:
        return (
            f"<Device {self.vendor_id:04x}:{self.product_id:04x} bus={self.bus:03d} "
            f"addr={self.address:03d} port={self.port_path}>"
        )

    def __str__(self) -> str:
        s = self.cached_strings()
        label = " ".join(x for x in (s.get("manufacturer"), s.get("product")) if x)
        return (
            f"Bus {self.bus:03d} Gerät {self.address:03d}: ID {self.vendor_id:04x}:{self.product_id:04x}"
            + (f" {label}" if label else "")
        )

    # -- Deskriptoren -----------------------------------------------------

    def config_descriptor(self, index: int = 0) -> ConfigDescriptor:
        """Konfigurationsdeskriptor Nr. ``index`` (0-basiert)."""
        p = POINTER(_ConfigDescriptor)()
        _check(self._lib.libusb_get_config_descriptor(self._require_ptr(), index, byref(p)),
               "libusb_get_config_descriptor")
        try:
            return ConfigDescriptor._from_c(p.contents)
        finally:
            self._lib.libusb_free_config_descriptor(p)

    def active_config_descriptor(self) -> ConfigDescriptor:
        """Deskriptor der aktiven Konfiguration (USBNotFoundError, falls unkonfiguriert)."""
        p = POINTER(_ConfigDescriptor)()
        _check(self._lib.libusb_get_active_config_descriptor(self._require_ptr(), byref(p)),
               "libusb_get_active_config_descriptor")
        try:
            return ConfigDescriptor._from_c(p.contents)
        finally:
            self._lib.libusb_free_config_descriptor(p)

    def config_descriptors(self) -> list[ConfigDescriptor]:
        return [self.config_descriptor(i) for i in range(self.descriptor.num_configurations)]

    def max_packet_size(self, endpoint: int) -> int:
        return _check(self._lib.libusb_get_max_packet_size(self._require_ptr(), endpoint),
                      "libusb_get_max_packet_size")

    # -- Strings ohne Öffnen ----------------------------------------------

    def cached_strings(self) -> dict[str, str | None]:
        """Hersteller/Produkt/Seriennummer, ohne das Gerät zu öffnen.

        Nutzt ``libusb_get_device_string`` (libusb ≥ 1.0.30) und fällt auf
        sysfs zurück.  Schlüssel: ``manufacturer``, ``product``, ``serial``.
        """
        result: dict[str, str | None] = {"manufacturer": None, "product": None, "serial": None}
        keys = (("manufacturer", _DEVICE_STRING_MANUFACTURER),
                ("product", _DEVICE_STRING_PRODUCT),
                ("serial", _DEVICE_STRING_SERIAL_NUMBER))
        fn = getattr(self._lib, "libusb_get_device_string", None)
        if fn is not None and self._ptr is not None and not self._ctx.closed:
            buf = ctypes.create_string_buffer(256)
            for key, kind in keys:
                n = fn(self._ptr, kind, buf, len(buf))
                if n > 0:
                    result[key] = buf.raw[:n].split(b"\0", 1)[0].decode("utf-8", "replace")
        sysfs = self.sysfs_path
        if sysfs:
            for key, fname in (("manufacturer", "manufacturer"), ("product", "product"), ("serial", "serial")):
                if result[key] is None:
                    result[key] = _read_sysfs(os.path.join(sysfs, fname))
        return result

    # -- Kernel-Treiber (sysfs, ohne Öffnen) ------------------------------

    def interface_drivers(self) -> dict[int, str | None]:
        """Gebundene Kernel-Treiber je Interface-Nummer der aktiven
        Konfiguration (aus sysfs), z. B. ``{0: "btusb", 1: "btusb", 2: None}``."""
        sysfs = self.sysfs_path
        out: dict[int, str | None] = {}
        if not sysfs:
            return out
        for path in sorted(glob.glob(glob.escape(sysfs) + ":*")):
            num = _read_sysfs(os.path.join(path, "bInterfaceNumber"))
            if num is None:
                continue
            try:
                number = int(num, 16)
            except ValueError:
                continue
            link = os.path.join(path, "driver")
            out[number] = os.path.basename(os.readlink(link)) if os.path.islink(link) else None
        return out

    # -- Öffnen ----------------------------------------------------------

    def open(self) -> "DeviceHandle":
        """Gerät öffnen (benötigt Schreibrecht auf :attr:`usbfs_path`)."""
        h = c_void_p()
        _check(self._lib.libusb_open(self._require_ptr(), byref(h)), "libusb_open")
        return DeviceHandle(self, h)


# ---------------------------------------------------------------------------
# Geöffnetes Gerät
# ---------------------------------------------------------------------------


class DeviceHandle:
    """Ein geöffnetes USB-Gerät (aus :meth:`Device.open`).

    Beim :meth:`close` werden geclaimte Interfaces freigegeben und
    Kernel-Treiber, die über dieses Handle gelöst wurden, wieder angebunden
    (Best-Effort – nach einem Reset/Re-Enumeration ist das Gerät ggf. weg).
    """

    def __init__(self, device: Device, handle: c_void_p):
        self.device = device
        self._ctx = device._ctx
        self._lib = device._lib
        self._ptr: c_void_p | None = handle
        self._claimed: set[int] = set()
        self._detached: set[int] = set()
        self._langid: int | None = None
        # eigene Referenz auf das Gerät halten, solange das Handle offen ist
        self._dev_ref = self._lib.libusb_ref_device(device._require_ptr())
        self._ctx._handles.add(self)

    # -- Lebenszyklus -----------------------------------------------------

    @property
    def closed(self) -> bool:
        return self._ptr is None

    def _h(self) -> c_void_p:
        if self._ptr is None or self._ctx.closed:
            raise USBError(LIBUSB_ERROR_INVALID_PARAM, "DeviceHandle", "Handle ist bereits geschlossen")
        return self._ptr

    def close(self) -> None:
        """Interfaces freigeben, gelöste Kernel-Treiber wieder anbinden, schließen."""
        if self._ptr is None:
            return
        if not self._ctx.closed:
            for intf in sorted(self._claimed):
                with contextlib.suppress(USBError):
                    self.release_interface(intf)
            for intf in sorted(self._detached):
                try:
                    self.attach_kernel_driver(intf)
                except USBError as exc:
                    log.debug("Treiber für Interface %d nicht wieder angebunden: %s", intf, exc)
            self._lib.libusb_close(self._ptr)
            if self._dev_ref:
                self._lib.libusb_unref_device(self._dev_ref)
        self._ptr = None
        self._dev_ref = None

    def __enter__(self) -> "DeviceHandle":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.close()

    def __repr__(self) -> str:
        state = "geschlossen" if self.closed else "offen"
        return f"<DeviceHandle {self.device!r} {state}>"

    # -- Konfiguration ----------------------------------------------------

    def get_configuration(self) -> int:
        cfg = c_int()
        _check(self._lib.libusb_get_configuration(self._h(), byref(cfg)), "libusb_get_configuration")
        return cfg.value

    def set_configuration(self, value: int) -> None:
        _check(self._lib.libusb_set_configuration(self._h(), value), "libusb_set_configuration")

    # -- Kernel-Treiber ---------------------------------------------------

    def kernel_driver_active(self, interface: int) -> bool:
        return bool(_check(self._lib.libusb_kernel_driver_active(self._h(), interface),
                           "libusb_kernel_driver_active"))

    def detach_kernel_driver(self, interface: int) -> bool:
        """Kernel-Treiber (z. B. ``btusb``) vom Interface lösen.

        Gibt True zurück, wenn ein Treiber gelöst wurde, False, wenn keiner
        gebunden war.  Gelöste Treiber werden bei :meth:`close` wieder
        angebunden.
        """
        ret = self._lib.libusb_detach_kernel_driver(self._h(), interface)
        if ret == LIBUSB_ERROR_NOT_FOUND:
            return False
        _check(ret, "libusb_detach_kernel_driver")
        self._detached.add(interface)
        return True

    def attach_kernel_driver(self, interface: int) -> None:
        """Kernel-Treiber wieder an das Interface binden."""
        ret = self._lib.libusb_attach_kernel_driver(self._h(), interface)
        self._detached.discard(interface)
        if ret == LIBUSB_ERROR_BUSY:  # schon wieder gebunden
            return
        _check(ret, "libusb_attach_kernel_driver")

    def set_auto_detach_kernel_driver(self, enable: bool = True) -> None:
        """libusb löst/bindet Kernel-Treiber automatisch beim Claim/Release."""
        _check(self._lib.libusb_set_auto_detach_kernel_driver(self._h(), int(bool(enable))),
               "libusb_set_auto_detach_kernel_driver")

    # -- Interfaces -------------------------------------------------------

    def claim_interface(self, interface: int) -> None:
        _check(self._lib.libusb_claim_interface(self._h(), interface), "libusb_claim_interface")
        self._claimed.add(interface)

    def release_interface(self, interface: int) -> None:
        self._claimed.discard(interface)
        _check(self._lib.libusb_release_interface(self._h(), interface), "libusb_release_interface")

    @contextlib.contextmanager
    def claimed_interface(self, interface: int, *, detach_kernel_driver: bool = True,
                          reattach: bool = True) -> Iterator["DeviceHandle"]:
        """Kontextmanager: ggf. Kernel-Treiber lösen, Interface claimen,
        danach freigeben und (wenn ``reattach``) den Treiber wieder anbinden."""
        detached = False
        if detach_kernel_driver:
            try:
                detached = self.detach_kernel_driver(interface)
            except USBNotSupportedError:
                detached = False
        try:
            self.claim_interface(interface)
            try:
                yield self
            finally:
                with contextlib.suppress(USBNoDeviceError):
                    if not self.closed:
                        self.release_interface(interface)
        finally:
            if detached and not self.closed:
                if reattach:
                    with contextlib.suppress(USBError):
                        self.attach_kernel_driver(interface)
                else:
                    self._detached.discard(interface)

    def set_interface_alt_setting(self, interface: int, alt_setting: int) -> None:
        _check(self._lib.libusb_set_interface_alt_setting(self._h(), interface, alt_setting),
               "libusb_set_interface_alt_setting")

    def clear_halt(self, endpoint: int) -> None:
        _check(self._lib.libusb_clear_halt(self._h(), endpoint), "libusb_clear_halt")

    def reset(self) -> None:
        """USB-Port-Reset.  Wirft :class:`USBNotFoundError`, wenn das Gerät
        dabei neu enumeriert wird (dann ist dieses Handle ungültig – mit
        :func:`wait_for_device` neu suchen)."""
        _check(self._lib.libusb_reset_device(self._h()), "libusb_reset_device")

    # -- Transfers --------------------------------------------------------

    def control_transfer(
        self,
        request_type: int,
        request: int,
        value: int = 0,
        index: int = 0,
        data_or_length: bytes | bytearray | memoryview | int | None = None,
        timeout: int = 1000,
    ) -> bytes | int:
        """Control-Transfer auf EP0.

        Bei IN-Richtung (``request_type & 0x80``) ist ``data_or_length`` die
        maximale Länge (int) und das Ergebnis die empfangenen ``bytes``.  Bei
        OUT-Richtung sind es die zu sendenden Daten und das Ergebnis die Anzahl
        gesendeter Bytes.  ``timeout`` in Millisekunden.
        """
        for name, v, hi in (("request_type", request_type, 0xFF), ("request", request, 0xFF),
                            ("value", value, 0xFFFF), ("index", index, 0xFFFF)):
            if not 0 <= int(v) <= hi:
                raise USBInvalidParamError(LIBUSB_ERROR_INVALID_PARAM, "control_transfer",
                                           f"{name}=0x{int(v):x} außerhalb 0..0x{hi:x}")
        h = self._h()
        if request_type & ENDPOINT_IN:
            length = 0 if data_or_length is None else int(data_or_length)  # type: ignore[arg-type]
            if not 0 <= length <= 0xFFFF:
                raise USBInvalidParamError(LIBUSB_ERROR_INVALID_PARAM, "control_transfer",
                                           f"Länge {length} außerhalb 0..65535")
            buf = (c_ubyte * max(length, 1))()
            ret = self._lib.libusb_control_transfer(h, request_type, request, value, index, buf, length,
                                                    int(timeout))
            _check(ret, "libusb_control_transfer")
            return bytes(buf[:ret])
        data = b"" if data_or_length is None else bytes(data_or_length)  # type: ignore[arg-type]
        if isinstance(data_or_length, int):
            raise USBInvalidParamError(LIBUSB_ERROR_INVALID_PARAM, "control_transfer",
                                       "OUT-Transfer erwartet Daten (bytes), keine Länge")
        if len(data) > 0xFFFF:
            raise USBInvalidParamError(LIBUSB_ERROR_INVALID_PARAM, "control_transfer",
                                       f"Datenlänge {len(data)} > 65535")
        buf = (c_ubyte * max(len(data), 1)).from_buffer_copy(data or b"\0")
        ret = self._lib.libusb_control_transfer(h, request_type, request, value, index, buf, len(data),
                                                int(timeout))
        return _check(ret, "libusb_control_transfer")

    def _transfer(self, fn_name: str, endpoint: int, data_or_length, timeout: int) -> bytes | int:
        fn = getattr(self._lib, fn_name)
        h = self._h()
        transferred = c_int(0)
        if endpoint & ENDPOINT_IN:
            if not isinstance(data_or_length, int):
                raise USBInvalidParamError(LIBUSB_ERROR_INVALID_PARAM, fn_name,
                                           "IN-Transfer erwartet eine Länge (int)")
            length = int(data_or_length)
            if length < 0:
                raise USBInvalidParamError(LIBUSB_ERROR_INVALID_PARAM, fn_name, "negative Länge")
            buf = (c_ubyte * max(length, 1))()
            ret = fn(h, endpoint, buf, length, byref(transferred), int(timeout))
            if ret < 0:
                err = USBError.from_code(ret, fn_name)
                err.transferred = transferred.value
                err.data = bytes(buf[:transferred.value])
                raise err
            return bytes(buf[:transferred.value])
        if isinstance(data_or_length, int):
            raise USBInvalidParamError(LIBUSB_ERROR_INVALID_PARAM, fn_name,
                                       "OUT-Transfer erwartet Daten (bytes), keine Länge")
        data = bytes(data_or_length or b"")
        buf = (c_ubyte * max(len(data), 1)).from_buffer_copy(data or b"\0")
        ret = fn(h, endpoint, buf, len(data), byref(transferred), int(timeout))
        if ret < 0:
            err = USBError.from_code(ret, fn_name)
            err.transferred = transferred.value
            raise err
        return transferred.value

    def bulk_transfer(self, endpoint: int, data_or_length: bytes | bytearray | memoryview | int,
                      timeout: int = 1000) -> bytes | int:
        """Bulk-Transfer.  IN-Endpoint (``endpoint & 0x80``): Länge → ``bytes``;
        OUT-Endpoint: Daten → Anzahl gesendeter Bytes.  Bei Fehlern enthält die
        Exception ``transferred``/``data``."""
        return self._transfer("libusb_bulk_transfer", endpoint, data_or_length, timeout)

    def interrupt_transfer(self, endpoint: int, data_or_length: bytes | bytearray | memoryview | int,
                           timeout: int = 1000) -> bytes | int:
        """Interrupt-Transfer (Semantik wie :meth:`bulk_transfer`)."""
        return self._transfer("libusb_interrupt_transfer", endpoint, data_or_length, timeout)

    # -- Deskriptoren über EP0 -------------------------------------------

    def get_descriptor(self, desc_type: int, index: int = 0, langid: int = 0, length: int = 255,
                       *, recipient: int = RECIPIENT_DEVICE, timeout: int = 1000) -> bytes:
        """Standard-GET_DESCRIPTOR (rein lesend)."""
        return self.control_transfer(  # type: ignore[return-value]
            ENDPOINT_IN | REQUEST_TYPE_STANDARD | recipient,
            REQUEST_GET_DESCRIPTOR,
            ((desc_type & 0xFF) << 8) | (index & 0xFF),
            langid,
            length,
            timeout,
        )

    def languages(self) -> list[int]:
        """Unterstützte LANGIDs (String-Deskriptor 0)."""
        data = self.get_descriptor(DT_STRING, 0)
        if len(data) < 2 or data[1] != DT_STRING:
            return []
        n = min(data[0], len(data))
        return [int.from_bytes(data[i:i + 2], "little") for i in range(2, n - 1, 2)]

    def get_string_descriptor(self, index: int, langid: int | None = None) -> str | None:
        """String-Deskriptor als Unicode (UTF-16LE dekodiert); ``index == 0`` → None."""
        if not index:
            return None
        if langid is None:
            if self._langid is None:
                try:
                    langs = self.languages()
                except USBError:
                    langs = []
                self._langid = langs[0] if langs else 0x0409
            langid = self._langid
        data = self.get_descriptor(DT_STRING, index, langid)
        if len(data) < 2 or data[1] != DT_STRING:
            raise USBIOError(LIBUSB_ERROR_IO, "get_string_descriptor", "ungültiger String-Deskriptor")
        n = min(data[0], len(data))
        return data[2:n].decode("utf-16-le", "replace")

    def get_string_descriptor_ascii(self, index: int) -> str | None:
        """libusb_get_string_descriptor_ascii (Nicht-ASCII wird zu '?')."""
        if not index:
            return None
        buf = (c_ubyte * 256)()
        n = _check(self._lib.libusb_get_string_descriptor_ascii(self._h(), index, buf, 256),
                   "libusb_get_string_descriptor_ascii")
        return bytes(buf[:n]).decode("ascii", "replace")

    @property
    def manufacturer(self) -> str | None:
        return self.get_string_descriptor(self.device.descriptor.i_manufacturer)

    @property
    def product(self) -> str | None:
        return self.get_string_descriptor(self.device.descriptor.i_product)

    @property
    def serial_number(self) -> str | None:
        return self.get_string_descriptor(self.device.descriptor.i_serial_number)


# ---------------------------------------------------------------------------
# Modulweite Bequemlichkeitsfunktionen
# ---------------------------------------------------------------------------


def list_devices(vid: int | None = None, pid: int | Iterable[int] | None = None,
                 context: Context | None = None) -> list[Device]:
    """Kurzform für ``Context().find(vid, pid)``.  Ohne ``context`` lebt der
    intern erzeugte Kontext, solange eines der Geräte referenziert ist."""
    ctx = context or Context()
    return ctx.find(vid, pid)


def wait_for_device(
    vid: int,
    pid: int | Iterable[int] | None = None,
    *,
    timeout: float = 10.0,
    interval: float = 0.25,
    ignore: Sequence["Device | tuple[int, int]"] = (),
    port_path: str | None = None,
    predicate: Callable[[Device], bool] | None = None,
    context: Context | None = None,
) -> Device:
    """Wartet, bis ein Gerät mit VID/PID (wieder) auftaucht – z. B. nach
    einem DFU-Detach/Reset, bei dem das Gerät neu enumeriert wird.

    Siehe :meth:`Context.wait_for_device` für die Parameter.  Ohne
    ``context`` wird ein eigener Kontext erzeugt, der so lange lebt wie das
    zurückgegebene :class:`Device`.
    """
    ctx = context or Context()
    return ctx.wait_for_device(vid, pid, timeout=timeout, interval=interval, ignore=ignore,
                               port_path=port_path, predicate=predicate)


def wait_for_device_gone(device: Device | tuple[int, int], *, timeout: float = 10.0,
                         interval: float = 0.1, context: Context | None = None) -> None:
    """Wartet, bis das Gerät (Bus/Adresse) verschwunden ist."""
    if context is None and isinstance(device, Device):
        context = device._ctx
    ctx = context or Context()
    ctx.wait_for_device_gone(device, timeout=timeout, interval=interval)
