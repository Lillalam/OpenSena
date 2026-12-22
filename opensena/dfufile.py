#!/usr/bin/env python3
"""CSR-/Sena-DFU-Firmwaredateien prüfen, zerlegen und neu packen.

Das Format wurde aus ``DFUEngine.dll`` (CSR BlueSuite 2.3.0.15, so wie der
Sena Bluetooth Device Manager sie mitliefert) rekonstruiert. Siehe
``research/dfu-format.md``. Dieses Modul braucht nur die Standardbibliothek und
spricht nie ein Gerät an.

Dateiaufbau (alle Mehrbyte-Zahlen Little-Endian)::

    +-------------------------------+  Offset 0
    | CSR-Header (header_length B.) |  "CSR-dfu1"/"CSR-dfu2", Version, ...
    +-------------------------------+
    | Sektion 0 .. Sektion 4        |  Längen stehen im Header (0x50..0x63)
    +-------------------------------+
    | Unicode-Kommentar (UTF-16LE)  |  Länge im Header (0x64), nur bei Headerlänge >= 0x68
    +-------------------------------+
    | (unbekannte Restbytes)        |  bei echten Dateien nicht gesehen, bleiben erhalten
    +-------------------------------+
    | innerer CRC (4 Bytes)         |  CRC über alles davor
    +-------------------------------+  <- Ende des "Inhalts"; nur das geht an das Gerät
    | DFU-Suffix (16 Bytes)         |  bcdDevice, idProduct, idVendor, bcdDFU, "UFD", bLength, dwCRC
    +-------------------------------+

Beide CRCs: reflektierte CRC-32 (Polynom 0xEDB88320), Startwert 0xFFFFFFFF,
**ohne** abschließendes XOR (wie USB-DFU 1.0 und ``CRC.cpp`` der DLL).

Kommandozeile::

    python3 -m opensena.dfufile info    DATEI [--json]
    python3 -m opensena.dfufile extract DATEI -o VERZEICHNIS
    python3 -m opensena.dfufile rebuild QUELLE -o AUSGABE [--section N=DATEI] [--comment TEXT] ...
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import math
import struct
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

__all__ = [
    "crc32_dfu",
    "crc32_dfu_reference",
    "DfuSuffix",
    "CsrHeader",
    "Section",
    "Finding",
    "DllVerdict",
    "DfuFile",
    "SenaContainer",
    "dll_check",
    "dll_csr_valid",
    "build_csr_dfu",
    "build_plain_dfu",
    "assemble_csr",
    "finalize_dfu",
    "dll_ascii_comment",
    "main",
]

# --------------------------------------------------------------------------
# Konstanten (Adressen beziehen sich auf DFUEngine.dll, Image-Basis 0x10000000)
# --------------------------------------------------------------------------

SUFFIX_LEN = 16                     # DFU-Suffix; die DLL entfernt immer genau 16 Bytes
SUFFIX_FORMAT = "<HHHH3sBI"         # bcdDevice, idProduct, idVendor, bcdDFU, ucDfuSignature, bLength, dwCRC
SUFFIX_SIGNATURE = b"UFD"           # Bytefolge in der Datei (0x100353bc)
BCD_DFU_1_0 = 0x0100                # einzige akzeptierte bcdDFU (0x100097d5)

CSR_MAGICS = (b"CSR-dfu1", b"CSR-dfu2")   # 0x10035448 / 0x10035450
CSR_HEADER_READ_MAX = 0x3C8         # die DLL liest höchstens so viele Header-Bytes (0x10009dc0)
CSR_HEADER_MIN = 0x10               # Mindest-Headerlänge (0x10009fb3)
CSR_HEADER_V1_LEN = 0x64            # Header ohne Unicode-Kommentarfeld
CSR_HEADER_V2_MIN = 0x68            # ab hier existiert das Feld bei 0x64 (0x1000a1f9)
CSR_SECTION_COUNT = 5
OFF_MAGIC = 0x00
OFF_VERSION = 0x08                  # u16, muss >= 1 sein
OFF_TOTAL_LENGTH = 0x0A             # u32 (unausgerichtet), Semantik unsicher, siehe Doku
OFF_HEADER_LENGTH = 0x0E            # u16
OFF_ASCII_COMMENT = 0x10            # 64 Bytes ASCII, mit Leerzeichen aufgefüllt
ASCII_COMMENT_LEN = 0x40
OFF_SECTION_LENGTHS = 0x50          # 5 x u32 (0x10009cc0)
OFF_UNICODE_COMMENT_LEN = 0x64      # u32, Länge des UTF-16LE-Kommentars in Bytes
INNER_CRC_LEN = 4

SENA_30K_VID = 0x092B
SENA_30K_PID = 0x3111
CSR_VID = 0x0A12

# DFUEngine::ResultCode-Werte, die beim Laden einer Datei vorkommen
RC_OK = 0x00
RC_FILE_CREATE = 0x09     # Datei konnte nicht angelegt werden (Speichern)
RC_FILE_OPEN = 0x0A       # Datei konnte nicht geöffnet werden
RC_FILE_TOO_SHORT = 0x0B  # Datei <= 16 Bytes
RC_FILE_INVALID = 0x0C    # Suffix ungültig (bLength/Signatur/bcdDFU)
RC_FILE_READ = 0x0D       # Lesefehler
RC_FILE_CORRUPT = 0x0E    # dwCRC passt nicht
RC_WRONG_VENDOR = 0x0F    # nur als Meldungstext vorhanden, in der DLL nicht erzeugt gefunden
RC_WRONG_PRODUCT = 0x10   # dito

RESULT_TEXT = {
    RC_OK: "Datei geladen.",
    RC_FILE_CREATE: "Datei konnte nicht angelegt werden.",
    RC_FILE_OPEN: "Datei konnte nicht zum Lesen geöffnet werden.",
    RC_FILE_TOO_SHORT: "Datei ist zu kurz für eine Firmware-Datei (<= 16 Bytes).",
    RC_FILE_INVALID: "Keine gültige Firmware-Datei: DFU-Suffix ungültig (bLength, Signatur 'UFD' oder bcdDFU 0x0100).",
    RC_FILE_READ: "Datei konnte nicht gelesen werden.",
    RC_FILE_CORRUPT: "Keine gültige Firmware-Datei: dwCRC im DFU-Suffix stimmt nicht (Datei beschädigt).",
    RC_WRONG_VENDOR: "Datei ist für das Produkt eines anderen Herstellers.",
    RC_WRONG_PRODUCT: "Datei ist für ein anderes Produkt.",
}

# Sena-Container ("long header", Beschreibung aus masterX244/SenaFirmwareUtils,
# NICHT an der DLL verifiziert): Magie liegt bei Offset 24.
SENA_CONTAINER_MAGIC = bytes((0x19, 0x28, 0xC5, 0xE6))
SENA_SHORT_RECORD_LEN = 32
SENA_LONG_RECORD_LEN = 312

MANIFEST_NAME = "manifest.json"
MANIFEST_FORMAT = "opensena-dfu-extract"
OLD_MANIFEST_FORMAT = "sdm-linux-dfu-extract"      # bis 0.1.0-beta.3
MANIFEST_VERSION = 1


# --------------------------------------------------------------------------
# CRC
# --------------------------------------------------------------------------

def _make_crc_table() -> tuple[int, ...]:
    table = []
    for n in range(256):
        c = n
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if c & 1 else c >> 1
        table.append(c)
    return tuple(table)


_CRC_TABLE = _make_crc_table()


def crc32_dfu(data: bytes | bytearray | memoryview, state: int = 0xFFFFFFFF) -> int:
    """CRC wie die DLL: reflektiert, Startwert 0xFFFFFFFF, kein Final-XOR.

    ``state`` erlaubt fortlaufende Berechnung: ``crc32_dfu(b, crc32_dfu(a)) == crc32_dfu(a + b)``.
    Entspricht ``zlib.crc32(data) ^ 0xFFFFFFFF``.
    """
    return zlib.crc32(data, state ^ 0xFFFFFFFF) ^ 0xFFFFFFFF


def crc32_dfu_reference(data: bytes | bytearray | memoryview, state: int = 0xFFFFFFFF) -> int:
    """Tabellen-Implementierung wie in der DLL (0x10001d50), langsam; für Tests."""
    crc = state & 0xFFFFFFFF
    for byte in bytes(data):
        crc = (crc >> 8) ^ _CRC_TABLE[(crc ^ byte) & 0xFF]
    return crc


# --------------------------------------------------------------------------
# Datenstrukturen
# --------------------------------------------------------------------------

@dataclass
class DfuSuffix:
    """DFU-Suffix nach USB-DFU 1.0 (letzte 16 Bytes der Datei)."""

    bcd_device: int = 0xFFFF
    id_product: int = 0xFFFF
    id_vendor: int = 0xFFFF
    bcd_dfu: int = BCD_DFU_1_0
    signature: bytes = SUFFIX_SIGNATURE
    length: int = SUFFIX_LEN
    crc: int = 0

    @classmethod
    def from_bytes(cls, raw: bytes) -> "DfuSuffix":
        if len(raw) != SUFFIX_LEN:
            raise ValueError(f"DFU-Suffix muss {SUFFIX_LEN} Bytes haben, nicht {len(raw)}")
        dev, prod, ven, bcd, sig, blen, crc = struct.unpack(SUFFIX_FORMAT, raw)
        return cls(dev, prod, ven, bcd, sig, blen, crc)

    def body_bytes(self) -> bytes:
        """Die ersten 12 Bytes (alles außer dwCRC); gehen mit in den dwCRC ein."""
        return self.to_bytes()[:12]

    def to_bytes(self, crc: int | None = None) -> bytes:
        return struct.pack(
            SUFFIX_FORMAT,
            self.bcd_device & 0xFFFF,
            self.id_product & 0xFFFF,
            self.id_vendor & 0xFFFF,
            self.bcd_dfu & 0xFFFF,
            bytes(self.signature)[:3].ljust(3, b"\0"),
            self.length & 0xFF,
            (self.crc if crc is None else crc) & 0xFFFFFFFF,
        )

    def to_dict(self) -> dict:
        return {
            "bcdDevice": self.bcd_device,
            "idProduct": self.id_product,
            "idVendor": self.id_vendor,
            "bcdDFU": self.bcd_dfu,
            "ucDfuSignature": self.signature.decode("latin-1"),
            "bLength": self.length,
            "dwCRC": self.crc,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "DfuSuffix":
        return cls(
            bcd_device=int(d["bcdDevice"]),
            id_product=int(d["idProduct"]),
            id_vendor=int(d["idVendor"]),
            bcd_dfu=int(d.get("bcdDFU", BCD_DFU_1_0)),
            signature=str(d.get("ucDfuSignature", "UFD")).encode("latin-1"),
            length=int(d.get("bLength", SUFFIX_LEN)),
            crc=int(d.get("dwCRC", 0)),
        )


def _u16(buf: bytes, off: int) -> int:
    return struct.unpack_from("<H", buf, off)[0]


def _u32(buf: bytes, off: int) -> int:
    return struct.unpack_from("<I", buf, off)[0]


@dataclass
class CsrHeader:
    """Innerer CSR-Header ("CSR-dfu1"/"CSR-dfu2").

    ``raw`` enthält die Header-Bytes so, wie sie in der Datei stehen (``header_length``
    Bytes, ggf. weniger, falls die Datei abgeschnitten ist). Unbekannte Bereiche
    (insbesondere 0x68..header_length) werden beim Neuschreiben unverändert übernommen.
    """

    magic: bytes
    version: int
    total_length: int
    header_length: int
    ascii_comment: bytes
    section_lengths: list[int]
    unicode_comment_length: int | None
    raw: bytes = b""

    @classmethod
    def parse(cls, content: bytes) -> "CsrHeader | None":
        """Header wie die DLL lesen (0x10009dc0): 16 Bytes, dann min(Headerlänge, 0x3c8)
        Bytes; was jenseits der Headerlänge liegt, gilt als 0. ``None`` bei < 16 Bytes."""
        if len(content) < CSR_HEADER_MIN:
            return None
        hl = _u16(content, OFF_HEADER_LENGTH)
        view = content[: min(hl, CSR_HEADER_READ_MAX)].ljust(CSR_HEADER_READ_MAX, b"\0")
        lengths = [_u32(view, OFF_SECTION_LENGTHS + 4 * i) for i in range(CSR_SECTION_COUNT)]
        ucl = _u32(view, OFF_UNICODE_COMMENT_LEN) if hl >= CSR_HEADER_V2_MIN else None
        return cls(
            magic=bytes(view[OFF_MAGIC:OFF_MAGIC + 8]),
            version=_u16(view, OFF_VERSION),
            total_length=_u32(view, OFF_TOTAL_LENGTH),
            header_length=hl,
            ascii_comment=bytes(view[OFF_ASCII_COMMENT:OFF_ASCII_COMMENT + ASCII_COMMENT_LEN]),
            section_lengths=lengths,
            unicode_comment_length=ucl,
            raw=bytes(content[:hl]),
        )

    def to_bytes(self) -> bytes:
        """Header mit den aktuellen Feldwerten serialisieren (Länge = header_length)."""
        hl = self.header_length
        if hl < CSR_HEADER_MIN:
            raise ValueError(f"Headerlänge {hl} < {CSR_HEADER_MIN}")
        if hl > 0xFFFF:
            raise ValueError("Headerlänge passt nicht in 16 Bit")
        buf = bytearray(self.raw[:hl].ljust(hl, b"\0"))

        def put(off: int, fmt: str, value) -> bool:
            size = struct.calcsize(fmt)
            if off + size > hl:
                return False
            struct.pack_into(fmt, buf, off, value)
            return True

        put(OFF_MAGIC, "8s", bytes(self.magic)[:8].ljust(8, b"\0"))
        put(OFF_VERSION, "<H", self.version & 0xFFFF)
        put(OFF_TOTAL_LENGTH, "<I", self.total_length & 0xFFFFFFFF)
        put(OFF_HEADER_LENGTH, "<H", hl)
        ac = bytes(self.ascii_comment)[:ASCII_COMMENT_LEN].ljust(ASCII_COMMENT_LEN, b" ")
        if not put(OFF_ASCII_COMMENT, f"{ASCII_COMMENT_LEN}s", ac):
            if any(c not in (0x00, 0x20) for c in ac):
                raise ValueError("ASCII-Kommentar passt nicht in einen so kurzen Header")
        if len(self.section_lengths) != CSR_SECTION_COUNT:
            raise ValueError(f"genau {CSR_SECTION_COUNT} Sektionslängen erwartet")
        for i, n in enumerate(self.section_lengths):
            if not 0 <= n <= 0xFFFFFFFF:
                raise ValueError(f"Sektion {i}: Länge {n} passt nicht in 32 Bit")
            if not put(OFF_SECTION_LENGTHS + 4 * i, "<I", n) and n:
                raise ValueError(f"Headerlänge {hl} zu klein für Sektionslänge {i}")
        if hl >= CSR_HEADER_V2_MIN:
            put(OFF_UNICODE_COMMENT_LEN, "<I", (self.unicode_comment_length or 0) & 0xFFFFFFFF)
        elif self.unicode_comment_length:
            raise ValueError("Unicode-Kommentar braucht eine Headerlänge >= 0x68")
        return bytes(buf)

    @property
    def sections_total(self) -> int:
        return sum(self.section_lengths)

    def ascii_comment_text(self) -> str:
        return self.ascii_comment.split(b"\0", 1)[0].decode("latin-1").rstrip()

    def to_dict(self) -> dict:
        return {
            "magic": self.magic.decode("latin-1"),
            "version": self.version,
            "total_length": self.total_length,
            "header_length": self.header_length,
            "ascii_comment": self.ascii_comment_text(),
            "section_lengths": list(self.section_lengths),
            "unicode_comment_length": self.unicode_comment_length,
        }


@dataclass
class Section:
    index: int
    offset: int            # Offset im Inhalt = Offset in der Datei
    length: int            # Länge laut Header
    data: bytes            # tatsächlich vorhandene Bytes (kürzer, falls abgeschnitten)

    @property
    def truncated(self) -> bool:
        return len(self.data) < self.length

    @property
    def crc32(self) -> int:
        return zlib.crc32(self.data) & 0xFFFFFFFF

    @property
    def kind(self) -> str:
        return describe_blob(self.data)

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "offset": self.offset,
            "length": self.length,
            "present": len(self.data),
            "crc32": self.crc32,
            "sha256": hashlib.sha256(self.data).hexdigest(),
            "kind": self.kind,
            "head_hex": self.data[:16].hex(),
        }


@dataclass
class Finding:
    level: str      # "fehler" | "warnung" | "info"
    code: str
    message: str

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclass
class DllVerdict:
    """Was ``DFUEngine::IsDFUFileValid(path)`` sagen würde.

    ``state`` entspricht dem Feld, das die DLL im Datei-Info-Cache ablegt
    (0x1000d55e..0x1000d570): 0 = Laden fehlgeschlagen, 1 = DFU-Suffix + dwCRC ok,
    2 = zusätzlich gültiger CSR-Header mit innerem CRC. ``IsDFUFileValid`` liefert
    ``state != 0``.
    """

    state: int
    code: int
    message: str
    csr_valid: bool

    @property
    def is_valid(self) -> bool:
        return self.state != 0

    def to_dict(self) -> dict:
        return {
            "IsDFUFileValid": self.is_valid,
            "state": self.state,
            "result_code": self.code,
            "message": self.message,
            "csr_valid": self.csr_valid,
        }


# --------------------------------------------------------------------------
# Prüflogik exakt wie die DLL
# --------------------------------------------------------------------------

def dll_csr_valid(content: bytes) -> bool:
    """DFUFile2-Prüfung (0x10009e50) auf dem Inhalt (Datei ohne die letzten 16 Bytes)."""
    if len(content) < CSR_HEADER_MIN:
        return False                                   # 16-Byte-Lesen schlägt fehl
    hl = _u16(content, OFF_HEADER_LENGTH)
    if len(content) < min(hl, CSR_HEADER_READ_MAX):
        return False                                   # zweites Lesen schlägt fehl
    if content[:8] not in CSR_MAGICS:
        return False
    if _u16(content, OFF_VERSION) < 1:
        return False
    if hl < CSR_HEADER_MIN:
        return False
    if len(content) < INNER_CRC_LEN:
        return False
    stored = _u32(content, len(content) - INNER_CRC_LEN)
    return stored == crc32_dfu(memoryview(content)[: len(content) - INNER_CRC_LEN])


def dll_check(data: bytes) -> DllVerdict:
    """DFUFile::Load (0x10009540) + Zustandsberechnung von IsDFUFileValid nachbilden."""
    size = len(data)
    if size <= SUFFIX_LEN:
        return DllVerdict(0, RC_FILE_TOO_SHORT, RESULT_TEXT[RC_FILE_TOO_SHORT], False)
    suffix = DfuSuffix.from_bytes(data[-SUFFIX_LEN:])
    if (
        suffix.length < SUFFIX_LEN
        or size < suffix.length
        or suffix.signature != SUFFIX_SIGNATURE
        or suffix.bcd_dfu != BCD_DFU_1_0
    ):
        return DllVerdict(0, RC_FILE_INVALID, RESULT_TEXT[RC_FILE_INVALID], False)
    if crc32_dfu(memoryview(data)[: size - 4]) != suffix.crc:
        return DllVerdict(0, RC_FILE_CORRUPT, RESULT_TEXT[RC_FILE_CORRUPT], False)
    csr_ok = dll_csr_valid(data[: size - SUFFIX_LEN])
    return DllVerdict(2 if csr_ok else 1, RC_OK, RESULT_TEXT[RC_OK], csr_ok)


def dll_ascii_comment(text: str) -> bytes:
    """ASCII-Feld so füllen wie SetDFUFileComment (0x1000a4b0): 64 UTF-16-Einheiten,
    alles außerhalb 0x20..0x7e wird zum Leerzeichen, Rest mit Leerzeichen aufgefüllt."""
    units = struct.unpack(f"<{len(text.encode('utf-16-le')) // 2}H", text.encode("utf-16-le"))
    out = bytearray()
    for i in range(ASCII_COMMENT_LEN):
        c = units[i] if i < len(units) else 0x20
        out.append(c if 0x20 <= c < 0x7F else 0x20)
    return bytes(out)


# --------------------------------------------------------------------------
# Hilfen
# --------------------------------------------------------------------------

def _entropy(data: bytes) -> float:
    if not data:
        return 0.0
    counts = [0] * 256
    for b in data:
        counts[b] += 1
    n = len(data)
    return -sum(c / n * math.log2(c / n) for c in counts if c)


def describe_blob(data: bytes) -> str:
    """Grobe Inhaltsbeschreibung einer Sektion (nur Heuristik)."""
    if not data:
        return "leer"
    if data.startswith(b"CSRbcfw1"):
        ver = f", Version-Feld @0x12 = {_u16(data, 0x12)}" if len(data) >= 0x14 else ""
        return f"CSR-BlueCore-Firmwaresegment ('CSRbcfw1'{ver})"
    if data[:8] in CSR_MAGICS:
        return "verschachtelter CSR-DFU-Header"
    if data.count(data[0]) == len(data):
        return f"konstant 0x{data[0]:02x}"
    sample = data[: 1 << 20]
    return f"unbekannt (Entropie {_entropy(sample):.2f} Bit/Byte)"


def _parse_int(text: str) -> int:
    return int(text, 0)


def _hex16(v: int) -> str:
    return f"0x{v:04x}"


# --------------------------------------------------------------------------
# Sena-Container (nur erkennen/auflisten)
# --------------------------------------------------------------------------

@dataclass
class SenaRecord:
    index: int
    offset: int
    length: int
    name: str
    md5: bytes
    raw: bytes

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "offset": self.offset,
            "length": self.length,
            "name": self.name,
            "md5": self.md5.hex(),
        }


@dataclass
class SenaContainer:
    """Sena-Firmwarecontainer mit "long header" (Aufbau laut SenaFirmwareUtils,
    in diesem Projekt nicht an einer echten Datei verifiziert)."""

    version: str
    product_id: int
    records: list[SenaRecord]

    @classmethod
    def parse(cls, data: bytes) -> "SenaContainer | None":
        if len(data) < 36 or data[24:28] != SENA_CONTAINER_MAGIC:
            return None
        version = data[0:24].split(b"\0", 1)[0].decode("latin-1", "replace")
        product_id = _u32(data, 28)
        count = _u32(data, 32)
        base = 36 + SENA_SHORT_RECORD_LEN * count
        if count == 0 or count > 4096 or base + SENA_LONG_RECORD_LEN * count > len(data):
            return None
        records = []
        for i in range(count):
            r = data[base + i * SENA_LONG_RECORD_LEN: base + (i + 1) * SENA_LONG_RECORD_LEN]
            off, length = _u32(r, 8), _u32(r, 12)
            if off + length > len(data):
                return None
            name = r[168:296].split(b"\0", 1)[0].decode("latin-1", "replace")
            records.append(SenaRecord(i, off, length, name, r[296:312], r))
        return cls(version, product_id, records)

    def module(self, data: bytes, rec: SenaRecord) -> bytes:
        return data[rec.offset: rec.offset + rec.length]


# --------------------------------------------------------------------------
# Hauptklasse
# --------------------------------------------------------------------------

class DfuFile:
    """Eine geparste DFU-Datei. Wirft beim Parsen nie wegen Formatfehlern;
    Probleme stehen in :attr:`verdict` und :meth:`findings`."""

    def __init__(self, data: bytes, name: str = "<bytes>"):
        self.data = bytes(data)
        self.name = name
        self.verdict = dll_check(self.data)
        self.suffix: DfuSuffix | None = (
            DfuSuffix.from_bytes(self.data[-SUFFIX_LEN:]) if len(self.data) >= SUFFIX_LEN else None
        )
        self.content: bytes = self.data[:-SUFFIX_LEN] if len(self.data) > SUFFIX_LEN else b""
        self.header: CsrHeader | None = None
        if self.content[:8] in CSR_MAGICS:
            self.header = CsrHeader.parse(self.content)
        self.container = SenaContainer.parse(self.data)

    # -- Laden -------------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path) -> "DfuFile":
        p = Path(path)
        return cls(p.read_bytes(), name=str(p))

    # -- abgeleitete Werte -------------------------------------------------
    @property
    def has_csr_header(self) -> bool:
        return self.header is not None

    @property
    def computed_suffix_crc(self) -> int | None:
        if len(self.data) < 4:
            return None
        return crc32_dfu(memoryview(self.data)[:-4])

    @property
    def stored_inner_crc(self) -> int | None:
        if len(self.content) < INNER_CRC_LEN:
            return None
        return _u32(self.content, len(self.content) - INNER_CRC_LEN)

    @property
    def computed_inner_crc(self) -> int | None:
        if len(self.content) < INNER_CRC_LEN:
            return None
        return crc32_dfu(memoryview(self.content)[:-INNER_CRC_LEN])

    @property
    def body_end(self) -> int:
        """Ende des Bereichs vor dem inneren CRC."""
        return max(0, len(self.content) - INNER_CRC_LEN)

    @property
    def sections(self) -> list[Section]:
        if not self.header:
            return []
        out, off = [], self.header.header_length
        for i, n in enumerate(self.header.section_lengths):
            out.append(Section(i, off, n, self.content[off: min(off + n, self.body_end)]))
            off += n
        return out

    @property
    def comment_offset(self) -> int | None:
        if not self.header:
            return None
        return self.header.header_length + self.header.sections_total

    @property
    def unicode_comment(self) -> bytes:
        if not self.header or not self.header.unicode_comment_length:
            return b""
        off = self.comment_offset
        return self.content[off: min(off + self.header.unicode_comment_length, self.body_end)]

    @property
    def trailer(self) -> bytes:
        """Bytes zwischen Kommentarende und innerem CRC (normalerweise leer)."""
        if not self.header:
            return b""
        end = self.comment_offset + (self.header.unicode_comment_length or 0)
        return self.content[end: self.body_end] if end < self.body_end else b""

    def dll_comment(self) -> str:
        """Kommentar wie DFUFile2::GetComment (0x1000a180)."""
        if not self.verdict.csr_valid or not self.header:
            return ""
        h = self.header
        if h.header_length >= CSR_HEADER_V2_MIN and h.unicode_comment_length:
            off, n = self.comment_offset, h.unicode_comment_length
            if off + n > len(self.content):
                return ""                       # Lesefehler -> leerer Kommentar
            units = n // 2
            return self.content[off: off + 2 * units].decode("utf-16-le", "replace").rstrip()
        return h.ascii_comment_text()

    def total_length_relation(self) -> str:
        if not self.header:
            return "-"
        t = self.header.total_length
        rel = []
        if t == len(self.content):
            rel.append("Inhaltslänge inkl. innerem CRC")
        if t == len(self.content) - INNER_CRC_LEN:
            rel.append("Inhaltslänge ohne inneren CRC")
        if t == len(self.data):
            rel.append("Dateigröße")
        return " / ".join(rel) if rel else "passt zu keiner bekannten Länge"

    # -- Befunde -----------------------------------------------------------
    def findings(self, expect_vid: int | None = None, expect_pid: int | None = None) -> list[Finding]:
        f: list[Finding] = []
        v = self.verdict
        if self.container:
            f.append(Finding("info", "sena-container",
                             f"Sena-Container erkannt ({len(self.container.records)} Module); "
                             "das ist selbst keine DFU-Datei. Module mit 'extract' auspacken."))
        if not v.is_valid:
            f.append(Finding("fehler", f"dll-0x{v.code:02x}", v.message))
        else:
            f.append(Finding("info", "dll-ok",
                             "DFUEngine.dll würde die Datei akzeptieren (IsDFUFileValid = wahr)."))
        s = self.suffix
        if s and v.code not in (RC_FILE_TOO_SHORT,):
            if s.length > SUFFIX_LEN and s.length <= len(self.data):
                f.append(Finding("warnung", "suffix-blength",
                                 f"bLength = {s.length} > 16: die DLL entfernt trotzdem nur 16 Bytes; "
                                 "die zusätzlichen Suffix-Bytes landen im Inhalt und würden zum Gerät geschickt."))
            if expect_vid is not None and s.id_vendor not in (expect_vid, 0xFFFF):
                f.append(Finding("warnung", "suffix-vid",
                                 f"idVendor {_hex16(s.id_vendor)} != erwartet {_hex16(expect_vid)} "
                                 "(die DLL vergleicht das nicht; das Gerät sieht das Suffix nicht)."))
            if expect_pid is not None and s.id_product not in (expect_pid, 0xFFFF):
                f.append(Finding("warnung", "suffix-pid",
                                 f"idProduct {_hex16(s.id_product)} != erwartet {_hex16(expect_pid)}."))
        if not v.is_valid:
            return f
        if not self.header:
            f.append(Finding("warnung", "kein-csr-header",
                             "Kein 'CSR-dfu1'/'CSR-dfu2'-Header. Die DLL akzeptiert die Datei trotzdem "
                             "(Zustand 1), aber ein BlueCore-Bootloader erwartet diesen Header vermutlich."))
            return f
        h = self.header
        if not v.csr_valid:
            reasons = []
            if h.version < 1:
                reasons.append("Version < 1")
            if h.header_length < CSR_HEADER_MIN:
                reasons.append("Headerlänge < 16")
            if len(self.content) < min(h.header_length, CSR_HEADER_READ_MAX):
                reasons.append("Datei kürzer als Header")
            if self.stored_inner_crc != self.computed_inner_crc:
                reasons.append(f"innerer CRC 0x{self.stored_inner_crc or 0:08x} != berechnet "
                               f"0x{self.computed_inner_crc or 0:08x}")
            f.append(Finding("warnung", "csr-ungueltig",
                             "CSR-Prüfung der DLL schlägt fehl (" + ", ".join(reasons or ["?"]) + "). "
                             "IsDFUFileValid bleibt wahr, das Gerät wird die Datei aber vermutlich ablehnen."))
        if h.magic == b"CSR-dfu1" and h.version >= 2:
            f.append(Finding("info", "magie-version", "Magie 'CSR-dfu1' mit Version >= 2 (ungewöhnlich)."))
        if h.version > 2:
            f.append(Finding("warnung", "version", f"Header-Version {h.version} > 2 ist unbekannt."))
        if h.header_length > CSR_HEADER_READ_MAX:
            f.append(Finding("warnung", "header-lang",
                             f"Headerlänge 0x{h.header_length:x} > 0x3c8: die DLL liest nur die ersten 0x3c8 Bytes."))
        if h.header_length < CSR_HEADER_V1_LEN:
            f.append(Finding("warnung", "header-kurz",
                             f"Headerlänge 0x{h.header_length:x} < 0x64: Sektionslängen liegen außerhalb des "
                             "Headers und gelten für die DLL als 0."))
        if h.unicode_comment_length and h.unicode_comment_length % 2:
            f.append(Finding("warnung", "kommentar-ungerade", "Unicode-Kommentarlänge ist ungerade."))
        needed = h.header_length + h.sections_total + (h.unicode_comment_length or 0)
        if needed > self.body_end:
            f.append(Finding("fehler", "sektionen-zu-lang",
                             f"Header + Sektionen + Kommentar = {needed} Bytes, vor dem inneren CRC sind aber "
                             f"nur {self.body_end} Bytes vorhanden (die DLL prüft das nicht)."))
        elif needed < self.body_end:
            f.append(Finding("warnung", "unbekannter-rest",
                             f"{self.body_end - needed} unbekannte Bytes zwischen Kommentarende und innerem CRC "
                             "(evtl. Signatur?). Sie bleiben beim Neubau erhalten."))
        rel = self.total_length_relation()
        if rel == "passt zu keiner bekannten Länge":
            f.append(Finding("warnung", "gesamtlaenge",
                             f"Gesamtlängen-Feld (0x0a) = {h.total_length} passt weder zur Inhalts- noch zur "
                             "Dateigröße."))
        else:
            f.append(Finding("info", "gesamtlaenge", f"Gesamtlängen-Feld (0x0a) = {rel}."))
        for sec in self.sections:
            if sec.data.startswith(b"CSRbcfw1"):
                f.append(Finding("info", f"sektion-{sec.index}",
                                 f"Sektion {sec.index} ist ein CSR-BlueCore-Firmwaresegment ('CSRbcfw1')."))
        f.append(Finding("info", "signatur",
                         "Die DLL prüft keine Signatur. Ob/wo die Datei signiert ist, ist unbekannt; "
                         "geänderte Sektionen machen eine vorhandene Signatur ungültig."))
        return f

    # -- Ausgabe -----------------------------------------------------------
    def to_dict(self, expect_vid: int | None = None, expect_pid: int | None = None) -> dict:
        d: dict = {
            "file": self.name,
            "size": len(self.data),
            "sha256": hashlib.sha256(self.data).hexdigest(),
            "dll": self.verdict.to_dict(),
            "suffix": self.suffix.to_dict() if self.suffix else None,
            "suffix_crc_computed": self.computed_suffix_crc,
            "content_length": len(self.content),
            "csr_header": self.header.to_dict() if self.header else None,
        }
        if self.header:
            d.update({
                "inner_crc_stored": self.stored_inner_crc,
                "inner_crc_computed": self.computed_inner_crc,
                "total_length_relation": self.total_length_relation(),
                "sections": [s.to_dict() for s in self.sections],
                "unicode_comment": self.unicode_comment.decode("utf-16-le", "replace").rstrip(),
                "dll_comment": self.dll_comment(),
                "trailer_length": len(self.trailer),
            })
        if self.container:
            d["sena_container"] = {
                "version": self.container.version,
                "product_id": self.container.product_id,
                "records": [
                    {**r.to_dict(),
                     "is_dfu": dll_check(self.container.module(self.data, r)).is_valid}
                    for r in self.container.records
                ],
            }
        d["findings"] = [x.to_dict() for x in self.findings(expect_vid, expect_pid)]
        return d

    # -- Neubau --------------------------------------------------------------
    def rebuild(
        self,
        *,
        sections: dict[int, bytes] | None = None,
        unicode_comment: bytes | None = None,
        ascii_comment: bytes | None = None,
        comment_text: str | None = None,
        trailer: bytes | None = None,
        payload: bytes | None = None,
        suffix: DfuSuffix | None = None,
        total_length_mode: str = "delta",
        header: CsrHeader | None = None,
    ) -> bytes:
        """Datei mit geänderten Teilen neu bauen; alle Prüfsummen werden neu berechnet.

        * ``sections``: {Index: neue Bytes}; nicht genannte Sektionen bleiben gleich.
        * ``comment_text``: Kommentar wie SetDFUFileComment setzen (ASCII-Feld + UTF-16LE,
          Version >= 2, Header auf 0x3c8 erweitern).
        * ``payload``: nur für Dateien ohne CSR-Header – ersetzt den kompletten Inhalt.
        * ``total_length_mode``: ``delta`` (Feld um die Größenänderung anpassen, wie die DLL),
          ``content`` (= Inhaltslänge inkl. innerem CRC) oder ``keep``.
        Ohne Änderungen ist das Ergebnis byte-identisch zur Eingabe (sofern die Eingabe gültig war).
        """
        sfx = dataclasses.replace(suffix or self.suffix or DfuSuffix())
        if not self.header and header is None:
            if sections or unicode_comment is not None or comment_text is not None or ascii_comment is not None:
                raise ValueError("Datei hat keinen CSR-Header: nur --payload ist möglich")
            return finalize_dfu(self.content if payload is None else payload, sfx)
        if payload is not None:
            raise ValueError("payload ist nur für Dateien ohne CSR-Header gedacht")
        h = dataclasses.replace(header or self.header)
        h.section_lengths = list(h.section_lengths)
        secs = [s.data for s in self.sections] if self.header else [b""] * CSR_SECTION_COUNT
        for i, blob in (sections or {}).items():
            if not 0 <= i < CSR_SECTION_COUNT:
                raise ValueError(f"Sektionsindex {i} außerhalb 0..{CSR_SECTION_COUNT - 1}")
            secs[i] = bytes(blob)
        ucom = self.unicode_comment if unicode_comment is None else bytes(unicode_comment)
        if comment_text is not None:
            h.ascii_comment = dll_ascii_comment(comment_text)
            ucom = comment_text.encode("utf-16-le")
            h.version = max(h.version, 2)
            if h.header_length < CSR_HEADER_READ_MAX:
                h.raw = h.raw[: h.header_length].ljust(CSR_HEADER_READ_MAX, b"\0")
                h.header_length = CSR_HEADER_READ_MAX
        if ascii_comment is not None:
            h.ascii_comment = bytes(ascii_comment)
        tr = self.trailer if trailer is None else bytes(trailer)
        return assemble_csr(h, secs, ucom, tr, sfx,
                            total_length_mode=total_length_mode,
                            old_content_length=len(self.content))


# --------------------------------------------------------------------------
# Bauen
# --------------------------------------------------------------------------

def finalize_dfu(content: bytes, suffix: DfuSuffix) -> bytes:
    """Inhalt + DFU-Suffix; dwCRC = CRC(Inhalt + erste 12 Suffix-Bytes) wie 0x100094f0."""
    body = suffix.body_bytes()
    crc = crc32_dfu(body, crc32_dfu(content))
    return bytes(content) + suffix.to_bytes(crc)


def assemble_csr(
    header: CsrHeader,
    sections: Sequence[bytes],
    unicode_comment: bytes,
    trailer: bytes,
    suffix: DfuSuffix,
    *,
    total_length_mode: str = "content",
    old_content_length: int | None = None,
) -> bytes:
    """Header + Sektionen + Kommentar + Rest + innerer CRC + Suffix zusammensetzen."""
    if len(sections) != CSR_SECTION_COUNT:
        raise ValueError(f"genau {CSR_SECTION_COUNT} Sektionen erwartet")
    h = dataclasses.replace(header)
    h.section_lengths = [len(s) for s in sections]
    if unicode_comment and h.header_length < CSR_HEADER_V2_MIN:
        raise ValueError("Unicode-Kommentar braucht eine Headerlänge >= 0x68 (z. B. comment_text verwenden)")
    h.unicode_comment_length = len(unicode_comment) if h.header_length >= CSR_HEADER_V2_MIN else None
    new_len = h.header_length + sum(h.section_lengths) + len(unicode_comment) + len(trailer) + INNER_CRC_LEN
    if total_length_mode == "delta":
        if old_content_length is None:
            raise ValueError("delta braucht die alte Inhaltslänge")
        h.total_length = (h.total_length + new_len - old_content_length) & 0xFFFFFFFF
    elif total_length_mode == "content":
        h.total_length = new_len
    elif total_length_mode != "keep":
        raise ValueError(f"unbekannter total_length_mode {total_length_mode!r}")
    body = h.to_bytes() + b"".join(bytes(s) for s in sections) + bytes(unicode_comment) + bytes(trailer)
    content = body + struct.pack("<I", crc32_dfu(body))
    assert len(content) == new_len
    return finalize_dfu(content, suffix)


def build_csr_dfu(
    sections: Sequence[bytes] = (b"",) * CSR_SECTION_COUNT,
    *,
    magic: bytes = b"CSR-dfu2",
    version: int = 2,
    header_length: int = CSR_HEADER_READ_MAX,
    comment: str | None = None,
    ascii_comment: bytes | None = None,
    unicode_comment: bytes = b"",
    trailer: bytes = b"",
    header_extra: bytes = b"",
    id_vendor: int = CSR_VID,
    id_product: int = 0xFFFF,
    bcd_device: int = 0xFFFF,
) -> bytes:
    """Neue (synthetische) CSR-DFU-Datei bauen. ``header_extra`` füllt den unbekannten
    Bereich ab 0x68. Gesamtlängen-Feld = Inhaltslänge inkl. innerem CRC (Annahme)."""
    secs = list(sections) + [b""] * (CSR_SECTION_COUNT - len(sections))
    raw = bytearray(header_length)
    if header_extra:
        end = min(header_length, CSR_HEADER_V2_MIN + len(header_extra))
        raw[CSR_HEADER_V2_MIN:end] = header_extra[: end - CSR_HEADER_V2_MIN]
    ucom = unicode_comment
    ac = ascii_comment if ascii_comment is not None else b" " * ASCII_COMMENT_LEN
    if comment is not None:
        ac = dll_ascii_comment(comment)
        ucom = comment.encode("utf-16-le")
    h = CsrHeader(magic, version, 0, header_length, ac, [0] * 5, None, bytes(raw))
    sfx = DfuSuffix(bcd_device=bcd_device, id_product=id_product, id_vendor=id_vendor)
    return assemble_csr(h, secs, ucom, trailer, sfx, total_length_mode="content")


def build_plain_dfu(payload: bytes, *, id_vendor: int = 0xFFFF, id_product: int = 0xFFFF,
                    bcd_device: int = 0xFFFF) -> bytes:
    """Beliebige Nutzdaten mit DFU-Suffix versehen (ohne CSR-Header)."""
    return finalize_dfu(payload, DfuSuffix(bcd_device=bcd_device, id_product=id_product, id_vendor=id_vendor))


# --------------------------------------------------------------------------
# Extrahieren / aus Verzeichnis neu bauen
# --------------------------------------------------------------------------

def extract(dfu: DfuFile, outdir: str | Path) -> dict:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    manifest: dict = {
        "format": MANIFEST_FORMAT,
        "format_version": MANIFEST_VERSION,
        "source": {"name": Path(dfu.name).name, "size": len(dfu.data),
                   "sha256": hashlib.sha256(dfu.data).hexdigest()},
        "dll": dfu.verdict.to_dict(),
        "suffix": dfu.suffix.to_dict() if dfu.suffix else None,
        "content_length": len(dfu.content),
        "csr": bool(dfu.header),
    }

    def put(name: str, blob: bytes) -> str:
        (out / name).write_bytes(blob)
        return name

    if dfu.container:
        mods = []
        moddir = out / "modules"
        moddir.mkdir(exist_ok=True)
        for r in dfu.container.records:
            safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in r.name) or f"module{r.index}"
            fname = f"{r.index:02d}_{safe}"
            blob = dfu.container.module(dfu.data, r)
            (moddir / fname).write_bytes(blob)
            mods.append({**r.to_dict(), "file": f"modules/{fname}",
                         "md5_ok": hashlib.md5(blob).digest() == r.md5,
                         "is_dfu": dll_check(blob).is_valid})
        manifest["sena_container"] = {"version": dfu.container.version,
                                      "product_id": dfu.container.product_id, "modules": mods}
        if not dfu.verdict.is_valid:
            # Der Container selbst ist keine DFU-Datei: nur die Module ausgeben.
            manifest["container_only"] = True
            manifest["csr"] = False
            (out / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                                             encoding="utf-8")
            return manifest
    if dfu.suffix:
        manifest["suffix_file"] = put("suffix.bin", dfu.data[-SUFFIX_LEN:])
    if dfu.header:
        h = dfu.header
        manifest["header"] = h.to_dict()
        manifest["header_file"] = put("header.bin", h.raw)
        manifest["sections"] = []
        for s in dfu.sections:
            entry = s.to_dict()
            entry["file"] = put(f"section{s.index}.bin", s.data)
            manifest["sections"].append(entry)
        manifest["unicode_comment_file"] = put("comment_utf16le.bin", dfu.unicode_comment)
        (out / "comment.txt").write_text(dfu.dll_comment() + "\n", encoding="utf-8")
        manifest["trailer_file"] = put("trailer.bin", dfu.trailer)
        manifest["inner_crc_stored"] = dfu.stored_inner_crc
    else:
        manifest["payload_file"] = put("payload.bin", dfu.content)
    (out / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                                     encoding="utf-8")
    return manifest


def rebuild_from_dir(
    directory: str | Path,
    *,
    sections: dict[int, bytes] | None = None,
    comment_text: str | None = None,
    payload: bytes | None = None,
    suffix_overrides: dict | None = None,
    total_length_mode: str = "delta",
) -> bytes:
    d = Path(directory)
    m = json.loads((d / MANIFEST_NAME).read_text(encoding="utf-8"))
    if m.get("format") not in (MANIFEST_FORMAT, OLD_MANIFEST_FORMAT):
        raise ValueError(f"{d / MANIFEST_NAME}: kein Manifest von opensena.dfufile")
    if m.get("container_only"):
        raise ValueError("Sena-Container neu packen wird nicht unterstützt; ein Modul einzeln bearbeiten")
    if not m.get("suffix"):
        raise ValueError("Manifest enthält kein DFU-Suffix")
    sfx = DfuSuffix.from_dict(m["suffix"])
    for k, v in (suffix_overrides or {}).items():
        setattr(sfx, k, v)
    if not m.get("csr"):
        if sections or comment_text is not None:
            raise ValueError("Quelle hat keinen CSR-Header: nur --payload ist möglich")
        data = payload if payload is not None else (d / m["payload_file"]).read_bytes()
        return finalize_dfu(data, sfx)
    if payload is not None:
        raise ValueError("--payload nur für Dateien ohne CSR-Header")
    raw = (d / m["header_file"]).read_bytes()
    h = CsrHeader.parse(raw)
    if h is None:
        raise ValueError("header.bin ist zu kurz")
    h.raw = raw
    if len(raw) != h.header_length:
        raise ValueError(f"header.bin hat {len(raw)} Bytes, Headerlänge-Feld sagt {h.header_length}")
    secs = [(d / e["file"]).read_bytes() for e in sorted(m["sections"], key=lambda e: e["index"])]
    for i, blob in (sections or {}).items():
        secs[i] = blob
    ucom = (d / m["unicode_comment_file"]).read_bytes() if m.get("unicode_comment_file") else b""
    tr = (d / m["trailer_file"]).read_bytes() if m.get("trailer_file") else b""
    if comment_text is not None:
        h.ascii_comment = dll_ascii_comment(comment_text)
        ucom = comment_text.encode("utf-16-le")
        h.version = max(h.version, 2)
        if h.header_length < CSR_HEADER_READ_MAX:
            h.raw = h.raw.ljust(CSR_HEADER_READ_MAX, b"\0")
            h.header_length = CSR_HEADER_READ_MAX
    return assemble_csr(h, secs, ucom, tr, sfx, total_length_mode=total_length_mode,
                        old_content_length=int(m["content_length"]))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _print_info(dfu: DfuFile, expect_vid: int | None, expect_pid: int | None, out=None) -> None:
    out = out or sys.stdout
    w = lambda s="": print(s, file=out)  # noqa: E731
    w(f"Datei: {dfu.name}")
    w(f"  Größe {len(dfu.data)} Bytes, SHA-256 {hashlib.sha256(dfu.data).hexdigest()}")
    if dfu.container:
        c = dfu.container
        w("")
        w(f"== Sena-Container (Version '{c.version}', ID 0x{c.product_id:08x}) ==")
        for r in c.records:
            mod = c.module(dfu.data, r)
            md5ok = "MD5 ok" if hashlib.md5(mod).digest() == r.md5 else "MD5 FALSCH"
            isdfu = "DFU" if dll_check(mod).is_valid else "keine DFU"
            w(f"  [{r.index:2d}] {r.name:<40s} Offset 0x{r.offset:08x} Länge {r.length:>9d}  {md5ok}, {isdfu}")
    s = dfu.suffix
    if s:
        w("")
        w("== DFU-Suffix (letzte 16 Bytes) ==")
        w(f"  bcdDevice   {_hex16(s.bcd_device)}")
        w(f"  idProduct   {_hex16(s.id_product)}")
        w(f"  idVendor    {_hex16(s.id_vendor)}")
        w(f"  bcdDFU      {_hex16(s.bcd_dfu)}")
        w(f"  Signatur    {s.signature!r}")
        w(f"  bLength     {s.length}")
        calc = dfu.computed_suffix_crc
        w(f"  dwCRC       0x{s.crc:08x} (berechnet 0x{calc:08x}, {'OK' if calc == s.crc else 'FALSCH'})")
    v = dfu.verdict
    w("")
    w("== Urteil wie DFUEngine.dll ==")
    state_txt = {0: "Laden fehlgeschlagen", 1: "DFU-Suffix + CRC ok, kein gültiger CSR-Teil",
                 2: "DFU-Suffix + CRC ok, CSR-Header + innerer CRC ok"}[v.state]
    w(f"  IsDFUFileValid(): {'JA' if v.is_valid else 'NEIN'}  (Zustand {v.state}: {state_txt})")
    if not v.is_valid:
        w(f"  Fehlercode 0x{v.code:02x}: {v.message}")
    h = dfu.header
    if h:
        w("")
        w("== CSR-Header ==")
        w(f"  Magie {h.magic.decode('latin-1')!r}, Version {h.version}, "
          f"Headerlänge {h.header_length} (0x{h.header_length:x})")
        w(f"  Gesamtlängen-Feld {h.total_length} ({dfu.total_length_relation()})")
        w(f"  ASCII-Kommentar   {h.ascii_comment_text()!r}")
        if h.unicode_comment_length is not None:
            w(f"  Unicode-Kommentar {h.unicode_comment_length} Bytes: "
              f"{dfu.unicode_comment.decode('utf-16-le', 'replace').rstrip()!r}")
        si, sc = dfu.stored_inner_crc, dfu.computed_inner_crc
        if si is not None:
            w(f"  innerer CRC       0x{si:08x} (berechnet 0x{sc:08x}, {'OK' if si == sc else 'FALSCH'})")
        if dfu.trailer:
            w(f"  unbekannter Rest  {len(dfu.trailer)} Bytes vor dem inneren CRC")
        w("")
        w("== Sektionen ==")
        w("   #  Offset       Länge      CRC32       Art")
        for sec in dfu.sections:
            trunc = " (ABGESCHNITTEN)" if sec.truncated else ""
            w(f"   {sec.index}  0x{sec.offset:08x}  {sec.length:>10d}  0x{sec.crc32:08x}  {sec.kind}{trunc}")
    w("")
    w("== Befunde ==")
    for fnd in dfu.findings(expect_vid, expect_pid):
        w(f"  [{fnd.level}] {fnd.message}")


def _parse_section_args(items: Iterable[str]) -> dict[int, bytes]:
    out: dict[int, bytes] = {}
    for item in items or ():
        idx, sep, path = item.partition("=")
        if not sep:
            raise SystemExit(f"--section erwartet N=DATEI, nicht {item!r}")
        out[int(idx, 0)] = Path(path).read_bytes()
    return out


def _cmd_info(args) -> int:
    dfu = DfuFile.load(args.file)
    if args.json:
        print(json.dumps(dfu.to_dict(args.expect_vid, args.expect_pid), indent=2, ensure_ascii=False))
    else:
        _print_info(dfu, args.expect_vid, args.expect_pid)
    return 0 if dfu.verdict.is_valid else 2


def _cmd_extract(args) -> int:
    dfu = DfuFile.load(args.file)
    if not dfu.verdict.is_valid and not dfu.container and not args.force:
        print(f"Fehler: {dfu.verdict.message} (mit --force trotzdem auspacken)", file=sys.stderr)
        return 1
    m = extract(dfu, args.output)
    files = sorted({str(p.relative_to(args.output)) for p in Path(args.output).rglob("*") if p.is_file()})
    print(f"{len(files)} Dateien nach {args.output} geschrieben:")
    for f_ in files:
        print(f"  {f_}")
    if m.get("csr") and not m["dll"]["csr_valid"]:
        print("Warnung: CSR-Teil ist laut DLL-Prüfung ungültig (siehe 'info').", file=sys.stderr)
    return 0


def _cmd_rebuild(args) -> int:
    src = Path(args.source)
    out = Path(args.output)
    if out.exists() and not args.force:
        print(f"Fehler: {out} existiert bereits (--force zum Überschreiben)", file=sys.stderr)
        return 1
    if out.resolve() == src.resolve():
        print("Fehler: Ausgabe darf nicht die Quelle sein", file=sys.stderr)
        return 1
    sections = _parse_section_args(args.section)
    payload = Path(args.payload).read_bytes() if args.payload else None
    overrides = {}
    if args.vid is not None:
        overrides["id_vendor"] = args.vid
    if args.pid is not None:
        overrides["id_product"] = args.pid
    if args.bcd_device is not None:
        overrides["bcd_device"] = args.bcd_device
    source_csr_valid = None
    try:
        if src.is_dir():
            m = json.loads((src / MANIFEST_NAME).read_text(encoding="utf-8"))
            source_csr_valid = bool(m.get("dll", {}).get("csr_valid"))
            data = rebuild_from_dir(src, sections=sections, comment_text=args.comment, payload=payload,
                                    suffix_overrides=overrides, total_length_mode=args.total_length)
        else:
            orig = DfuFile.load(src)
            if not orig.verdict.is_valid and not args.force:
                print(f"Fehler: Quelle ungültig: {orig.verdict.message} (--force)", file=sys.stderr)
                return 1
            source_csr_valid = orig.verdict.csr_valid
            sfx = dataclasses.replace(orig.suffix) if orig.suffix else DfuSuffix()
            for k, v in overrides.items():
                setattr(sfx, k, v)
            sfx.signature, sfx.bcd_dfu, sfx.length = SUFFIX_SIGNATURE, BCD_DFU_1_0, SUFFIX_LEN
            data = orig.rebuild(sections=sections, comment_text=args.comment, payload=payload,
                                suffix=sfx, total_length_mode=args.total_length)
    except (ValueError, OSError, KeyError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1
    new = DfuFile(data, name=str(out))
    problems = []
    if not new.verdict.is_valid:
        problems.append(new.verdict.message)
    if source_csr_valid and not new.verdict.csr_valid:
        problems.append("CSR-Teil nach dem Neubau ungültig")
    if any(f_.level == "fehler" for f_ in new.findings()):
        problems.append("Befunde mit Stufe 'fehler' (siehe info)")
    if problems and not args.force:
        print("Fehler: Ergebnis würde die Prüfung nicht bestehen: " + "; ".join(problems), file=sys.stderr)
        return 1
    out.write_bytes(data)
    print(f"{out} geschrieben: {len(data)} Bytes, dwCRC 0x{new.suffix.crc:08x}, "
          f"IsDFUFileValid={'JA' if new.verdict.is_valid else 'NEIN'}, CSR-Teil "
          f"{'gültig' if new.verdict.csr_valid else 'ungültig/fehlt'}")
    if sections or args.comment is not None or payload is not None:
        print("Achtung: Eine eventuell vorhandene Signatur wurde NICHT neu berechnet. "
              "Ob das Gerät die Datei annimmt, ist ungeprüft.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python3 -m opensena.dfufile",
        description="CSR-/Sena-DFU-Firmwaredateien prüfen, zerlegen und neu packen "
                    "(Format rekonstruiert aus DFUEngine.dll, BlueSuite 2.3).",
    )
    sub = p.add_subparsers(dest="command", required=True)

    pi = sub.add_parser("info", help="Datei analysieren und wie DFUEngine.dll prüfen")
    pi.add_argument("file")
    pi.add_argument("--json", action="store_true", help="maschinenlesbare Ausgabe")
    pi.add_argument("--expect-vid", type=_parse_int, default=None, metavar="VID",
                    help="erwartete idVendor im Suffix (nur Warnung)")
    pi.add_argument("--expect-pid", type=_parse_int, default=None, metavar="PID",
                    help="erwartete idProduct im Suffix (nur Warnung)")
    pi.set_defaults(func=_cmd_info)

    pe = sub.add_parser("extract", help="Header, Sektionen, Kommentar und Suffix in ein Verzeichnis schreiben")
    pe.add_argument("file")
    pe.add_argument("-o", "--output", required=True, help="Zielverzeichnis")
    pe.add_argument("--force", action="store_true", help="auch ungültige Dateien auspacken")
    pe.set_defaults(func=_cmd_extract)

    pr = sub.add_parser("rebuild", help="aus Datei oder extract-Verzeichnis neu bauen (alle CRCs neu)")
    pr.add_argument("source", help="DFU-Datei oder von 'extract' erzeugtes Verzeichnis")
    pr.add_argument("-o", "--output", required=True)
    pr.add_argument("--section", action="append", metavar="N=DATEI", help="Sektion N ersetzen (mehrfach)")
    pr.add_argument("--comment", default=None, help="Kommentar wie SetDFUFileComment setzen")
    pr.add_argument("--payload", default=None, metavar="DATEI",
                    help="kompletten Inhalt ersetzen (nur Dateien ohne CSR-Header)")
    pr.add_argument("--vid", type=_parse_int, default=None, help="idVendor im Suffix setzen")
    pr.add_argument("--pid", type=_parse_int, default=None, help="idProduct im Suffix setzen")
    pr.add_argument("--bcd-device", type=_parse_int, default=None, help="bcdDevice im Suffix setzen")
    pr.add_argument("--total-length", choices=("delta", "content", "keep"), default="delta",
                    help="Umgang mit dem Gesamtlängen-Feld bei 0x0a (Standard: delta, wie die DLL)")
    pr.add_argument("--force", action="store_true", help="Prüfungen übergehen / Ausgabe überschreiben")
    pr.set_defaults(func=_cmd_rebuild)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except FileNotFoundError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
