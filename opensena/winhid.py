"""HID-Geräte unter Windows auflisten (SetupAPI über ctypes, nur lesend).

Liefert die Gerätepfade aller vorhandenen HID-Schnittstellen, z. B.
``\\\\?\\hid#vid_092b&pid_3211&mi_00#7&1a2b3c&0&0000#{4d1e55b2-…}``.
VID/PID stehen im Pfad; geöffnet wird kein Gerät.
"""
from __future__ import annotations

import ctypes
import re
import sys
from typing import Optional

_PATH_RE = re.compile(r"vid_([0-9a-f]{4})&pid_([0-9a-f]{4})", re.IGNORECASE)

DIGCF_PRESENT = 0x02
DIGCF_DEVICEINTERFACE = 0x10


def parse_path(path: str) -> Optional[tuple[int, int]]:
    """(VID, PID) aus einem Windows-Gerätepfad oder None."""
    m = _PATH_RE.search(path)
    return (int(m.group(1), 16), int(m.group(2), 16)) if m else None


def hid_paths() -> list[str]:
    """Gerätepfade aller vorhandenen HID-Schnittstellen (nur unter Windows)."""
    if sys.platform != "win32":
        raise OSError("nur unter Windows")
    from ctypes import POINTER, byref, c_void_p, c_wchar_p, sizeof, wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", GUID),
                    ("Flags", wintypes.DWORD), ("Reserved", ctypes.c_size_t)]

    hid = ctypes.WinDLL("hid")
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    hid.HidD_GetHidGuid.argtypes = [POINTER(GUID)]
    hid.HidD_GetHidGuid.restype = None
    get_devs = setupapi.SetupDiGetClassDevsW
    get_devs.argtypes = [POINTER(GUID), c_wchar_p, wintypes.HWND, wintypes.DWORD]
    get_devs.restype = c_void_p
    enum_if = setupapi.SetupDiEnumDeviceInterfaces
    enum_if.argtypes = [c_void_p, c_void_p, POINTER(GUID), wintypes.DWORD,
                        POINTER(SP_DEVICE_INTERFACE_DATA)]
    enum_if.restype = wintypes.BOOL
    detail = setupapi.SetupDiGetDeviceInterfaceDetailW
    detail.argtypes = [c_void_p, POINTER(SP_DEVICE_INTERFACE_DATA), c_void_p, wintypes.DWORD,
                       POINTER(wintypes.DWORD), c_void_p]
    detail.restype = wintypes.BOOL
    destroy = setupapi.SetupDiDestroyDeviceInfoList
    destroy.argtypes = [c_void_p]
    destroy.restype = wintypes.BOOL

    guid = GUID()
    hid.HidD_GetHidGuid(byref(guid))
    hinfo = get_devs(byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    if hinfo in (None, c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    out: list[str] = []
    try:
        index = 0
        while True:
            data = SP_DEVICE_INTERFACE_DATA()
            data.cbSize = sizeof(SP_DEVICE_INTERFACE_DATA)
            if not enum_if(hinfo, None, byref(guid), index, byref(data)):
                break                                    # ERROR_NO_MORE_ITEMS
            index += 1
            need = wintypes.DWORD(0)
            detail(hinfo, byref(data), None, 0, byref(need), None)
            if need.value < 6:
                continue
            buf = ctypes.create_string_buffer(need.value)
            # SP_DEVICE_INTERFACE_DETAIL_DATA_W.cbSize: 8 (64 Bit) bzw. 6 (32 Bit)
            ctypes.c_uint32.from_buffer(buf).value = 8 if sizeof(c_void_p) == 8 else 6
            if detail(hinfo, byref(data), buf, need, None, None):
                out.append(ctypes.wstring_at(ctypes.addressof(buf) + 4))
    finally:
        destroy(hinfo)
    return out


def scan(vid: int) -> frozenset:
    """Billige Hotplug-Prüfung: {(VID, PID)} aller HID-Geräte des Herstellers."""
    found = set()
    for p in hid_paths():
        ids = parse_path(p)
        if ids and ids[0] == vid:
            found.add(ids)
    return frozenset(found)
