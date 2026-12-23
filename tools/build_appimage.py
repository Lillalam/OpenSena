#!/usr/bin/env python3
"""Baut ``dist/Device-Manager-for-Sena-<version>-x86_64.AppImage``.

Inhalt: portables CPython (python-build-standalone), PySide6-Essentials (auf das
Nötige gekürzt) und das Paket ``dmsena``. Alle heruntergeladenen Bauteile
haben feste Versionen und werden per SHA-256 geprüft (PyPI-Pakete prüft pip).

    python3 tools/build_appimage.py            # baut und testet
    python3 tools/build_appimage.py --keep     # AppDir für die Fehlersuche behalten

Braucht: Internet (nur beim ersten Mal, danach Cache in build/downloads),
readelf (binutils). Läuft auf x86_64-Linux, auch in CI-Containern ohne FUSE.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build")
DOWNLOADS = os.path.join(BUILD, "downloads")
APPDIR = os.path.join(BUILD, "AppDir")
DIST = os.path.join(ROOT, "dist")
UA = "dmsena-build"

# --- feste Versionen (beim Aktualisieren Prüfsumme mit ändern) ---------------------
PYTHON = ("https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
          "cpython-3.12.16+20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
          "482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad")
APPIMAGETOOL = ("https://github.com/AppImage/appimagetool/releases/download/1.9.1/"
                "appimagetool-x86_64.AppImage",
                "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0")
RUNTIME = ("https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64",
           "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d")
PYSIDE = "6.12.1"

# --- was von Qt bleibt ----------------------------------------------------------------
KEEP_QT_LIBS = {"Core", "Gui", "Widgets", "DBus", "XcbQpa", "WaylandClient", "OpenGL", "Svg",
                "Network"}
KEEP_PY_MODULES = {"QtCore", "QtGui", "QtWidgets"}
DROP_PLUGIN_DIRS = {"designer", "qmltooling", "sqldrivers", "egldeviceintegrations",
                    "wayland-graphics-integration-server", "printsupport", "vectorimageformats",
                    "networkinformation", "tls", "generic"}
DROP_PYSIDE_FILES = {"assistant", "designer", "linguist", "lrelease", "lupdate", "qmlformat",
                     "qmllint", "qmlls", "qmlcachegen", "qmlimportscanner", "qmltyperegistrar",
                     "rcc", "uic", "balsam", "balsamui", "svgtoqml", "doc", "include", "glue",
                     "typesystems", "scripts", "examples"}


def log(msg: str) -> None:
    print(f"==> {msg}", flush=True)


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(item: tuple[str, str]) -> str:
    url, want = item
    os.makedirs(DOWNLOADS, exist_ok=True)
    path = os.path.join(DOWNLOADS, url.rsplit("/", 1)[1].replace("+", "_"))
    if not (os.path.exists(path) and sha256(path) == want):
        log(f"Lade {url}")
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=120) as r, open(path + ".part", "wb") as fh:
            shutil.copyfileobj(r, fh)
        got = sha256(path + ".part")
        if got != want:
            os.unlink(path + ".part")
            raise SystemExit(f"Prüfsumme falsch für {url}\n  erwartet {want}\n  erhalten {got}")
        os.replace(path + ".part", path)
    return path


def run(*cmd: str, **kw) -> subprocess.CompletedProcess:
    print("   $", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=True, **kw)


def needed(path: str) -> set[str]:
    out = subprocess.run(["readelf", "-d", path], capture_output=True, text=True).stdout
    return set(re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", out))


def qt_name(lib: str) -> str | None:
    m = re.match(r"libQt6(\w+?)\.so", lib)
    return m.group(1) if m else None


def prune_qt(site: str) -> None:
    ps = os.path.join(site, "PySide6")
    qt = os.path.join(ps, "Qt")
    for name in os.listdir(ps):
        if name in DROP_PYSIDE_FILES:
            p = os.path.join(ps, name)
            shutil.rmtree(p) if os.path.isdir(p) else os.unlink(p)
    for d in ("qml", "metatypes", "libexec", "resources/qtwebengine_devtools_resources.pak"):
        shutil.rmtree(os.path.join(qt, d), ignore_errors=True)
    # Übersetzungen: nur qtbase_* (Standard-Dialoge)
    tr = os.path.join(qt, "translations")
    for f in os.listdir(tr):
        p = os.path.join(tr, f)
        if os.path.isdir(p):
            shutil.rmtree(p)
        elif not f.startswith("qtbase_"):
            os.unlink(p)
    # Bibliotheken
    lib = os.path.join(qt, "lib")
    for f in os.listdir(lib):
        n = qt_name(f)
        if n is not None and n not in KEEP_QT_LIBS:
            os.unlink(os.path.join(lib, f))
    kept = {f for f in os.listdir(lib)}
    # Plugins: ganze Ordner weg, übrige nur, wenn alle Qt-Abhängigkeiten noch da sind
    plugins = os.path.join(qt, "plugins")
    for d in os.listdir(plugins):
        if d in DROP_PLUGIN_DIRS:
            shutil.rmtree(os.path.join(plugins, d))
    for dirpath, _dirs, files in os.walk(plugins):
        for f in files:
            p = os.path.join(dirpath, f)
            if f.endswith(".so") and any(qt_name(x) and x not in kept for x in needed(p)):
                os.unlink(p)
    # Python-Module
    for f in os.listdir(ps):
        m = re.match(r"(Qt\w+)\.(abi3\.so|pyi)$", f)
        if m and m.group(1) not in KEEP_PY_MODULES:
            os.unlink(os.path.join(ps, f))
    for f in os.listdir(ps):
        if f.startswith("libpyside6qml"):
            os.unlink(os.path.join(ps, f))
    # Kontrolle: jede verbleibende Qt-Datei findet ihre Qt-Abhängigkeiten
    missing = []
    for dirpath, _dirs, files in os.walk(ps):
        for f in files:
            if ".so" in f:
                p = os.path.join(dirpath, f)
                for x in needed(p):
                    if (qt_name(x) and x not in kept) or x.startswith("libpyside6qml"):
                        missing.append(f"{os.path.relpath(p, ps)} -> {x}")
    if missing:
        raise SystemExit("Fehlende Abhängigkeiten nach dem Kürzen:\n  " + "\n  ".join(missing))


def slim_python(py: str) -> None:
    lib = os.path.join(py, "lib", "python3.12")
    for d in ("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "pydoc_data",
              "unittest/test", "site-packages/pip"):
        shutil.rmtree(os.path.join(lib, d), ignore_errors=True)
    for f in os.listdir(os.path.join(lib, "lib-dynload")):
        if f.startswith(("_tkinter", "_test", "xxlimited", "_ctypes_test")):
            os.unlink(os.path.join(lib, "lib-dynload", f))
    shutil.rmtree(os.path.join(py, "share"), ignore_errors=True)
    shutil.rmtree(os.path.join(py, "include"), ignore_errors=True)
    for d in os.listdir(os.path.join(py, "lib")):
        if d.startswith(("libtcl", "libtk", "tcl", "tk", "itcl", "thread")):
            p = os.path.join(py, "lib", d)
            shutil.rmtree(p) if os.path.isdir(p) else os.unlink(p)
    for dirpath, dirs, _files in os.walk(py):
        for d in list(dirs):
            if d == "__pycache__":
                shutil.rmtree(os.path.join(dirpath, d))
                dirs.remove(d)


APPRUN = """#!/bin/sh
# Start von Device Manager for Sena aus dem AppImage. Ohne Argumente: Oberfläche; sonst Kommandozeile.
HERE="$(dirname "$(readlink -f "$0")")"
unset PYTHONHOME PYTHONPATH PYTHONSTARTUP
export PYTHONDONTWRITEBYTECODE=1
[ $# -eq 0 ] && set -- gui
exec "$HERE/usr/python/bin/python3" -I -m dmsena "$@"
"""

DESKTOP = """[Desktop Entry]
Type=Application
Name=Device Manager for Sena
GenericName=Headset Manager
GenericName[de]=Headset-Manager
Comment=Firmware and voice prompts for Sena 30K headsets (unofficial)
Comment[de]=Firmware und Sprachansagen für Sena-30K-Headsets (inoffiziell)
Exec=dmsena gui
Icon=device-manager-for-sena
Terminal=false
Categories=Utility;
Keywords=Sena;30K;Headset;Firmware;Bluetooth;Voice;Prompts;
StartupNotify=true
StartupWMClass=device-manager-for-sena
X-AppImage-Version={version}
"""


def version() -> str:
    text = open(os.path.join(ROOT, "dmsena", "__init__.py"), encoding="utf-8").read()
    return re.search(r'__version__ = "([^"]+)"', text).group(1)


def build(keep: bool) -> str:
    ver = version()
    py_tar, tool, runtime = fetch(PYTHON), fetch(APPIMAGETOOL), fetch(RUNTIME)
    shutil.rmtree(APPDIR, ignore_errors=True)
    usr = os.path.join(APPDIR, "usr")
    os.makedirs(usr)
    log("Python entpacken")
    with tarfile.open(py_tar) as tf:
        tf.extractall(usr, filter="data")                      # ergibt usr/python
    py = os.path.join(usr, "python")
    pybin = os.path.join(py, "bin", "python3")
    log(f"PySide6-Essentials {PYSIDE} installieren")
    run(pybin, "-m", "pip", "install", "--quiet", "--no-compile", "--disable-pip-version-check",
        "--only-binary=:all:", f"PySide6-Essentials=={PYSIDE}", f"shiboken6=={PYSIDE}")
    site = os.path.join(py, "lib", "python3.12", "site-packages")
    log("Device Manager for Sena hineinkopieren")
    shutil.copytree(os.path.join(ROOT, "dmsena"), os.path.join(site, "dmsena"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    log("Qt und Python verkleinern")
    prune_qt(site)
    slim_python(py)
    log("AppDir-Dateien")
    with open(os.path.join(APPDIR, "AppRun"), "w") as fh:
        fh.write(APPRUN)
    os.chmod(os.path.join(APPDIR, "AppRun"), 0o755)
    with open(os.path.join(APPDIR, "device-manager-for-sena.desktop"), "w") as fh:
        fh.write(DESKTOP.format(version=ver))
    icon = os.path.join(ROOT, "dmsena", "data", "device-manager-for-sena.svg")
    shutil.copyfile(icon, os.path.join(APPDIR, "device-manager-for-sena.svg"))
    shutil.copyfile(icon, os.path.join(APPDIR, ".DirIcon"))
    ico_dir = os.path.join(usr, "share", "icons", "hicolor", "scalable", "apps")
    os.makedirs(ico_dir)
    shutil.copyfile(icon, os.path.join(ico_dir, "device-manager-for-sena.svg"))
    lic = os.path.join(usr, "share", "doc", "device-manager-for-sena")
    os.makedirs(lic)
    for f in ("LICENSE", "README.md"):
        if os.path.exists(os.path.join(ROOT, f)):
            shutil.copyfile(os.path.join(ROOT, f), os.path.join(lic, f))
    shutil.copytree(os.path.join(ROOT, "licenses"), os.path.join(lic, "licenses"))
    shutil.copyfile(os.path.join(py, "lib", "python3.12", "LICENSE.txt"),
                    os.path.join(lic, "licenses", "Python-LICENSE.txt"))
    log("Selbsttest im AppDir")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=os.path.join(BUILD, "home"))
    os.makedirs(env["HOME"], exist_ok=True)
    run(os.path.join(APPDIR, "AppRun"), "--version", env=env)
    run(os.path.join(APPDIR, "AppRun"), "gui", "--selftest", env=env)
    log("AppImage packen")
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, f"Device-Manager-for-Sena-{ver}-x86_64.AppImage")
    os.chmod(tool, 0o755)
    tenv = dict(os.environ, ARCH="x86_64", APPIMAGE_EXTRACT_AND_RUN="1", VERSION=ver)
    run(tool, "--no-appstream", "--runtime-file", runtime, APPDIR, out, env=tenv)
    os.chmod(out, 0o755)
    log("Selbsttest des fertigen AppImage")
    aenv = dict(env, APPIMAGE_EXTRACT_AND_RUN=os.environ.get("APPIMAGE_EXTRACT_AND_RUN", ""))
    run(out, "--version", env=aenv)
    run(out, "gui", "--selftest", env=aenv)
    with open(out + ".sha256", "w") as fh:
        fh.write(f"{sha256(out)}  {os.path.basename(out)}\n")
    if not keep:
        shutil.rmtree(APPDIR)
    log(f"Fertig: {out} ({os.path.getsize(out) / 1048576:.1f} MB)")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--keep", action="store_true", help="AppDir behalten")
    args = ap.parse_args()
    if sys.platform != "linux" or os.uname().machine != "x86_64":
        raise SystemExit("Nur auf x86_64-Linux.")
    if not shutil.which("readelf"):
        raise SystemExit("readelf fehlt (Paket binutils).")
    build(args.keep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
