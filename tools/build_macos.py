#!/usr/bin/env python3
"""Baut ``dist/Device-Manager-for-Sena-<version>-macos-<arch>.dmg`` mit ``Device Manager for Sena.app`` (PyInstaller).

Läuft nur auf einem Mac (GitHub Actions: macos-latest = Apple Silicon). Voraussetzungen:

    python3 -m pip install PySide6-Essentials==6.12.1 pyinstaller==6.22.3

Die App ist nur ad-hoc signiert, nicht bei Apple notarisiert (Hinweis in LIESMICH-MAC.txt).
"""
from __future__ import annotations

import os
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_windows import ROOT, copy_licenses, log, sha256, version  # noqa: E402

BUILD = os.path.join(ROOT, "build", "macos")
DIST = os.path.join(ROOT, "dist")
APP = "Device Manager for Sena"
BUNDLE_ID = "io.github.lillalam.device-manager-for-sena"

#: ICNS-Typen mit PNG-Inhalt: (Typ, Kantenlänge in Pixeln)
ICNS_TYPES = (("icp4", 16), ("icp5", 32), ("icp6", 64), ("ic07", 128), ("ic08", 256),
              ("ic09", 512), ("ic10", 1024), ("ic11", 32), ("ic12", 64), ("ic13", 256),
              ("ic14", 512))


def render_pngs(svg: str, sizes) -> dict[int, bytes]:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QGuiApplication, QIcon
    app = QGuiApplication.instance() or QGuiApplication([])
    icon = QIcon(svg)
    out = {}
    for n in sorted(set(sizes)):
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if not icon.pixmap(n, n).save(buf, "PNG"):
            raise SystemExit(f"Symbol {n}px konnte nicht gerendert werden")
        out[n] = bytes(ba)
    del app
    return out


def make_icns(svg: str, out: str) -> None:
    """Apple-Symboldatei (.icns) mit PNG-Einträgen."""
    pngs = render_pngs(svg, [n for _t, n in ICNS_TYPES])
    body = b"".join(t.encode() + struct.pack(">I", 8 + len(pngs[n])) + pngs[n] for t, n in ICNS_TYPES)
    with open(out, "wb") as fh:
        fh.write(b"icns" + struct.pack(">I", 8 + len(body)) + body)


def apple_version(ver: str) -> str:
    """Apple verlangt reine Zahlen (0.1.0-beta.1 → 0.1.0)."""
    m = re.match(r"\d+(?:\.\d+){0,2}", ver)
    return m.group(0) if m else "0.0.0"


def build() -> str:
    ver = version()
    arch = platform.machine() or "arm64"
    shutil.rmtree(BUILD, ignore_errors=True)
    os.makedirs(BUILD)
    icns = os.path.join(BUILD, "device-manager-for-sena.icns")
    log("Symbol (ICNS)")
    make_icns(os.path.join(ROOT, "dmsena", "data", "device-manager-for-sena.svg"), icns)
    log("PyInstaller")
    sep = os.pathsep
    args = [
        os.path.join(ROOT, "packaging", "dmsena_gui.py"),
        "--name", APP, "--windowed", "--noconfirm", "--clean", "--icon", icns,
        "--osx-bundle-identifier", BUNDLE_ID,
        "--paths", ROOT, "--collect-submodules", "dmsena",
        "--add-data", f"{os.path.join(ROOT, 'dmsena', 'data')}{sep}dmsena/data",
        "--add-data", f"{os.path.join(ROOT, 'dmsena', 'webgui_page.html')}{sep}dmsena",
        "--exclude-module", "tkinter", "--exclude-module", "unittest",
        "--distpath", os.path.join(BUILD, "dist"), "--workpath", os.path.join(BUILD, "work"),
        "--specpath", BUILD,
    ]
    subprocess.run([sys.executable, "-m", "PyInstaller", *args], check=True)
    app = os.path.join(BUILD, "dist", APP + ".app")
    log("Info.plist")
    plist_path = os.path.join(app, "Contents", "Info.plist")
    with open(plist_path, "rb") as fh:
        info = plistlib.load(fh)
    info.update({
        "CFBundleDisplayName": APP, "CFBundleName": APP,
        "CFBundleShortVersionString": apple_version(ver), "CFBundleVersion": apple_version(ver),
        "DMSenaVersion": ver,
        "NSHighResolutionCapable": True, "LSApplicationCategoryType": "public.app-category.utilities",
        "NSHumanReadableCopyright": "MIT License · unofficial, not affiliated with Sena Technologies",
    })
    with open(plist_path, "wb") as fh:
        plistlib.dump(info, fh)
    copy_licenses(os.path.join(app, "Contents", "Resources"))      # reist mit der App mit
    log("Ad-hoc-Signatur (keine Apple-Notarisierung)")
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", app], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    log("Selbsttest der App")
    result = os.path.join(tempfile.mkdtemp(), "selftest.txt")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", DMSENA_SELFTEST_OUT=result)
    exe = os.path.join(app, "Contents", "MacOS", APP)
    code = subprocess.run([exe, "--selftest"], env=env, timeout=180).returncode
    line = open(result, encoding="utf-8").read().strip() if os.path.exists(result) else "(kein Ergebnis)"
    print("   ", line)
    if code != 0 or not line.startswith("selftest ok"):
        raise SystemExit(f"Selbsttest fehlgeschlagen (Rückgabe {code})")
    log("DMG packen")
    stage = os.path.join(BUILD, "dmg")
    os.makedirs(stage)
    subprocess.run(["ditto", app, os.path.join(stage, APP + ".app")], check=True)
    os.symlink("/Applications", os.path.join(stage, "Applications"))
    for src, dst in (("LICENSE", "LICENSE.txt"),
                     (os.path.join("packaging", "macos", "LIESMICH-MAC.txt"), "LIESMICH-MAC.txt")):
        shutil.copyfile(os.path.join(ROOT, src), os.path.join(stage, dst))
    copy_licenses(stage)
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, f"Device-Manager-for-Sena-{ver}-macos-{arch}.dmg")
    if os.path.exists(out):
        os.unlink(out)
    subprocess.run(["hdiutil", "create", "-volname", APP, "-srcfolder", stage, "-ov",
                    "-format", "UDZO", out], check=True)
    with open(out + ".sha256", "w") as fh:
        fh.write(f"{sha256(out)}  {os.path.basename(out)}\n")
    log(f"Fertig: {out} ({os.path.getsize(out) / 1048576:.1f} MB)")
    return out


if __name__ == "__main__":
    if sys.platform != "darwin":
        raise SystemExit("Nur auf macOS (z. B. GitHub Actions macos-latest).")
    build()
