"""Sprachansagen-Partition `vp.bin` des Sena 30K: lesen, exportieren, ersetzen.

Am echten 30K_v3.5-build0.img bestätigt (Modul 1 des Sena-Containers):

* Read-only-CSR-Dateisystem, alle Felder BIG-ENDIAN (16-Bit-Wörter):
    0x00  'File'
    0x04  u32  Gesamtgröße in Wörtern (inkl. Trailer)
    0x08  u16  Anzahl Blöcke (Wurzel + Ordner + Dateien)
    0x0A  Blöcke à 12 Byte: u32 fno (Bits 31..24 Flags: 0x80 Ordner, 0x40 Code;
          Bits 23..0 Namens-Offset in Wörtern), u32 data_off, u32 size.
          Ordner: data_off = 1-basierter Index des ersten Kinds, size = Anzahl Kinder.
          Datei:  data_off = Daten-Offset in Wörtern, size = Größe in Byte.
    Namen:   u16 Länge in Wörtern, dann UTF-16BE (gleiche Namen werden geteilt).
    Daten:   4-Byte-ausgerichtet; identische Dateien teilen sich die Daten.
    Ende:    Füllbytes, dann Trailer: u32 Größe in Wörtern + 'File'.
    Prüfung: XOR aller 16-Bit-Wörter = 0.
  Keine 'fsr_dfu1'-Kennung, keine RSA-Signatur: diese Partition ist unsigniert.
  (Das interne CSR-Format `iFel` ist dasselbe mit little-endian Wörtern.)

* Ordner `<SPRACHE>_TARGET` mit je 89 Ansagen `N.prm`: rohes IMA-ADPCM
  (DVI/CWI-Variante, High-Nibble zuerst), 8000 Hz, mono, ohne Kopf,
  Startzustand (0, 0). Belegt durch Dekodierung: nur diese Lesart ergibt
  gleichanteilfreie Sprache, die in Stille endet.

Ersetzen arbeitet als gezielter Patch: alle nicht betroffenen Bytes bleiben
unverändert. Die Partition wächst nur mit ausdrücklichem `allow_grow=True`,
weil die Größe der Flash-Partition im Headset nicht bekannt ist.
"""
from __future__ import annotations

import math
import os
import shutil
import struct
import subprocess
import sys
import wave
from array import array
from dataclasses import dataclass
from functools import reduce
from operator import xor
from typing import Optional

from . import prompts as _prompts
from .i18n import _

MAGIC = b"File"
HEADER = 10
BLOCK = 12
FLAG_DIR = 0x80
FLAG_CODE = 0x40
RATE = 8000
ALIGN = 4
#: Längste erlaubte Ansage: CSR-Vorlagen kürzen die Größe auf 16 Bit (research/prompts-fs.md 3.1).
#: Im Original ist keine Ansage länger als 2,7 s; darüber ist nichts am Gerät geprüft.
MAX_PROMPT = 0xFFFC

#: Ordnerkürzel -> Sprache (Ordner heißen <KÜRZEL>_TARGET)
LANGUAGES = {
    "EN": "Englisch", "GM": "Deutsch", "FR": "Französisch", "SP": "Spanisch",
    "IT": "Italienisch", "KR": "Koreanisch", "JP": "Japanisch",
    "DC": "Niederländisch", "RS": "Russisch", "CN": "Chinesisch", "FN": "Finnisch",
}


class VpError(Exception):
    pass


@dataclass
class VpEntry:
    index: int
    path: str
    flags: int
    name_off: int
    data_off: int
    size: int

    @property
    def is_dir(self) -> bool:
        return bool(self.flags & FLAG_DIR)

    @property
    def start(self) -> int:
        return self.data_off * 2


def _align(n: int, a: int = ALIGN) -> int:
    return (n + a - 1) // a * a


def xor16_be(buf) -> int:
    """XOR aller 16-Bit-Wörter, big-endian gelesen."""
    a = array("H")
    a.frombytes(bytes(buf))
    if sys.byteorder == "little":
        a.byteswap()
    return reduce(xor, a, 0)


class VpImage:
    """Eine geladene vp.bin. Änderungen wirken auf `self.buf`."""

    def __init__(self, blob: bytes):
        self.buf = bytearray(blob)
        self._parse()

    # --- Lesen ----------------------------------------------------------------
    def _u16(self, off: int) -> int:
        return struct.unpack_from(">H", self.buf, off)[0]

    def _u32(self, off: int) -> int:
        return struct.unpack_from(">I", self.buf, off)[0]

    def _name_at(self, off_words: int) -> str:
        if off_words == 0:
            return ""
        p = off_words * 2
        n = self._u16(p)
        return bytes(self.buf[p + 2:p + 2 + 2 * n]).decode("utf-16-be").rstrip("\0")

    def _parse(self) -> None:
        b = self.buf
        if len(b) < HEADER + 8 or bytes(b[:4]) != MAGIC:
            raise VpError("keine vp.bin (Kennung 'File' fehlt)")
        if len(b) % 2:
            raise VpError("ungerade Dateilänge")
        size_words = self._u32(4)
        if size_words * 2 != len(b):
            raise VpError(f"Größe im Kopf ({size_words * 2} B) passt nicht zur Datei ({len(b)} B)")
        if bytes(b[-4:]) != MAGIC or self._u32(len(b) - 8) != size_words:
            raise VpError("Trailer fehlt oder passt nicht zum Kopf")
        n = self._u16(8)
        if HEADER + n * BLOCK > len(b):
            raise VpError("Blocktabelle reicht über das Dateiende")
        raw = [struct.unpack_from(">III", b, HEADER + i * BLOCK) for i in range(n)]
        paths: list[Optional[str]] = [None] * n
        paths[0] = ""
        stack, seen = [0], set()
        while stack:
            i = stack.pop()
            if i in seen:
                raise VpError("Zyklus im Verzeichnisbaum")
            seen.add(i)
            fno, doff, size = raw[i]
            if (fno >> 24) & FLAG_DIR:
                first = doff - 1
                for c in range(first, first + size):
                    if not 0 < c < n:
                        raise VpError(f"Kind-Index {c} außerhalb der Tabelle")
                    paths[c] = f"{paths[i]}/{self._name_at(raw[c][0] & 0xFFFFFF)}"
                    stack.append(c)
        self.entries: list[VpEntry] = []
        for i, (fno, doff, size) in enumerate(raw):
            if paths[i] is None:
                raise VpError(f"Block {i} hängt an keinem Ordner")
            e = VpEntry(i, paths[i] or "/", fno >> 24, fno & 0xFFFFFF, doff, size)
            if not e.is_dir and e.start + e.size > len(b) - 8:
                raise VpError(f"{e.path}: Daten reichen über das Ende")
            self.entries.append(e)
        self._files = {e.path: e for e in self.entries if not e.is_dir}
        self.data_end = max((_align(e.start + e.size) for e in self._files.values()),
                            default=_align(HEADER + n * BLOCK))
        self.slack = len(b) - 8 - self.data_end
        if self.slack < 0:
            raise VpError("Daten überlappen den Trailer")

    def files(self) -> dict[str, VpEntry]:
        return dict(self._files)

    def entry(self, path: str) -> VpEntry:
        try:
            return self._files[path]
        except KeyError:
            raise VpError(f"keine Datei {path!r} in vp.bin") from None

    def read(self, path: str) -> bytes:
        e = self.entry(path)
        return bytes(self.buf[e.start:e.start + e.size])

    def languages(self) -> list[str]:
        out = set()
        for p in self._files:
            top = p.split("/")[1]
            if top.endswith("_TARGET"):
                out.add(top[:-len("_TARGET")])
        return sorted(out)

    def prompt_ids(self, lang: str) -> list[int]:
        prefix = f"/{lang}_TARGET/"
        ids = []
        for p in self._files:
            if p.startswith(prefix) and p.endswith(".prm"):
                stem = p[len(prefix):-4]
                if stem.isdigit():
                    ids.append(int(stem))
        return sorted(ids)

    @staticmethod
    def prompt_path(lang: str, num: int) -> str:
        return f"/{lang}_TARGET/{num}.prm"

    def sharers(self, path: str) -> list[str]:
        e = self.entry(path)
        return sorted(f.path for f in self._files.values()
                      if f.data_off == e.data_off and f.path != path)

    def capacity(self, path: str) -> int:
        """Bytes, die an Ort und Stelle Platz haben (eigene Daten + Ausrichtung)."""
        e = self.entry(path)
        starts = sorted({f.start for f in self._files.values()})
        i = starts.index(e.start)
        end = starts[i + 1] if i + 1 < len(starts) else self.data_end
        return end - e.start

    def xor16(self) -> int:
        return xor16_be(self.buf)

    # --- Ändern ----------------------------------------------------------------
    def _set_entry(self, e: VpEntry, data_off: int, size: int) -> None:
        struct.pack_into(">II", self.buf, HEADER + e.index * BLOCK + 4, data_off, size)
        e.data_off, e.size = data_off, size

    def replace(self, path: str, data: bytes, *, allow_grow: bool = False) -> str:
        """Ersetzt die Daten einer Datei. Gibt zurück, wie ersetzt wurde."""
        e = self.entry(path)
        if e.flags & FLAG_CODE:
            raise VpError(f"{path} ist eine Code-Datei, keine Ansage")
        if len(data) % 2:
            data += b"\0"
        shared = self.sharers(path)
        cap = self.capacity(path)
        if not shared and len(data) <= cap:
            self.buf[e.start:e.start + cap] = data + bytes(cap - len(data))
            self._set_entry(e, e.data_off, len(data))
            how = "an Ort und Stelle"
        elif allow_grow:
            self._append(e, data)
            how = "angehängt (vp.bin wächst)"
        elif shared:
            raise VpError(f"{path} teilt seine Daten mit {', '.join(shared)}; "
                          "Ersetzen geht nur mit allow_grow (oder alle gleich ersetzen)")
        else:
            raise VpError(f"{path}: neue Ansage {len(data)} B "
                          f"({len(data) * 2 / RATE:.2f} s) passt nicht in den Platz "
                          f"von {cap} B ({cap * 2 / RATE:.2f} s)")
        self._fix_xor()
        return how

    def replace_all(self, paths: list[str], data: bytes, *,
                    allow_grow: bool = False) -> dict[str, str]:
        """Ersetzt mehrere Dateien durch dieselben Daten.

        Teilen sich Dateien ihre Daten und sind ALLE Teilhaber dabei, werden sie
        gemeinsam an Ort und Stelle ersetzt (bzw. einmal angehängt).
        """
        if len(data) % 2:
            data += b"\0"
        todo = list(dict.fromkeys(paths))
        for p in todo:
            if self.entry(p).flags & FLAG_CODE:       # früh prüfen
                raise VpError(f"{p} ist eine Code-Datei, keine Ansage")
        results: dict[str, str] = {}
        while todo:
            p = todo.pop(0)
            group = [p] + self.sharers(p)
            if len(group) > 1 and set(group) <= set(todo) | {p}:
                e = self.entry(p)
                cap = self.capacity(p)
                if len(data) <= cap:
                    self.buf[e.start:e.start + cap] = data + bytes(cap - len(data))
                    how = "an Ort und Stelle (gemeinsam)"
                elif allow_grow:
                    self._append(e, data)
                    how = "angehängt (gemeinsam, vp.bin wächst)"
                else:
                    raise VpError(f"{p}: neue Ansage {len(data)} B passt nicht in {cap} B")
                for q in group:
                    self._set_entry(self.entry(q), e.data_off, len(data))
                    results[q] = how
                    if q in todo:
                        todo.remove(q)
                continue
            results[p] = self.replace(p, data, allow_grow=allow_grow)
        self._fix_xor()
        return results

    def rearrange(self, new: dict[str, bytes], *, give_up: tuple[str, ...] = (),
                  base: str = "EN", dry_run: bool = False) -> dict:
        """Ansagen neu anordnen, damit einzelne länger werden können. Die Dateigröße bleibt gleich.

        `give_up`: Sprachen, die ihren Platz abgeben. Ihre Einträge bleiben bestehen und zeigen auf
        die Ansage gleicher Nummer der Sprache `base` (geteilte Daten gibt es auch im Original).
        Alles außer Ansagen (Spracherkennung `/NowSpeakASR`) behält Ort und Inhalt.
        Gibt Belegung und freien Rest in Byte zurück; passt es nicht, bleibt das Bild unverändert.
        Mit `dry_run` wird nur gerechnet.
        """
        langs = set(self.languages())
        if base in give_up or base not in langs or not set(give_up) <= langs:
            raise VpError("Sprachen zum Freigeben passen nicht zu dieser Firmware")
        prompts = {p: e for p, e in self._files.items()
                   if p.split("/")[1].endswith("_TARGET") and p.endswith(".prm")
                   and not e.flags & FLAG_CODE}
        for p, d in new.items():
            if p not in prompts:
                raise VpError(f"{p} ist keine Ansage")
            if p.split("/")[1][:-len("_TARGET")] in give_up:
                raise VpError(f"{p}: diese Sprache gibt ihren Platz ab")
            if not 0 < len(d) <= MAX_PROMPT:
                raise VpError(f"{p}: {len(d) * 2 / RATE:.1f} s – erlaubt sind höchstens "
                              f"{MAX_PROMPT * 2 / RATE:.1f} s")
        blobs: dict[bytes, list[VpEntry]] = {}
        for p, e in prompts.items():
            lang, name = p[1:].split("/", 1)
            src = f"/{base}_TARGET/{name}" if lang[:-len("_TARGET")] in give_up else p
            if src not in prompts:
                raise VpError(f"{base} hat keine Ansage {name}")
            data = new.get(src, None)
            data = self.read(src) if data is None else data + b"\0" * (len(data) % 2)
            blobs.setdefault(data, []).append(e)
        # freie Bereiche = Datenbereich ohne die festen Dateien
        names_end = min(e.start for e in self._files.values())
        # Nach einem früheren Umräumen liegt freier Platz am Dateiende, hinter der letzten Ansage:
        # mitbenutzen, aber 16 Byte Füllbereich (Original: 12 bis 16) und die 8 Byte Schluss stehen lassen
        end = max(self.data_end, (len(self.buf) - 8 - 16) // ALIGN * ALIGN)
        fixed = sorted((e.start, _align(e.start + e.size))
                       for p, e in self._files.items() if p not in prompts)
        gaps, pos = [], names_end
        for a, b in [*fixed, (end, end)]:
            if a > pos:
                gaps.append([pos, a])
            pos = max(pos, b)
        total = sum(b - a for a, b in gaps)
        place = []
        for data in sorted(blobs, key=lambda d: (-len(d), blobs[d][0].index)):
            need = _align(len(data))
            gap = next((g for g in gaps if g[1] - g[0] >= need), None)
            if gap is None:
                over = sum(_align(len(d)) for d in blobs) - total
                raise VpError(f"Die Ansagen passen nicht: {max(over, need) * 2 / RATE:.1f} s zu viel. "
                              "Kürzen oder weitere Sprachen freigeben")
            place.append((gap[0], data))
            gap[0] += need
        res = {"total": total, "free": sum(b - a for a, b in gaps)}
        if dry_run:
            return res
        for a, b in gaps:
            self.buf[a:b] = bytes(b - a)
        self.slack -= end - self.data_end
        self.data_end = end
        for start, data in place:
            self.buf[start:start + _align(len(data))] = data + bytes(_align(len(data)) - len(data))
            for e in blobs[data]:
                self._set_entry(e, start // 2, len(data))
        self._fix_xor()
        return res

    def _append(self, e: VpEntry, data: bytes) -> None:
        start = self.data_end                         # schon 4-Byte-ausgerichtet
        blob = data + bytes(_align(len(data)) - len(data))
        slack = bytes(self.buf[self.data_end:self.data_end + self.slack])
        if len(slack) < 4:
            slack += bytes(4 - len(slack))
        buf = bytearray(self.buf[:self.data_end]) + blob + slack
        size_words = (len(buf) + 8) // 2
        buf += struct.pack(">I", size_words) + MAGIC
        struct.pack_into(">I", buf, 4, size_words)
        self.buf = buf
        self._set_entry(e, start // 2, len(data))
        self.data_end = start + len(blob)
        self.slack = len(slack)

    def _fix_xor(self) -> None:
        x = self.xor16()
        if not x:
            return
        if self.slack < 2:
            raise VpError("kein Füllwort für die XOR-Prüfsumme frei")
        off = self.data_end                           # erstes Füllwort
        w = struct.unpack_from(">H", self.buf, off)[0] ^ x
        struct.pack_into(">H", self.buf, off, w)

    def to_bytes(self) -> bytes:
        """Fertige vp.bin; wird vorher vollständig neu geprüft."""
        out = bytes(self.buf)
        VpImage(out)
        if xor16_be(out):
            raise VpError("XOR-Prüfsumme ist nicht 0")
        return out


def build_vp(files: dict[str, bytes], *, slack: int = 16,
             code_suffixes: tuple[str, ...] = (".kap",)) -> bytes:
    """Baut eine vp.bin im selben Format (eine Ordnerebene).

    Gleiche Namen und gleiche Daten werden geteilt, Daten 4-Byte-ausgerichtet,
    danach `slack` Füllbytes (das erste Wort gleicht die XOR-Prüfsumme aus) und
    der Trailer. Nicht byteidentisch mit Senas Werkzeug, aber formatgleich.
    """
    if slack < 2 or slack % 2:
        raise VpError("slack muss gerade und mindestens 2 sein")
    dirs: dict[str, list[tuple[str, bytes]]] = {}
    root_files: list[tuple[str, bytes]] = []
    for path, data in files.items():
        parts = path.strip("/").split("/")
        if len(parts) == 1:
            root_files.append((parts[0], bytes(data)))
        elif len(parts) == 2:
            dirs.setdefault(parts[0], []).append((parts[1], bytes(data)))
        else:
            raise VpError(f"nur eine Ordnerebene: {path}")

    def natural(item):
        stem = item[0].split(".")[0]
        return (0, int(stem), item[0]) if stem.isdigit() else (1, 0, item[0])

    root_files.sort(key=natural)
    dir_names = sorted(dirs)
    n_top = len(dir_names) + len(root_files)
    entries = [["", FLAG_DIR, None, 1, n_top]]           # Wurzel
    nxt = 1 + n_top
    for d in dir_names:
        dirs[d].sort(key=natural)
        entries.append([d, FLAG_DIR, None, nxt, len(dirs[d])])
        nxt += len(dirs[d])
    entries += [[nm, 0, data, 0, 0] for nm, data in root_files]
    for d in dir_names:
        entries += [[nm, 0, data, 0, 0] for nm, data in dirs[d]]
    n = len(entries)

    pos = HEADER + n * BLOCK
    name_off: dict[str, int] = {}
    pool = bytearray()
    for e in entries:
        if e[0] and e[0] not in name_off:
            name_off[e[0]] = (pos + len(pool)) // 2
            enc = e[0].encode("utf-16-be")
            pool += struct.pack(">H", len(enc) // 2) + enc
    data_start = _align(pos + len(pool))
    data_off: dict[bytes, int] = {}
    blob = bytearray()
    for e in entries:
        if e[2] is not None and e[2] not in data_off:
            data_off[e[2]] = (data_start + len(blob)) // 2
            blob += e[2] + bytes(_align(len(e[2])) - len(e[2]))
    slack_start = data_start + len(blob)
    total = slack_start + slack + 8
    buf = bytearray(total)
    buf[:4] = MAGIC
    struct.pack_into(">IH", buf, 4, total // 2, n)
    for i, (nm, flags, data, first, count) in enumerate(entries):
        noff = name_off.get(nm, 0)
        if flags & FLAG_DIR:
            rec = ((FLAG_DIR << 24) | noff, first + 1, count)
        else:
            code = FLAG_CODE if nm.endswith(code_suffixes) else 0   # wie t2sisxtts_kal.kap
            rec = ((code << 24) | noff, data_off[data], len(data))
        struct.pack_into(">III", buf, HEADER + i * BLOCK, *rec)
    buf[pos:pos + len(pool)] = pool
    buf[data_start:slack_start] = blob
    buf[-8:] = struct.pack(">I", total // 2) + MAGIC
    x = xor16_be(buf)
    if x:
        w = struct.unpack_from(">H", buf, slack_start)[0] ^ x
        struct.pack_into(">H", buf, slack_start, w)
    return bytes(buf)


# =============================================================================
# Audio
# =============================================================================
def decode_prompt(data: bytes) -> list[int]:
    samples, _ = _prompts.adpcm_decode(data)
    return samples


def _adpcm_tables() -> tuple[list[int], list[int]]:
    """Je (Index, Nibble): vorzeichenbehaftete Änderung und nächster Index (wie der Dekoder)."""
    diff, nidx = [], []
    top = len(_prompts.STEP_TABLE) - 1
    for idx, step in enumerate(_prompts.STEP_TABLE):
        for nib in range(16):
            d = step >> 3
            if nib & 4:
                d += step
            if nib & 2:
                d += step >> 1
            if nib & 1:
                d += step >> 2
            diff.append(-d if nib & 8 else d)
            nidx.append(min(top, max(0, idx + _prompts.INDEX_DELTA[nib])))
    return diff, nidx


_DIFF, _NIDX = _adpcm_tables()


def adpcm_encode_trellis(samples: list[int], paths: int = 8) -> bytes:
    """IMA-ADPCM mit Vorausschau („Trellis“): behält die `paths` besten Wege.

    Statt je Sample gierig den nächstliegenden Wert zu nehmen, werden mehrere
    Kodierwege parallel verfolgt und am Ende der mit dem kleinsten Gesamtfehler
    gewählt. Ergibt bei Sprache etwa 2 dB weniger Kodierrauschen; der Datenstrom
    bleibt normales IMA-ADPCM (der Dekoder im Headset ändert sich nicht).
    Je Weg werden nur die gierige Stufe, ihre Nachbarn und um 0 beide Vorzeichen
    probiert – so gut wie alle 16 Nibbles, aber etwa dreimal schneller.
    """
    steps, diff, nidx = _prompts.STEP_TABLE, _DIFF, _NIDX
    live: list[tuple] = [(0, 0, 0, None)]            # (Fehler, Wert, Index, Verlauf)
    for x in samples:
        x = -32768 if x < -32768 else 32767 if x > 32767 else x
        best: dict = {}
        get = best.get
        for err, v0, idx, hist in live:
            d = x - v0
            sign = 8 if d < 0 else 0
            m = (abs(d) << 2) // steps[idx]
            if m > 7:
                m = 7
            base = idx << 4
            cands = [sign | m]
            if m > 0:
                cands.append(sign | (m - 1))
            if m < 7:
                cands.append(sign | (m + 1))
            if m <= 1:
                cands += [(8 - sign), (8 - sign) | 1]
            for nib in cands:
                v = v0 + diff[base + nib]
                v = -32768 if v < -32768 else 32767 if v > 32767 else v
                e = err + (x - v) * (x - v)
                key = (v, nidx[base + nib])
                old = get(key)
                if old is None or e < old[0]:
                    best[key] = (e, v, key[1], (nib, hist))
        live = sorted(best.values(), key=lambda t: t[0])[:paths]
    nibs: list[int] = []
    hist = live[0][3]
    while hist:
        nibs.append(hist[0])
        hist = hist[1]
    nibs.reverse()
    if len(nibs) % 2:
        nibs.append(0)                                # wie das ADK-Werkzeug
    return bytes((nibs[i] << 4) | nibs[i + 1] for i in range(0, len(nibs), 2))


def encode_prompt(samples: list[int], *, paths: int = 8) -> bytes:
    """Kodiert 8-kHz-Samples zu IMA-ADPCM für eine Ansage (gerade Byteanzahl).

    ``paths=1`` = einfacher gieriger Kodierer (wie Senas/CSRs Werkzeug).
    """
    payload, _ = _prompts.adpcm_encode(samples)
    if paths > 1 and samples:
        better = adpcm_encode_trellis(samples, paths)
        # Absicherung: nie schlechter als der gierige Kodierer (Strahlsuche kann ihn verwerfen)
        if _sq_err(samples, better) <= _sq_err(samples, payload):
            payload = better
    return payload + (b"\0" if len(payload) % 2 else b"")


def _sq_err(samples: list[int], payload: bytes) -> int:
    dec = decode_prompt(payload)
    return sum((a - b) * (a - b) for a, b in zip(samples, dec))


def write_wav(path: str, samples: list[int], rate: int = RATE) -> None:
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def _bessel_i0(x: float) -> float:
    total, term, k = 1.0, 1.0, 1
    while term > 1e-12 * total:
        term *= (x / (2 * k)) ** 2
        total += term
        k += 1
    return total


def resample(samples: list[int], src: int, dst: int, *, zeros: int = 12,
             cutoff: float = 0.92, beta: float = 8.0) -> list[int]:
    """Abtastrate wandeln ohne ffmpeg: gefensterter Sinc-Tiefpass (Kaiser), mehrphasig.

    Grenzfrequenz ``cutoff`` × halbe Zielrate (8 kHz → bis etwa 3,7 kHz), Sperrdämpfung
    um 70 dB: Frequenzen über 4 kHz spiegeln sich nicht als Störtöne in die Ansage.
    """
    if src == dst or not samples:
        return list(samples)
    if src <= 0 or dst <= 0:
        raise VpError(f"ungültige Abtastrate {src} → {dst}")
    from fractions import Fraction
    ratio = Fraction(dst, src)                       # Ausgabe je Eingabe-Sample
    up, down = ratio.numerator, ratio.denominator
    phases = up if up <= 512 else 512                # ungerade Raten: Phase runden
    fc = 0.5 * cutoff * min(1.0, dst / src)          # Grenzfrequenz in Zyklen/Eingabe-Sample
    half = max(2, math.ceil(zeros / (2 * fc)))       # Filter-Halbbreite in Eingabe-Samples
    norm = _bessel_i0(beta)
    table = []
    for p in range(phases):
        frac = p / phases
        row = []
        for k in range(-half + 1, half + 1):
            t = frac - k                              # Abstand Ausgabezeitpunkt – Eingabe-Sample
            w = 1.0 - (t / half) ** 2
            if w <= 0:
                row.append(0.0)
                continue
            arg = 2 * fc * t
            sinc = 1.0 if arg == 0 else math.sin(math.pi * arg) / (math.pi * arg)
            row.append(2 * fc * sinc * _bessel_i0(beta * math.sqrt(w)) / norm)
        table.append(row)
    pad = [0] * half
    x = pad + list(samples) + pad
    width = 2 * half
    from operator import mul
    out = []
    n_out = (len(samples) * up) // down
    for j in range(n_out):
        num = j * down                                # Ausgabezeit in 1/up Eingabe-Samples
        i, rem = divmod(num, up)
        phase = rem if phases == up else (rem * phases) // up
        start = i + 1                                 # x[i + k] mit k ab -half+1, um half verschoben
        v = sum(map(mul, x[start:start + width], table[phase]))
        out.append(-32768 if v < -32768 else 32767 if v > 32767 else int(round(v)))
    return out


#: alter Name (vor 0.2): einfache Mittelwert-/Linear-Umrechnung, jetzt Sinc
_resample_linear = resample


def _riff_chunks(data: bytes):
    if len(data) < 12 or data[:4] not in (b"RIFF", b"RF64") or data[8:12] != b"WAVE":
        raise VpError(_("This is not a WAV file."))
    pos = 12
    while pos + 8 <= len(data):
        cid = data[pos:pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        body = data[pos + 8:pos + 8 + size]
        yield cid, body
        pos += 8 + size + (size & 1)


def read_wav(path: str) -> tuple[list[int], int, int]:
    """WAV lesen → ``(16-Bit-Samples verschachtelt, Rate, Kanäle)``.

    Versteht 8/16/24/32-Bit-Ganzzahl und 32/64-Bit-Gleitkomma, auch WAVE_FORMAT_EXTENSIBLE
    (z. B. Audacity-, DAW- oder Handy-Aufnahmen) – ohne ffmpeg.
    """
    with open(path, "rb") as fh:
        data = fh.read()
    fmt = frames = None
    for cid, body in _riff_chunks(data):
        if cid == b"fmt " and len(body) >= 16:
            fmt = body
        elif cid == b"data":
            frames = body
    if fmt is None or frames is None:
        raise VpError(_("The WAV file is damaged (no audio data)."))
    tag, channels, rate, _bps, align, bits = struct.unpack_from("<HHIIHH", fmt)
    if tag == 0xFFFE and len(fmt) >= 26:              # EXTENSIBLE: Unterformat-GUID
        tag = struct.unpack_from("<H", fmt, 24)[0]
    width = (bits + 7) // 8
    if channels < 1 or rate <= 0 or width < 1 or align < width * channels:
        raise VpError(_("The WAV file is damaged (no audio data)."))
    if align != width * channels:                     # z. B. 20 Bit in 3 Byte
        width = align // channels
    frames = frames[:len(frames) // align * align]
    big = sys.byteorder == "big"
    if tag == 3 and width in (4, 8):                  # IEEE-Gleitkomma
        a = array("f" if width == 4 else "d", frames)
        if big:
            a.byteswap()
        out = [int(v * 32767.0) if -1.0 < v < 1.0 else (32767 if v >= 1.0 else -32768) for v in a]
    elif tag == 1 and width == 1:                     # 8 Bit, vorzeichenlos
        out = [(b - 128) << 8 for b in frames]
    elif tag == 1 and width == 2:
        a = array("h", frames)
        if big:
            a.byteswap()
        out = a.tolist()
    elif tag == 1 and width in (3, 4):                # obere 16 Bit übernehmen
        hi = bytearray(len(frames) // width * 2)
        hi[0::2] = frames[width - 2::width]
        hi[1::2] = frames[width - 1::width]
        a = array("h", bytes(hi))
        if big:
            a.byteswap()
        out = a.tolist()
    else:
        raise VpError(_("This WAV format is not supported ({bits} bit, format {tag}).", bits=bits, tag=tag))
    return out, rate, channels


def _downmix(samples: list[int], channels: int) -> list[int]:
    if channels <= 1:
        return list(samples)
    return [sum(samples[i:i + channels]) // channels
            for i in range(0, len(samples) - channels + 1, channels)]


def find_ffmpeg() -> Optional[str]:
    """ffmpeg im PATH oder an üblichen Orten (macOS: Homebrew/MacPorts; Windows: neben dem Programm).

    Aus dem Finder gestartete Mac-Apps sehen /opt/homebrew/bin nicht im PATH.
    """
    import sys
    found = shutil.which("ffmpeg")
    if found:
        return found
    extra: list[str] = []
    if sys.platform == "darwin":
        extra = ["/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"]
    elif sys.platform == "win32":
        extra = [os.path.dirname(sys.executable)]
    for d in extra:
        found = shutil.which("ffmpeg", path=d)
        if found:
            return found
    return None


def _afconvert(path: str, rate: int) -> Optional[list[int]]:
    """macOS: MP3/M4A/AAC/AIFF/FLAC über Apples eingebautes afconvert (kein ffmpeg nötig)."""
    exe = "/usr/bin/afconvert"
    if sys.platform != "darwin" or not os.path.exists(exe):
        return None
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        proc = subprocess.run([exe, "-f", "WAVE", "-d", f"LEI16@{rate}", "-c", "1", path, tmp],
                              capture_output=True, check=False)
        if proc.returncode != 0:
            return None
        samples, src, channels = read_wav(tmp)
        return resample(_downmix(samples, channels), src, rate)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def load_audio(path: str, rate: int = RATE) -> list[int]:
    """Liest eine Audiodatei als 16-Bit-Mono mit `rate` Hz.

    Mit ffmpeg: jedes Format (WAV, MP3, OGG, …). Ohne ffmpeg: WAV in allen gängigen
    Varianten, auf dem Mac zusätzlich alles, was macOS selbst kann (MP3, M4A, AIFF …).
    """
    path = os.path.abspath(path)
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        proc = subprocess.run(
            [ffmpeg, "-v", "error", "-nostdin", "-i", path, "-ac", "1", "-ar", str(rate),
             "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"],
            capture_output=True, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode != 0:
            raise VpError(f"ffmpeg konnte {path} nicht lesen: "
                          f"{proc.stderr.decode(errors='replace').strip()}")
        pcm = proc.stdout[:len(proc.stdout) // 2 * 2]
        return list(struct.unpack(f"<{len(pcm) // 2}h", pcm))
    with open(path, "rb") as fh:
        head = fh.read(12)
    if head[:4] in (b"RIFF", b"RF64") and head[8:12] == b"WAVE":
        samples, src_rate, channels = read_wav(path)
        return resample(_downmix(samples, channels), src_rate, rate)
    converted = _afconvert(path, rate)
    if converted is not None:
        return converted
    raise VpError(_("Without ffmpeg only WAV files can be used.") + " " + _(
        "Install ffmpeg (Windows: winget install ffmpeg, macOS: brew install ffmpeg) "
        "or save the sound as WAV."))


def active_rms(samples: list[int], frame: int = 160) -> float:
    """RMS über die lauten 20-ms-Abschnitte (Stille zählt nicht mit)."""
    frames = []
    for i in range(0, len(samples) - frame + 1, frame):
        f = samples[i:i + frame]
        frames.append(math.sqrt(sum(x * x for x in f) / frame))
    if not frames:
        return math.sqrt(sum(x * x for x in samples) / len(samples)) if samples else 0.0
    top = max(frames)
    loud = [r for r in frames if r >= 0.1 * top] or frames
    return sum(loud) / len(loud)


def match_level(samples: list[int], reference: list[int], *,
                gain_db: float = 0.0, peak_limit: float = 0.9) -> list[int]:
    """Skaliert `samples` auf den Pegel der Original-Ansage (+ gain_db)."""
    r_new = active_rms(samples)
    if r_new == 0:
        return list(samples)
    g = active_rms(reference) / r_new * 10 ** (gain_db / 20)
    peak = max(abs(x) for x in samples) * g
    if peak > 32767 * peak_limit:
        g *= 32767 * peak_limit / peak
    return [max(-32768, min(32767, int(round(x * g)))) for x in samples]


def apply_gain(samples: list[int], gain_db: float) -> list[int]:
    """Pegel um `gain_db` ändern (ohne Angleichen an das Original), mit Begrenzung."""
    if not gain_db:
        return list(samples)
    g = 10 ** (gain_db / 20)
    return [max(-32768, min(32767, int(round(x * g)))) for x in samples]


def fit_to(samples: list[int], max_bytes: int, *, fade_ms: int = 20) -> list[int]:
    """Kürzt so, dass das ADPCM höchstens `max_bytes` belegt (mit kurzer Ausblendung)."""
    max_samples = max_bytes * 2
    if len(samples) <= max_samples:
        return samples
    out = list(samples[:max_samples])
    fade = min(len(out), RATE * fade_ms // 1000)
    for i in range(fade):
        out[-1 - i] = int(out[-1 - i] * i / fade)
    return out
