"""HID-Transport, Firmware-Container und Update-Ablauf für den Sena 30K.

Grundlage: Reverse Engineering von SenaDeviceManagerForWindows.exe (v4.4.18).
  * Ablauf:        research/exe-30k-flow.md, Abschnitt 4 (Thread FUN_00722170)
  * Container:     research/dfuengine.md, Abschnitt 10; am echten
                   30K_v3.5-build0.img Byte für Byte bestätigt (3 Module, MD5 ok)
  * Einstellungen: research/exe-settings.md (HID-Cmds 0x03/0x04, PSKEY_USR4)

Der 30K wird NICHT über csrbc/DFUEngine/BCCMD angesprochen, sondern über HID
(Vendor-UsagePage 0xFF00). Unter Linux genügt /dev/hidraw.

Sicherheit: `run_update()` schreibt nur mit `dry_run=False`. Die CLI verlangt
zusätzlich eine ausdrückliche Bestätigung. Vor dem ersten Byte wird der ganze
Container geprüft (Modell-Code, MD5 jedes Moduls) – wie in der EXE (@0x722245,
@0x7224f7). Der 30K V2 (0x3211) hat einen eigenen Ablauf (FUN_00716f70,
research/exe-30k-flow.md Abschnitt 7): zweites Gerät 0x3220 über 62-Byte-
Set/Get-Report („Protokoll B“), CRC je Block in der Antwort, keine Wiederholungen.

Legende:  [B] beobachtet im Code · [A] abgeleitet · [?] offen
"""
from __future__ import annotations

import errno
import hashlib
import struct
import time
from dataclasses import dataclass, field
from typing import Callable, Optional, Protocol

# --- USB-Identität -----------------------------------------------------------
VID_SENA = 0x092B
PID_30K_APP = 0x3110          # [B] 30K, App (HID)
PID_BOOM_30K_APP = 0x3112     # [B] Boom! Audio 30K, gleicher Thread
PID_30K_SUB = 0x3120          # [B] zweites HID-Gerät nach `01 50`
PID_30K_V2_APP = 0x3211       # [B] 30K V2
PID_30K_V2_SUB = 0x3220       # [B]
SUPPORTED_APP_PIDS = (PID_30K_APP, PID_BOOM_30K_APP)

# --- Reports (Protokoll A: WriteFile/ReadFile) -------------------------------
REPORT_ID = 0x01              # [B] out[0]
OUT_LEN = 1023                # [B] 0x3ff
IN_LEN = 67                   # [B] 0x43
IN_STATUS = 2                 # [B] in[2]: 0 OK, 1 busy (weiterlesen), sonst Fehler
IN_DATA = 3
STATUS_OK = 0x00
STATUS_BUSY = 0x01

SUB_BLOCK = 0x3A              # [B] 58 Byte je Block ans zweite Gerät
APP_BLOCK = 0x3FB             # [B] 1019 Byte je Block an die App (4 + 1019 = 1023)

# --- Opcodes -----------------------------------------------------------------
OP_VERSION = 0x01             # [B] Antwort in[3..7]
OP_CFG_READ = 0x03            # [B] 01 03 04 -> USR4-Block
OP_CFG_WRITE = 0x04           # [B]
OP_BEGIN = 0x05               # [B] 01 05 <id>
OP_DATA = 0x06                # [B] 01 06 len_hi len_lo data
OP_END_SECTION = 0x07         # [B]
OP_COMMIT_RESET = 0x08        # [B] 01 08 00
OP_BRIDGE_ON = 0x50           # [B] danach erscheint 0x3120   [A] Bedeutung
OP_BRIDGE_DONE = 0x52         # [B] Ergebnis ignoriert        [?]
OP_BRIDGE_OFF = 0x53          # [B] Ergebnis ignoriert        [?]
OP_LANGUAGE = 0x59            # [B] 01 59 <lang>
OP_BLOCK_CRC = 0x5A           # [B] 01 5A 00 02 lo hi  ("Write CRC Check")
OP_TOTAL_CRC = 0x5B           # [B] 01 5B 00 02 lo hi  ("Verify All")

# --- Zeiten (Sekunden) und Wiederholungen ------------------------------------
T_AFTER_BRIDGE_ON = 3.0       # [B]
T_SHORT = 1.0                 # [B]
T_AFTER_SUB_RESET = 10.0      # [B]
T_AFTER_APP_RESET = 65.0      # [B]
OPEN_TRIES = 100              # [B] je 1 s
SECTION_TRIES = 6             # [B] CRC-Pfad: Sektion höchstens 6× neu
BLOCK_RETRIES = 20            # [A] EXE wiederholt unbegrenzt; hier begrenzt
READ_TIMEOUT = 180.0          # EXE liest blockierend; am 30K V2 dauerte `01 05 01` (Löschen) 40 s
BUSY_POLLS = 10_000

CRC_PATH_MIN_VERSION = (1, 0, 2, 1)   # [B] @0x722f36: ab hier mit 0x5A/0x5B

#: Container-Magic (@0x18). Die EXE prüft sie NICHT; wir warnen nur.
CONTAINER_MAGIC = 0xE6C52819

#: Dateinamen-Suffix -> Sprachindex, 0 = ohne Suffix
LANG_SUFFIX_INDEX = {"fr": 1, "de": 2, "it": 3, "jp": 4, "kr": 5,
                     "es": 6, "dc": 7, "rs": 8, "cn": 9, "fn": 10}
#: FUN_00705280: Index -> Code für `01 59`
LANG_INDEX_TO_CODE = {0: 0, 1: 1, 2: 4, 3: 3, 4: 6, 5: 5, 6: 2,
                      7: 7, 8: 8, 9: 9, 10: 10}


class Transport(Protocol):
    def write(self, data: bytes) -> int: ...
    def read(self, size: int = IN_LEN, timeout: Optional[float] = None) -> Optional[bytes]: ...
    def close(self) -> None: ...


class Hid30kError(RuntimeError):
    pass


class DeviceNotPresent(Hid30kError):
    """Das HID-Gerät ist (noch) nicht da – Warten und erneut Versuchen ist sinnvoll."""


class TransferredUnconfirmed(Hid30kError):
    """Alle Module sind übertragen, aber der Abschluss (Schritte 20–22) ist nicht bestätigt."""


class Hid30kStatusError(Hid30kError):
    def __init__(self, op: int, status: int):
        super().__init__(f"Kommando 0x{op:02x}: Status 0x{status:02x}")
        self.op = op
        self.status = status


class ContainerError(Hid30kError):
    pass


# =============================================================================
# CRC-16/XMODEM (Tabelle @0x86c010: 0000 1021 2042 3063 …)
# =============================================================================
def crc16_xmodem(data: bytes, crc: int = 0) -> int:
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


# =============================================================================
# Versionsvergleich FUN_007571a0, mode 0
# =============================================================================
def compare_version(v: tuple, ref: tuple) -> int:
    """(Major, Minor, Art, Build): erst Major/Minor, dann Art (1 sortiert ganz
    unten), dann Build. Ergebnis -1/0/+1."""
    def sgn(x, y):
        return (x > y) - (x < y)
    a, b, c, d = (tuple(v) + (0, 0, 0, 0))[:4]
    e, f, g, h = ref
    r = sgn(a, e) or sgn(b, f)
    if r:
        return r
    r = sgn(-1 if c == 1 else c, -1 if g == 1 else g)
    return r or sgn(d, h)


# =============================================================================
# Sena-Container (.img)
# =============================================================================
def version_key(v: tuple) -> tuple:
    """(Major, Minor, Patch) aus den fünf Versionsstellen eines 30K V2.

    Die dritte Stelle ist die Release-Art, nicht der Patch: 2 = mit Patch (4. Stelle), sonst ohne.
    Belegt an Senas Dateien: 4.0.4 = 4.0.2.4.2, 4.1 = 4.1.0.0.3, 4.2 = 4.2.0.0.2, 4.5 = 4.5.0.0.0,
    4.5.1 = 4.5.2.1.0, 4.5.2 = 4.5.2.2.0.
    """
    v = tuple(v) + (0,) * 4
    return v[0], v[1], v[3] if v[2] == 2 else 0


def version_text(v: tuple) -> str:
    """So, wie Sena die Version nennt: 4.5.2.1.0 → „4.5.1“."""
    a, b, c = version_key(v)
    return f"{a}.{b}.{c}" if c else f"{a}.{b}"


@dataclass
class Section:
    index: int
    type: int          # 0 -> nach den App-Sektionen Commit+Reset
    ident: int         # Low-Byte geht als Parameter in `01 05`
    offset: int
    length: int
    md5: bytes
    name: str
    version: tuple
    data: bytes = field(repr=False, default=b"")
    #: Originalbytes der Tabelleneinträge. Die lange Tabelle enthält bei
    #: +0x24..+0xA7 Felder unbekannter Bedeutung [?]; beim Neuaufbau bleiben
    #: sie unverändert, nur Typ/ID/Offset/Länge/Version/Name/MD5 werden gesetzt.
    raw_short: bytes = field(repr=False, default=b"")
    raw_long: bytes = field(repr=False, default=b"")


@dataclass
class Container:
    version_string: str
    magic: int
    model: int
    sections: list[Section]
    warnings: list[str]
    prefix: bytes = field(repr=False, default=b"")   # Bytes 0x00..0x17 im Original

    def rebuild(self, sections: Optional[list[Section]] = None) -> bytes:
        """Container mit (ggf. geänderten) Sektionen neu bauen; Unbekanntes bleibt."""
        return build_container(self.version_string, self.model,
                               self.sections if sections is None else sections,
                               prefix=self.prefix or None)

    def section(self, name: str) -> Section:
        for s in self.sections:
            if s.name == name:
                return s
        raise KeyError(name)


def parse_container(blob: bytes) -> Container:
    """Liest den Sena-Container und prüft ihn wie die EXE (MD5 jeder Sektion)."""
    if len(blob) < 0x24:
        raise ContainerError("Datei zu kurz für einen Sena-Container")
    vstr = blob[:0x18].split(b"\0", 1)[0].decode("latin-1")
    magic, model, n = struct.unpack_from("<III", blob, 0x18)
    if not 0 < n <= 16:
        raise ContainerError(f"unplausible Modulzahl {n}")
    long_base = 0x24 + n * 0x20
    if len(blob) < long_base + n * 0x138:
        raise ContainerError("Tabellen reichen über das Dateiende")
    warnings = []
    if magic != CONTAINER_MAGIC:
        warnings.append(f"unbekannte Magic 0x{magic:08x} (EXE prüft sie nicht)")
    sections = []
    for i in range(n):
        s_type, s_id, s_off, s_len = struct.unpack_from("<IIII", blob, 0x24 + i * 0x20)
        s_md5 = blob[0x24 + i * 0x20 + 0x10:0x24 + i * 0x20 + 0x20]
        L = long_base + i * 0x138
        l_type, l_id, l_off, l_len = struct.unpack_from("<IIII", blob, L)
        l_ver = struct.unpack_from("<5I", blob, L + 0x10)
        l_name = blob[L + 0xA8:L + 0x128].split(b"\0", 1)[0].decode("latin-1")
        l_md5 = blob[L + 0x128:L + 0x138]
        if (s_type, s_id, s_off, s_len) != (l_type, l_id, l_off, l_len):
            warnings.append(f"Modul {i}: kurze und lange Tabelle weichen ab")
        if l_off + l_len > len(blob):
            raise ContainerError(f"Modul {i} ({l_name}) reicht über das Dateiende")
        data = blob[l_off:l_off + l_len]
        real = hashlib.md5(data).digest()
        if real != l_md5:                                   # wie @0x7224f7
            raise ContainerError(f"Modul {i} ({l_name}): MD5 falsch "
                                 f"({real.hex()} statt {l_md5.hex()})")
        if s_md5 != l_md5:
            warnings.append(f"Modul {i}: MD5 der kurzen Tabelle weicht ab")
        sections.append(Section(i, l_type, l_id, l_off, l_len, l_md5,
                                l_name, l_ver, data,
                                raw_short=blob[0x24 + i * 0x20:0x24 + (i + 1) * 0x20],
                                raw_long=blob[L:L + 0x138]))
    return Container(vstr, magic, model, sections, warnings, prefix=blob[:0x18])


def build_container(version_string: str, model: int,
                    sections: list[Section], *, prefix: Optional[bytes] = None) -> bytes:
    """Baut einen Container neu (Offsets, Längen, MD5 in beiden Tabellen).

    Für eigene Sprachansagen: `vp.bin` ersetzen, den Rest unverändert lassen.
    Unbekannte Tabellenbytes werden aus `raw_short`/`raw_long` übernommen, so
    dass ein unveränderter Container byteidentisch herauskommt. Der Container
    selbst braucht keinen Schlüssel; ob das Gerät ein geändertes Modul annimmt,
    entscheidet dessen eigene Prüfung.
    """
    n = len(sections)
    short_base = 0x24
    long_base = 0x24 + n * 0x20
    header_len = long_base + n * 0x138
    out = bytearray(header_len)
    if prefix is not None and len(prefix) == 0x18:
        out[:0x18] = prefix
    else:
        out[:0x18] = version_string.encode("latin-1")[:0x17].ljust(0x18, b"\0")
    struct.pack_into("<III", out, 0x18, CONTAINER_MAGIC, model, n)
    offset = header_len
    payload = bytearray()
    for i, s in enumerate(sections):
        md5 = hashlib.md5(s.data).digest()
        S = short_base + i * 0x20
        if len(s.raw_short) == 0x20:
            out[S:S + 0x20] = s.raw_short
        struct.pack_into("<IIII", out, S, s.type, s.ident, offset, len(s.data))
        out[S + 0x10:S + 0x20] = md5
        L = long_base + i * 0x138
        if len(s.raw_long) == 0x138:
            out[L:L + 0x138] = s.raw_long
        struct.pack_into("<IIII", out, L, s.type, s.ident, offset, len(s.data))
        struct.pack_into("<5I", out, L + 0x10, *(tuple(s.version) + (0,) * 5)[:5])
        out[L + 0xA8:L + 0x128] = s.name.encode("latin-1")[:0x7F].ljust(0x80, b"\0")
        out[L + 0x128:L + 0x138] = md5
        payload += s.data
        offset += len(s.data)
    return bytes(out + payload)


def language_code_for_filename(name: str) -> int:
    """Sprachcode für `01 59` aus dem .img-Namen (Suffix _de, _fr …)."""
    stem = name.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
    suffix = stem.rsplit("_", 1)[-1] if "_" in stem else ""
    return LANG_INDEX_TO_CODE[LANG_SUFFIX_INDEX.get(suffix, 0)]


# =============================================================================
# HID-Kommandos
# =============================================================================
def build_output(op: int, params: bytes = b"") -> bytes:
    """1023-Byte-Output-Report, Puffer vorher genullt (wie die EXE)."""
    if len(params) > OUT_LEN - 2:
        raise ValueError("Parameter zu lang für einen Report")
    body = bytes((REPORT_ID, op)) + params
    return body + b"\x00" * (OUT_LEN - len(body))


@dataclass
class Hid30k:
    dev: Transport
    sleep: Callable[[float], None] = time.sleep
    read_timeout: Optional[float] = None                 # None = READ_TIMEOUT

    def command(self, op: int, params: bytes = b"") -> bytes:
        """Report senden, dann Status lesen (busy -> weiterlesen). Gibt in[3:] zurück."""
        self.dev.write(build_output(op, params))
        return self.read_status(op)

    def read_status(self, op: int) -> bytes:
        for _ in range(BUSY_POLLS):
            resp = self.dev.read(IN_LEN, self.read_timeout or READ_TIMEOUT)
            if resp is None:
                raise Hid30kError(f"Kommando 0x{op:02x}: keine Antwort")
            if len(resp) <= IN_STATUS:
                raise Hid30kError(f"Input-Report zu kurz ({len(resp)} Byte)")
            status = resp[IN_STATUS]
            if status == STATUS_BUSY:
                continue
            if status != STATUS_OK:
                raise Hid30kStatusError(op, status)
            return bytes(resp[IN_DATA:])
        raise Hid30kError(f"Kommando 0x{op:02x}: Gerät bleibt busy")

    def command_ignore(self, op: int, params: bytes = b"") -> None:
        """Wie die EXE bei 0x52/0x53: Ergebnis wird ignoriert."""
        try:
            self.command(op, params)
        except (Hid30kError, OSError, TimeoutError):
            pass

    def version(self) -> tuple:
        return tuple(self.command(OP_VERSION)[:5])

    def send_data(self, chunk: bytes) -> None:
        self.command(OP_DATA, struct.pack(">H", len(chunk)) + chunk)

    def read_config(self) -> bytes:
        """`01 03 04`: USR4-Konfigurationsblock (Antwort ab in[3]). Nur lesen."""
        return self.command(OP_CFG_READ, b"\x04")


def config_words(resp: bytes) -> list[int]:
    """Wörter aus einer `01 03 04`-Antwort: in[4] = Anzahl, ab in[5] big-endian.

    `resp` beginnt bei in[3] (so liefert es Hid30k.command).
    """
    count = resp[1]
    return [struct.unpack_from(">H", resp, 2 + 2 * i)[0] for i in range(count)]


# =============================================================================
# Update-Ablauf (FUN_00722170)
# =============================================================================
@dataclass
class UpdatePlan:
    container: Container
    model_pid: int
    sub_sections: list[Section]
    app_sections: list[Section]
    language_code: int = 0


def plan_from_img(path: str, *, model_pid: int = PID_30K_APP) -> UpdatePlan:
    """Liest und prüft eine .img-Datei und verteilt die Module wie die EXE."""
    with open(path, "rb") as fh:
        blob = fh.read()
    return plan_from_container(parse_container(blob), model_pid=model_pid,
                               language_code=language_code_for_filename(path))


def plan_from_container(c: Container, *, model_pid: int = PID_30K_APP,
                        language_code: int = 0) -> UpdatePlan:
    if model_pid not in SUPPORTED_APP_PIDS + (PID_30K_V2_APP,):
        raise Hid30kError(f"Update für PID 0x{model_pid:04x} ist nicht umgesetzt "
                          "(nur 30K, Boom 30K und 30K V2)")
    if c.model != model_pid:                                     # @0x722245
        raise ContainerError(f"Image ist für Modell 0x{c.model:04x}, "
                             f"Gerät meldet 0x{model_pid:04x}")
    if len(c.sections) < 3:
        raise ContainerError(f"30K-Image braucht 3 Module, hat {len(c.sections)}")
    # 30K/Boom (@0x722170) und V2 (@0x716f70, fester Index 2 @0x717581,
    # App-Schleife bricht bei Index 2 ab @0x7180fb): Sektion 2 -> zweites Gerät,
    # Sektionen 0 und 1 -> App  [B]
    return UpdatePlan(c, model_pid, [c.sections[2]],
                      [c.sections[0], c.sections[1]], language_code)


def _chunks(data: bytes, size: int):
    for pos in range(0, len(data), size):
        yield data[pos:pos + size]


_ABSENT_ERRNOS = (errno.ENOENT, errno.ENODEV, errno.ENXIO)


def _open_retry(opener, pid, sleep, tries=OPEN_TRIES):
    """Wartet bis zu `tries` Sekunden auf das Gerät (wie die EXE: 100 × 1 s).

    Nur „Gerät nicht da" wird wiederholt. Fehlende Rechte und alle anderen
    Fehler brechen sofort ab, statt 100 s zu warten.
    """
    last = None
    for _ in range(tries):
        try:
            return opener(pid)
        except PermissionError as exc:
            raise Hid30kError(
                f"Keine Rechte für HID-Gerät 0x{pid:04x} ({exc}). "
                "udev-Regel udev/60-sdm-linux.rules installieren und Gerät neu anstecken.") from exc
        except (DeviceNotPresent, FileNotFoundError, LookupError) as exc:
            last = exc
        except OSError as exc:
            if exc.errno not in _ABSENT_ERRNOS:
                raise
            last = exc
        sleep(1.0)
    raise DeviceNotPresent(f"HID-Gerät 0x{pid:04x} erscheint nicht ({last})")


def _send_sub_section(hid: Hid30k, sec: Section, crc_path: bool, note) -> None:
    """Sektion ans zweite Gerät in 58-Byte-Blöcken (Schritt 6a/6b)."""
    if not crc_path:
        for chunk in _chunks(sec.data, SUB_BLOCK):
            hid.send_data(chunk)
        return
    for attempt in range(1, SECTION_TRIES + 1):
        running = 0
        for chunk in _chunks(sec.data, SUB_BLOCK):
            crc = crc16_xmodem(chunk)
            for _ in range(BLOCK_RETRIES):
                hid.send_data(chunk)
                try:
                    hid.command(OP_BLOCK_CRC, b"\x00\x02" + struct.pack("<H", crc))
                    break
                except Hid30kStatusError:
                    continue
            else:
                raise Hid30kError("Block-CRC wiederholt fehlgeschlagen")
            running = crc16_xmodem(chunk, running)
        try:
            hid.command(OP_TOTAL_CRC, b"\x00\x02" + struct.pack("<H", running))
            return
        except Hid30kStatusError:
            note(f"Gesamt-CRC falsch, Versuch {attempt}/{SECTION_TRIES}")
    raise Hid30kError("Gesamt-CRC nach 6 Versuchen falsch")


def run_update(plan: UpdatePlan, opener: Callable[[int], Transport], *,
               dry_run: bool = True,
               sleep: Callable[[float], None] = time.sleep,
               progress: Optional[Callable[[str, float], None]] = None) -> dict:
    """Bildet FUN_00722170 Schritt für Schritt nach (exe-30k-flow.md, Abschnitt 4).

    `opener(pid)` öffnet ein HID-Gerät. Bei `dry_run=True` wird kein Gerät
    geöffnet und nichts gesendet.
    """
    if plan.model_pid == PID_30K_V2_APP:
        return run_update_v2(plan, opener, dry_run=dry_run, sleep=sleep, progress=progress)
    steps: list[str] = []

    def note(msg: str, frac: float = 0.0):
        steps.append(msg)
        if progress:
            progress(msg, frac)

    summary = {
        "sub_sections": [s.name for s in plan.sub_sections],
        "app_sections": [s.name for s in plan.app_sections],
        "sub_blocks": sum(-(-s.length // SUB_BLOCK) for s in plan.sub_sections),
        "app_blocks": sum(-(-s.length // APP_BLOCK) for s in plan.app_sections),
        "bytes": sum(s.length for s in plan.sub_sections + plan.app_sections),
    }
    if dry_run:
        note(f"[Trockenlauf] zweites Gerät 0x{PID_30K_SUB:04x}: "
             f"{', '.join(summary['sub_sections'])} ({summary['sub_blocks']} Blöcke à 58 B)")
        note(f"[Trockenlauf] App 0x{plan.model_pid:04x}: "
             f"{', '.join(summary['app_sections'])} ({summary['app_blocks']} Blöcke à 1019 B)")
        return {"dry_run": True, "steps": steps, **summary}

    h_app = opener(plan.model_pid)
    happ = Hid30k(h_app, sleep=sleep)
    try:
        # Schritte 2–3: Bridge an, zweites Gerät erscheint
        happ.command(OP_BRIDGE_ON)
        sleep(T_AFTER_BRIDGE_ON)
        h_sub = _open_retry(opener, PID_30K_SUB, sleep)
        hsub = Hid30k(h_sub, sleep=sleep)
        try:
            try:                                                # Schritt 4
                sub_ver = hsub.version()
            except Hid30kError:
                sub_ver = (1, 0, 0, 0, 0)
            note(f"Version zweites Gerät: {'.'.join(map(str, sub_ver[:4]))}")
            hsub.command(OP_BEGIN, b"\x00")                     # Schritt 5
            crc_path = compare_version(sub_ver, CRC_PATH_MIN_VERSION) >= 0   # Schritt 6
            for sec in plan.sub_sections:
                _send_sub_section(hsub, sec, crc_path, note)
                note(f"{sec.name} übertragen ({sec.length} B, CRC-Pfad={crc_path})", 0.3)
            hsub.command(OP_END_SECTION)                        # Schritt 7
            sleep(T_SHORT)                                      # Schritt 8
            happ.command_ignore(OP_BRIDGE_DONE)                 # Schritt 9
            sleep(T_SHORT)                                      # Schritt 10
            hsub.command(OP_COMMIT_RESET, b"\x00")              # Schritt 11
        finally:
            h_sub.close()

        sleep(T_AFTER_SUB_RESET)                                # Schritt 12
        happ.command_ignore(OP_BRIDGE_OFF)                      # Schritt 13
        happ.command(OP_BRIDGE_ON)                              # Schritt 14
        sleep(T_AFTER_BRIDGE_ON)
        _open_retry(opener, PID_30K_SUB, sleep).close()         # Schritt 15

        any_type0 = False
        total = max(1, summary["app_blocks"])
        sent = 0
        for sec in plan.app_sections:                           # Schritte 16–18
            happ.command(OP_BEGIN, bytes((sec.ident & 0xFF,)))
            for chunk in _chunks(sec.data, APP_BLOCK):
                happ.send_data(chunk)
                sent += 1
                if progress and sent % 64 == 0:
                    progress(f"App-Daten {sent}/{total}", 0.3 + 0.6 * sent / total)
            happ.command(OP_END_SECTION)
            any_type0 |= sec.type == 0
            note(f"{sec.name} übertragen ({sec.length} B)", 0.3 + 0.6 * sent / total)
        if any_type0:
            happ.command(OP_COMMIT_RESET, b"\x00")              # Schritt 19
    finally:
        h_app.close()

    sleep(T_AFTER_APP_RESET)                                    # Schritt 20
    try:
        h_new = _open_retry(opener, plan.model_pid, sleep)
    except Hid30kError as exc:
        raise TransferredUnconfirmed(
            f"Alle Module wurden übertragen, aber das Headset meldet sich danach nicht "
            f"als 0x{plan.model_pid:04x} zurück ({exc}). Gerät aus- und einschalten und "
            f"mit `sdm-linux info` prüfen.") from exc
    try:
        hnew = Hid30k(h_new, sleep=sleep)
        try:                                                    # Schritt 21
            hnew.command(OP_LANGUAGE, bytes((plan.language_code,)))
        except Hid30kError:
            hnew.command_ignore(OP_LANGUAGE, b"\x00")
        if plan.model_pid == PID_30K_APP:                       # Schritt 22 (nur lesen)
            try:
                note(f"App-Version nach Update: {'.'.join(map(str, hnew.version()[:4]))}", 1.0)
            except Hid30kError:
                pass
        # [?] Die EXE setzt danach ggf. die Sprache in der Konfiguration (01 03/01 04).
        # Zwei widersprüchliche Zuordnungen (FUN_00705280 vs FUN_00705320) -> hier
        # bewusst NICHT umgesetzt; die Konfiguration bleibt unangetastet.
    finally:
        h_new.close()
    return {"dry_run": False, "steps": steps, **summary}



# =============================================================================
# 30K V2 (PID 0x3211): FUN_00716f70 – research/exe-30k-flow.md, Abschnitt 7
# =============================================================================
B_REPORT_LEN = 0x3E           # [B] 62 Byte, HidD_SetOutputReport / HidD_GetInputReport
B_TAG = 0x3C                  # [B] out[1], setzt der Helfer 0x4bdbe0 @0x4bdc6d
B_IN_REPORT_ID = 0x02         # [B] tmp[0] vor jedem GetInputReport
B_MAX_DATA = 0x3A             # [B] 58 Byte Nutzdaten je Report
B_POLLS = 10_000              # [B] höchstens 10000 Polls à 1 ms
#: [B] Tabelle @0x8bdfe8: Opcode -> Nutzlänge der Antwort (Rest 0)
B_REPLY_LEN = {0x01: 5, 0x02: 6, 0x03: 58, 0x06: 2, 0x0A: 1}
B_KNOWN_OPS = frozenset(range(0x00, 0x0E)) | frozenset(range(0x50, 0x5C))   # [B] 26 Einträge
OP_V2_FINISH = 0x0A           # [B] nach dem Neustart von 0x3220; Antwort nicht ausgewertet  [?] Bedeutung
T_V2_AFTER_BRIDGE = 2.0       # [B] FUN_004c6d00 @0x4ced2e
T_V2_AFTER_SUB_RESET = 6.0    # [B] @0x717e58


class TransportB(Protocol):
    def set_output_report(self, data: bytes) -> int: ...
    def get_input_report(self, report_id: int, length: int) -> bytes: ...
    def close(self) -> None: ...


@dataclass
class HidSubV2:
    """Zweites Gerät des 30K V2 (0x3220), Protokoll B (Helfer 0x4bdbe0).

    Out:  [0]=0x01 [1]=0x3C [2]=Opcode [3]=Parameter/Länge [4..61]=Daten
    In:   Polling per GET_REPORT (ID 2). [1] = Nutzbytes dieses Reports; die
          gesammelten Bytes sind Opcode-Echo, Status (0 = OK), Nutzdaten.
    """
    dev: TransportB
    sleep: Callable[[float], None] = time.sleep

    def command(self, op: int, param: int = 0, data: bytes = b"") -> bytes:
        if op not in B_KNOWN_OPS:                                   # Tabellensuche @0x8bdfe8
            raise Hid30kError(f"0x3220: Opcode 0x{op:02x} unbekannt")
        if len(data) > B_REPORT_LEN - 4:
            raise Hid30kError(f"0x3220: zu viele Daten ({len(data)} Byte)")
        out = bytearray(B_REPORT_LEN)
        out[0], out[1], out[2], out[3] = REPORT_ID, B_TAG, op, param & 0xFF
        out[4:4 + len(data)] = data
        self.dev.set_output_report(bytes(out))
        want = B_REPLY_LEN.get(op, 0) + 2
        acc = bytearray()
        first_id = None
        for _ in range(B_POLLS):
            rep = self.dev.get_input_report(B_IN_REPORT_ID, B_REPORT_LEN)
            if not rep or len(rep) < 2:
                raise Hid30kError(f"0x3220 Kommando 0x{op:02x}: Antwort zu kurz")
            n = rep[1]
            if n == 0:
                self.sleep(0.001)
                continue
            if first_id is None:
                first_id = rep[0]
            acc += rep[2:2 + n]
            if len(acc) > want:                                     # [B] dann Fehler
                raise Hid30kError(f"0x3220 Kommando 0x{op:02x}: zu viele Antwortbytes")
            if len(acc) == want:
                break
        else:
            raise Hid30kError(f"0x3220 Kommando 0x{op:02x}: keine Antwort")
        if first_id != B_IN_REPORT_ID or acc[0] != op:              # @0x4bddbc
            raise Hid30kError(f"0x3220 Kommando 0x{op:02x}: unerwartete Antwort {bytes(acc[:2]).hex()}")
        if acc[1] != STATUS_OK:
            raise Hid30kStatusError(op, acc[1])
        return bytes(acc[2:])


def _n(x: int) -> str:
    """Zahl mit deutschem Tausenderpunkt."""
    return f"{x:,}".replace(",", ".")


def _v2_sub_crc(data: bytes) -> int:
    run = 0
    for chunk in _chunks(data, B_MAX_DATA):
        run = crc16_xmodem(chunk, run)
    return run


def run_update_v2(plan: UpdatePlan, opener: Callable[[int], object], *,
                  dry_run: bool = True,
                  sleep: Callable[[float], None] = time.sleep,
                  stage: Optional[Callable[[str, int, int], None]] = None,
                  progress: Optional[Callable[[str, float], None]] = None) -> dict:
    """30K V2 nach FUN_00716f70 (Schritttabelle 7.3) plus Vorbereitung aus FUN_004c6d00.

    Wie die EXE: keine Wiederholungen, jeder Fehler bricht ab. Die Sprache in
    der Konfiguration (Schritt 20) wird bewusst nicht angefasst.
    `stage(name, erledigt, gesamt)`: check, write, chip_restart, prepare, finish, restart.
    """
    def at(name: str, n: int = 0):
        if stage:
            stage(name, n, total)

    steps: list[str] = []

    def note(msg: str, frac: float = 0.0):
        steps.append(msg)
        if progress:
            progress(msg, frac)

    sub = plan.sub_sections
    sub_blocks = sum(-(-s.length // B_MAX_DATA) for s in sub)
    app_blocks = sum(-(-s.length // APP_BLOCK) for s in plan.app_sections)
    any_type0 = any(s.type == 0 for s in plan.app_sections)
    summary = {"sub_sections": [s.name for s in sub],
               "app_sections": [s.name for s in plan.app_sections],
               "sub_blocks": sub_blocks, "app_blocks": app_blocks,
               "bytes": sum(s.length for s in sub + plan.app_sections)}
    total_crc = {s.name: _v2_sub_crc(s.data) for s in sub}
    total = max(1, sub_blocks + app_blocks)

    if dry_run:
        P = f"0x{plan.model_pid:04x}"
        note(f"Firmware geprüft: Modell {P}, {len(plan.container.sections)} Module, jedes MD5 korrekt")
        note(f"Headset {P}: 01 01 (Version lesen), 01 50 (zweites Gerät 0x3220 einschalten), 2 s warten")
        note("Zweites Gerät 0x3220 öffnen (bis zu 100 Versuche à 1 s)")
        for s in sub:
            crc = total_crc[s.name]
            note(f"0x3220: 01 3C 05 00 – Beginn; {s.name} ({_n(s.length)} B) in "
                 f"{_n(-(-s.length // B_MAX_DATA))} Blöcken à höchstens 58 B (01 3C 06 …)")
            note("0x3220: jede Antwort enthält die CRC des Blocks – weicht sie ab, wird abgebrochen")
            note(f"0x3220: 01 3C 5B 00 02 {crc & 0xFF:02X} {crc >> 8:02X} – Gesamt-CRC 0x{crc:04X} prüfen lassen")
        note("0x3220: 01 3C 08 00 – übernehmen und neu starten; schließen, 6 s warten")
        note("0x3220 erneut öffnen (bis zu 100 × 1 s), 01 3C 0A 00 – Abschluss, schließen")
        for s in plan.app_sections:
            note(f"Headset {P}: 01 05 {s.ident & 0xFF:02X} – {s.name} ({_n(s.length)} B) in "
                 f"{_n(-(-s.length // APP_BLOCK))} Blöcken à höchstens 1019 B (01 06 …), dann 01 07")
        if any_type0:
            note(f"Headset {P}: 01 08 00 – übernehmen und neu starten")
        note(f"65 s warten, dann Headset {P} wieder öffnen (bis zu 100 × 1 s)")
        note("Keine Wiederholungen: Jeder Fehler bricht sofort ab (wie das Windows-Programm)")
        return {"dry_run": True, "steps": steps, **summary}

    done = 0
    at("check")
    h_app = opener(plan.model_pid)
    happ = Hid30k(h_app, sleep=sleep)
    try:
        try:
            note(f"Headset-Version: {'.'.join(map(str, happ.version()[:4]))}")   # @0x4ceba8
        except Hid30kError:
            pass
        happ.command_ignore(OP_BRIDGE_ON)                                   # @0x4ced21
        sleep(T_V2_AFTER_BRIDGE)                                            # @0x4ced2e
        h_sub = _open_retry(opener, PID_30K_V2_SUB, sleep)                  # 7.3 #4
        hs = HidSubV2(h_sub, sleep=sleep)
        try:
            try:
                note(f"Version 0x3220: {'.'.join(map(str, hs.command(OP_VERSION)[:4]))}")  # @0x4cedb2
            except Hid30kError:
                pass
            for s in sub:
                at("chip_prepare")
                hs.command(OP_BEGIN, 0x00)                                  # 7.3 #5
                at("write", done)
                running = 0
                for i, chunk in enumerate(_chunks(s.data, B_MAX_DATA)):    # 7.3 #6
                    reply = hs.command(OP_DATA, len(chunk), chunk)
                    dev_crc = int.from_bytes(reply[:2], "little")
                    crc = crc16_xmodem(chunk)
                    if dev_crc != crc:                                      # 7.3 #6a
                        raise Hid30kError(f"{s.name}, Block {i}: Write CRC Check Fail "
                                          f"(Gerät 0x{dev_crc:04x}, erwartet 0x{crc:04x})")
                    running = crc16_xmodem(chunk, running)
                    done += 1
                    if done % 200 == 0:
                        at("write", done)
                        if progress:
                            progress(f"{s.name}: Block {i + 1}", done / total)
                hs.command(OP_TOTAL_CRC, 0x00, b"\x02" + struct.pack("<H", running))   # 7.3 #7
                note(f"{s.name} übertragen, Gesamt-CRC 0x{running:04x} bestätigt", done / total)
            at("chip_restart", done)
            hs.command(OP_COMMIT_RESET, 0x00)                               # 7.3 #8
        finally:
            h_sub.close()                                                   # 7.3 #9
        sleep(T_V2_AFTER_SUB_RESET)
        h_sub2 = _open_retry(opener, PID_30K_V2_SUB, sleep)                 # 7.3 #10
        try:
            HidSubV2(h_sub2, sleep=sleep).command(OP_V2_FINISH, 0x00)       # 7.3 #11
        finally:
            h_sub2.close()

        for s in plan.app_sections:                                         # 7.3 #12–16
            at("prepare", done)
            happ.command(OP_BEGIN, bytes((s.ident & 0xFF,)))
            at("write", done)
            for chunk in _chunks(s.data, APP_BLOCK):
                happ.send_data(chunk)
                done += 1
                if done % 20 == 0:
                    at("write", done)
                if progress and done % 100 == 0:
                    progress(f"{s.name} …", done / total)
            at("finish", done)
            happ.command(OP_END_SECTION)
            note(f"{s.name} übertragen ({s.length} B)", done / total)
        at("restart", done)
        if any_type0:
            happ.command(OP_COMMIT_RESET, b"\x00")                          # 7.3 #17
    finally:
        h_app.close()

    sleep(T_AFTER_APP_RESET)                                                # 7.3 #18
    try:
        h_new = _open_retry(opener, plan.model_pid, sleep)                  # 7.3 #19
    except Hid30kError as exc:
        raise TransferredUnconfirmed(
            f"Alle Module wurden übertragen, aber das Headset meldet sich danach nicht "
            f"als 0x{plan.model_pid:04x} zurück ({exc}). Gerät aus- und einschalten und "
            f"mit `sdm-linux list` prüfen.") from exc
    version = None
    try:
        version = Hid30k(h_new, sleep=sleep, read_timeout=5.0).version()
    except (Hid30kError, OSError):
        pass                                                                # nur die Kontrolle fehlt
    finally:
        h_new.close()
    note("Headset hat sich nach dem Neustart zurückgemeldet"
         + (f": Version {'.'.join(map(str, version))}" if version else ""), 1.0)
    return {"dry_run": False, "steps": steps, "version": version, **summary}


def check_prompts_section(plan: UpdatePlan) -> Section:
    """Die Ansagen-Sektion eines 30K-V2-Images (Typ 1, Ziel-ID 1, CSR-Dateisystem) oder Fehler."""
    if plan.model_pid != PID_30K_V2_APP:
        raise Hid30kError("Nur Ansagen übertragen ist nur für den 30K V2 umgesetzt")
    found = [s for s in plan.app_sections if s.type == 1]
    if len(found) != 1 or found[0].ident != 1 or found[0].name != "vp.bin" \
            or not found[0].data.startswith(b"File") or len(found[0].data) != found[0].length:
        raise ContainerError("Ansagen-Modul (vp.bin, Typ 1, ID 1) nicht eindeutig gefunden")
    return found[0]


def run_prompts_v2(plan: UpdatePlan, opener: Callable[[int], Transport], *,
                   dry_run: bool = True,
                   expect_version: Optional[tuple] = None,
                   stage: Optional[Callable[[str, int, int], None]] = None,
                   progress: Optional[Callable[[str, float], None]] = None) -> dict:
    """Nur die Sprachansagen (vp.bin) eines 30K V2 übertragen.

    Teilstück von FUN_00716f70 (Schritte 13–16 für Sektion 1): `01 05 01`, `01 06 …`, `01 07`.
    Haupt-Firmware und zweiter Chip (0x3220) werden nicht angesprochen. Wie in der EXE ohne
    Typ-0-Sektion folgt kein `01 08`. Kein Wiederholen; jeder Fehler bricht ab.
    Die EXE überträgt sonst immer alle drei Module. Am echten 30K V2 (4.5.2) am 2026-12-22 mit den
    Original-Ansagen durchgelaufen: 40 s bis zur Antwort auf `05`, 28 ms je Block, zusammen 183 s.
    """
    sec = check_prompts_section(plan)
    blocks = -(-sec.length // APP_BLOCK)
    res = {"dry_run": dry_run, "section": sec.name, "blocks": blocks, "bytes": sec.length, "sent": 0}

    def note(msg: str, frac: float = 0.0):
        if progress:
            progress(msg, frac)

    def at(name: str, done: int = 0):
        if stage:
            stage(name, done, blocks)

    if dry_run:
        note(f"Würde senden: 01 05 01, {blocks} Blöcke 01 06 ({sec.length} B), 01 07 – nur an 0x3211")
        return res
    dev = opener(plan.model_pid)
    try:
        hid = Hid30k(dev)
        at("check")
        res["version"] = hid.version()                        # antwortet das Gerät überhaupt?
        if expect_version and tuple(res["version"][:len(expect_version)]) != tuple(expect_version):
            raise Hid30kError(f"Headset meldet Version {res['version']}, erwartet {expect_version}")
        note("Version " + ".".join(map(str, res["version"])))
        at("prepare")
        hid.command(OP_BEGIN, bytes((sec.ident & 0xFF,)))
        note("Beginn bestätigt")
        at("write")
        for i, chunk in enumerate(_chunks(sec.data, APP_BLOCK)):
            try:
                hid.send_data(chunk)
            except (Hid30kError, OSError) as exc:
                raise Hid30kError(f"{sec.name}: Abbruch bei Block {i + 1} von {blocks}: {exc}") from exc
            res["sent"] += len(chunk)
            if (i + 1) % 20 == 0 or i + 1 == blocks:
                at("write", i + 1)
            if (i + 1) % 100 == 0 or i + 1 == blocks:
                note(f"Block {i + 1}/{blocks}", (i + 1) / blocks)
        at("finish", blocks)
        hid.command(OP_END_SECTION)
        note("Ende bestätigt", 1.0)
    finally:
        dev.close()
    return res


def open_30k(pid: int, *, vid: int = VID_SENA):
    """Öffnet das HID-Gerät vid:pid über /dev/hidraw."""
    from . import hidraw
    info = hidraw.find_hidraw(vid, pid)
    if not info:
        raise DeviceNotPresent(f"Kein HID-Gerät {vid:04x}:{pid:04x} gefunden")
    if isinstance(info, list):
        info = info[0]
    return hidraw.HidrawDevice(getattr(info, "path", info))
