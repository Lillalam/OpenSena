"""Sprachansagen der CSR/BlueCore-Firmware: dekodieren nach WAV, kodieren aus WAV.

Das ADK-Voice-Prompts-Plugin legt jede Ansage als Paar ab:

* ``headers/N.idx`` – 12-Byte-Kopf mit Codec, Abtastrate, Größe, Mono/Stereo,
* ``prompts/N.prm`` – roher Audio-Payload (kein eigener Header/Framing).

Dieses Modul kennt den ``.idx``-Kopf (:class:`PromptHeader`) und die Codecs
**PCM** (roh 16-bit-LE) und **IMA-ADPCM** (CWI-/``audioop``-Dialekt) vollständig in
beide Richtungen. Es schreibt/liest WAV über das Standardmodul :mod:`wave`.

Warum eigene ADPCM-Implementierung: ``audioop`` wurde in Python 3.13 aus der
Standardbibliothek entfernt (das Zielsystem läuft auf 3.14). Der hier
implementierte Dialekt deckt sich byteweise mit dem ADK-Werkzeug
``voice_prompt_tool.exe`` – siehe ``research/prompts-fs.md`` Abschnitt 4.

Belegstand und Formatquellen: ``research/prompts-fs.md`` (Abschnitte 3 und 4).

Reine Standardbibliothek. Keine Netz-/Geräte-/Paketzugriffe.
"""

from __future__ import annotations

import io
import struct
import wave
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Format-Konstanten (zentrale, an echter Sena-Firmware prüfbare Annahmen).
# Siehe research/prompts-fs.md Abschnitt 7.
# ---------------------------------------------------------------------------

IDX_SIZE = 12               # Länge eines .idx-Kopfes in Byte (SIZE_PROMPT_DATA)

# Byte-Offsets im .idx (aus csr_voice_prompts.c, rx_array[...]):
IDX_OFF_MARKER = 0          # beobachtet konstant 0x02
IDX_OFF_INDEX = 2           # Prompt-Index (klein, LE); vom Gerät beim Decode ignoriert
IDX_OFF_STEREO = 4          # 0 = mono, 1 = stereo
IDX_OFF_SIZE = 5            # u32 Big-Endian: Payload-Größe in Byte
IDX_OFF_CODEC = 9           # Codec-ID
IDX_OFF_RATE = 10           # u16 Big-Endian: Abtastrate in Hz
IDX_MARKER = 0x02           # Wert an IDX_OFF_MARKER in allen beobachteten Dateien

# Codec-IDs (voice_prompts_codec, Enum-Reihenfolge aus audio_plugin_if.h):
CODEC_NONE = 0
CODEC_IMA_ADPCM = 1
CODEC_SBC = 2
CODEC_MP3 = 3
CODEC_AAC = 4
CODEC_PCM = 5
CODEC_TONE = 6

CODEC_NAMES = {
    CODEC_NONE: "none",
    CODEC_IMA_ADPCM: "ima_adpcm",
    CODEC_SBC: "sbc",
    CODEC_MP3: "mp3",
    CODEC_AAC: "aac",
    CODEC_PCM: "pcm",
    CODEC_TONE: "tone",
}

DEFAULT_RATE = 8000         # ADK-Standard für Ansagen (8 kHz)
DEFAULT_CODEC = CODEC_IMA_ADPCM
SAMPLE_WIDTH = 2            # PCM-Samples sind 16 bit

# IMA-ADPCM-Standardtabellen (öffentlicher IMA/DVI-Standard):
STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230,
    253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024,
    3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493,
    10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623,
    27086, 29794, 32767,
)
INDEX_DELTA = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)

_INT16_MIN = -32768
_INT16_MAX = 32767
_INDEX_MAX = len(STEP_TABLE) - 1  # 88


class PromptError(Exception):
    """Fehler beim Dekodieren/Kodieren einer Ansage."""


# ---------------------------------------------------------------------------
# .idx-Kopf
# ---------------------------------------------------------------------------

@dataclass
class PromptHeader:
    """Der 12-Byte-``.idx``-Kopf einer Ansage."""

    size: int                       # Payload-Größe in Byte
    codec: int = DEFAULT_CODEC
    rate: int = DEFAULT_RATE
    stereo: bool = False
    index: int = 0                  # Prompt-Index (nur informativ; Gerät ignoriert ihn)
    marker: int = IDX_MARKER

    @property
    def channels(self) -> int:
        return 2 if self.stereo else 1

    @property
    def codec_name(self) -> str:
        return CODEC_NAMES.get(self.codec, f"0x{self.codec:02x}")

    @classmethod
    def parse(cls, raw: bytes) -> "PromptHeader":
        """Parst einen ``.idx``-Kopf (mindestens :data:`IDX_SIZE` Byte)."""
        if len(raw) < IDX_SIZE:
            raise PromptError(f".idx zu kurz: {len(raw)} < {IDX_SIZE} Byte")
        marker = raw[IDX_OFF_MARKER]
        index = struct.unpack_from("<H", raw, IDX_OFF_INDEX)[0]
        stereo = bool(raw[IDX_OFF_STEREO])
        size = struct.unpack_from(">I", raw, IDX_OFF_SIZE)[0]
        codec = raw[IDX_OFF_CODEC]
        rate = struct.unpack_from(">H", raw, IDX_OFF_RATE)[0]
        return cls(size=size, codec=codec, rate=rate, stereo=stereo,
                   index=index, marker=marker)

    def to_bytes(self) -> bytes:
        """Serialisiert den Kopf zu genau :data:`IDX_SIZE` Byte."""
        buf = bytearray(IDX_SIZE)
        buf[IDX_OFF_MARKER] = self.marker & 0xFF
        struct.pack_into("<H", buf, IDX_OFF_INDEX, self.index & 0xFFFF)
        buf[IDX_OFF_STEREO] = 1 if self.stereo else 0
        struct.pack_into(">I", buf, IDX_OFF_SIZE, self.size & 0xFFFFFFFF)
        buf[IDX_OFF_CODEC] = self.codec & 0xFF
        struct.pack_into(">H", buf, IDX_OFF_RATE, self.rate & 0xFFFF)
        return bytes(buf)


# ---------------------------------------------------------------------------
# IMA-ADPCM (CWI-/audioop-Dialekt), selbst implementiert
# ---------------------------------------------------------------------------

def adpcm_decode(data: bytes, state: tuple[int, int] = (0, 0)) -> tuple[list[int], tuple[int, int]]:
    """Dekodiert IMA-ADPCM-Bytes zu einer Liste von int16-Samples.

    Erstes Sample jedes Bytes = High-Nibble, zweites = Low-Nibble. Startzustand
    ``(valpred, index)`` = ``(0, 0)``. Gibt ``(samples, endzustand)`` zurück.
    """
    valpred, index = state
    out: list[int] = []
    append = out.append
    for byte in data:
        for nibble in (byte >> 4, byte & 0x0F):
            step = STEP_TABLE[index]
            vpdiff = step >> 3
            if nibble & 4:
                vpdiff += step
            if nibble & 2:
                vpdiff += step >> 1
            if nibble & 1:
                vpdiff += step >> 2
            if nibble & 8:
                valpred -= vpdiff
            else:
                valpred += vpdiff
            if valpred < _INT16_MIN:
                valpred = _INT16_MIN
            elif valpred > _INT16_MAX:
                valpred = _INT16_MAX
            index += INDEX_DELTA[nibble]
            if index < 0:
                index = 0
            elif index > _INDEX_MAX:
                index = _INDEX_MAX
            append(valpred)
    return out, (valpred, index)


def adpcm_encode(samples: list[int], state: tuple[int, int] = (0, 0)) -> tuple[bytes, tuple[int, int]]:
    """Kodiert int16-Samples zu IMA-ADPCM-Bytes.

    Spiegelbild von :func:`adpcm_decode`. Eine ungerade Sample-Anzahl füllt das
    letzte Low-Nibble mit 0 auf (so wie das ADK-Werkzeug). Gibt ``(bytes, endzustand)``.
    """
    valpred, index = state
    out = bytearray()
    buffer = 0
    have_high = False
    for val in samples:
        if val < _INT16_MIN:
            val = _INT16_MIN
        elif val > _INT16_MAX:
            val = _INT16_MAX
        step = STEP_TABLE[index]
        diff = val - valpred
        if diff < 0:
            sign = 8
            diff = -diff
        else:
            sign = 0
        delta = 0
        vpdiff = step >> 3
        if diff >= step:
            delta = 4
            diff -= step
            vpdiff += step
        step >>= 1
        if diff >= step:
            delta |= 2
            diff -= step
            vpdiff += step
        step >>= 1
        if diff >= step:
            delta |= 1
            vpdiff += step
        if sign:
            valpred -= vpdiff
        else:
            valpred += vpdiff
        if valpred < _INT16_MIN:
            valpred = _INT16_MIN
        elif valpred > _INT16_MAX:
            valpred = _INT16_MAX
        delta |= sign
        index += INDEX_DELTA[delta]
        if index < 0:
            index = 0
        elif index > _INDEX_MAX:
            index = _INDEX_MAX

        if have_high:
            out.append(buffer | delta)
            have_high = False
        else:
            buffer = delta << 4
            have_high = True
    if have_high:
        out.append(buffer)  # dangling High-Nibble, Low-Nibble = 0
    return bytes(out), (valpred, index)


# ---------------------------------------------------------------------------
# PCM-Helfer
# ---------------------------------------------------------------------------

def pcm_bytes_to_samples(data: bytes) -> list[int]:
    """Roh 16-bit-LE-PCM-Bytes -> Liste von int16-Samples."""
    n = len(data) // SAMPLE_WIDTH
    return list(struct.unpack_from("<%dh" % n, data, 0)) if n else []


def pcm_samples_to_bytes(samples: list[int]) -> bytes:
    """int16-Samples -> roh 16-bit-LE-PCM-Bytes (mit Klemmung auf int16)."""
    clamped = [
        _INT16_MIN if s < _INT16_MIN else _INT16_MAX if s > _INT16_MAX else s
        for s in samples
    ]
    return struct.pack("<%dh" % len(clamped), *clamped)


# ---------------------------------------------------------------------------
# High-Level: Payload <-> Samples, und WAV
# ---------------------------------------------------------------------------

def decode_to_samples(payload: bytes, header: PromptHeader) -> list[int]:
    """Dekodiert einen ``.prm``-Payload anhand seines ``.idx``-Kopfes zu int16-Samples.

    Unterstützt :data:`CODEC_PCM` und :data:`CODEC_IMA_ADPCM`. :data:`CODEC_SBC`,
    MP3, AAC sind nicht implementiert (siehe Modul-Doku); :data:`CODEC_TONE` hat
    keinen Datei-Payload.
    """
    if header.codec == CODEC_PCM:
        return pcm_bytes_to_samples(payload)
    if header.codec == CODEC_IMA_ADPCM:
        samples, _ = adpcm_decode(payload)
        return samples
    if header.codec == CODEC_SBC:
        raise NotImplementedError(
            "SBC-Dekodierung ist nicht implementiert (keine Testvektoren; "
            "siehe research/prompts-fs.md Abschnitt 4)."
        )
    if header.codec in (CODEC_MP3, CODEC_AAC):
        raise NotImplementedError(
            f"Codec {header.codec_name} braucht einen DSP-Decoder und ist nicht implementiert."
        )
    if header.codec == CODEC_TONE:
        raise PromptError("Codec 'tone' hat keinen Datei-Payload (ringtone_note-Folge).")
    raise PromptError(f"unbekannte Codec-ID {header.codec}")


def encode_from_samples(
    samples: list[int], codec: int = DEFAULT_CODEC
) -> bytes:
    """Kodiert int16-Samples zu einem ``.prm``-Payload im gewünschten Codec."""
    if codec == CODEC_PCM:
        return pcm_samples_to_bytes(samples)
    if codec == CODEC_IMA_ADPCM:
        payload, _ = adpcm_encode(samples)
        # ADK pad­det .prm auf gerade Byte-Länge.
        if len(payload) % 2:
            payload += b"\x00"
        return payload
    if codec == CODEC_SBC:
        raise NotImplementedError("SBC-Kodierung ist nicht implementiert.")
    raise PromptError(f"Codec {codec} wird zum Kodieren nicht unterstützt")


def decode_to_wav(payload: bytes, header: PromptHeader, wav_path: str) -> None:
    """Dekodiert eine Ansage und schreibt sie als WAV-Datei (16-bit)."""
    samples = decode_to_samples(payload, header)
    with wave.open(wav_path, "wb") as w:
        w.setnchannels(header.channels)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(header.rate)
        w.writeframes(pcm_samples_to_bytes(samples))


def decode_to_wav_bytes(payload: bytes, header: PromptHeader) -> bytes:
    """Wie :func:`decode_to_wav`, aber liefert die WAV-Datei als Bytes."""
    samples = decode_to_samples(payload, header)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(header.channels)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(header.rate)
        w.writeframes(pcm_samples_to_bytes(samples))
    return buf.getvalue()


def _read_wav(src) -> tuple[list[int], int, int]:
    """Liest WAV (16-bit) -> ``(samples, rate, channels)``. Mono wird bevorzugt."""
    with wave.open(src, "rb") as w:
        if w.getsampwidth() != SAMPLE_WIDTH:
            raise PromptError("nur 16-bit-WAV wird unterstützt")
        channels = w.getnchannels()
        rate = w.getframerate()
        frames = w.readframes(w.getnframes())
    samples = pcm_bytes_to_samples(frames)
    return samples, rate, channels


def encode_wav_to_prompt(
    wav_path_or_file, codec: int = DEFAULT_CODEC, *, index: int = 0, downmix: bool = True
) -> tuple[bytes, PromptHeader]:
    """Liest eine 16-bit-WAV-Datei und liefert ``(prm_payload, idx_header)``.

    Bei Stereo und ``downmix=True`` wird zu Mono gemischt (ADK-Ansagen sind i. d. R.
    mono). Der erzeugte Kopf trägt Codec, Rate, Größe und das Mono/Stereo-Flag.
    """
    samples, rate, channels = _read_wav(wav_path_or_file)
    stereo = channels == 2
    if stereo and downmix:
        # L/R mitteln
        mono = [
            (samples[i] + samples[i + 1]) // 2
            for i in range(0, len(samples) - 1, 2)
        ]
        samples = mono
        stereo = False
    payload = encode_from_samples(samples, codec)
    header = PromptHeader(
        size=len(payload), codec=codec, rate=rate, stereo=stereo, index=index
    )
    return payload, header


# =============================================================================
# CLI-Hook: `sdm-linux prompts list|extract|replace` (Sena 30K, vp.bin)
# =============================================================================
def _resolve_prompt_ids(img, ident: str, lang: str | None) -> list[str]:
    """'EN/5', 'all/5', '*/5', '/EN_TARGET/5.prm' oder '5' (mit --lang)."""
    ident = ident.strip()
    if ident.startswith("/"):
        img.entry(ident)
        return [ident]
    if "/" in ident:
        lg, num = ident.split("/", 1)
    elif lang:
        lg, num = lang, ident
    else:
        raise PromptError(f"Ansage {ident!r}: Sprache fehlt (z. B. EN/{ident} oder --lang EN)")
    if not num.isdigit():
        raise PromptError(f"Ansage {ident!r}: Nummer erwartet")
    n = int(num)
    langs = img.languages() if lg.lower() in ("all", "*", "alle") else [lg.upper()]
    paths = [img.prompt_path(L, n) for L in langs if n in img.prompt_ids(L)]
    if not paths:
        raise PromptError(f"Ansage {ident!r} gibt es nicht")
    return paths


def cli_prompts(args) -> int:
    """Hook für `sdm-linux prompts …` – arbeitet auf .img-Container oder vp.bin.

    Schreibt nur Dateien auf der Platte, nie auf ein Gerät.
    """
    from . import vp as _vp
    try:
        return _cli_prompts(args)
    except (_vp.VpError, PromptError) as exc:
        print(f"Fehler: {exc}")
        if "passt nicht" in str(exc):
            print("Tipp: --trim kürzt auf den alten Platz; --grow vergrößert vp.bin "
                  "(Partitionsgröße unbekannt).")
        return 2


def _cli_import(args) -> int:
    """``prompts import``: einen (bearbeiteten) Export-Ordner auf einmal einspielen."""
    import hashlib
    import os
    from .promptedit import EditError, PromptSession

    src = os.path.expanduser(args.firmware)
    try:
        session = PromptSession.open(src)
        res = session.import_folder(os.path.expanduser(args.folder), lang=getattr(args, "lang", None),
                                    gain_db=float(getattr(args, "gain", 0.0) or 0.0),
                                    trim=bool(getattr(args, "trim", False)),
                                    keep_level=bool(getattr(args, "keep_level", False)))
    except EditError as exc:
        print(f"Fehler: {exc}")
        return 2
    for rep in res.replaced:
        extra = ", gekürzt" if rep.trimmed else ""
        where = "alle Sprachen" if len(rep.targets) > 1 and rep.source_name.upper().startswith("ALL") \
            else ", ".join(_short_target(t) for t in rep.targets)
        print(f"  ersetzt  {rep.source_name}: {rep.seconds:.2f} s → {where}{extra}")
    for f, why in res.skipped:
        print(f"  übersprungen  {f}: {why}")
    print(f"{len(res.replaced)} ersetzt, {res.unchanged} unverändert, {len(res.skipped)} übersprungen.")
    if not res.replaced:
        print("Nichts geändert – keine neue Datei geschrieben.")
        return 1
    out_blob = session.build()
    dest = os.path.expanduser(args.output)
    tmp = dest + ".part"
    with open(tmp, "wb") as fh:
        fh.write(out_blob)
    os.replace(tmp, dest)
    rep = session.build_report(out_blob)
    print(f"Geschrieben: {dest} ({rep['size']} B, {rep['changed_bytes']} Byte anders als das Original)")
    print(f"  SHA-256 {hashlib.sha256(out_blob).hexdigest()}")
    print("  Es wurde nichts auf ein Gerät geschrieben.")
    return 0 if not res.skipped else 3


def _short_target(path: str) -> str:
    parts = path.strip("/").split("/")
    if len(parts) == 2 and parts[0].endswith("_TARGET"):
        return f"{parts[0][:-7]}/{parts[1].removesuffix('.prm')}"
    return path


def _cli_prompts(args) -> int:
    import dataclasses
    import hashlib
    import json
    import os
    from . import hid30k
    from . import prompt_texts, vp as _vp

    if args.prompts_cmd == "import":
        return _cli_import(args)
    src = os.path.expanduser(args.firmware)
    with open(src, "rb") as fh:
        blob = fh.read()
    container = None
    if blob[:4] == _vp.MAGIC:
        vpdata = blob
    else:
        container = hid30k.parse_container(blob)
        try:
            vpdata = container.section("vp.bin").data
        except KeyError:
            print("Im Container gibt es kein vp.bin.")
            return 1
    img = _vp.VpImage(vpdata)
    lang = getattr(args, "lang", None)
    lang = lang.upper() if lang else None
    langs = [lang] if lang else img.languages()
    for L in langs:
        if L not in img.languages():
            raise PromptError(f"Sprache {L!r} gibt es nicht (vorhanden: {', '.join(img.languages())})")

    if args.prompts_cmd == "list":
        rows = []
        for L in langs:
            for n in img.prompt_ids(L):
                p = img.prompt_path(L, n)
                e = img.entry(p)
                rows.append({"lang": L, "id": n, "path": p, "bytes": e.size,
                             "text": prompt_texts.text(n, L, "de"),
                             "seconds": round(e.size * 2 / _vp.RATE, 3),
                             "capacity_seconds": round(img.capacity(p) * 2 / _vp.RATE, 3),
                             "shared_with": img.sharers(p)})
        if getattr(args, "json", False):
            print(json.dumps(rows, ensure_ascii=False, indent=1))
            return 0
        print(f"vp.bin: {len(vpdata)} B, {len(img.files())} Dateien, unsigniert, XOR ok")
        for L in langs:
            mine = [r for r in rows if r["lang"] == L]
            total = sum(r["seconds"] for r in mine)
            print(f"\n{L} – {_vp.LANGUAGES.get(L, '?')}: {len(mine)} Ansagen, {total:.1f} s")
            if lang:
                print("    ID   Dauer   max. an Ort   Text   [geteilt mit]")
                for r in mine:
                    sh = ", ".join(x.split("/")[1][:-7] + "/" + x.rsplit("/", 1)[1][:-4]
                                   for x in r["shared_with"])
                    print(f"  {r['id']:4}  {r['seconds']:5.2f} s   {r['capacity_seconds']:5.2f} s     {r['text']}"
                          + (f"   [{sh}]" if sh else ""))
        if not lang:
            print("\nDetails je Sprache: --lang EN (Deutsch: --lang GM)")
        return 0

    if args.prompts_cmd == "extract":
        out = os.path.expanduser(args.outdir)
        count = 0
        for L in langs:
            d = os.path.join(out, L)
            os.makedirs(d, exist_ok=True)
            for n in img.prompt_ids(L):
                data = img.read(img.prompt_path(L, n))
                if getattr(args, "raw", False):
                    with open(os.path.join(d, f"{n}.prm"), "wb") as fh:
                        fh.write(data)
                else:
                    _vp.write_wav(os.path.join(d, f"{n}.wav"), _vp.decode_prompt(data))
                count += 1
        print(f"{count} Ansagen nach {out} geschrieben "
              f"({'roh' if getattr(args, 'raw', False) else 'WAV, 8 kHz mono'}).")
        return 0

    if args.prompts_cmd == "replace":
        gain = float(getattr(args, "gain", 0.0) or 0.0)
        grow = bool(getattr(args, "grow", False))
        trim = bool(getattr(args, "trim", False))
        for item in args.set:
            ident, audio = item.split("=", 1)
            targets = _resolve_prompt_ids(img, ident, lang)
            ref_path = next((t for t in targets if t.startswith("/EN_TARGET/")), targets[0])
            samples = _vp.load_audio(os.path.expanduser(audio))
            samples = _vp.match_level(samples, _vp.decode_prompt(img.read(ref_path)), gain_db=gain)
            if trim:
                cap = min(img.capacity(t) for t in targets)
                samples = _vp.fit_to(samples, cap)
            data = _vp.encode_prompt(samples)
            res = img.replace_all(targets, data, allow_grow=grow)
            for t, how in res.items():
                print(f"  {t}: {len(data) * 2 / _vp.RATE:.2f} s, {how}")
        new_vp = img.to_bytes()
        if container is not None:
            secs = [dataclasses.replace(s, data=new_vp) if s.name == "vp.bin" else s
                    for s in container.sections]
            out_blob = container.rebuild(secs)
            hid30k.parse_container(out_blob)          # Gegenprobe: MD5 & Tabellen
        else:
            out_blob = new_vp
        dest = os.path.expanduser(args.output)
        with open(dest, "wb") as fh:
            fh.write(out_blob)
        changed = sum(a != b for a, b in zip(out_blob, blob)) + abs(len(out_blob) - len(blob))
        print(f"Geschrieben: {dest} ({len(out_blob)} B, {changed} Byte anders als das Original)")
        print(f"  SHA-256 {hashlib.sha256(out_blob).hexdigest()}")
        print("  Es wurde nichts auf ein Gerät geschrieben.")
        return 0

    raise PromptError(f"unbekannter Unterbefehl {args.prompts_cmd!r}")
