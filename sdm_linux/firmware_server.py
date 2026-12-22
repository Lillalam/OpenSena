"""Firmware-Download vom Sena-Server.

Grundlage (beobachtet, aus SenaDeviceManagerForWindows.exe, v4.4.18):
  - Basis-URL        0x88e568 (UTF-16): https://firmware.sena.com/senabluetoothmanager/
  - China-Spiegel    0x88e5c8 (UTF-16): https://firmware.senachina.com/senabluetoothmanager/
  - Hilfe/Release-Notes unter .../SenaBluetoothDeviceManagerForWindowsHelp/Contents/Resources/<Sprache>/

Das Manifest-/Index-Format ist bestätigt (research/exe-server.md, Parser @0x742f8b):
Index-Datei `Firmware` (Klartext, kein XML/JSON), Zeilen LF-getrennt, Felder `:`-getrennt
und getrimmt. Erste Zeile `SENA` wird übersprungen. Formen:
  MODELL:vMAJ.MIN:DATEI               (ohne Sprache)
  MODELL:vMAJ.MIN:SPRACHE:DATEI       (mit Sprache)
  MODELL:N                            (N = Patch-Stelle, z. B. 30KV2:2 -> v4.5.2)
Die `.img`-Firmware liegt direkt unter der Basis-URL. 30K (0x3110) -> Schlüssel "30K",
30K V2 (0x3211) -> "30KV2".

Dieses Modul lädt KEINE Firmware automatisch auf ein Gerät. Es holt nur Dateien vom
Server und prüft sie. Nur Standardbibliothek.
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
import re
import ssl
import urllib.request
import urllib.error
from typing import Callable, Optional

# Sprachen in der festen Reihenfolge des Index (beobachtet @0x742f8b ff.)

def default_cache_dir() -> str:
    """Ablage für heruntergeladene Firmware.

    Linux: ``$XDG_CACHE_HOME/sdm-linux`` (Standard ``~/.cache/sdm-linux``),
    Windows: ``%LOCALAPPDATA%\\sdm-linux\\cache``, macOS: ``~/Library/Caches/sdm-linux``.
    """
    import sys
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        return os.path.join(base, "sdm-linux", "cache")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Caches/sdm-linux")
    return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "sdm-linux")


DEFAULT_CACHE = default_cache_dir()

LANGUAGES = ("English", "French", "Spanish", "Italian", "German", "Korean",
             "Japanese", "Dutch", "Russian", "Chinese", "Finnish")

# Index-Dateinamen relativ zur Basis-URL (beobachtet)
FIRMWARE_INDEX = "Firmware"       # aktuelle Firmware je Modell
REVISIONS_INDEX = "Revisions"     # ältere Versionen (Restore)
SOFTWARE_INDEX = "Software"       # Updates fürs Manager-Programm

# Beobachtet in der EXE (siehe Modulkopf).
BASE_URLS = (
    "https://firmware.sena.com/senabluetoothmanager/",
    "https://firmware.senachina.com/senabluetoothmanager/",
)

# Generischer User-Agent: niemals persönliche Daten in Anfragen.
USER_AGENT = "sdm-linux/0.1 (+https://github.com/local/sdm-linux)"

DEFAULT_TIMEOUT = 30.0


class ServerError(RuntimeError):
    pass


@dataclasses.dataclass
class FirmwareEntry:
    """Ein Firmware-Eintrag aus dem Server-Manifest.

    Felder, die das Manifest nicht hergibt, bleiben None. Welche das Manifest
    wirklich liefert, trägt die Server-Analyse ein.
    """
    model: str
    version: str                 # aufgelöst, z. B. "3.5" oder "4.5.2"
    url: str
    language: Optional[str] = None
    major: int = 0
    minor: int = 0
    patch: int = 0
    filename: Optional[str] = None
    size: Optional[int] = None
    checksum: Optional[str] = None          # hex (S3-ETag = MD5 bei Einzelteil-Dateien)
    checksum_algo: Optional[str] = None      # z. B. "md5", "sha1"
    raw: Optional[dict] = None


def _opener() -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context()
    handler = urllib.request.HTTPSHandler(context=ctx)
    opener = urllib.request.build_opener(handler)
    opener.addheaders = [("User-Agent", USER_AGENT)]
    return opener


def _request(url: str, method: str, timeout: float) -> urllib.response.addinfourl:
    req = urllib.request.Request(url, method=method)
    return _opener().open(req, timeout=timeout)


def fetch_text(path: str, *, timeout: float = DEFAULT_TIMEOUT) -> tuple[str, str]:
    """Lädt eine kleine Textdatei (Manifest/Index) über beide Basis-URLs.

    `path` ist relativ zur Basis-URL. Gibt (Text, verwendete_URL) zurück.
    Versucht erst den Hauptserver, dann den Spiegel.
    """
    last: Optional[Exception] = None
    for base in BASE_URLS:
        url = base + path.lstrip("/")
        try:
            with _request(url, "GET", timeout) as resp:
                data = resp.read()
            # Server liefern Manifeste als UTF-8 oder UTF-16; robust dekodieren.
            for enc in ("utf-8-sig", "utf-16", "latin-1"):
                try:
                    return data.decode(enc), url
                except UnicodeDecodeError:
                    continue
            return data.decode("utf-8", "replace"), url
        except (urllib.error.URLError, OSError) as exc:  # Netzfehler → Spiegel
            last = exc
    raise ServerError(f"Manifest nicht erreichbar ({path}): {last}")


def head(path_or_url: str, *, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """HEAD auf eine Datei: liefert Status, Größe (Content-Length), Datum.

    Nützlich, um Firmware-Größe/Datum zu erfahren, ohne sie zu laden.
    """
    url = path_or_url
    if not url.startswith("http"):
        # relativ: beide Basen probieren
        last: Optional[Exception] = None
        for base in BASE_URLS:
            try:
                return head(base + path_or_url.lstrip("/"), timeout=timeout)
            except ServerError as exc:
                last = exc
        raise ServerError(f"HEAD fehlgeschlagen: {last}")
    try:
        with _request(url, "HEAD", timeout) as resp:
            etag = (resp.headers.get("ETag") or "").strip('"') or None
            return {
                "url": url,
                "status": resp.status,
                "size": int(resp.headers.get("Content-Length", 0)) or None,
                "last_modified": resp.headers.get("Last-Modified"),
                "content_type": resp.headers.get("Content-Type"),
                "etag": etag,
                # S3-Einzelteil-Dateien: ETag = MD5 (32 Hex, ohne '-')
                "md5": etag if etag and re.fullmatch(r"[0-9a-fA-F]{32}", etag) else None,
            }
    except (urllib.error.URLError, OSError) as exc:
        raise ServerError(f"HEAD fehlgeschlagen ({url}): {exc}")


def download(url: str, dest_path: str, *, expected_size: Optional[int] = None,
             checksum: Optional[str] = None, checksum_algo: str = "md5",
             timeout: float = DEFAULT_TIMEOUT, chunk: int = 65536,
             progress: Optional[Callable[[int, Optional[int]], None]] = None) -> dict:
    """Lädt eine (Firmware-)Datei und prüft Größe und Prüfsumme.

    Wird NICHT automatisch aufgerufen; das Flashen bleibt eine bewusste Aktion.
    """
    h = hashlib.new(checksum_algo) if checksum else None
    total = 0
    with _request(url, "GET", timeout) as resp, open(dest_path, "wb") as fh:
        while True:
            block = resp.read(chunk)
            if not block:
                break
            fh.write(block)
            total += len(block)
            if h is not None:
                h.update(block)
            if progress is not None:
                progress(total, expected_size)
    if expected_size is not None and total != expected_size:
        raise ServerError(f"Größe weicht ab: {total} statt {expected_size}")
    digest = h.hexdigest() if h is not None else None
    if checksum is not None and digest is not None and digest.lower() != checksum.lower():
        raise ServerError(f"Prüfsumme weicht ab: {digest} statt {checksum}")
    return {"path": dest_path, "size": total, "checksum": digest, "url": url}


def model_key_for_pid(pid: int, *, v2_flag: bool = True) -> str:
    """Index-Schlüssel aus dem HID-Modell-Code (beobachtet: FUN_00775880).

    0x3110 -> "30K"; 0x3211 -> "30KV2" (mit flag=1, so rufen Download und
    Parser auf), sonst "30K".
    """
    if pid == 0x3110:
        return "30K"
    if pid == 0x3211:
        return "30KV2" if v2_flag else "30K"
    raise ServerError(f"Unbekannter Modell-Code 0x{pid:04x}")


def _wtoi(s: str) -> int:
    """Wie MSVC _wtoi: führende Ganzzahl, sonst 0."""
    m = re.match(r"\s*(-?\d+)", s)
    return int(m.group(1)) if m else 0


def _parse_version(ver: str) -> tuple[int, int]:
    """'v3.5' -> (3, 5). Feld ohne führendes 'v', Major/Minor per _wtoi."""
    s = ver.strip().lstrip("vV")
    parts = s.split(".")
    major = _wtoi(parts[0]) if parts else 0
    minor = _wtoi(parts[1]) if len(parts) > 1 else 0
    return major, minor


def parse_manifest(text: str, *, model: Optional[str] = None,
                   language: Optional[str] = None,
                   base_url: str = BASE_URLS[0]) -> list[FirmwareEntry]:
    """Zerlegt den `Firmware`-Index in Firmware-Einträge.

    Bildet den EXE-Parser nach (@0x742f8b–0x743990): Einträge je Modell stehen
    zusammen; eine `MODELL:N`-Zeile setzt die Patch-Stelle für den ganzen Block
    (fehlt sie, ist der Patch 0). SPRACHE == "OTA" beendet den Block.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    entries: list[FirmwareEntry] = []
    base = base_url.rstrip("/") + "/"
    n = len(lines)
    i = 0
    while i < n:
        head_fields = [f.strip() for f in lines[i].split(":")]
        if ":" not in lines[i] or not head_fields[0]:
            i += 1                       # 'SENA' oder Leerzeile überspringen
            continue
        cur = head_fields[0]
        versions: list[tuple[str, Optional[str], str]] = []
        patch = 0
        ota = False
        while i < n:
            line = lines[i]
            if ":" not in line:
                i += 1
                continue
            fields = [f.strip() for f in line.split(":")]
            if fields[0] != cur:
                break                    # anderes Modell -> Blockende
            if len(fields) == 2 and re.fullmatch(r"-?\d+", fields[1]):
                patch = int(fields[1])
            elif len(fields) == 3:
                versions.append((fields[1], None, fields[2]))
            elif len(fields) >= 4:
                if fields[2] == "OTA":
                    ota = True           # Rest des Blocks verwerfen
                else:
                    versions.append((fields[1], fields[2], fields[3]))
            i += 1
        if ota:
            continue                     # OTA-Modell: kein Manager-Update anbieten
        for ver, lang, fname in versions:
            major, minor = _parse_version(ver)
            vstr = f"{major}.{minor}" if patch == 0 else f"{major}.{minor}.{patch}"
            entries.append(FirmwareEntry(
                model=cur, version=vstr, url=base + fname, language=lang,
                major=major, minor=minor, patch=patch, filename=fname,
                raw={"ota": ota}))

    if model is not None:
        entries = [e for e in entries if e.model == model]
    if language is not None:
        entries = [e for e in entries if e.language in (None, language)]
    return entries


def select_entry(entries: list[FirmwareEntry], *,
                 language: Optional[str] = None) -> Optional[FirmwareEntry]:
    """Wählt den Eintrag wie die EXE: passende Sprache, sonst der erste."""
    if not entries:
        return None
    if language:
        for e in entries:
            if e.language == language:
                return e
    return entries[0]


def latest_for_model(model: str, *, language: Optional[str] = None,
                     timeout: float = DEFAULT_TIMEOUT) -> FirmwareEntry:
    """Aktuelle Firmware für ein Modell (Index-Schlüssel, z. B. '30K').

    Holt den `Firmware`-Index (Hauptserver, sonst Spiegel) und wählt den Eintrag.
    Lädt KEINE Firmware herunter.
    """
    text, used = fetch_text(FIRMWARE_INDEX, timeout=timeout)
    base = used.rsplit("/", 1)[0] + "/"
    entry = select_entry(parse_manifest(text, model=model, base_url=base),
                         language=language)
    if entry is None:
        raise ServerError(f"Kein Firmware-Eintrag für Modell {model!r}")
    return entry


def revisions_for_model(model: str, *, timeout: float = DEFAULT_TIMEOUT) -> list[FirmwareEntry]:
    """Alle Versionen, die Sena für ein Modell zum Aufspielen anbietet: neueste zuerst, dann der
    Index `Revisions` (ältere Versionen). Jede Datei nur einmal."""
    out: list[FirmwareEntry] = []
    for index in (FIRMWARE_INDEX, REVISIONS_INDEX):
        text, used = fetch_text(index, timeout=timeout)
        for e in parse_manifest(text, model=model, base_url=used.rsplit("/", 1)[0] + "/"):
            m = re.search(r"-v(\d+(?:\.\d+)+)", e.filename or "")
            if m:                                      # genauer als die Angabe im Index (v4.0 = 4.0.4)
                e.version = m.group(1)
            if e.filename and all(e.filename != o.filename for o in out):
                out.append(e)
    if not out:
        raise ServerError(f"Kein Firmware-Eintrag für Modell {model!r}")
    return out


def is_update_available(dev_major: int, dev_minor: int, srv: FirmwareEntry, *,
                        dev_patch: int = 0, dev_rc: bool = False) -> bool:
    """Versionsvergleich wie die EXE (FUN_0073ded0 @0x73f9d1–0x73fb37).

    cmp = devMaj != srvMaj ? devMaj - srvMaj : devMin - srvMin
    Update, wenn cmp < 0, oder cmp == 0 und Server-Patch > Geräte-Patch,
    oder das Gerät eine rc-Version hat und cmp <= 0.
    """
    cmp = (dev_major - srv.major) if dev_major != srv.major else (dev_minor - srv.minor)
    if cmp < 0:
        return True
    if cmp == 0 and srv.patch > dev_patch:
        return True
    if dev_rc and cmp <= 0:
        return True
    return False


def _md5_file(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def fetch_firmware(entry: FirmwareEntry, cache_dir: str, *,
                   timeout: float = DEFAULT_TIMEOUT,
                   progress: Optional[Callable[[int, Optional[int]], None]] = None) -> dict:
    """Lädt die `.img` eines Index-Eintrags in `cache_dir` und prüft sie.

    Prüft (anders als die EXE, die nur „Bytes > 0“ prüft): HTTP-Status,
    Größe laut HEAD und MD5 gegen den S3-ETag. Liegt die Datei mit passendem
    MD5 schon im Cache, wird nichts geladen. Schreibt NICHTS auf ein Gerät.
    """
    import os
    os.makedirs(cache_dir, exist_ok=True)
    meta = head(entry.url, timeout=timeout)
    if meta.get("status") != 200:
        raise ServerError(f"HEAD {entry.url}: Status {meta.get('status')}")
    dest = os.path.join(cache_dir, entry.filename or entry.url.rsplit("/", 1)[-1])
    md5 = meta.get("md5")
    if os.path.isfile(dest) and md5 and _md5_file(dest) == md5.lower():
        return {"path": dest, "size": os.path.getsize(dest), "checksum": md5,
                "url": entry.url, "cached": True}
    tmp = dest + ".part"
    try:
        result = download(entry.url, tmp, expected_size=meta.get("size"),
                          checksum=md5, checksum_algo="md5", timeout=timeout,
                          progress=progress)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    os.replace(tmp, dest)
    result.update(path=dest, cached=False)
    return result


def _model_from_args(args) -> str:
    """Index-Schlüssel aus den CLI-Argumenten bzw. dem erkannten Gerät."""
    explicit = getattr(args, "model", None)
    if explicit:
        return explicit
    target = getattr(args, "target", None)
    model = getattr(target, "model", None) if target is not None else None
    key = getattr(model, "base_key", None)
    if key:
        return key                       # 0x3110/0x3120 -> "30K", 0x3211/0x3220 -> "30KV2"
    return "30K"


def cli_update_check(args) -> int:
    """Hook für `sdm-linux update --check`: zeigt die aktuelle Server-Firmware.

    Lädt nichts herunter und schreibt nichts aufs Gerät.
    """
    model = _model_from_args(args)
    language = getattr(args, "language", None)
    try:
        entry = latest_for_model(model, language=language)
    except ServerError as exc:
        print(f"Server nicht erreichbar: {exc}")
        return 2
    print(f"Modell:   {entry.model}")
    print(f"Neueste:  v{entry.version}")
    print(f"Datei:    {entry.filename}")
    print(f"URL:      {entry.url}")
    return 0
