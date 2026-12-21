#!/usr/bin/env python3
"""Erzeugt die Modelltabelle in ``sdm_linux/devices.py`` aus der Treiber-INF
des Windows-Programms "Sena Bluetooth Device Manager"
(``SenaBluetoothDeviceUSB.inf``).

Aufruf::

    python3 tools/gen_devices.py [INF] --write   # devices.py aktualisieren
    python3 tools/gen_devices.py [INF] --check   # Exit 1, wenn veraltet
    python3 tools/gen_devices.py [INF]           # Tabelle nur ausgeben

Ohne ``INF`` wird ``$SDM_INF`` bzw. der Standardpfad der Wine-Installation
(``~/.wine-sena/drive_c/Program Files (x86)/Sena Technologies/
SenaBluetoothDeviceManager/SenaBluetoothDeviceUSB.inf``) verwendet.

Die INF kann ANSI/UTF-8, UTF-16 (mit/ohne BOM) oder "Mojibake" sein (eine
8-Bit-Datei, die fälschlich als UTF-16LE gelesen und als UTF-8 gespeichert
wurde) – alle Varianten werden erkannt.  Es werden nur Fakten übernommen
(VID, PID, INF-Schlüssel, Anzeigename, Marke aus dem Zeilenkommentar).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEVICES_PY = ROOT / "sdm_linux" / "devices.py"
BEGIN_MARKER = "# BEGIN GENERATED MODEL TABLE"
END_MARKER = "# END GENERATED MODEL TABLE"

DEFAULT_INF_PATHS = [
    Path.home() / ".wine-sena/drive_c/Program Files (x86)/Sena Technologies/"
    "SenaBluetoothDeviceManager/SenaBluetoothDeviceUSB.inf",
    Path.home() / ".wine/drive_c/Program Files (x86)/Sena Technologies/"
    "SenaBluetoothDeviceManager/SenaBluetoothDeviceUSB.inf",
]

_MODEL_RE = re.compile(
    r"^\s*%(?P<key>[^%]+)%\s*=\s*[^,]+,\s*USB\\VID_(?P<vid>[0-9A-Fa-f]{4})&PID_(?P<pid>[0-9A-Fa-f]{4})"
    r"(?P<rest>[^;]*)(?:;\s*(?P<comment>.*))?$"
)
_STRING_RE = re.compile(r'^\s*(?P<key>[^=;\s][^=;]*?)\s*=\s*"(?P<val>[^"]*)"')
_SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]")
_DRIVERVER_RE = re.compile(r"^\s*DriverVer\s*=\s*(?P<val>[^;]+?)\s*(?:;.*)?$", re.IGNORECASE)


@dataclass(frozen=True)
class InfModel:
    vid: int
    pid: int
    key: str      # INF-Schlüssel ohne ".DeviceDesc", z. B. "30K"
    name: str     # Anzeigename aus [Strings], z. B. "Sena 30K"
    brand: str    # Marke aus dem Zeilenkommentar, z. B. "Sena"
    dfu: bool     # DFU-/Bootloader-Modus


# ---------------------------------------------------------------------------
# Einlesen / Kodierung
# ---------------------------------------------------------------------------


def _looks_like_mojibake(text: str) -> bool:
    """8-Bit-Text, der als UTF-16LE gelesen wurde, besteht überwiegend aus
    CJK-/Hangul-Zeichen (je zwei ASCII-Bytes ergeben ein Zeichen)."""
    sample = text[:4000]
    if not sample:
        return False
    odd = sum(1 for ch in sample if 0x2000 <= ord(ch) <= 0xFFFF and not ch.isspace())
    return odd > len(sample) * 0.3


def decode_inf_bytes(raw: bytes) -> str:
    """Dekodiert INF-Bytes robust (siehe Moduldoku)."""
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    # UTF-16LE ohne BOM: viele NUL-Bytes an ungeraden Positionen
    if len(raw) > 16 and raw[1::2].count(0) > len(raw) // 4:
        return raw.decode("utf-16-le", "replace")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")
    if _looks_like_mojibake(text):
        # Ursprungsbytes rekonstruieren; ggf. eingebettete UTF-16-Teile
        # (NUL-Bytes) entfernen – INF-Inhalte sind ASCII.
        orig = text.encode("utf-16-le", "surrogatepass")
        return orig.replace(b"\x00", b"").decode("cp1252", "replace")
    return text


def read_inf_text(path: str | os.PathLike) -> str:
    return decode_inf_bytes(Path(path).read_bytes())


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def _brand_from_comment(comment: str | None) -> str:
    if not comment:
        return ""
    comment = comment.strip()
    if "..." in comment:
        return comment.split("...", 1)[0].strip()
    return comment.split()[0] if comment.split() else ""


def _strip_desc(key: str) -> str:
    key = key.strip()
    if key.lower().endswith(".devicedesc"):
        key = key[: -len(".devicedesc")]
    return key


def parse_inf(text: str) -> tuple[list[InfModel], str | None]:
    """Gibt ``(modelle, driver_ver)`` zurück.  Modelle sind nach (VID, PID)
    eindeutig und sortiert; bei Konflikten gewinnt der erste Eintrag."""
    strings: dict[str, str] = {}
    raw_models: list[tuple[str, int, int, str | None]] = []
    driver_ver: str | None = None
    section = ""
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith(";"):
            continue
        m = _SECTION_RE.match(line)
        if m:
            section = m.group("name").strip().lower()
            continue
        if section == "strings":
            m = _STRING_RE.match(line)
            if m:
                strings.setdefault(m.group("key").strip().lower(), m.group("val").strip())
            continue
        if section == "version" and driver_ver is None:
            m = _DRIVERVER_RE.match(line)
            if m:
                driver_ver = m.group("val").strip()
            continue
        m = _MODEL_RE.match(line)
        if m:
            raw_models.append((m.group("key"), int(m.group("vid"), 16), int(m.group("pid"), 16),
                               m.group("comment")))

    models: dict[tuple[int, int], InfModel] = {}
    for key, vid, pid, comment in raw_models:
        if (vid, pid) in models:
            continue
        name = strings.get(key.strip().lower())
        base = _strip_desc(key)
        if name is None:
            name = base
        dfu = base.upper().endswith("DFU") or " DFU" in name.upper() or name.upper().endswith("DFU")
        models[(vid, pid)] = InfModel(vid=vid, pid=pid, key=base, name=name,
                                      brand=_brand_from_comment(comment), dfu=dfu)
    return sorted(models.values(), key=lambda mo: (mo.vid, mo.pid)), driver_ver


# ---------------------------------------------------------------------------
# Ausgabe
# ---------------------------------------------------------------------------


def render_block(models: list[InfModel], driver_ver: str | None, source_name: str) -> str:
    lines = [
        BEGIN_MARKER,
        f"# Erzeugt von tools/gen_devices.py aus {source_name} – nicht von Hand ändern.",
        f"INF_DRIVER_VER: str | None = {driver_ver!r}",
        "",
        "# (vid, pid, inf_key, name, brand, dfu)",
        "_RAW_MODELS: tuple[tuple[int, int, str, str, str, bool], ...] = (",
    ]
    for m in models:
        lines.append(
            f"    (0x{m.vid:04X}, 0x{m.pid:04X}, {m.key!r}, {m.name!r}, {m.brand!r}, {m.dfu!r}),"
        )
    lines += [")", END_MARKER]
    return "\n".join(lines)


def replace_block(source: str, block: str) -> str:
    start = source.find(BEGIN_MARKER)
    end = source.find(END_MARKER)
    if start < 0 or end < 0 or end < start:
        raise ValueError(f"Marker {BEGIN_MARKER!r}/{END_MARKER!r} nicht gefunden")
    end += len(END_MARKER)
    return source[:start] + block + source[end:]


def find_default_inf() -> Path | None:
    env = os.environ.get("SDM_INF")
    if env:
        return Path(env)
    for p in DEFAULT_INF_PATHS:
        if p.is_file():
            return p
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("inf", nargs="?", help="Pfad zur SenaBluetoothDeviceUSB.inf")
    ap.add_argument("--target", default=str(DEVICES_PY), help="zu aktualisierende devices.py")
    grp = ap.add_mutually_exclusive_group()
    grp.add_argument("--write", action="store_true", help="Tabelle in devices.py schreiben")
    grp.add_argument("--check", action="store_true", help="nur prüfen, ob devices.py aktuell ist")
    args = ap.parse_args(argv)

    inf = Path(args.inf) if args.inf else find_default_inf()
    if inf is None or not inf.is_file():
        print("INF nicht gefunden – Pfad angeben oder SDM_INF setzen.", file=sys.stderr)
        return 2
    models, driver_ver = parse_inf(read_inf_text(inf))
    if not models:
        print(f"Keine USB-Modelle in {inf} gefunden.", file=sys.stderr)
        return 1
    block = render_block(models, driver_ver, "SenaBluetoothDeviceUSB.inf")

    if not (args.write or args.check):
        print(block)
        print(f"# {len(models)} Einträge", file=sys.stderr)
        return 0

    target = Path(args.target)
    current = target.read_text(encoding="utf-8")
    updated = replace_block(current, block)
    if args.check:
        if updated != current:
            print(f"{target} ist veraltet – 'tools/gen_devices.py --write' ausführen.", file=sys.stderr)
            return 1
        print(f"{target} ist aktuell ({len(models)} Einträge).")
        return 0
    if updated != current:
        target.write_text(updated, encoding="utf-8")
        print(f"{target} aktualisiert ({len(models)} Einträge, DriverVer {driver_ver}).")
    else:
        print(f"{target} war bereits aktuell ({len(models)} Einträge).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
