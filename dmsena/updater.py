"""App-Updates: neue Version auf GitHub finden, laden, prüfen und das AppImage ersetzen.

Geladen wird nur von der Release-Seite dieses Projekts. Vor dem Austausch müssen Größe und
SHA-256 stimmen und die neue Datei auf diesem Rechner starten. Ausgetauscht wird in einem
Schritt; geht vorher etwas schief, bleibt die bisherige Datei unangetastet. Der Pfad bleibt
gleich, damit Menüeintrag und Verknüpfungen weiter funktionieren.
"""
from __future__ import annotations

import dataclasses
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
from typing import Callable, Optional

from . import firmware_server as fs
from .i18n import _

REPO = "Lillalam/device-manager-for-sena-linux"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE_URL = f"https://github.com/{REPO}/releases/latest"
_DOWNLOADS = f"https://github.com/{REPO}/releases/download/"
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:-?(a|alpha|b|beta|rc)\.?(\d+))?")


class UpdateError(RuntimeError):
    pass


@dataclasses.dataclass
class Release:
    version: str
    notes: str = ""
    url: Optional[str] = None                 # AppImage für diesen Rechner
    size: int = 0
    sha256: str = ""


def version_key(text: str) -> Optional[tuple]:
    """'v0.1.0-beta.4' → vergleichbares Tupel; fertige Versionen liegen über ihren Betas."""
    m = _VERSION.fullmatch(text.strip())
    if not m:
        return None
    stage = {"a": 0, "b": 1, "r": 2}[m[4][0]] if m[4] else 3
    return int(m[1]), int(m[2]), int(m[3]), stage, int(m[5] or 0)


def parse_release(data: dict) -> Release:
    version = str(data.get("tag_name") or "").removeprefix("v")
    if version_key(version) is None:
        raise UpdateError(_("The answer from GitHub could not be read."))
    rel = Release(version, str(data.get("body") or ""))
    for a in data.get("assets") or []:
        url, digest = str(a.get("browser_download_url") or ""), str(a.get("digest") or "")
        if (str(a.get("name")).endswith("-x86_64.AppImage") and url.startswith(_DOWNLOADS)
                and re.fullmatch(r"sha256:[0-9a-f]{64}", digest) and a.get("size")):
            rel.url, rel.size, rel.sha256 = url, int(a["size"]), digest[7:]
    return rel


def check(current: str) -> Optional[Release]:
    """Neueste Version, falls sie neuer als ``current`` ist, sonst None."""
    try:
        with fs._request(API_URL, "GET", 15) as resp:
            data = json.loads(resp.read(2_000_000))
    except (OSError, ValueError) as exc:
        raise UpdateError(_("GitHub could not be reached: {e}", e=exc)) from exc
    rel = parse_release(data)
    return rel if version_key(rel.version) > (version_key(current) or (0,)) else None


def appimage_path() -> Optional[str]:
    """Pfad des laufenden AppImage, wenn es sich selbst ersetzen kann."""
    path = os.environ.get("APPIMAGE")
    if not path or not sys.platform.startswith("linux") or platform.machine() != "x86_64":
        return None
    path = os.path.realpath(path)
    return path if os.path.isfile(path) and os.access(os.path.dirname(path), os.W_OK) else None


def _starts(path: str, version: str) -> bool:
    try:
        r = subprocess.run([path, "--version"], capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and r.stdout.split()[-1:] == [version]


def install(rel: Release, path: str, progress: Callable[[int, Optional[int]], None] = lambda n, t: None) -> str:
    """Neue Version laden, prüfen und an die Stelle von ``path`` setzen."""
    if not rel.url:
        raise UpdateError(_("There is no verifiable file for this system."))
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".dmsena-update-", suffix=".AppImage", dir=os.path.dirname(path))
        os.close(fd)
        fs.download(rel.url, tmp, expected_size=rel.size, checksum=rel.sha256, checksum_algo="sha256",
                    progress=progress)
        os.chmod(tmp, (os.stat(path).st_mode & 0o777) | 0o100)
        if not _starts(tmp, rel.version):
            raise UpdateError(_("The new version does not start on this system."))
        os.replace(tmp, path)
        tmp = None
    except (OSError, fs.ServerError) as exc:
        raise UpdateError(str(exc)) from exc
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return path
