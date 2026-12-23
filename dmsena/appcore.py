"""Gemeinsamer Kern der Oberflächen (Qt-App und Browser-Oberfläche).

Firmware-Cache, geladene Firmware (PromptSession), Gerätesuche, udev-Zugriff,
Abfrage beim Sena-Server und Update-Probelauf. Schreibt nie auf ein Gerät.
"""
from __future__ import annotations

import glob
import io
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import wave
from typing import Optional

from . import firmware_server as fs
from . import hid30k, migrate, vp
from .promptedit import EditError, PromptSession

CACHE = fs.DEFAULT_CACHE
IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = {"30KV2": ("Sena 30K V2", hid30k.PID_30K_V2_APP),
          "30K": ("Sena 30K", hid30k.PID_30K_APP)}
PID_TO_MODEL = {hid30k.PID_30K_V2_APP: "30KV2", hid30k.PID_30K_V2_SUB: "30KV2",
                hid30k.PID_30K_APP: "30K", hid30k.PID_30K_SUB: "30K",
                hid30k.PID_BOOM_30K_APP: "30K"}
UDEV_RULE = "60-device-manager-for-sena.rules"
UDEV_DIRS = ("/etc/udev/rules.d", "/usr/lib/udev/rules.d", "/lib/udev/rules.d")


class AppError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def wav_bytes(samples: list[int], rate: int = vp.RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(int(x).to_bytes(2, "little", signed=True) for x in samples))
    return buf.getvalue()


def _img_model(path: str) -> Optional[int]:
    """Modell-PID aus dem Container-Kopf (ohne die ganze Datei zu lesen)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(0x24)
    except OSError:
        return None
    if len(head) < 0x24 or int.from_bytes(head[0x18:0x1C], "little") != hid30k.CONTAINER_MAGIC:
        return None
    return int.from_bytes(head[0x1C:0x20], "little")


class App:
    """Zustand der Oberfläche (ein Nutzer, eine geladene Firmware)."""

    def __init__(self, cache_dir: str = CACHE, *, autoload: bool = True):
        self.lock = threading.RLock()
        self.cache_dir = cache_dir
        self.model = "30KV2"
        self.session: Optional[PromptSession] = None
        self.jobs: dict[str, dict] = {}
        self.last_seen: Optional[float] = None
        if autoload:
            self.autoload()

    # --- Firmware-Dateien ------------------------------------------------------
    def cached_images(self) -> list[dict]:
        out = []
        for d in (self.cache_dir, os.path.join(self.cache_dir, "eigene")):
            if not os.path.isdir(d):
                continue
            for name in os.listdir(d):
                p = os.path.join(d, name)
                if not name.endswith(".img") or not os.path.isfile(p):
                    continue
                pid = _img_model(p)
                if pid is None:
                    continue
                out.append({"path": p, "file": name, "size": os.path.getsize(p),
                            "model": PID_TO_MODEL.get(pid), "model_pid": pid,
                            "mtime": os.path.getmtime(p),
                            "uploaded": os.path.basename(d) == "eigene"})
        out.sort(key=lambda x: x["mtime"], reverse=True)
        return out

    def autoload(self) -> None:
        pid = MODELS[self.model][1]
        for item in self.cached_images():
            if item["model_pid"] == pid and not item["uploaded"]:
                try:
                    self.load(item["path"])
                except Exception:
                    continue
                return

    def load(self, path: str) -> dict:
        path = os.path.abspath(path)
        try:
            s = PromptSession.open(path)
        except (hid30k.Hid30kError, vp.VpError, EditError, OSError) as exc:
            raise AppError(f"Firmware nicht lesbar: {exc}") from exc
        with self.lock:
            self.session = s
            if s.model_pid in PID_TO_MODEL:
                self.model = PID_TO_MODEL[s.model_pid]
        return s.info()

    def need_session(self) -> PromptSession:
        if self.session is None:
            raise AppError("Noch keine Firmware geladen.", 409)
        return self.session

    # --- Geräte ----------------------------------------------------------------
    def devices(self) -> dict:
        from . import devices
        found = []
        err = None
        if IS_WINDOWS:
            return windows_devices()
        if IS_MAC:
            return mac_devices()
        try:
            for d in devices.detect():
                if not d.is_sena:
                    continue
                nodes = list(d.hidraw)
                access = bool(nodes) and all(os.access(n, os.R_OK | os.W_OK) for n in nodes)
                found.append({
                    "name": d.model.name if d.model else (d.product or d.name),
                    "usb_id": d.usb_id, "pid": d.pid,
                    "model": PID_TO_MODEL.get(d.pid),
                    "update_mode": d.pid in (hid30k.PID_30K_SUB, hid30k.PID_30K_V2_SUB),
                    "hidraw": nodes, "access": access,
                    "firmware_bcd": d.bcd_device_str,
                })
        except Exception as exc:                       # libusb fehlt o. ä.
            err = str(exc)
        rule_src = RULE_PATH
        installed = udev_installed()
        cmd = (f"sudo install -m 644 '{rule_src}' /etc/udev/rules.d/ && "
               "sudo udevadm control --reload-rules && sudo udevadm trigger")
        return {"devices": merge_companions(found), "error": err,
                "udev": {"installed": installed, "command": cmd,
                         "rule_exists": os.path.exists(rule_src)}}

    # --- Server-Abfragen ---------------------------------------------------------
    def check(self, model: str, language: Optional[str]) -> dict:
        if model not in MODELS:
            raise AppError(f"Unbekanntes Modell {model!r}")
        try:
            e = fs.latest_for_model(model, language=language, timeout=20)
        except Exception as exc:
            raise AppError(f"Sena-Server nicht erreichbar oder Antwort unklar: {exc}", 502) from exc
        cached = os.path.join(self.cache_dir, e.filename or "")
        return {"model": model, "version": e.version, "file": e.filename, "url": e.url,
                "language": e.language, "cached": bool(e.filename) and os.path.isfile(cached)}

    def start_download(self, model: str, language: Optional[str]) -> str:
        job_id = secrets.token_hex(6)
        job = {"id": job_id, "state": "läuft", "done": 0, "total": None, "message": "Index wird gelesen …"}
        self.jobs[job_id] = job

        def work():
            try:
                e = fs.latest_for_model(model, language=language, timeout=20)
                job["message"] = f"Lade {e.filename} …"

                def prog(done, total):
                    job["done"], job["total"] = done, total
                r = fs.fetch_firmware(e, self.cache_dir, progress=prog)
                job["done"] = job["total"] = r["size"]
                info = self.load(r["path"])
                job.update(state="fertig", result=info,
                           message=("Aus dem Cache (MD5 geprüft)" if r.get("cached")
                                    else "Geladen, Größe und MD5 geprüft"))
            except Exception as exc:
                job.update(state="fehler", message=str(exc))
        threading.Thread(target=work, daemon=True).start()
        return job_id

    # --- Update-Probelauf ------------------------------------------------------
    def plan(self) -> dict:
        s = self.need_session()
        if s.container is None or not s.source_path:
            raise AppError("Für den Probelauf wird eine komplette .img-Datei gebraucht.")
        pid = s.container.model
        steps: list[str] = []
        try:
            plan = hid30k.plan_from_img(s.source_path, model_pid=pid)

            def opener(_pid):
                raise hid30k.Hid30kError("Probelauf öffnet kein Gerät")
            res = hid30k.run_update(plan, opener, dry_run=True)
            steps = res.get("steps", steps)
            return {"supported": True, "model_pid": pid, "steps": steps,
                    "flash_enabled": False,
                    "flash_reason": "Gesperrt: noch nicht an einem echten Headset geprüft, "
                                    "und die Wiederherstellung nach einem Fehler ist ungeklärt."}
        except hid30k.Hid30kError as exc:
            return {"supported": False, "model_pid": pid, "steps": [], "message": str(exc),
                    "flash_enabled": False}

    # --- Ansagen ---------------------------------------------------------------
    def replace(self, lang: str, num: int, body: bytes, filename: str, *,
                trim: bool, gain: float, all_languages: bool) -> dict:
        s = self.need_session()
        if not body:
            raise AppError("Leere Datei")
        suffix = os.path.splitext(filename)[1][:10] or ".audio"
        work = os.path.join(self.cache_dir, "tmp")
        os.makedirs(work, exist_ok=True)
        fd, tmp = tempfile.mkstemp(suffix=suffix, dir=work)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(body)
            with self.lock:
                rep = s.prepare_file(lang, num, tmp, source_name=os.path.basename(filename),
                                     gain_db=gain, trim=trim, all_languages=all_languages)
        except EditError as exc:
            raise AppError(str(exc)) from exc
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return rep.to_dict()


# =============================================================================
# Zugriff (udev) und schnelle Hotplug-Erkennung
# =============================================================================
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
RULE_PATH = os.path.join(DATA, UDEV_RULE)


def udev_installed() -> list[str]:
    return [os.path.join(d, name) for d in UDEV_DIRS for name in (UDEV_RULE, *migrate.OLD_UDEV_RULES)
            if os.path.exists(os.path.join(d, name))]


def pkexec_udev_command() -> tuple[list[str], str]:
    """Befehl, der die udev-Regel mit Passwortdialog (pkexec) installiert.

    Die Regel wird vorher nach /tmp kopiert: Aus dem FUSE-Mount eines AppImage
    kann root nicht lesen. Rückgabe: (Befehl, temporärer Ordner zum Aufräumen).
    """
    tmpdir = tempfile.mkdtemp(prefix="dmsena-udev-")
    dst = os.path.join(tmpdir, UDEV_RULE)
    shutil.copyfile(RULE_PATH, dst)
    os.chmod(tmpdir, 0o755)
    os.chmod(dst, 0o644)
    script = ('install -m 644 "$1" /etc/udev/rules.d/' + UDEV_RULE + ' && '
              'udevadm control --reload-rules && '
              'udevadm trigger --action=change --subsystem-match=usb --subsystem-match=hidraw')
    return ["pkexec", "/bin/sh", "-c", script, "sh", dst], tmpdir


def read_installed_version(dev: dict) -> Optional[tuple]:
    """Firmware-Version vom Headset lesen: genau ein Report ``01 01``, wie Senas Programm beim Verbinden.

    Nur Linux (hidraw) und nur der Hauptchip; ohne Zugriff oder Antwort: None.
    """
    if not IS_LINUX or not dev.get("access") or not dev.get("hidraw") \
            or dev.get("pid") not in (hid30k.PID_30K_APP, hid30k.PID_30K_V2_APP):
        return None
    from . import hidraw
    try:
        with hidraw.HidrawDevice(dev["hidraw"][0]) as h:
            if h.get_raw_info()[1:] != (hid30k.VID_SENA, dev["pid"]):      # Knoten inzwischen neu vergeben
                return None
            h.lock()                                                       # belegt -> OSError -> None
            return hid30k.Hid30k(h, read_timeout=2.0).version()
    except (OSError, ValueError, hid30k.Hid30kError):
        return None


def merge_companions(found: list[dict]) -> list[dict]:
    """Zweiten Chip (0x3120/0x3220) dem Headset zuordnen statt ihn als eigenes Gerät zu zeigen.

    Beide Chips sind im normalen Betrieb gleichzeitig am USB (am echten 30K V2 gesehen). Nur wenn
    der Hauptchip fehlt, bleibt der zweite allein stehen und gilt als Update-/Wiederherstellungsmodus.
    """
    from . import devices
    main_of = {sub[1]: main[1] for sub, main in devices.COMPANION_OF.items()}
    mains = [d for d in found if d["pid"] not in main_of]
    alone = []
    for d in found:
        if d["pid"] not in main_of:
            continue
        host = next((m for m in mains if m["pid"] == main_of[d["pid"]] and "companion" not in m), None)
        if host is None:
            alone.append(d)
            continue
        host["companion"] = {"usb_id": d["usb_id"], "hidraw": d["hidraw"], "access": d["access"]}
        host["access"] = host["access"] and d["access"]
    return mains + alone


def windows_devices() -> dict:
    """Sena-HID-Geräte unter Windows (aus den Gerätepfaden; nichts wird geöffnet)."""
    from . import devices, winhid
    found: dict[tuple[int, int], dict] = {}
    err = None
    try:
        for path in winhid.hid_paths():
            ids = winhid.parse_path(path)
            if not ids or ids[0] != hid30k.VID_SENA:
                continue
            vid, pid = ids
            d = found.setdefault(ids, {
                "name": devices.model_name(vid, pid), "usb_id": f"{vid:04x}:{pid:04x}", "pid": pid,
                "model": PID_TO_MODEL.get(pid),
                "update_mode": pid in (hid30k.PID_30K_SUB, hid30k.PID_30K_V2_SUB),
                "hidraw": [], "access": True, "firmware_bcd": None})
            d["hidraw"].append(path)
    except Exception as exc:                           # SetupAPI-Fehler o. ä.
        err = str(exc)
    return {"devices": merge_companions(list(found.values())), "error": err,
            "udev": {"installed": [], "command": "", "rule_exists": False}}


def _hex_id(value) -> Optional[int]:
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        import re
        m = re.search(r"0x([0-9a-fA-F]{1,4})", value) or re.fullmatch(r"\s*(\d{1,5})\s*", value)
        if m:
            return int(m.group(1), 16 if value.strip().lower().startswith("0x") or "0x" in value else 10)
    return None


def parse_system_profiler(data) -> list[tuple[int, int, str]]:
    """(VID, PID, Name) aller USB-Geräte aus ``system_profiler SPUSB…DataType -json``.

    Sucht rekursiv nach Einträgen mit Hersteller- und Produkt-ID (Schlüsselnamen unterscheiden
    sich zwischen macOS-Versionen, z. B. ``vendor_id`` oder ``USBDeviceKeyVendorID``).
    """
    out: list[tuple[int, int, str]] = []

    def walk(node):
        if isinstance(node, dict):
            vid = pid = None
            for k, v in node.items():
                kl = k.lower()
                if "vendor" in kl and "id" in kl and vid is None:
                    vid = _hex_id(v)
                elif "product" in kl and "id" in kl and pid is None:
                    pid = _hex_id(v)
            if vid is not None and pid is not None:
                out.append((vid, pid, str(node.get("_name", ""))))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(data)
    return out


def mac_devices() -> dict:
    """Sena-Geräte am Mac über system_profiler (Apple-Werkzeug, nichts wird geöffnet)."""
    import json
    import subprocess
    from . import devices
    found: dict[tuple[int, int], dict] = {}
    err = None
    try:
        items: list[tuple[int, int, str]] = []
        for kind in ("SPUSBHostDataType", "SPUSBDataType"):
            proc = subprocess.run(["/usr/sbin/system_profiler", kind, "-json"],
                                  capture_output=True, text=True, timeout=20)
            if proc.returncode == 0 and proc.stdout.strip():
                items = parse_system_profiler(json.loads(proc.stdout))
                if items:
                    break
        for vid, pid, _name in items:
            if vid != hid30k.VID_SENA:
                continue
            found.setdefault((vid, pid), {
                "name": devices.model_name(vid, pid), "usb_id": f"{vid:04x}:{pid:04x}", "pid": pid,
                "model": PID_TO_MODEL.get(pid),
                "update_mode": pid in (hid30k.PID_30K_SUB, hid30k.PID_30K_V2_SUB),
                "hidraw": [], "access": True, "firmware_bcd": None})
    except Exception as exc:
        err = str(exc)
    return {"devices": merge_companions(list(found.values())), "error": err,
            "udev": {"installed": [], "command": "", "rule_exists": False}}


def quick_scan() -> frozenset:
    """Hotplug-Prüfung je System (Linux: sysfs, Windows: SetupAPI)."""
    if IS_WINDOWS:
        from . import winhid
        try:
            return winhid.scan(hid30k.VID_SENA)
        except OSError:
            return frozenset()
    return quick_usb_scan()


def quick_usb_scan(root: str = "/sys/bus/usb/devices") -> frozenset:
    """Billige Hotplug-Prüfung: (Bus-Pfad, PID) aller Sena-Geräte aus sysfs."""
    out = set()
    for d in glob.glob(os.path.join(root, "*")):
        try:
            with open(os.path.join(d, "idVendor")) as fh:
                if fh.read().strip().lower() != f"{hid30k.VID_SENA:04x}":
                    continue
            with open(os.path.join(d, "idProduct")) as fh:
                out.add((os.path.basename(d), int(fh.read().strip(), 16)))
        except (OSError, ValueError):
            continue
    return frozenset(out)


# =============================================================================
# Menüeintrag (für den Start aus dem Quellordner; das AppImage bringt seinen eigenen mit)
# =============================================================================
DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name=Device Manager for Sena
GenericName=Headset Manager
GenericName[de]=Headset-Manager
Comment=Firmware and voice prompts for Sena 30K headsets (unofficial)
Comment[de]=Firmware und Sprachansagen für Sena-30K-Headsets (inoffiziell)
Exec=env PYTHONPATH={project} {python} -m dmsena gui
Icon=device-manager-for-sena
Terminal=false
Categories=Utility;
Keywords=Sena;30K;Headset;Firmware;Bluetooth;Voice;Prompts;
StartupNotify=true
StartupWMClass=device-manager-for-sena
"""


def desktop_quote(arg: str) -> str:
    """Ein Argument für Exec= nach der Desktop-Entry-Spezifikation quoten."""
    inner = "".join("\\" + ch if ch in '"`$\\' else ch for ch in arg)   # Quoting-Regel
    inner = inner.replace("\\", "\\\\").replace("%", "%%")            # dann String-Escape
    return f'"{inner}"'


def _copy_icon(dark: bool) -> str:
    """Helles oder dunkles Symbol unter ~/.local/share ablegen; gibt den Pfad zurück."""
    icons = os.path.join(os.path.expanduser("~"), ".local", "share", "icons", "hicolor", "scalable", "apps")
    os.makedirs(icons, exist_ok=True)
    name = "device-manager-for-sena-dark.svg" if dark else "device-manager-for-sena.svg"
    shutil.copyfile(os.path.join(DATA, name), os.path.join(icons, name))
    return os.path.join(icons, name)


def sync_desktop_icon(dark: bool) -> bool:
    """Symbol des vorhandenen Menüeintrags an hell/dunkel anpassen (Startmenü und Taskleiste).

    Nur die Icon-Zeile ändert sich, und nur, wenn sie auf ein Symbol dieser App zeigt.
    """
    path = os.path.join(os.path.expanduser("~"), ".local", "share", "applications", "device-manager-for-sena.desktop")
    try:
        with open(path, encoding="utf-8") as fh:
            old = fh.read()
        m = re.search(r"^Icon=.*/(device-manager-for-sena(?:-dark)?\.svg)$", old, re.M)
        if not m or m[1] == ("device-manager-for-sena-dark.svg" if dark else "device-manager-for-sena.svg"):
            return False
        icon = _copy_icon(dark).replace("\\", "\\\\")
        tmp = path + ".neu"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(old[:m.start()] + "Icon=" + icon + old[m.end():])
        os.replace(tmp, path)
    except OSError:
        return False
    return True


def install_desktop_entry(python: Optional[str] = None, *, appimage: Optional[str] = None,
                          dark: bool = False) -> str:
    """Menüeintrag + Symbol unter ~/.local/share anlegen.

    Aus dem AppImage: ``appimage`` = Pfad der AppImage-Datei (Umgebungsvariable APPIMAGE).
    """
    import sys
    home = os.path.join(os.path.expanduser("~"), ".local", "share")
    icon = _copy_icon(dark)
    d = os.path.join(home, "applications")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "device-manager-for-sena.desktop")
    text = DESKTOP_ENTRY.format(project=PROJECT, python=python or sys.executable)
    # Voller Pfad statt Themenname: Plasma merkt sich beim Start, welche Symbolordner es gibt, und
    # zeigt ein danach installiertes Themensymbol erst nach dem nächsten Anmelden.
    text = text.replace("Icon=device-manager-for-sena\n", "Icon=" + icon.replace("\\", "\\\\") + "\n")
    if appimage:
        quoted = desktop_quote(appimage)
        text = "\n".join(f"Exec={quoted} gui" if line.startswith("Exec=") else line
                         for line in text.splitlines()) + "\n"
    with open(path, "w") as fh:
        fh.write(text)
    migrate.desktop_entry(home)
    return path
