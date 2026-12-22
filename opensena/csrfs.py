"""Read-only-Dateisystem von CSR/BlueCore-Firmware (``iFel``-Format).

Dieses Modul liest, listet, extrahiert und *baut neu* das eingebettete Read-only-
Dateisystem der CSR867x/BlueCore-Headset-Firmware (ADK ``packfile``-Format). Es
arbeitet auf dem **FS-Bereich** eines DFU-Containers – also ab der ``fsr_dfu1``-
Bereichs-ID bzw., bei einem rohen Blob, direkt ab dem ``iFel``-Magic. Den
DFU-Container selbst (``CSR-dfu2`` …) zerlegt ein anderes Modul (``dfufile.py``).

Formatquellen und Belegstand: siehe ``research/prompts-fs.md`` (Abschnitt 2).
Kurz:

* Alle 32-bit-Felder des FS-**Body** sind PDP-/middle-endian (die beiden 16-bit-
  Hälften getauscht). 16-bit-Felder (``nfiles``, Namenslänge) sind normales LE.
  Achtung: der umgebende DFU-**Header** ist dagegen reines LE – das ist nicht hier.
* Namen sind UTF-16LE mit u16-Längenpräfix (Länge in *Worten*).
* Blocktabelle: 12 Byte je Eintrag ``(fno, data_off, size)``, alle PDP-u32.
* Dateidaten sind auf 2 Worte (dwort) ausgerichtet.
* Abschluss: ``size_in_words``-Kopie (PDP) + ``iFel``.

Grenzen des Neubauens: Die 128-Byte-RSA-Signatur eines signierten FS-Bereichs lässt
sich **nicht** neu berechnen (privater Schlüssel fehlt und ist nicht nötig für die
Analyse). :meth:`CsrFilesystem.build` reicht Signatur und 32-bit-Digest unverändert
durch und stellt nur die 16-bit-XOR-Quersumme (= 0) wieder her. Ein FS mit
geänderter Datei hat deshalb eine ungültige Signatur und wird vom Gerät über
USB-DFU abgewiesen; siehe ``research/prompts-fs.md`` Abschnitt 6.

Reine Standardbibliothek. Keine Netz-/Geräte-/Paketzugriffe.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Format-Konstanten (zentrale, an echter Sena-Firmware prüfbare Annahmen).
# Siehe research/prompts-fs.md Abschnitt 7.
# ---------------------------------------------------------------------------

AREA_ID = b"fsr_dfu1"       # ID eines signierten FS-Bereichs im DFU-Container
FS_MAGIC = b"iFel"          # PDP-Speicherung von "File"; Wort 0 des FS-Body
SIGNATURE_SIZE = 128        # RSA-1024-Signatur (nur bei signiertem Bereich)
DIGEST_SIZE = 4             # 32-bit-Quersumme (unidentifiziert, wird durchgereicht)
WORD_SIZE = 2               # ein "Wort" = 16 bit
DATA_ALIGN_WORDS = 2        # Dateidaten auf Vielfaches von 2 Worten ausgerichtet

FLAG_DIRECTORY = 0x80       # obere 8 bit von fno: Eintrag ist Verzeichnis
FLAG_CODE = 0x40            # Code-/wide-Datei (StreamFileSource liefert dafür 0)

_BLOCK_ENTRY_SIZE = 12      # (fno, data_off, size), je PDP-u32


class CsrFsError(Exception):
    """Fehler beim Parsen/Bauen eines CSR-Dateisystems."""


# ---------------------------------------------------------------------------
# PDP-/middle-endian-Helfer
# ---------------------------------------------------------------------------

def pdp_swap(value: int) -> int:
    """Tauscht die beiden 16-bit-Hälften eines 32-bit-Wertes (middle-endian).

    Die Abbildung ist ihre eigene Inverse.
    """
    value &= 0xFFFFFFFF
    return ((value >> 16) & 0xFFFF) | ((value & 0xFFFF) << 16)


def read_pdp_u32(buf: bytes, off: int) -> int:
    """Liest ein PDP-u32 (32-bit middle-endian) ab ``off``."""
    return pdp_swap(struct.unpack_from("<I", buf, off)[0])


def pack_pdp_u32(value: int) -> bytes:
    """Packt ``value`` als PDP-u32."""
    return struct.pack("<I", pdp_swap(value))


def xor16(buf: bytes) -> int:
    """16-bit-XOR-Quersumme über ``buf`` (ungerade Länge: letztes Byte als LSB).

    Über einen gültigen FS-Body muss das Ergebnis 0 sein.
    """
    acc = 0
    n = len(buf)
    full = n & ~1
    for i in range(0, full, 2):
        acc ^= buf[i] | (buf[i + 1] << 8)
    if n & 1:
        acc ^= buf[full]
    return acc & 0xFFFF


# ---------------------------------------------------------------------------
# Datenmodell
# ---------------------------------------------------------------------------

@dataclass
class FsEntry:
    """Ein Block-Eintrag der FS-Tabelle (Datei oder Verzeichnis)."""

    index: int
    name: str
    flags: int
    #: Verzeichnis: 1-basierter Index des ersten Kindes; Datei: Daten-Offset (Worte).
    data_off: int
    #: Verzeichnis: Anzahl Kinder; Datei: Größe in Byte.
    size: int
    #: Nur bei Dateien gesetzt: der rohe Inhalt.
    data: bytes = b""

    @property
    def is_dir(self) -> bool:
        return bool(self.flags & FLAG_DIRECTORY)

    @property
    def is_code(self) -> bool:
        return bool(self.flags & FLAG_CODE)


@dataclass
class CsrFilesystem:
    """Geparstes CSR-``iFel``-Dateisystem.

    Nach dem Parsen ist :attr:`entries` die Blocktabelle in Originalreihenfolge
    (Block 0 = Wurzelverzeichnis). :meth:`files` liefert die flache Pfadliste.
    """

    #: 128-Byte-RSA-Signatur oder ``b""`` bei einem bare-``iFel``-Blob.
    signature: bytes = b""
    #: 4-Byte-Digest oder ``b""`` bei einem bare-Blob.
    digest: bytes = b""
    #: Blocktabelle in Originalreihenfolge.
    entries: list[FsEntry] = field(default_factory=list)
    #: True, wenn der Blob mit ``fsr_dfu1`` (Signatur + Digest) begann.
    signed: bool = False
    #: Slack-Bytes zwischen letzter Datei und Trailer im Original (für exakten Round-Trip).
    _orig_slack: bytes = b""
    #: size_in_words des Originals (für exakten Round-Trip, wenn nichts geändert wird).
    _orig_siw: int = 0

    # -- Baum-Helfer --------------------------------------------------------

    def files(self) -> dict[str, FsEntry]:
        """Flache Abbildung ``"/pfad/name" -> FsEntry`` aller Dateien (keine Verzeichnisse)."""
        out: dict[str, FsEntry] = {}

        def walk(idx: int, prefix: str) -> None:
            entry = self.entries[idx]
            if entry.is_dir:
                sub = prefix + (entry.name + "/" if entry.name else "")
                first = entry.data_off - 1
                for child in range(first, first + entry.size):
                    if 0 <= child < len(self.entries):
                        walk(child, sub)
            else:
                out[prefix + entry.name] = entry

        if self.entries:
            walk(0, "/")
        return out

    def list_files(self) -> list[tuple[str, int, int]]:
        """``[(pfad, größe, flags), ...]`` sortiert nach Pfad."""
        return sorted(
            (p, e.size, e.flags) for p, e in self.files().items()
        )

    def read_file(self, path: str) -> bytes:
        """Inhalt der Datei unter ``path`` (z. B. ``"/prompts/0.prm"``)."""
        tbl = self.files()
        key = path if path.startswith("/") else "/" + path
        if key not in tbl:
            raise KeyError(path)
        return tbl[key].data

    def replace_file(self, path: str, data: bytes) -> None:
        """Ersetzt den Inhalt einer existierenden Datei (für :meth:`build`)."""
        tbl = self.files()
        key = path if path.startswith("/") else "/" + path
        if key not in tbl:
            raise KeyError(path)
        entry = tbl[key]
        entry.data = bytes(data)
        entry.size = len(data)

    # -- Parsen -------------------------------------------------------------

    @classmethod
    def parse(cls, blob: bytes) -> "CsrFilesystem":
        """Parst einen FS-Bereich (ab ``fsr_dfu1`` oder ``iFel``) bzw. sucht das Magic."""
        signature = b""
        digest = b""
        signed = False
        magic_off = -1

        if blob[: len(AREA_ID)] == AREA_ID:
            signed = True
            off = len(AREA_ID)
            signature = blob[off : off + SIGNATURE_SIZE]
            off += SIGNATURE_SIZE
            digest = blob[off : off + DIGEST_SIZE]
            off += DIGEST_SIZE
            if blob[off : off + len(FS_MAGIC)] == FS_MAGIC:
                magic_off = off
        if magic_off < 0:
            # bare blob oder leicht abweichender Kopf: Magic suchen
            if blob[: len(FS_MAGIC)] == FS_MAGIC:
                magic_off = 0
            else:
                magic_off = blob.find(FS_MAGIC)
        if magic_off < 0:
            raise CsrFsError("kein iFel-Magic gefunden")

        return cls._parse_body(blob, magic_off, signature, digest, signed)

    @classmethod
    def _parse_body(
        cls, blob: bytes, mstart: int, signature: bytes, digest: bytes, signed: bool
    ) -> "CsrFilesystem":
        if blob[mstart : mstart + len(FS_MAGIC)] != FS_MAGIC:
            raise CsrFsError("iFel-Magic an erwarteter Stelle fehlt")

        size_in_words = read_pdp_u32(blob, mstart + 4)
        nfiles = struct.unpack_from("<H", blob, mstart + 8)[0]

        entries: list[FsEntry] = []
        p = mstart + 10
        for i in range(nfiles):
            if p + _BLOCK_ENTRY_SIZE > len(blob):
                raise CsrFsError(f"Blocktabelle reicht über das Puffer-Ende (Eintrag {i})")
            fno = read_pdp_u32(blob, p)
            data_off = read_pdp_u32(blob, p + 4)
            size = read_pdp_u32(blob, p + 8)
            p += _BLOCK_ENTRY_SIZE

            name_off = fno & 0xFFFFFF
            flags = (fno >> 24) & 0xFF
            name = ""
            if name_off:
                np = mstart + name_off * WORD_SIZE
                nlen_words = struct.unpack_from("<H", blob, np)[0]
                raw = blob[np + 2 : np + 2 + nlen_words * WORD_SIZE]
                name = raw.decode("utf-16-le", "replace")
            entries.append(FsEntry(i, name, flags, data_off, size))

        # Dateidaten anhängen
        for entry in entries:
            if not entry.is_dir:
                start = mstart + entry.data_off * WORD_SIZE
                entry.data = blob[start : start + entry.size]

        fs = cls(
            signature=signature,
            digest=digest,
            entries=entries,
            signed=signed,
            _orig_siw=size_in_words,
        )

        # Slack (für exakten Round-Trip): Bereich zwischen Ende der letzten Datei
        # und dem 4-Wort-Trailer.
        data_entries = [e for e in entries if not e.is_dir]
        if data_entries:
            last = max(data_entries, key=lambda e: e.data_off)
            end_word = last.data_off + (last.size + 1) // 2
            slack_start = mstart + end_word * WORD_SIZE
            slack_end = mstart + (size_in_words - 4) * WORD_SIZE
            if 0 <= slack_start <= slack_end <= len(blob):
                fs._orig_slack = blob[slack_start:slack_end]
        return fs

    # -- Aus einem Verzeichnisbaum erzeugen ---------------------------------

    @classmethod
    def from_tree(cls, tree: dict, *, signed: bool = False) -> "CsrFilesystem":
        """Baut ein frisches FS aus einem verschachtelten Baum.

        ``tree`` ist ein Dict: Schlüssel = Name, Wert = ``bytes`` (Datei) oder
        ``dict`` (Unterverzeichnis). Die Wurzel (Block 0) hat keinen Namen.

        Die Block-Indizes werden so vergeben, dass die Kinder jedes Verzeichnisses
        einen zusammenhängenden Indexbereich belegen (BFS) – so wie es das
        ``data_off = erster_kind_index + 1`` / ``size = anzahl_kinder``-Schema des
        Formats verlangt.
        """
        entries: list[FsEntry] = []

        root = FsEntry(index=0, name="", flags=FLAG_DIRECTORY, data_off=0, size=0)
        entries.append(root)
        # Warteschlange: (verzeichnis-eintrag, kinder-dict)
        queue: list[tuple[FsEntry, dict]] = [(root, tree)]
        while queue:
            dir_entry, children = queue.pop(0)
            first_child = len(entries)
            child_entries: list[tuple[FsEntry, dict | None]] = []
            for name, value in children.items():
                idx = len(entries)
                if isinstance(value, dict):
                    e = FsEntry(idx, name, FLAG_DIRECTORY, data_off=0, size=0)
                    entries.append(e)
                    child_entries.append((e, value))
                else:
                    data = bytes(value)
                    e = FsEntry(idx, name, 0, data_off=0, size=len(data), data=data)
                    entries.append(e)
                    child_entries.append((e, None))
            dir_entry.data_off = first_child + 1  # 1-basiert
            dir_entry.size = len(child_entries)
            for e, sub in child_entries:
                if sub is not None:
                    queue.append((e, sub))

        return cls(signature=b"", digest=b"", entries=entries, signed=signed)

    # -- Bauen --------------------------------------------------------------

    def build(self, *, fix_xor: bool = True, keep_slack: bool = True) -> bytes:
        """Serialisiert das FS wieder zu einem Bereichs-Blob.

        * Ohne Änderung an Dateien und mit ``keep_slack=True`` ist das Ergebnis
          byteidentisch zum Original (Round-Trip-Test).
        * Signatur und Digest werden unverändert durchgereicht – sie werden
          **nicht** neu berechnet (siehe Modul-Doku und research/prompts-fs.md §6).
        * ``fix_xor`` setzt ein Slack-Wort so, dass die 16-bit-XOR-Quersumme über den
          Body 0 ergibt.

        Gibt den vollständigen Bereichs-Blob zurück (bei signiertem FS mit
        ``fsr_dfu1`` + Signatur + Digest vorangestellt).
        """
        nfiles = len(self.entries)
        # Body beginnt bei 'iFel'. Wort-Layout: iFel(2) + siw(2) + nfiles(1) +
        # 6 Worte je Block-Eintrag (12 Byte) + Namenspool + Dateidaten + Slack + Trailer.
        header_words = 5 + nfiles * 6  # iFel(2)+siw(2)+nfiles(1) + 6/Eintrag

        # Namenspool in Original-Offset-Reihenfolge (für exakten Round-Trip).
        named = [e for e in self.entries if e.name]
        # Offsets neu vergeben, in stabiler Reihenfolge (Index), damit deterministisch.
        named_sorted = sorted(named, key=lambda e: e.index)
        name_off: dict[int, int] = {}
        pool = bytearray()
        w = header_words
        for e in named_sorted:
            name_off[e.index] = w
            nb = e.name.encode("utf-16-le")
            if len(nb) % 2:
                raise CsrFsError("UTF-16-Name mit ungerader Bytelänge")
            pool += struct.pack("<H", len(nb) // 2) + nb
            w += 1 + len(nb) // 2

        # Dateidaten, dwort-ausgerichtet.
        data_entries = sorted(
            (e for e in self.entries if not e.is_dir), key=lambda e: e.index
        )
        data_off: dict[int, int] = {}
        data = bytearray()
        data_start_word = w
        for e in data_entries:
            # auf DATA_ALIGN_WORDS ausrichten
            while w % DATA_ALIGN_WORDS:
                data += b"\x00" * WORD_SIZE
                w += 1
            data_off[e.index] = w
            data += e.data
            if len(e.data) % WORD_SIZE:
                data += b"\x00"  # auf ganze Worte auffüllen
            w += (len(e.data) + 1) // WORD_SIZE

        # Blocktabelle.
        blocks = bytearray()
        blocks += FS_MAGIC
        siw_field_off = len(blocks)
        blocks += pack_pdp_u32(0)              # size_in_words, unten gepatcht
        blocks += struct.pack("<H", nfiles)
        for e in self.entries:
            fno = ((e.flags & 0xFF) << 24) | (name_off.get(e.index, 0) & 0xFFFFFF)
            doff = e.data_off if e.is_dir else data_off[e.index]
            blocks += pack_pdp_u32(fno) + pack_pdp_u32(doff) + pack_pdp_u32(e.size)
        if len(blocks) // WORD_SIZE != header_words:
            raise CsrFsError("interne Inkonsistenz: Blocktabellen-Größe")

        body = bytearray(blocks) + pool + data

        # Slack + Trailer. Trailer belegt die letzten 4 Worte.
        cur_words = len(body) // WORD_SIZE
        target_words = self._orig_siw - 4 if self._orig_siw else cur_words
        if cur_words > target_words:
            # Inhalt ist gewachsen: auf Dwort ausrichten + kleine Reserve wie beim ADK-Packer.
            target_words = cur_words + ((cur_words + 4) % 2) + 6
        # Für die XOR-Korrektur wird mindestens ein Slack-Wort gebraucht.
        if fix_xor and target_words - cur_words < 1:
            target_words = cur_words + 2
        pad_words = target_words - cur_words

        slack = bytes(self._orig_slack) if keep_slack else b""
        if len(slack) != pad_words * WORD_SIZE:
            slack = b"\x00" * (pad_words * WORD_SIZE)
        body += slack

        siw_final = (len(body) // WORD_SIZE) + 4  # inkl. 4-Wort-Trailer
        body += pack_pdp_u32(siw_final)
        body += FS_MAGIC
        # size_in_words-Felder (vorn und im Trailer) patchen.
        struct.pack_into("<I", body, siw_field_off, pdp_swap(siw_final))
        struct.pack_into("<I", body, len(body) - 8, pdp_swap(siw_final))

        if fix_xor and pad_words >= 1:
            # Letztes Slack-Wort so wählen, dass XOR über den gesamten Body 0 wird.
            slack_word_off = (target_words - 1) * WORD_SIZE
            struct.pack_into("<H", body, slack_word_off, 0)
            residual = xor16(body)
            struct.pack_into("<H", body, slack_word_off, residual)
            if xor16(body) != 0:  # pragma: no cover - Sicherheitsnetz
                raise CsrFsError("XOR-Korrektur fehlgeschlagen")

        if self.signed or self.signature or self.digest:
            # Signatur/Digest unverändert durchreichen; fehlen sie (frisch gebaut),
            # mit Nullen in korrekter Länge auffüllen, damit der Blob parsebar bleibt.
            sig = self.signature if len(self.signature) == SIGNATURE_SIZE else b"\x00" * SIGNATURE_SIZE
            dig = self.digest if len(self.digest) == DIGEST_SIZE else b"\x00" * DIGEST_SIZE
            return bytes(AREA_ID + sig + dig + body)
        return bytes(body)

    # -- Diagnose -----------------------------------------------------------

    def signature_is_recomputed(self) -> bool:
        """Immer False: dieses Modul berechnet die RSA-Signatur nie neu.

        Dient als expliziter Hinweis für Aufrufer, dass ein ``build()`` nach einer
        Dateiänderung ein gerätseitig ungültig signiertes FS liefert.
        """
        return False


# ---------------------------------------------------------------------------
# Komfort-Funktionen
# ---------------------------------------------------------------------------

def parse(blob: bytes) -> CsrFilesystem:
    """Parst einen FS-Bereich. Siehe :meth:`CsrFilesystem.parse`."""
    return CsrFilesystem.parse(blob)
