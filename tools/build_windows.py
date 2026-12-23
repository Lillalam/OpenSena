#!/usr/bin/env python3
"""Baut ``dist/Device-Manager-for-Sena-<version>-windows-x64.zip`` (PyInstaller, Ordner-Variante).

Läuft unter Windows (GitHub Actions: windows-latest) oder unter Wine mit
Windows-Python. Voraussetzungen im benutzten Python:

    python -m pip install PySide6-Essentials==6.12.1 pyinstaller==6.22.3

Das Programm ist unsigniert (Hinweis steht in LIESMICH-WINDOWS.txt).
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build", "windows")
DIST = os.path.join(ROOT, "dist")
APP = "Device Manager for Sena"


def log(msg: str) -> None:
    print(f"==> {msg}", flush=True)


def version() -> str:
    with open(os.path.join(ROOT, "dmsena", "__init__.py"), encoding="utf-8") as fh:
        return re.search(r'__version__ = "([^"]+)"', fh.read()).group(1)


def make_ico(svg: str, out: str, sizes=(16, 24, 32, 48, 64, 128, 256)) -> None:
    """ICO mit PNG-Einträgen aus dem SVG-Symbol (über Qt gerendert)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QGuiApplication, QIcon
    app = QGuiApplication.instance() or QGuiApplication([])
    icon = QIcon(svg)
    pngs = []
    for n in sizes:
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if not icon.pixmap(n, n).save(buf, "PNG"):
            raise SystemExit(f"Symbol {n}px konnte nicht gerendert werden")
        pngs.append(bytes(ba))
    del app
    head = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries, blobs = b"", b""
    for n, png in zip(sizes, pngs):
        entries += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
        blobs += png
    with open(out, "wb") as fh:
        fh.write(head + entries + blobs)


def copy_licenses(dest: str) -> str:
    """Lizenztexte der mitgelieferten Bestandteile nach ``dest/licenses`` (Qt/PySide6 LGPL, Python …)."""
    import sysconfig
    out = os.path.join(dest, "licenses")
    shutil.copytree(os.path.join(ROOT, "licenses"), out, dirs_exist_ok=True)
    for cand in (os.path.join(sys.base_prefix, "LICENSE.txt"),
                 os.path.join(sysconfig.get_paths()["stdlib"], "LICENSE.txt")):
        if os.path.isfile(cand):
            shutil.copyfile(cand, os.path.join(out, "Python-LICENSE.txt"))
            break
    else:
        print("    Warnung: LICENSE.txt des Python-Interpreters nicht gefunden (PSF-2.0.txt liegt bei)")
    return out


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def build() -> str:
    ver = version()
    shutil.rmtree(BUILD, ignore_errors=True)
    os.makedirs(BUILD)
    ico = os.path.join(BUILD, "device-manager-for-sena.ico")
    log("Symbol (ICO)")
    make_ico(os.path.join(ROOT, "dmsena", "data", "device-manager-for-sena.svg"), ico)
    log("PyInstaller")
    sep = os.pathsep
    args = [
        os.path.join(ROOT, "packaging", "dmsena_gui.py"),
        "--name", APP, "--windowed", "--noconfirm", "--clean", "--icon", ico,
        "--paths", ROOT, "--collect-submodules", "dmsena",
        "--add-data", f"{os.path.join(ROOT, 'dmsena', 'data')}{sep}dmsena/data",
        "--add-data", f"{os.path.join(ROOT, 'dmsena', 'webgui_page.html')}{sep}dmsena",
        "--exclude-module", "tkinter", "--exclude-module", "unittest",
        "--distpath", os.path.join(BUILD, "dist"), "--workpath", os.path.join(BUILD, "work"),
        "--specpath", BUILD,
    ]
    subprocess.run([sys.executable, "-m", "PyInstaller", *args], check=True)
    appdir = os.path.join(BUILD, "dist", APP)
    exe = os.path.join(appdir, APP + ".exe")
    for f, dst in (("LICENSE", "LICENSE.txt"), (os.path.join("packaging", "windows", "LIESMICH-WINDOWS.txt"),
                                               "LIESMICH-WINDOWS.txt")):
        shutil.copyfile(os.path.join(ROOT, f), os.path.join(appdir, dst))
    copy_licenses(appdir)
    log("Selbsttest des Programms")
    result = os.path.join(tempfile.mkdtemp(), "selftest.txt")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", DMSENA_SELFTEST_OUT=result)
    code = subprocess.run([exe, "--selftest"], env=env, timeout=120).returncode
    line = open(result, encoding="utf-8").read().strip() if os.path.exists(result) else "(kein Ergebnis)"
    print("   ", line)
    if code != 0 or not line.startswith("selftest ok"):
        raise SystemExit(f"Selbsttest fehlgeschlagen (Rückgabe {code})")
    log("ZIP packen")
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, f"Device-Manager-for-Sena-{ver}-windows-x64.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for dirpath, _dirs, files in os.walk(appdir):
            for f in files:
                p = os.path.join(dirpath, f)
                zf.write(p, os.path.join(APP, os.path.relpath(p, appdir)))
    with open(out + ".sha256", "w") as fh:
        fh.write(f"{sha256(out)}  {os.path.basename(out)}\n")
    log(f"Fertig: {out} ({os.path.getsize(out) / 1048576:.1f} MB)")
    return out


if __name__ == "__main__":
    if sys.platform != "win32":
        raise SystemExit("Nur mit Windows-Python (Windows oder Wine).")
    build()
