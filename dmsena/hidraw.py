"""HID-Zugriff über ``/dev/hidraw*`` (Reserve für HID-basierte Sena-Modelle).

Nur Standardbibliothek (``fcntl.ioctl``, ``os``, ``select``).  Funktionen:

* :func:`find_hidraw` – sysfs-Suche nach hidraw-Knoten (optional nach
  VID/PID gefiltert), ohne Geräte zu öffnen.
* :class:`HidrawDevice` – öffnen, ``HIDIOCGRAWINFO``/``…NAME``/``…PHYS``,
  Report-Deskriptor, Feature-Reports lesen/setzen, Input/Output-Reports
  lesen/schreiben.

Konvention: Bei allen Report-Funktionen ist das **erste Byte die Report-ID**
(``0``, wenn das Gerät keine Report-IDs verwendet) – wie beim Linux-hidraw-
Treiber.
"""

from __future__ import annotations

import errno
import fcntl
import glob
import os
import select
import struct
from dataclasses import dataclass

__all__ = [
    "HidrawInfo", "HidrawDevice", "find_hidraw",
    "HIDIOCGRDESCSIZE", "HIDIOCGRDESC", "HIDIOCGRAWINFO",
    "HIDIOCGRAWNAME", "HIDIOCGRAWPHYS", "HIDIOCGRAWUNIQ",
    "HIDIOCSFEATURE", "HIDIOCGFEATURE", "HIDIOCSINPUT", "HIDIOCGINPUT",
    "HIDIOCSOUTPUT", "HIDIOCGOUTPUT",
    "BUS_USB", "BUS_BLUETOOTH",
]

# ---------------------------------------------------------------------------
# ioctl-Nummern (linux/hidraw.h, asm-generic/ioctl.h)
# ---------------------------------------------------------------------------

_IOC_NRBITS, _IOC_TYPEBITS, _IOC_SIZEBITS = 8, 8, 14
_IOC_NRSHIFT = 0
_IOC_TYPESHIFT = _IOC_NRSHIFT + _IOC_NRBITS
_IOC_SIZESHIFT = _IOC_TYPESHIFT + _IOC_TYPEBITS
_IOC_DIRSHIFT = _IOC_SIZESHIFT + _IOC_SIZEBITS
_IOC_WRITE, _IOC_READ = 1, 2

HID_MAX_DESCRIPTOR_SIZE = 4096


def _IOC(direction: int, typ: int, nr: int, size: int) -> int:
    if not 0 <= size < (1 << _IOC_SIZEBITS):
        raise ValueError(f"ioctl-Größe {size} außerhalb des gültigen Bereichs")
    return (direction << _IOC_DIRSHIFT) | (typ << _IOC_TYPESHIFT) | (nr << _IOC_NRSHIFT) | (size << _IOC_SIZESHIFT)


_H = ord("H")
HIDIOCGRDESCSIZE = _IOC(_IOC_READ, _H, 0x01, 4)                              # int
HIDIOCGRDESC = _IOC(_IOC_READ, _H, 0x02, 4 + HID_MAX_DESCRIPTOR_SIZE)        # struct hidraw_report_descriptor
HIDIOCGRAWINFO = _IOC(_IOC_READ, _H, 0x03, 8)                                # struct hidraw_devinfo


def HIDIOCGRAWNAME(length: int) -> int:
    return _IOC(_IOC_READ, _H, 0x04, length)


def HIDIOCGRAWPHYS(length: int) -> int:
    return _IOC(_IOC_READ, _H, 0x05, length)


def HIDIOCSFEATURE(length: int) -> int:
    return _IOC(_IOC_WRITE | _IOC_READ, _H, 0x06, length)


def HIDIOCGFEATURE(length: int) -> int:
    return _IOC(_IOC_WRITE | _IOC_READ, _H, 0x07, length)


def HIDIOCGRAWUNIQ(length: int) -> int:
    return _IOC(_IOC_READ, _H, 0x08, length)


def HIDIOCSINPUT(length: int) -> int:
    return _IOC(_IOC_WRITE | _IOC_READ, _H, 0x09, length)


def HIDIOCGINPUT(length: int) -> int:
    return _IOC(_IOC_WRITE | _IOC_READ, _H, 0x0A, length)


def HIDIOCSOUTPUT(length: int) -> int:
    return _IOC(_IOC_WRITE | _IOC_READ, _H, 0x0B, length)


def HIDIOCGOUTPUT(length: int) -> int:
    return _IOC(_IOC_WRITE | _IOC_READ, _H, 0x0C, length)


# Bustypen (linux/input.h)
BUS_USB = 0x03
BUS_BLUETOOTH = 0x05
BUS_I2C = 0x18
BUS_NAMES = {BUS_USB: "USB", BUS_BLUETOOTH: "Bluetooth", BUS_I2C: "I2C", 0x06: "virtuell"}


# ---------------------------------------------------------------------------
# sysfs-Suche
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HidrawInfo:
    """Ein hidraw-Knoten laut sysfs (ohne das Gerät zu öffnen)."""

    devnode: str              # /dev/hidrawN
    sysfs_path: str           # aufgelöster Pfad des HID-Geräts
    bustype: int
    vendor_id: int
    product_id: int
    name: str
    phys: str
    uniq: str
    driver: str | None
    usb_interface: int | None  # bInterfaceNumber des USB-Interfaces (falls USB)
    usb_port_path: str | None  # z. B. "1-2"

    @property
    def bus_name(self) -> str:
        return BUS_NAMES.get(self.bustype, f"0x{self.bustype:04x}")

    @property
    def accessible(self) -> bool:
        return os.access(self.devnode, os.R_OK | os.W_OK)

    def report_descriptor(self) -> bytes | None:
        """Report-Deskriptor aus sysfs (meist für alle lesbar)."""
        try:
            with open(os.path.join(self.sysfs_path, "report_descriptor"), "rb") as fh:
                return fh.read()
        except OSError:
            return None


def _parse_uevent(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                k, sep, v = line.rstrip("\n").partition("=")
                if sep:
                    out[k] = v
    except OSError:
        pass
    return out


def _usb_parent(hid_sysfs: str) -> tuple[int | None, str | None]:
    """bInterfaceNumber und Port-Pfad des übergeordneten USB-Interfaces."""
    path = hid_sysfs
    while path and path != "/":
        path = os.path.dirname(path)
        num_file = os.path.join(path, "bInterfaceNumber")
        if os.path.isfile(num_file):
            try:
                with open(num_file) as fh:
                    num = int(fh.read().strip(), 16)
            except (OSError, ValueError):
                num = None
            base = os.path.basename(path)  # "1-2:1.0"
            return num, base.split(":", 1)[0]
    return None, None


def find_hidraw(vid: int | None = None, pid: int | None = None,
                sysfs_root: str = "/sys/class/hidraw") -> list[HidrawInfo]:
    """Alle hidraw-Knoten (optional gefiltert nach VID/PID) aus sysfs."""
    out: list[HidrawInfo] = []
    for node in sorted(glob.glob(os.path.join(sysfs_root, "hidraw*")),
                       key=lambda p: int("".join(ch for ch in os.path.basename(p) if ch.isdigit()) or 0)):
        dev_link = os.path.join(node, "device")
        hid_path = os.path.realpath(dev_link)
        ue = _parse_uevent(os.path.join(dev_link, "uevent"))
        hid_id = ue.get("HID_ID", "")
        try:
            bus_s, vid_s, pid_s = hid_id.split(":")
            bustype, v, p = int(bus_s, 16), int(vid_s, 16), int(pid_s, 16)
        except ValueError:
            continue
        if vid is not None and v != vid:
            continue
        if pid is not None and p != pid:
            continue
        intf, port = _usb_parent(hid_path) if bustype == BUS_USB else (None, None)
        out.append(HidrawInfo(
            devnode="/dev/" + os.path.basename(node),
            sysfs_path=hid_path,
            bustype=bustype,
            vendor_id=v,
            product_id=p,
            name=ue.get("HID_NAME", ""),
            phys=ue.get("HID_PHYS", ""),
            uniq=ue.get("HID_UNIQ", ""),
            driver=ue.get("DRIVER"),
            usb_interface=intf,
            usb_port_path=port,
        ))
    return out


# ---------------------------------------------------------------------------
# Gerät
# ---------------------------------------------------------------------------


class HidrawDevice:
    """Geöffneter hidraw-Knoten.  Als Kontextmanager verwenden::

        with HidrawDevice("/dev/hidraw3") as hid:
            bus, vid, pid = hid.get_raw_info()
            data = hid.get_feature_report(0x01, 64)
    """

    def __init__(self, path: str | HidrawInfo, *, read_only: bool = False, nonblocking: bool = False):
        self.path = path.devnode if isinstance(path, HidrawInfo) else str(path)
        flags = (os.O_RDONLY if read_only else os.O_RDWR) | os.O_CLOEXEC
        if nonblocking:
            flags |= os.O_NONBLOCK
        self._fd: int | None = os.open(self.path, flags)

    # -- Lebenszyklus -----------------------------------------------------

    @property
    def fd(self) -> int:
        if self._fd is None:
            raise ValueError(f"{self.path} ist geschlossen")
        return self._fd

    @property
    def closed(self) -> bool:
        return self._fd is None

    def close(self) -> None:
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)

    def lock(self) -> None:
        """Gerät für andere Teile dieses Programms sperren; OSError, wenn es gerade benutzt wird.

        So funkt z. B. die Versionsabfrage der Oberfläche nicht in eine laufende Übertragung.
        """
        fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def __enter__(self) -> "HidrawDevice":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def fileno(self) -> int:
        return self.fd

    # -- Informationen ----------------------------------------------------

    def get_raw_info(self) -> tuple[int, int, int]:
        """``HIDIOCGRAWINFO`` → ``(bustype, vendor_id, product_id)``."""
        buf = bytearray(8)
        fcntl.ioctl(self.fd, HIDIOCGRAWINFO, buf, True)
        bustype, vendor, product = struct.unpack("<Ihh", bytes(buf))
        return bustype, vendor & 0xFFFF, product & 0xFFFF

    def _get_string(self, req_fn, length: int = 256) -> str:
        buf = bytearray(length)
        n = fcntl.ioctl(self.fd, req_fn(length), buf, True)
        return bytes(buf[:max(n, 0)]).split(b"\0", 1)[0].decode("utf-8", "replace")

    def get_raw_name(self) -> str:
        return self._get_string(HIDIOCGRAWNAME)

    def get_raw_phys(self) -> str:
        return self._get_string(HIDIOCGRAWPHYS)

    def get_raw_uniq(self) -> str:
        return self._get_string(HIDIOCGRAWUNIQ)

    def get_report_descriptor(self) -> bytes:
        size_buf = bytearray(4)
        fcntl.ioctl(self.fd, HIDIOCGRDESCSIZE, size_buf, True)
        size = struct.unpack("<I", bytes(size_buf))[0]
        buf = bytearray(4 + HID_MAX_DESCRIPTOR_SIZE)
        struct.pack_into("<I", buf, 0, size)
        fcntl.ioctl(self.fd, HIDIOCGRDESC, buf, True)
        return bytes(buf[4:4 + size])

    # -- Feature-/Input-/Output-Reports per ioctl ------------------------

    def get_feature_report(self, report_id: int, length: int) -> bytes:
        """Feature-Report lesen.  ``length`` inkl. Report-ID-Byte; Ergebnis
        beginnt mit der Report-ID."""
        return self._get_report(HIDIOCGFEATURE, report_id, length)

    def set_feature_report(self, data: bytes) -> int:
        """Feature-Report senden (``data[0]`` = Report-ID)."""
        return self._set_report(HIDIOCSFEATURE, data)

    def get_input_report(self, report_id: int, length: int) -> bytes:
        """Input-Report per ``HIDIOCGINPUT`` abfragen (Kernel ≥ 5.11)."""
        return self._get_report(HIDIOCGINPUT, report_id, length)

    def set_output_report(self, data: bytes) -> int:
        """Output-Report per ``HIDIOCSOUTPUT`` (Control-Pipe) senden (Kernel ≥ 5.11)."""
        return self._set_report(HIDIOCSOUTPUT, data)

    def _get_report(self, req_fn, report_id: int, length: int) -> bytes:
        if not 1 <= length < (1 << _IOC_SIZEBITS):
            raise ValueError(f"ungültige Report-Länge {length}")
        buf = bytearray(length)
        buf[0] = report_id & 0xFF
        n = fcntl.ioctl(self.fd, req_fn(length), buf, True)
        return bytes(buf[:n])

    def _set_report(self, req_fn, data: bytes) -> int:
        data = bytes(data)
        if not data:
            raise ValueError("Report darf nicht leer sein (erstes Byte = Report-ID)")
        buf = bytearray(data)
        return fcntl.ioctl(self.fd, req_fn(len(buf)), buf, True)

    # -- Input/Output über read/write -------------------------------------

    def write(self, data: bytes) -> int:
        """Output-Report über den Interrupt-OUT-Endpoint (bzw. Control-Pipe)
        senden; ``data[0]`` = Report-ID (0 ohne IDs)."""
        if not data:
            raise ValueError("Report darf nicht leer sein (erstes Byte = Report-ID)")
        return os.write(self.fd, bytes(data))

    def read(self, size: int = 64, timeout: float | None = None) -> bytes | None:
        """Einen Input-Report lesen.  ``timeout`` in Sekunden (None =
        blockierend); bei Zeitüberschreitung ``None``."""
        if timeout is not None:
            poller = select.poll()
            poller.register(self.fd, select.POLLIN)
            events = poller.poll(max(0.0, timeout) * 1000.0)
            if not events:
                return None
            for _fd, ev in events:
                if ev & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
                    raise OSError(errno.ENODEV, f"{self.path}: Gerät getrennt")
        try:
            return os.read(self.fd, size)
        except BlockingIOError:
            return None
