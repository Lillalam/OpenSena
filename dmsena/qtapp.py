"""Device Manager for Sena – Desktop-App (Qt / PySide6).

Start: ``python -m dmsena gui`` (ohne PySide6 → Browser-Oberfläche).
Aufbau: Seitenleiste mit Start (Checkliste), Firmware, Ansagen, Info.
Die Logik steckt in appcore/promptedit/firmware_server/hid30k; hier nur Oberfläche.
Aufs Headset geschrieben wird nur nach ausdrücklicher Bestätigung (InstallDialog, FirmwareDialog).
"""
from __future__ import annotations

import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable, Optional

from PySide6.QtCore import (QLibraryInfo, QLocale, QObject, QProcess, QSettings, QSize, Qt, QThread,
                            QTimer, QTranslator, QUrl, Signal, qVersion)
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QRadioButton, QScrollArea, QSizePolicy, QSlider, QStackedWidget, QTableWidget,
    QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from . import __version__, appcore, dfu, hid30k, i18n, install, migrate, prompt_texts, updater, vp

IS_BETA = "beta" in __version__ or "rc" in __version__


def display_path(path: str) -> str:
    """Pfad ohne Benutzerordner anzeigen (~/…), z. B. für Screenshots in Fehlerberichten."""
    home = os.path.expanduser("~")
    p = os.path.abspath(path)
    if home and home != os.sep and (p == home or p.startswith(home + os.sep)):
        return "~" + p[len(home):]
    return p
from . import firmware_server as fs
from .i18n import _, num
from .promptedit import EditError

APP_NAME = "Device Manager for Sena"
APP_ID = "device-manager-for-sena"        # .desktop-Name / Wayland-App-ID
REPO_URL = "https://github.com/Lillalam/device-manager-for-sena-linux"
ICON_PATH = os.path.join(appcore.DATA, "device-manager-for-sena.svg")
ICON_DARK_PATH = os.path.join(appcore.DATA, "device-manager-for-sena-dark.svg")
ACCENT = "#0f766e"
IS_LINUX = sys.platform.startswith("linux")

#: Server-Sprachen (Index-Schlüssel) -> Anzeigename (übersetzt)
SERVER_LANG_NAMES = {
    "English": "English", "French": "French", "Spanish": "Spanish", "Italian": "Italian",
    "German": "German", "Korean": "Korean", "Japanese": "Japanese", "Dutch": "Dutch",
    "Russian": "Russian", "Chinese": "Chinese", "Finnish": "Finnish",
}
#: Ordnerkürzel in vp.bin -> englischer Sprachname
PROMPT_LANG_NAMES = {
    "EN": "English", "GM": "German", "FR": "French", "SP": "Spanish", "IT": "Italian",
    "KR": "Korean", "JP": "Japanese", "DC": "Dutch", "RS": "Russian", "CN": "Chinese",
    "FN": "Finnish",
}


# =============================================================================
# Hintergrundarbeit
# =============================================================================
class Task(QThread):
    """Führt fn(report) im Hintergrund aus; report(obj) sendet Fortschritt."""
    done = Signal(object)
    failed = Signal(str)
    progressed = Signal(object)

    def __init__(self, fn: Callable, parent: QObject):
        super().__init__(parent)
        self.fn = fn

    def run(self):
        try:
            self.done.emit(self.fn(self.progressed.emit))
        except Exception as exc:                          # an die Oberfläche melden
            self.failed.emit(str(exc) or type(exc).__name__)


def run_task(owner: QObject, fn: Callable, done=None, failed=None, progress=None) -> Task:
    t = Task(fn, owner)
    if done:
        t.done.connect(done)
    if failed:
        t.failed.connect(failed)
    if progress:
        t.progressed.connect(progress)
    tasks = owner.__dict__.setdefault("_tasks", set())
    tasks.add(t)
    t.finished.connect(lambda: tasks.discard(t))
    t.start()
    return t


# =============================================================================
# Abspielen (ohne QtMultimedia: pw-play/paplay/aplay bzw. winsound)
# =============================================================================
@functools.lru_cache(maxsize=None)
def _pw_play_has_properties(path: str) -> bool:
    try:
        return "--properties" in subprocess.run([path, "--help"], capture_output=True, text=True,
                                                errors="replace", timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return False


def player_name_args(path: str) -> list[str]:
    """Name und Symbol für die Lautstärkeregelung (sonst stünde dort „pw-play“ oder „paplay“)."""
    exe, title = os.path.basename(path), _("Voice prompt")
    if exe == "pw-play" and _pw_play_has_properties(path):
        props = {"application.name": APP_NAME, "application.id": APP_ID, "node.name": APP_ID,
                 "application.icon-name": APP_ID, "media.name": title}
        return ["-P", json.dumps(props, ensure_ascii=False)]
    if exe == "paplay":
        return [f"--client-name={APP_NAME}", f"--stream-name={title}",
                f"--property=application.icon-name={APP_ID}"]
    return []


class Player(QObject):
    changed = Signal(object)                              # Schlüssel oder None

    def __init__(self, parent=None):
        super().__init__(parent)
        self.proc: Optional[subprocess.Popen] = None
        self.key = None
        self.tmpdir = tempfile.mkdtemp(prefix="dmsena-audio-")
        self.timer = QTimer(self, interval=200)
        self.timer.timeout.connect(self._poll)

    @staticmethod
    def backend() -> Optional[list[str]]:
        for exe, args in (("afplay", []), ("pw-play", []), ("paplay", []), ("aplay", ["-q"])):
            path = shutil.which(exe)
            if path:
                return [path, *args]
        return None

    def play(self, key, wav: bytes) -> None:
        self.stop()
        path = os.path.join(self.tmpdir, "preview.wav")
        with open(path, "wb") as fh:
            fh.write(wav)
        if sys.platform == "win32":
            import winsound
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            self.key = key
            self.changed.emit(key)
            dur_ms = int(1000 * max(0, len(wav) - 44) / (2 * vp.RATE)) + 200
            QTimer.singleShot(dur_ms, lambda: self._finished(key))
            return
        cmd = self.backend()
        if not cmd:
            raise RuntimeError(_("No audio player found (pw-play, paplay or aplay)."))  # macOS: afplay
        cmd = [*cmd, *player_name_args(cmd[0])]
        self.proc = subprocess.Popen([*cmd, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.key = key
        self.changed.emit(key)
        self.timer.start()

    def _finished(self, key):
        if self.key == key:
            self.key = None
            self.changed.emit(None)

    def _poll(self):
        if self.proc is not None and self.proc.poll() is not None:
            self.proc = None
            self.timer.stop()
            self._finished(self.key)

    def stop(self) -> None:
        if sys.platform == "win32" and self.key is not None:
            import winsound
            winsound.PlaySound(None, 0)
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
        self.proc = None
        self.timer.stop()
        if self.key is not None:
            self.key = None
            self.changed.emit(None)

    def cleanup(self):
        self.stop()
        shutil.rmtree(self.tmpdir, ignore_errors=True)


# =============================================================================
# Bausteine
# =============================================================================
def card(title: Optional[str] = None, subtitle: Optional[str] = None) -> tuple[QFrame, QVBoxLayout]:
    f = QFrame(objectName="card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(18, 16, 18, 16)
    lay.setSpacing(10)
    if title:
        lay.addWidget(QLabel(title, objectName="h2"))
    if subtitle:
        s = QLabel(subtitle, objectName="muted", wordWrap=True)
        lay.addWidget(s)
    return f, lay


def is_dark() -> bool:
    return QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128


def app_icon() -> QIcon:
    """App-Symbol passend zum hellen oder dunklen Design."""
    return QIcon(ICON_DARK_PATH if is_dark() else ICON_PATH)


def primary(text: str) -> QPushButton:
    b = QPushButton(text, objectName="primary")
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


def page_scroll(inner: QWidget) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.Shape.NoFrame)
    sa.setWidget(inner)
    return sa


#: Eigene Symbole (24er-Raster, Linien) – unabhängig vom Symbolthema der Distribution
ICONS = {
    "start": '<path d="M3 11l9-7 9 7"/><path d="M5.5 9.5V20h13V9.5"/><path d="M10 20v-5h4v5"/>',
    "firmware": '<rect x="6" y="6" width="12" height="12" rx="2"/>'
                '<path d="M9 2.5V6M15 2.5V6M9 18v3.5M15 18v3.5M2.5 9H6M2.5 15H6M18 9h3.5M18 15h3.5"/>',
    "prompts": '<path d="M4 9h3.5L13 4.5v15L7.5 15H4z"/><path d="M16.5 9a4.5 4.5 0 0 1 0 6M19 6.5a8 8 0 0 1 0 11"/>',
    "about": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6"/><circle cx="12" cy="7.8" r=".6"/>',
    "folder": '<path d="M3 6.5h6l2 2h10V19H3z"/>',
    "play": '<path d="M8 5.5l10.5 6.5L8 18.5z" fill="{c}"/>',
    "stop": '<rect x="7" y="7" width="10" height="10" rx="1.5" fill="{c}"/>',
    "undo": '<path d="M9 13.5L4.5 9 9 4.5"/><path d="M4.5 9H14a5.5 5.5 0 0 1 0 11h-3"/>',
}


def icon(name: str, color: Optional[str] = None) -> QIcon:
    if color is None:
        color = QApplication.palette().color(QPalette.ColorRole.WindowText).name()
    body = ICONS[name].replace("{c}", color)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="64" height="64" '
           f'fill="none" stroke="{color}" stroke-width="1.8" stroke-linecap="round" '
           f'stroke-linejoin="round">{body}</svg>')
    pm = QPixmap()
    pm.loadFromData(svg.encode(), "SVG")
    return QIcon(pm)


def mb(n: int) -> str:
    return f"{num(n / 1048576, 2)} MB"


class StatusDot(QLabel):
    COLORS = {"ok": "#15803d", "todo": "#64748b", "warn": "#b45309"}
    GLYPHS = {"ok": "✓", "todo": "•", "warn": "!"}

    def __init__(self):
        super().__init__()
        self.setFixedSize(30, 30)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set("todo")

    def set(self, state: str):
        self.setText(self.GLYPHS[state])
        self.setStyleSheet(f"background:{self.COLORS[state]};color:white;border-radius:15px;"
                           "font-weight:700;font-size:14pt;")


class StepRow(QWidget):
    def __init__(self, title: str):
        super().__init__()
        g = QGridLayout(self)
        g.setContentsMargins(0, 6, 0, 6)
        g.setHorizontalSpacing(14)
        self.dot = StatusDot()
        self.title = QLabel(title, objectName="h3")
        self.detail = QLabel("", objectName="muted", wordWrap=True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.button = QPushButton()
        self.button.hide()
        g.addWidget(self.dot, 0, 0, 2, 1, Qt.AlignmentFlag.AlignTop)
        g.addWidget(self.title, 0, 1)
        g.addWidget(self.detail, 1, 1)
        g.addWidget(self.button, 0, 2, 2, 1, Qt.AlignmentFlag.AlignVCenter)
        g.setColumnStretch(1, 1)

    def update_state(self, state: str, detail: str, button: Optional[str] = None):
        self.dot.set(state)
        self.detail.setText(detail)
        self.button.setVisible(bool(button))
        if button:
            self.button.setText(button)


# =============================================================================
# Seite: Start
# =============================================================================
class StartPage(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(16)

        head = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(app_icon().pixmap(56, 56))
        head.addWidget(icon)
        tl = QVBoxLayout()
        tl.addWidget(QLabel(APP_NAME, objectName="h1"))
        tl.addWidget(QLabel(_("Firmware and voice prompts for Sena 30K headsets – unofficial"),
                            objectName="muted"))
        head.addLayout(tl, 1)
        lay.addLayout(head)

        f, c = card(_("Headset model"))
        row = QHBoxLayout()
        self.model = QComboBox()
        for key, (name, _pid) in appcore.MODELS.items():
            self.model.addItem(name, key)
        row.addWidget(self.model)
        row.addWidget(QLabel(_("Chosen automatically when a headset is connected."), objectName="muted"), 1)
        c.addLayout(row)
        lay.addWidget(f)

        f, c = card(_("Getting started"))
        self.step_dev = StepRow(_("1. Connect the headset"))
        self.step_acc = StepRow(_("2. Allow USB access"))
        self.step_fw = StepRow(_("3. Get the latest firmware"))
        for s in (self.step_dev, self.step_acc, self.step_fw):
            c.addWidget(s)
        lay.addWidget(f)

        if not IS_LINUX:
            note = _("On this system you can change voice prompts and save a new firmware file. "
                     "Installing it on the headset only works on Linux for now.")
        elif not dfu.REAL_FLASH_ENABLED:
            note = _("You can install voice prompts on the Sena 30K V2. Installing complete firmware "
                     "is still disabled in this version.")
        else:
            note = ""
        if note:
            lay.addWidget(QLabel("🔒 " + note, objectName="muted", wordWrap=True))
        lay.addStretch(1)

        self.model.currentIndexChanged.connect(self._model_changed)
        self.step_acc.button.clicked.connect(win.setup_access)
        self.step_fw.button.clicked.connect(win.download_latest)
        self.step_dev.button.clicked.connect(win.refresh_devices)

    def _model_changed(self):
        key = self.model.currentData()
        if key and key != self.win.core.model:
            self.win.set_model(key)

    def refresh(self):
        core, info = self.win.core, self.win.dev_info
        i = self.model.findData(core.model)
        if i >= 0 and i != self.model.currentIndex():
            self.model.blockSignals(True)
            self.model.setCurrentIndex(i)
            self.model.blockSignals(False)
        devs = (info or {}).get("devices", [])
        if info is None:
            self.step_dev.update_state("todo", _("Searching …"))
        elif devs:
            d = devs[0]
            extra = " · " + _("in update mode") if d["update_mode"] else ""
            if d.get("installed"):
                extra += " · " + _("installed firmware: {version}",
                                     version=hid30k.version_text(d["installed"]))
            self.step_dev.update_state("ok", f"{d['name']} (USB {d['usb_id']}){extra}")
        else:
            self.step_dev.update_state(
                "todo", _("Switch the headset on and connect it with a USB data cable "
                          "(a charge-only cable will not work)."), _("Search again"))
        if not IS_LINUX:
            self.step_acc.update_state("ok", _("Not needed on this system."))
        else:
            installed = bool((info or {}).get("udev", {}).get("installed"))
            if devs and all(d["access"] for d in devs):
                self.step_acc.update_state("ok", _("The headset can be used without administrator rights."))
            elif installed and devs:
                self.step_acc.update_state("warn", _("The access rule is installed. Unplug the headset "
                                                     "and plug it in again."))
            elif installed:
                self.step_acc.update_state("ok", _("The access rule is installed."))
            else:
                self.step_acc.update_state(
                    "todo", _("Linux only lets administrators talk to USB devices directly. "
                              "A small rule fixes that once; you will be asked for your password."),
                    _("Allow access …"))
        fw = core.session.info() if core.session else None
        if fw:
            self.step_fw.update_state("ok", _("{file} loaded (version {version}).",
                                              file=fw["file"], version=fw["version"] or "–"))
        else:
            self.step_fw.update_state("todo", _("Downloads the newest firmware directly from Sena "
                                                "and checks it."), _("Download"))


# =============================================================================
# Seite: Firmware
# =============================================================================
class FirmwarePage(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(16)
        lay.addWidget(QLabel(_("Firmware"), objectName="h1"))

        f, c = card(_("Latest firmware from Sena"),
                    _("Checked and downloaded directly from Sena's update server."))
        row = QHBoxLayout()
        row.addWidget(QLabel(_("Language:")))
        self.lang = QComboBox()
        for key in fs.LANGUAGES:
            self.lang.addItem(_(SERVER_LANG_NAMES.get(key, key)), key)
        self.lang.setCurrentIndex(max(0, self.lang.findData(
            win.settings.value("server_language", "German" if i18n.language() == "de" else "English"))))
        row.addWidget(self.lang)
        row.addWidget(QLabel(_("Version:")))
        self.version = QComboBox()
        self.version.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.version.setToolTip(_("“Check for updates” also lists the older versions Sena still offers."))
        self.version.addItem(_("newest"), None)
        row.addWidget(self.version)
        self.check_btn = QPushButton(_("Check for updates"))
        self.dl_btn = primary(_("Download"))
        row.addWidget(self.check_btn)
        row.addWidget(self.dl_btn)
        row.addStretch(1)
        c.addLayout(row)
        self.check_out = QLabel("", wordWrap=True)
        self.check_out.hide()
        c.addWidget(self.check_out)
        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        self.prog.hide()
        c.addWidget(self.prog)
        lay.addWidget(f)

        f, c = card(_("Loaded firmware"))
        self.info = QLabel("", wordWrap=True)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        c.addWidget(self.info)
        self.mods = QTableWidget(0, 4)
        self.mods.setHorizontalHeaderLabels([_("Module"), _("Role"), _("Size"), _("Checksum")])
        self.mods.verticalHeader().hide()
        self.mods.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.mods.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.mods.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        c.addWidget(self.mods)
        row = QHBoxLayout()
        self.open_btn = QPushButton(icon("folder"), _("Open file …"))
        row.addWidget(self.open_btn)
        row.addSpacing(16)
        row.addWidget(QLabel(_("Recently used:")))
        self.cache = QComboBox()
        self.cache.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        row.addWidget(self.cache)
        self.cache_btn = QPushButton(_("Load"))
        row.addWidget(self.cache_btn)
        row.addStretch(1)
        c.addLayout(row)
        lay.addWidget(f)

        f, c = card(_("Install on the headset"),
                    _("The dry run shows step by step what an update would send. "
                      "No device is opened."))
        row = QHBoxLayout()
        self.plan_btn = QPushButton(_("Show dry run …"))
        self.flash_btn = QPushButton(_("Install firmware …"))
        row.addWidget(self.plan_btn)
        row.addWidget(self.flash_btn)
        row.addStretch(1)
        c.addLayout(row)
        self.flash_note = QLabel("", objectName="muted", wordWrap=True)
        c.addWidget(self.flash_note)
        lay.addWidget(f)
        lay.addStretch(1)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(page_scroll(inner))

        self.check_btn.clicked.connect(self.check)
        self.dl_btn.clicked.connect(win.download_latest)
        self.open_btn.clicked.connect(self.open_file)
        self.cache_btn.clicked.connect(self.load_cached)
        self.plan_btn.clicked.connect(self.show_plan)
        self.flash_btn.clicked.connect(self.install)
        self.lang.currentIndexChanged.connect(
            lambda: win.settings.setValue("server_language", self.lang.currentData()))

    def say(self, text: str) -> None:
        self.check_out.setText(text)
        self.check_out.setVisible(bool(text))

    def server_language(self) -> str:
        return self.lang.currentData()

    def refresh(self):
        core = self.win.core
        fw = core.session.info() if core.session else None
        if not fw:
            self.info.setText(_("No firmware loaded yet."))
            self.mods.setRowCount(0)
        else:
            model = next((v[0] for v in appcore.MODELS.values() if v[1] == fw["model_pid"]),
                         _("unknown"))
            per = next(iter(fw["prompts_per_language"].values()), 0)
            self.info.setText(
                f"<b>{fw['file']}</b> ({mb(fw['size'])})<br>"
                + _("Version {v} · {model} · {n} languages × {p} voice prompts",
                    v=fw["version"] or "–", model=model, n=len(fw["languages"]), p=per))
            self.mods.setRowCount(len(fw["modules"]))
            for r, m in enumerate(fw["modules"]):
                for col, text in enumerate((m["name"], m["role"], mb(m["size"]),
                                            "✓ MD5" if m["md5_ok"] else "✗")):
                    self.mods.setItem(r, col, QTableWidgetItem(text))
        self.mods.setFixedHeight(self.mods.horizontalHeader().height() + 4
                                 + sum(self.mods.rowHeight(r) for r in range(self.mods.rowCount())))
        self.cache.clear()
        for item in core.cached_images():
            label = item["file"] + (f"  ({_('own')})" if item["uploaded"] else "")
            self.cache.addItem(label, item["path"])
            if fw and fw["path"] == item["path"]:
                self.cache.setCurrentIndex(self.cache.count() - 1)
        self.cache_btn.setEnabled(self.cache.count() > 0)
        can = install.firmware_available(core.session)
        self.flash_btn.setEnabled(can)
        self.flash_btn.setText(("" if can else "🔒 ") + _("Install firmware …"))
        self.flash_note.setText(
            _("Installs the loaded firmware completely, including your own voice prompts. "
              "Newer and older versions are possible.") if can else
            _("The main firmware can only be installed on the 30K V2 under Linux.") if dfu.REAL_FLASH_ENABLED else
            _("The main firmware cannot be installed with this app yet. Voice prompts can: on the page “Voice prompts”."))

    def install(self):
        if install.firmware_available(self.win.core.session):
            self.win.run_install(FirmwareDialog(self.win))

    def compare_installed(self, entries) -> str:
        dev = next((d for d in (self.win.dev_info or {}).get("devices", [])
                    if d.get("installed") and d.get("model") == self.win.core.model), None)
        if not dev or not entries or dev["pid"] != hid30k.PID_30K_V2_APP:
            return ""
        have = hid30k.version_key(dev["installed"])
        new = tuple(int(x) for x in entries[0].version.split(".")) + (0, 0)
        return "<br>" + (_("Your headset has {v}: an update is available.") if have < new[:3] else
                         _("Your headset has {v}: up to date.")).format(v=hid30k.version_text(dev["installed"]))

    def set_versions(self, entries):
        """Auswahl füllen: neueste zuerst, danach die älteren."""
        old = self.version.currentText()
        self.version.clear()
        for i, e in enumerate(entries):
            self.version.addItem(e.version + (f" ({_('newest')})" if i == 0 else ""), e)
        self.version.setCurrentIndex(max(0, self.version.findText(old)))

    def check(self):
        model, lang = self.win.core.model, self.server_language()
        self.say(_("Asking Sena's server …"))
        self.check_btn.setEnabled(False)

        def done(res):
            r, entries = res
            self.check_btn.setEnabled(True)
            if entries and model == self.win.core.model:
                self.set_versions(entries)
            fw = self.win.core.session.info() if self.win.core.session else None
            have = fw and fw["file"] == r["file"]
            self.say(
                _("Newest version: <b>{v}</b> ({file})", v=r["version"], file=r["file"])
                + ("  ✓ " + _("already loaded") if have else "")
                + self.compare_installed(entries))

        def failed(msg):
            self.check_btn.setEnabled(True)
            self.say("")
            self.win.error(_("Could not reach Sena's update server."), msg)

        def work(_report):
            r = self.win.core.check(model, lang)
            try:
                return r, fs.revisions_for_model(model, timeout=20)
            except Exception:                             # nur die Liste älterer Versionen fehlt
                return r, []
        run_task(self, work, done, failed)

    def open_file(self):
        path, _f = QFileDialog.getOpenFileName(self, _("Open firmware file"), os.path.expanduser("~"),
                                               _("Sena firmware (*.img);;All files (*)"))
        if path:
            self.win.load_firmware(path)

    def load_cached(self):
        path = self.cache.currentData()
        if path:
            self.win.load_firmware(path)

    def show_plan(self):
        try:
            p = self.win.core.plan()
        except appcore.AppError as exc:
            return self.win.error(str(exc))
        dlg = QDialog(self)
        dlg.setWindowTitle(_("Dry run"))
        dlg.resize(760, 520)
        v = QVBoxLayout(dlg)
        if p["supported"]:
            v.addWidget(QLabel(_("{n} steps · no device is opened.",
                                 n=len(p["steps"])), wordWrap=True))
            text = "\n".join(f"{i:2}. {s}" for i, s in enumerate(p["steps"], 1))
        else:
            v.addWidget(QLabel(_("This firmware cannot be installed yet:"), wordWrap=True))
            text = p.get("message", "")
        box = QPlainTextEdit(text, readOnly=True)
        v.addWidget(box)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(dlg.reject)
        v.addWidget(bb)
        dlg.exec()


# =============================================================================
# Seite: Ansagen
# =============================================================================
class PromptTable(QTableWidget):
    fileDropped = Signal(int, str)

    def __init__(self):
        super().__init__(0, 5)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(44)
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)

    def _row(self, e) -> int:
        return self.rowAt(e.position().toPoint().y())

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        row = self._row(e)
        if e.mimeData().hasUrls() and row >= 0:
            self.selectRow(row)
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        row = self._row(e)
        urls = e.mimeData().urls()
        if row >= 0 and urls and urls[0].isLocalFile():
            e.acceptProposedAction()
            self.fileDropped.emit(row, urls[0].toLocalFile())


class SpaceDialog(QDialog):
    """Auswahl: Welche Sprachen geben ihren Platz für längere eigene Ansagen ab?"""

    def __init__(self, session, parent=None):
        super().__init__(parent)
        self.session = session
        self.setWindowTitle(_("Space for longer sounds"))
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        base = _(PROMPT_LANG_NAMES.get(session.base_lang, session.base_lang))
        lay.addWidget(QLabel(_("Tick the languages you do not need. Their space is used for longer sounds; "
                               "if one of them is selected on the headset, it plays {base}.", base=base),
                             wordWrap=True))
        grid = QGridLayout()
        self.boxes: dict[str, QCheckBox] = {}
        own = session.own_sound_langs()
        for i, code in enumerate(L for L in session.languages() if L != session.base_lang):
            b = QCheckBox(f"{_(PROMPT_LANG_NAMES.get(code, code))} ({code})")
            b.setChecked(code in session.give_up)
            if code in own:
                b.setEnabled(False)
                b.setToolTip(_("This language has own sounds."))
            b.toggled.connect(self.update_free)
            self.boxes[code] = b
            grid.addWidget(b, i // 2, i % 2)
        lay.addLayout(grid)
        self.free = QLabel("", objectName="h2")
        lay.addWidget(self.free)
        lay.addWidget(QLabel(_("One sound can be up to 16 seconds long."), objectName="muted", wordWrap=True))
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = bb.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText(_("Apply"))
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText(_("Cancel"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.setMinimumWidth(460)
        self.update_free()

    def selected(self) -> list[str]:
        return [code for code, b in self.boxes.items() if b.isChecked()]

    def update_free(self, _on=False):
        langs = self.selected()
        self.ok.setEnabled(True)
        if not langs:
            self.free.setText(_("No extra space"))
            return
        try:
            self.free.setText(_("{s} seconds free", s=int(self.session.free_seconds(tuple(langs)))))
        except EditError as exc:
            self.free.setText(str(exc))
            self.ok.setEnabled(False)


class GroupDialog(QDialog):
    """Mehrere Ansagen durch einen Sound ersetzen: 1. Ansagen anhaken, 2. Sound wählen."""

    #: Ansagen, die das Headset direkt nacheinander spielt (Reihenfolge am 30K V2 geprüft)
    MESH = (79, 78)

    def __init__(self, page: "PromptsPage"):
        super().__init__(page)
        self.page = page
        self.session, self.lang = page.win.core.session, page.lang_code
        self.order: list[int] = []                        # in der Reihenfolge des Anhakens
        self.samples: list[int] = []
        self.source = ""
        self.setWindowTitle(_("Replace several prompts"))
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        self.pages = QStackedWidget()
        lay.addWidget(self.pages, 1)

        # Schritt 1
        one = QWidget()
        v = QVBoxLayout(one)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        v.addWidget(QLabel(_("Step 1 of 2: Which prompts?"), objectName="h2"))
        v.addWidget(QLabel(_("Tick all prompts that one sound should replace."), wordWrap=True))
        h = QHBoxLayout()
        self.search = QLineEdit(placeholderText=_("Search text or number"))
        self.search.setClearButtonEnabled(True)
        h.addWidget(self.search, 1)
        self.mesh = QPushButton(_("Select mesh button"))
        self.mesh.setToolTip(_("Ticks the two prompts the headset plays one after the other when you press "
                               "the mesh button."))
        h.addWidget(self.mesh)
        v.addLayout(h)
        self.list = QListWidget()
        self.list.setMinimumHeight(240)
        self.items: dict[int, QListWidgetItem] = {}
        for r in page.rows:
            it = QListWidgetItem(self.label(r["num"]))
            it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, r["num"])
            self.items[r["num"]] = it
            self.list.addItem(it)
        self.mesh.setVisible(all(n in self.items for n in self.MESH))
        v.addWidget(self.list, 1)
        self.count = QLabel("", objectName="muted", wordWrap=True)
        v.addWidget(self.count)
        self.pages.addWidget(one)

        # Schritt 2
        two = QWidget()
        v = QVBoxLayout(two)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        v.addWidget(QLabel(_("Step 2 of 2: Which sound?"), objectName="h2"))
        h = QHBoxLayout()
        self.pick = QPushButton(_("Choose sound …"))
        h.addWidget(self.pick)
        self.file = QLabel(_("No sound chosen yet"), objectName="muted", wordWrap=True)
        h.addWidget(self.file, 1)
        v.addLayout(h)
        self.once = QRadioButton(_("Play it once for all of them"), checked=True)
        v.addWidget(self.once)
        v.addWidget(QLabel(_("For prompts the headset plays directly one after the other. The sound comes at the "
                             "first one, the others become silent."), objectName="muted", wordWrap=True))
        h = QHBoxLayout()
        self.first_lbl = QLabel(_("Comes first:"))
        h.addWidget(self.first_lbl)
        self.first = QComboBox()
        h.addWidget(self.first, 1)
        v.addLayout(h)
        self.each = QRadioButton(_("Play it at each of them"))
        v.addWidget(self.each)
        v.addWidget(QLabel(_("For prompts that come at different times."), objectName="muted", wordWrap=True))
        self.room = QLabel("", wordWrap=True)
        v.addWidget(self.room)
        self.space = QPushButton(_("Space for longer sounds …"))
        h = QHBoxLayout()
        h.addWidget(self.space)
        h.addStretch(1)
        v.addLayout(h)
        v.addStretch(1)
        self.pages.addWidget(two)

        foot = QHBoxLayout()
        self.back = QPushButton(_("Back"))
        self.cancel = QPushButton(_("Cancel"))
        self.next = primary(_("Next"))
        foot.addWidget(self.back)
        foot.addStretch(1)
        foot.addWidget(self.cancel)
        foot.addWidget(self.next)
        lay.addLayout(foot)

        self.list.itemChanged.connect(self._ticked)
        self.search.textChanged.connect(self._filter)
        self.mesh.clicked.connect(self.select_mesh)
        self.pick.clicked.connect(self.choose)
        self.once.toggled.connect(self.update_state)
        self.first.currentIndexChanged.connect(self.update_state)
        self.space.clicked.connect(self.make_room)
        self.back.clicked.connect(lambda: self.show_step(0))
        self.cancel.clicked.connect(self.reject)
        self.next.clicked.connect(self._next)
        self.show_step(0)

    def label(self, n: int) -> str:
        said = prompt_texts.text(n, self.lang, i18n.language())
        return f"{n} · {said}" if said else _("Prompt {n}", n=n)

    # --- Schritt 1 -------------------------------------------------------------
    def _ticked(self, it):
        n = it.data(Qt.ItemDataRole.UserRole)
        if it.checkState() == Qt.CheckState.Checked:
            if n not in self.order:
                self.order.append(n)
        elif n in self.order:
            self.order.remove(n)
        self.update_state()

    def _filter(self, text):
        f = text.strip().casefold()
        for it in self.items.values():
            it.setHidden(f not in it.text().casefold())

    def select_mesh(self):
        self.search.clear()
        for n, it in self.items.items():
            if n not in self.MESH:
                it.setCheckState(Qt.CheckState.Unchecked)
        for n in self.MESH:
            self.items[n].setCheckState(Qt.CheckState.Checked)
        self.order = list(self.MESH)
        self.list.scrollToItem(self.items[self.MESH[1]], QAbstractItemView.ScrollHint.PositionAtCenter)
        self.update_state()

    # --- Schritt 2 -------------------------------------------------------------
    def show_step(self, i: int):
        if i == 1:
            keep = self.first.currentData() if self.first.currentData() in self.order[1:] else None
            self.first.blockSignals(True)
            self.first.clear()
            for n in self.order:
                self.first.addItem(self.label(n), n)
            if keep is not None and self._shown == sorted(self.order):
                self.first.setCurrentIndex(self.first.findData(keep))
            self.first.blockSignals(False)
            self._shown = sorted(self.order)
        self.pages.setCurrentIndex(i)
        self.update_state()

    _shown: Optional[list] = None

    def numbers(self) -> list[int]:
        """Die Ansagen, die erste zuerst."""
        n = self.first.currentData()
        return [n] + [x for x in self.order if x != n]

    def choose(self):
        path = self.page.ask_sound(_("Choose a sound"))
        if path:
            self.set_sound(path)

    def set_sound(self, path):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            samples = self.session.load_sound(path)
        except EditError as exc:
            QApplication.restoreOverrideCursor()
            return self.page.win.error(_("The sound could not be used."), str(exc))
        QApplication.restoreOverrideCursor()
        self.samples, self.source = samples, os.path.basename(path)
        self.file.setText(f"{self.source} · {num(len(samples) / vp.RATE)} s")
        self.update_state()

    def make_room(self):
        dlg = SpaceDialog(self.session, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.apply_space(dlg.selected())

    def apply_space(self, langs):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        err = None
        try:
            with self.page.win.core.lock:
                self.session.set_give_up(langs)
        except EditError as exc:
            err = str(exc)
        finally:
            QApplication.restoreOverrideCursor()
        self.page.refresh()
        self.update_state()
        if err:
            self.page.win.error(_("The space could not be changed."), err)

    def update_state(self, *_a):
        step = self.pages.currentIndex()
        self.back.setVisible(step == 1)
        self.next.setText(_("Next") if step == 0 else _("Replace"))
        if step == 0:
            n = len(self.order)
            self.count.setText(_("{n} ticked", n=n) if n > 1 else _("Tick at least two prompts."))
            self.next.setEnabled(n > 1)
            return
        once = self.once.isChecked()
        self.first.setEnabled(once)
        self.first_lbl.setEnabled(once)
        ok, text, short = bool(self.samples), "", False
        try:
            room = self.session.group_room(self.lang, self.numbers(), once=once,
                                           all_languages=self.page.all_langs.isChecked())
            long = len(self.samples) / vp.RATE
            short = ok and long > room + 0.01
            if short:
                text = _("Your sound is {a} s long, but there is only room for {b} s.", a=num(long), b=num(room))
                if self.page.trim.isChecked():
                    text += " " + _("The rest will be cut off.")
                else:
                    ok = False
        except EditError as exc:
            ok, text = False, str(exc)
        self.room.setText(text)
        self.space.setVisible(short)
        self.next.setEnabled(ok)

    def _next(self):
        if self.pages.currentIndex() == 0:
            self.show_step(1)
        else:
            self.accept()


class InstallDialog(QDialog):
    """Ansagen aufs Headset übertragen: Rückfrage, Fortschritt, Ergebnis."""

    def __init__(self, win: "MainWindow", runner: Callable = install.run):
        super().__init__(win)
        self.win, self.runner = win, runner
        self.running = self.succeeded = self.sending = False
        self._t_write = 0.0
        self.setWindowTitle(_("Install voice prompts"))
        self.setMinimumWidth(500)
        lay = QVBoxLayout(self)
        lay.setSpacing(12)
        s = win.core.session
        self.title = QLabel(_("Install these voice prompts on your 30K V2?"), objectName="h2", wordWrap=True)
        lay.addWidget(self.title)
        what = [_("{n} prompt(s) changed", n=len(s.replacements)) if s.replacements
                else _("Voice prompts from {file}", file=os.path.basename(s.source_path or "?"))]
        if s.give_up:
            what.append(_("{langs} give up their space", langs=", ".join(s.give_up)))
        self.text = QLabel("• " + "\n• ".join(what + [
            _("Takes about 3 minutes. Do not unplug or switch off the headset during this time."),
            _("Only the voice prompts are replaced. The main firmware stays as it is."),
            _("All prompts are replaced: sounds you installed earlier are only kept if they are in this file."),
            _("At your own risk: this is not an official Sena tool.")]), wordWrap=True)
        lay.addWidget(self.text)
        lost = install.would_lose(s, win.core.cache_dir)
        self.warn = QLabel("", wordWrap=True)
        self.warn.setStyleSheet("color: #d97706; font-weight: 600;")
        self.warn.setVisible(bool(lost))
        if lost:
            names = [f"{n} · {prompt_texts.text(n, L, i18n.language())} ({L})" for L, n in lost[:6]]
            self.warn.setText("⚠ " + _("These sounds from your last installation are not in this file and would "
                                       "be lost: {list}. To keep them, open “{file}” on the Firmware page and "
                                       "continue from there.", list=", ".join(names) + (" …" if len(lost) > 6 else ""),
                                       file=os.path.basename(install.last_installed_path(win.core.cache_dir))))
        lay.addWidget(self.warn)
        self.bar = QProgressBar()
        self.bar.hide()
        lay.addWidget(self.bar)
        self.step = QLabel("", objectName="muted", wordWrap=True)
        self.step.hide()
        lay.addWidget(self.step)
        row = QHBoxLayout()
        row.addStretch(1)
        self.close_btn = QPushButton(_("Cancel"))
        self.go_btn = primary(_("Install now"))
        self.close_btn.setDefault(True)
        self.go_btn.setAutoDefault(False)
        self.close_btn.clicked.connect(self.reject)
        self.go_btn.clicked.connect(self.start)
        row.addWidget(self.close_btn)
        row.addWidget(self.go_btn)
        lay.addLayout(row)

    def _fit(self):
        """Höhe an den Text anpassen (sonst wird er beim Wechsel der Anzeige abgeschnitten)."""
        lay = self.layout()
        lay.activate()
        w = max(self.width(), self.minimumWidth())
        self.resize(w, max(lay.totalHeightForWidth(w), lay.totalMinimumSize().height()))

    def start(self):
        if self.running:
            return
        self.running, self.sending = True, False
        self.go_btn.hide()
        self.close_btn.setEnabled(False)
        self.title.setText(_("Installing … do not unplug the headset"))
        self.warn.hide()
        self.bar.show()
        self.step.show()
        self.progress(("check", 0, 0))
        self._fit()
        core, info = self.win.core, self.win.dev_info

        def work(report):
            with core.lock:
                job = self.prepare(core, info)
            res = self.runner(job, report)
            try:
                install.remember(core.cache_dir, job)
            except OSError:
                pass                                      # nur die Merkhilfe fehlt, aufgespielt ist es
            return res
        run_task(self, work, self.finished_ok, self.finished_error, self.progress)

    @staticmethod
    def prepare(core, info):
        return install.prepare(core.session, info)

    def progress(self, p):
        stage, done, total = p
        if stage == "write":
            if not done:
                self._t_write = time.monotonic()
            self.bar.setRange(0, max(1, total))
            self.bar.setValue(done)
            text = _("Transferring the voice prompts …")
            if done:
                left = (time.monotonic() - self._t_write) / done * (total - done)
                text += " " + _("about {s} s left", s=int(left) + 1)
            self.step.setText(text)
            return
        self.sending = self.sending or stage == "prepare"
        self.bar.setRange(0, 0)                           # läuft ohne Prozentangabe
        self.step.setText({"check": _("Checking the headset …"),
                           "prepare": _("The headset is making room. This takes about 40 seconds; "
                                        "nothing seems to happen."),
                           "finish": _("Finishing …")}.get(stage, ""))
        self._fit()

    def _end(self, title: str, text: str):
        self.running = False
        self.title.setText(title)
        self.text.setText(text)
        self.step.hide()
        self.close_btn.setText(_("Close"))
        self.close_btn.setEnabled(True)
        self._fit()

    def finished_ok(self, _res):
        self.succeeded = True
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1)
        self.bar.setValue(1)
        self._end(_("Done"), _("The voice prompts are installed. Switch the headset off and on again "
                               "to hear them."))

    def finished_error(self, msg: str):
        self.bar.hide()
        if self.sending:
            text = _("The transfer was interrupted. Voice prompts may be missing until it is repeated. "
                     "The main firmware was not touched. Unplug the headset, plug it in again and "
                     "try again.")
        else:
            text = _("Nothing was written to the headset.")
        self._end(_("That did not work"), text + "\n\n" + msg)
        self.go_btn.setText(_("Try again"))
        self.go_btn.show()
        self._fit()

    def reject(self):                                     # auch Esc und Fenster-X
        if not self.running:
            super().reject()


class FirmwareDialog(InstallDialog):
    """Ganze Firmware übertragen (alle drei Module, neuer oder älter)."""

    def __init__(self, win: "MainWindow", runner: Callable = install.run_firmware):
        super().__init__(win, runner)
        s = win.core.session
        self.want = install.firmware_version(s)
        dev = next((d for d in (win.dev_info or {}).get("devices", []) if d.get("installed")), None)
        have = hid30k.version_key(dev["installed"]) if dev else None
        want = hid30k.version_key(self.want)
        v = hid30k.version_text(self.want)
        self.setWindowTitle(_("Install firmware"))
        self.title.setText(_("Install firmware {v} on your 30K V2?", v=v))
        what = []
        if have:
            what.append(_("Installed now: {v}", v=hid30k.version_text(dev["installed"]))
                        + (" – " + _("the same version") if have == want else
                           " – " + _("this goes back to an older version") if have > want else ""))
        what += [_("Takes about 6 minutes. The headset restarts by itself during this time."),
                 _("Do not unplug or switch off the headset, and keep the computer on. An interruption can "
                   "leave the headset unusable."),
                 _("Voice prompts: {n} of your changes are included. Sounds you installed earlier are only "
                   "kept if they are in this file.", n=len(s.replacements)),
                 _("At your own risk: this is not an official Sena tool.")]
        if have != want:
            what.insert(-1, _("After changing the version, check your settings in Sena's phone app."))
        self.text.setText("• " + "\n• ".join(what))
        if have != want:                             # andere Version: Originale unterscheiden sich ohnehin
            self.warn.hide()
        self.sure = QCheckBox(_("The headset is charged and the cable sits firmly."))
        self.layout().insertWidget(self.layout().indexOf(self.bar), self.sure)
        self.go_btn.setEnabled(False)
        self.sure.toggled.connect(self.go_btn.setEnabled)

    @staticmethod
    def prepare(core, info):
        return install.prepare_firmware(core.session, info, core.cache_dir)

    def start(self):
        if not self.sure.isChecked():
            return
        self.sure.hide()
        super().start()

    def progress(self, p):
        stage, done, total = p
        if stage == "write":
            self.bar.setRange(0, max(1, total))
            self.bar.setValue(done)
            self.step.setText(_("Transferring the firmware …"))
            return
        self.sending = self.sending or stage != "check"
        self.bar.setRange(0, 0)
        self.step.setText({"check": _("Checking the headset …"),
                           "chip_restart": _("The second chip restarts …"),
                           "finish": _("Finishing …"),
                           "restart": _("The headset restarts. This takes about a minute …")}.get(
                               stage, _("The headset is making room. This takes about 40 seconds; "
                                        "nothing seems to happen.")))
        self._fit()

    def finished_ok(self, res):
        super().finished_ok(res)
        got = tuple(res.get("version") or ())
        v = hid30k.version_text(got) if got else ""
        if got[:4] == self.want[:4]:
            self.text.setText(_("The headset now runs firmware {v}. Switch it off and on again once.", v=v))
        elif got:
            self.title.setText(_("Transferred, but not active"))
            self.text.setText(_("Everything was transferred, but the headset still reports firmware {v}. Switch "
                                "it off and on again, plug it in and look at the start page.", v=v))
        else:
            self.text.setText(_("Everything was transferred, but the headset did not report its version. Switch "
                                "it off and on again, plug it in and look at the start page."))
        self._fit()

    def finished_error(self, msg: str):
        super().finished_error(msg)
        if self.sending:
            self.text.setText(_("The transfer was interrupted. Leave the headset plugged in and try again. If it "
                                "no longer responds, repair it with Sena's own program under Windows.")
                              + "\n\n" + msg)
            self._fit()


class PromptsPage(QWidget):
    AUDIO_FILTER = "Audio (*.wav *.mp3 *.ogg *.oga *.opus *.flac *.m4a *.aac);;All files (*)"

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.rows: list[dict] = []
        self.lang_code: Optional[str] = None
        self.stack = QStackedWidget()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.stack)

        # Leerzustand
        empty = QWidget()
        ev = QVBoxLayout(empty)
        ev.addStretch(1)
        t = QLabel(_("No firmware loaded"), objectName="h2", alignment=Qt.AlignmentFlag.AlignCenter)
        ev.addWidget(t)
        ev.addWidget(QLabel(_("Download the latest firmware first or open an .img file."),
                            objectName="muted", alignment=Qt.AlignmentFlag.AlignCenter))
        b = primary(_("Go to firmware"))
        b.clicked.connect(lambda: win.goto(1))
        h = QHBoxLayout()
        h.addStretch(1)
        h.addWidget(b)
        h.addStretch(1)
        ev.addLayout(h)
        ev.addStretch(2)
        self.stack.addWidget(empty)

        # Inhalt
        main = QWidget()
        lay = QVBoxLayout(main)
        lay.setContentsMargins(28, 24, 28, 16)
        lay.setSpacing(12)
        lay.addWidget(QLabel(_("Voice prompts"), objectName="h1"))
        bar = QHBoxLayout()
        bar.addWidget(QLabel(_("Language:")))
        self.lang = QComboBox()
        self.lang.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        bar.addWidget(self.lang)
        self.search = QLineEdit(placeholderText=_("Search text or number"))
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(110)                 # gibt nach, wenn die Sprachauswahl breiter wird
        self.search.setMaximumWidth(200)
        bar.addWidget(self.search, 50)
        bar.addSpacing(12)
        self.space_btn = QPushButton(_("Space for longer sounds …"))
        self.space_btn.setToolTip(_("Languages you do not need can give up their space."))
        bar.addWidget(self.space_btn)
        self.space_lbl = QLabel("", objectName="muted", wordWrap=True)
        bar.addStretch(1)
        lay.addLayout(bar)
        bar = QHBoxLayout()
        self.trim = QCheckBox(_("Shorten sounds that are too long"), checked=True)
        self.trim.setToolTip(_("A sound longer than the original is faded out at the end."))
        self.all_langs = QCheckBox(_("In all languages"))
        bar.addWidget(self.trim)
        bar.addSpacing(8)
        bar.addWidget(self.all_langs)
        bar.addSpacing(24)
        bar.addWidget(QLabel(_("Volume:")))
        self.gain = QSlider(Qt.Orientation.Horizontal, minimum=-12, maximum=12, value=0)
        self.gain.setFixedWidth(110)
        self.gain_lbl = QLabel("0 dB")
        self.gain_lbl.setMinimumWidth(44)
        bar.addWidget(self.gain)
        bar.addWidget(self.gain_lbl)
        bar.addStretch(1)
        lay.addLayout(bar)
        hint = _("Tip: drag an audio file (WAV, MP3, OGG, FLAC …) onto a row. It is converted "
                 "to the headset's format and matched to the original volume.")
        if not vp.find_ffmpeg():
            hint += " " + _("Without ffmpeg only WAV files can be used.")
        bar = QHBoxLayout()
        bar.addWidget(QLabel(hint, objectName="muted", wordWrap=True), 1)
        self.group_btn = QPushButton(_("Replace several …"))
        self.group_btn.setToolTip(_("One sound for several prompts, e.g. for the mesh button."))
        bar.addWidget(self.group_btn)
        lay.addLayout(bar)

        self.table = PromptTable()
        self.table.setHorizontalHeaderLabels(["", _("Prompt"), _("Length"), _("New sound"), ""])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(0, 48)
        lay.addWidget(self.table, 1)

        self.changed = QLabel("", wordWrap=True)
        self.export_btn = QPushButton(_("Export as WAV …"))
        self.export_btn.setToolTip(_("Saves all prompts of this language as WAV files, e.g. to edit "
                                     "them in Audacity and import the folder again."))
        self.import_btn = QPushButton(_("Import folder …"))
        self.import_btn.setToolTip(_("Imports all changed sound files from a folder at once "
                                     "(laid out like the export: GM/5.wav, …)."))
        self.reset_btn = QPushButton(_("Reset all"))
        self.save_btn = primary(_("Save new firmware …"))
        self.install_btn = QPushButton(_("Install on headset …"))
        # Zwei Zeilen und feste Mindestbreiten: sonst schneidet Qt die Beschriftungen ab
        top, foot = QHBoxLayout(), QHBoxLayout()
        info = QVBoxLayout()                              # Texte brechen um und machen nichts breiter
        info.setSpacing(2)
        info.addWidget(self.changed)
        info.addWidget(self.space_lbl)
        top.addLayout(info, 1)
        top.addWidget(self.export_btn)
        top.addWidget(self.import_btn)
        foot.addStretch(1)
        for w in (self.reset_btn, self.save_btn, self.install_btn):
            foot.addWidget(w)
        for w in (self.export_btn, self.import_btn, self.reset_btn, self.save_btn, self.install_btn,
                  self.space_btn, self.group_btn):
            w.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        lay.addLayout(top)
        lay.addLayout(foot)
        self.stack.addWidget(main)

        self.lang.currentIndexChanged.connect(self._lang_changed)
        self.search.textChanged.connect(self.fill)
        self.gain.valueChanged.connect(lambda v: self.gain_lbl.setText(f"{v:+d} dB" if v else "0 dB"))
        self.table.fileDropped.connect(lambda row, path: self.replace(self.rows_shown[row]["num"], path))
        self.export_btn.clicked.connect(self.export)
        self.import_btn.clicked.connect(self.import_folder)
        self.reset_btn.clicked.connect(self.reset_all)
        self.save_btn.clicked.connect(self.save)
        self.space_btn.clicked.connect(self.choose_space)
        self.group_btn.clicked.connect(self.choose_group)
        self.install_btn.clicked.connect(self.install)
        win.player.changed.connect(lambda _k: self.fill())
        self.rows_shown: list[dict] = []

    # --- Daten -----------------------------------------------------------------
    def refresh(self):
        s = self.win.core.session
        self.stack.setCurrentIndex(1 if s else 0)
        if not s:
            return
        langs = s.languages()
        self.lang.blockSignals(True)
        self.lang.clear()
        for code in langs:
            label = f"{_(PROMPT_LANG_NAMES.get(code, code))} ({code})"
            if code in s.give_up:
                label += " → " + s.base_lang
            self.lang.addItem(label, code)
        want = self.lang_code if self.lang_code in langs else ("GM" if i18n.language() == "de" and "GM" in langs
                                                               else ("EN" if "EN" in langs else langs[0]))
        self.lang.setCurrentIndex(self.lang.findData(want))
        self.lang.blockSignals(False)
        self.lang_code = want
        self.reload()

    def _lang_changed(self):
        self.lang_code = self.lang.currentData()
        self.win.player.stop()
        self.reload()

    def reload(self):
        s = self.win.core.session
        if not s or not self.lang_code:
            return
        with self.win.core.lock:
            self.rows = s.rows(self.lang_code)
            n = len(s.replacements)
            places = sum(len(r.targets) for r in s.replacements.values())
            free = s.free_seconds() if s.give_up else 0.0
            short = any(r.trimmed for r in s.replacements.values())
        self.space_lbl.setText(_("{s} seconds free", s=int(free)) if s.give_up else
                               _("Sounds were shortened. “Space for longer sounds …” makes room for them.")
                               if short else "")
        self.group_btn.setEnabled(self.lang_code not in s.give_up)
        self.fill()
        if n:
            self.changed.setText(_("{n} prompt(s) changed", n=n)
                                 + (f" ({_('{p} places', p=places)})" if places > n else "")
                                 + " · " + _("the original file stays unchanged"))
        else:
            self.changed.setText(_("Nothing changed yet"))
        self.save_btn.setEnabled(bool(n or s.give_up))
        self.reset_btn.setEnabled(bool(n or s.give_up))
        can = install.available(s)
        self.install_btn.setText(("" if can else "🔒 ") + _("Install on headset …"))
        self.install_btn.setEnabled(can)
        self.install_btn.setToolTip("" if can else _("Not available for this firmware or in this version."))

    def fill(self):
        f = self.search.text().strip().casefold()
        ui = i18n.language()
        texts = {r["num"]: prompt_texts.text(r["num"], r["lang"], ui) for r in self.rows}
        self.rows_shown = [r for r in self.rows if not f or f in str(r["num"])
                           or f in texts[r["num"]].casefold()]
        t = self.table
        t.setRowCount(len(self.rows_shown))
        for i, r in enumerate(self.rows_shown):
            key = (r["lang"], r["num"], "orig")
            t.setCellWidget(i, 0, self._play_button(key, r["num"], "orig"))
            said = texts[r["num"]]
            t.setItem(i, 1, QTableWidgetItem(f"{r['num']} · {said}" if said else _("Prompt {n}", n=r["num"])))
            length = f"{num(r['seconds'])} s"
            item = QTableWidgetItem(length)
            if r["shared_with"]:
                item.setToolTip(_("Shares its sound with {x}", x=", ".join(r["shared_with"])))
            t.setItem(i, 2, item)
            rep = r["replacement"]
            if rep:
                w = QWidget()
                h = QHBoxLayout(w)
                h.setContentsMargins(4, 0, 4, 0)
                h.addWidget(self._play_button((r["lang"], r["num"], "new"), r["num"], "new"))
                txt = f"{rep['source']} · {num(rep['seconds'])} s"
                if rep["silent"]:
                    txt = _("silent · sound at {n}", n=rep["group"][0])
                if rep["trimmed"]:
                    txt += " · " + _("shortened")
                if len(rep["targets"]) > 1:
                    txt += " · " + _("{p} places", p=len(rep["targets"]))
                lbl = QLabel(txt)
                lbl.setToolTip(txt)
                h.addWidget(lbl, 1)
                undo = QToolButton(icon=icon("undo"), autoRaise=True)
                undo.setToolTip(_("Restore original") if not rep["group"] else
                                _("Restore originals ({list})", list=", ".join(map(str, rep["group"]))))
                undo.clicked.connect(lambda _c=False, n=r["num"]: self.undo(n))
                h.addWidget(undo)
                t.setCellWidget(i, 3, w)
            else:
                t.removeCellWidget(i, 3)
                t.setItem(i, 3, QTableWidgetItem(""))
            b = QPushButton(_("Replace …") if not rep else _("Other sound …"))
            b.clicked.connect(lambda _c=False, n=r["num"]: self.choose(n))
            b.setEnabled(r["lang"] not in self.win.core.session.give_up)
            t.setCellWidget(i, 4, b)

    def _play_button(self, key, number, which) -> QToolButton:
        b = QToolButton(autoRaise=True)
        on = self.win.player.key == key
        b.setIcon(icon("stop" if on else "play", ACCENT if on else None))
        b.setIconSize(QSize(18, 18))
        b.setToolTip(_("Stop") if on else (_("Play original") if which == "orig"
                                           else _("Play new sound (as the headset will play it)")))
        b.clicked.connect(lambda _c=False: self.play(key, number, which))
        return b

    # --- Aktionen ---------------------------------------------------------------
    def play(self, key, number, which):
        p = self.win.player
        if p.key == key:
            return p.stop()
        s = self.win.core.session
        try:
            samples = (s.new_samples(self.lang_code, number) if which == "new"
                       else s.original_samples(self.lang_code, number))
            p.play(key, appcore.wav_bytes(samples))
        except Exception as exc:
            self.win.error(_("Cannot play the sound."), str(exc))

    def ask_sound(self, title: str) -> str:
        path, _f = QFileDialog.getOpenFileName(self, title,
                                               self.win.settings.value("audio_dir", os.path.expanduser("~")),
                                               self.AUDIO_FILTER)
        if path:
            self.win.settings.setValue("audio_dir", os.path.dirname(path))
        return path

    def choose(self, number):
        path = self.ask_sound(_("Choose a sound for prompt {n}", n=number))
        if path:
            self.replace(number, path)

    def choose_group(self):
        dlg = GroupDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.replace_group(dlg)

    def replace_group(self, dlg: GroupDialog):
        core, lang, nums = self.win.core, self.lang_code, dlg.numbers()
        samples, opts = dlg.samples, dict(
            source_name=dlg.source, once=dlg.once.isChecked(), gain_db=float(self.gain.value()),
            trim=self.trim.isChecked(), all_languages=self.all_langs.isChecked())
        self.win.status(_("Converting {file} …", file=dlg.source))

        def work(report):
            with core.lock:
                return core.session.replace_group(lang, nums, samples, **opts)

        def done(reps):
            self.win.status(_("{n} prompts replaced by {file}", n=len(reps), file=reps[0].source_name))
            self.reload()
        run_task(self, work, done, lambda m: self.win.error(_("The sound could not be used."), m))

    def replace(self, number, path):
        core, lang = self.win.core, self.lang_code
        opts = dict(gain_db=float(self.gain.value()), trim=self.trim.isChecked(),
                    all_languages=self.all_langs.isChecked())
        self.win.status(_("Converting {file} …", file=os.path.basename(path)))

        def work(report):
            with core.lock:
                return core.session.prepare_file(lang, number, path, **opts)

        def done(rep):
            msg = _("Prompt {n}: {file} → {s} s", n=number, file=rep.source_name, s=num(rep.seconds))
            if rep.trimmed:
                msg += " (" + _("shortened") + ")"
            self.win.status(msg)
            self.reload()
        run_task(self, work, done, lambda m: self.win.error(_("The sound could not be used."), m))

    def undo(self, number):
        with self.win.core.lock:
            self.win.core.session.remove(self.lang_code, number)
        self.win.player.stop()
        self.reload()

    def reset_all(self):
        with self.win.core.lock:
            self.win.core.session.clear()
            self.win.core.session.set_give_up(())
        self.win.player.stop()
        self.refresh()

    def choose_space(self):
        dlg = SpaceDialog(self.win.core.session, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.set_space(dlg.selected())

    def set_space(self, langs):
        core = self.win.core
        self.space_btn.setEnabled(False)
        self.install_btn.setEnabled(False)
        self.space_lbl.setText(_("Adjusting the sounds …"))

        def work(report):                                 # gekürzte Sounds werden neu berechnet
            with core.lock:
                core.session.set_give_up(langs)

        def done(_res=None):
            self.space_btn.setEnabled(True)
            self.refresh()

        def failed(m):
            done()
            self.win.error(_("The space could not be changed."), m)
        run_task(self, work, done, failed)

    def install(self):
        if install.available(self.win.core.session):
            self.win.player.stop()
            self.win.run_install(InstallDialog(self.win))

    def export(self):
        d = QFileDialog.getExistingDirectory(self, _("Export voice prompts to …"), os.path.expanduser("~"))
        if not d:
            return
        s, lang = self.win.core.session, self.lang_code

        def work(report):
            out = os.path.join(d, f"{lang}")
            os.makedirs(out, exist_ok=True)
            for r in s.rows(lang):
                with open(os.path.join(out, f"{r['num']}.wav"), "wb") as fh:
                    fh.write(appcore.wav_bytes(s.original_samples(lang, r["num"])))
            return out
        run_task(self, work, lambda out: self.win.status(_("Exported to {d}", d=out)),
                 lambda m: self.win.error(_("Export failed."), m))

    def import_folder(self, folder: Optional[str] = None):
        if folder is None:
            start = self.win.settings.value("import_dir", "") or os.path.expanduser("~")
            folder = QFileDialog.getExistingDirectory(self, _("Import sound files from …"), start)
            if not folder:
                return
            self.win.settings.setValue("import_dir", folder)
        core, lang = self.win.core, self.lang_code
        opts = dict(lang=lang, gain_db=float(self.gain.value()), trim=self.trim.isChecked())
        self.import_btn.setEnabled(False)
        self.win.status(_("Importing …"))

        def work(report):
            with core.lock:
                return core.session.import_folder(folder, report=report, **opts)

        def progress(p):
            i, total, name = p
            self.win.status(_("Importing {i} of {n}: {file}", i=i + 1, n=total, file=name))

        def done(res):
            self.import_btn.setEnabled(True)
            msg = _("{r} replaced, {u} unchanged, {s} skipped",
                    r=len(res.replaced), u=res.unchanged, s=len(res.skipped))
            self.win.status(msg)
            self.reload()
            if res.skipped:
                lines = "\n".join(f"• {f}: {why}" for f, why in res.skipped[:15])
                if len(res.skipped) > 15:
                    lines += "\n…"
                QMessageBox.warning(self, _("Some files were skipped"), msg + "\n\n" + lines)

        def failed(m):
            self.import_btn.setEnabled(True)
            self.win.error(_("Import failed."), m)
        run_task(self, work, done, failed, progress)

    def save(self):
        s = self.win.core.session
        start = os.path.join(os.path.expanduser("~"), s.output_name())
        path, _f = QFileDialog.getSaveFileName(self, _("Save new firmware"), start,
                                               _("Sena firmware (*.img);;All files (*)"))
        if not path:
            return

        def work(report):
            with self.win.core.lock:
                out = s.build()
                rep = s.build_report(out)
            tmp = path + ".part"
            with open(tmp, "wb") as fh:
                fh.write(out)
            os.replace(tmp, path)
            return rep

        def done(rep):
            QMessageBox.information(
                self, _("Saved"),
                _("The new firmware was saved:\n{path}\n\n{b} bytes differ from the original; all "
                  "checksums were recalculated. Nothing was written to the headset.",
                  path=path, b=f"{rep['changed_bytes']:,}".replace(",", "." if i18n.language() == "de" else ",")))
        run_task(self, work, done, lambda m: self.win.error(_("Saving failed."), m))


# =============================================================================
# Seite: Info
# =============================================================================
def auto_update_check(settings: QSettings) -> bool:
    return str(settings.value("check_updates", "1")) != "0"


class AboutPage(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        inner = QWidget()
        outer.addWidget(page_scroll(inner))
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(16)
        lay.addWidget(QLabel(_("About"), objectName="h1"))
        f, c = card()
        head = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(app_icon().pixmap(64, 64))
        head.addWidget(icon)
        tl = QVBoxLayout()
        tl.addWidget(QLabel(f"{APP_NAME} {__version__}", objectName="h2"))
        tl.addWidget(QLabel(_("Free, open-source companion app for Sena 30K headsets."),
                            objectName="muted", wordWrap=True))
        head.addLayout(tl, 1)
        c.addLayout(head)
        disc = QLabel(_("This project is not affiliated with, endorsed or supported by Sena "
                        "Technologies. Sena and 30K are trademarks of their respective owners. "
                        "Firmware is downloaded from Sena's servers and is not part of this app. "
                        "Use at your own risk."), wordWrap=True, objectName="muted")
        c.addWidget(disc)
        if IS_BETA:
            beta = _("Beta version: tested with one Sena 30K V2 so far, not on every system. "
                     "Please report problems.")
            if REPO_URL:
                beta += f' <a href="{REPO_URL}/issues">' + _("Report a problem") + "</a>"
            self.beta_lbl = QLabel(beta, wordWrap=True, openExternalLinks=True)
            self.beta_lbl.setStyleSheet("color: #b45309;")
            c.addWidget(self.beta_lbl)
        if REPO_URL:
            c.addWidget(QLabel(f'<a href="{REPO_URL}">{REPO_URL}</a>', openExternalLinks=True))
        lic = _("License: GPL-3.0. Uses Qt and PySide6 (LGPL-3.0), Python (PSF) and other components "
                "under their own licenses.")
        if REPO_URL:
            lic += f' <a href="{REPO_URL}/blob/main/licenses/THIRD-PARTY-NOTICES.md">' + \
                _("Third-party licenses") + "</a>"
        self.license_lbl = QLabel(lic, wordWrap=True, objectName="muted", openExternalLinks=True)
        c.addWidget(self.license_lbl)
        lay.addWidget(f)

        f, c = card(_("Language"))
        row = QHBoxLayout()
        self.lang = QComboBox()
        self.lang.addItem(_("System default"), "")
        self.lang.addItem("English", "en")
        self.lang.addItem("Deutsch", "de")
        self.lang.setCurrentIndex(max(0, self.lang.findData(win.settings.value("language", ""))))
        row.addWidget(self.lang)
        self.restart = QPushButton(_("Restart now"))
        self.restart.hide()
        row.addWidget(self.restart)
        row.addStretch(1)
        c.addLayout(row)
        self.lang_note = QLabel(_("The new language is used after a restart."), objectName="muted")
        self.lang_note.hide()
        c.addWidget(self.lang_note)
        lay.addWidget(f)

        f, c = card(_("System"))
        player = Player.backend()
        ffmpeg = vp.find_ffmpeg()
        lines = [
            f"Python {sys.version.split()[0]} · Qt {qVersion()} · {sys.platform}",
            _("Audio playback: {x}", x=os.path.basename(player[0]) if player else
              ("winsound" if sys.platform == "win32" else _("not available"))),
            _("Audio conversion: {x}", x="ffmpeg" if ffmpeg else _("WAV only (ffmpeg not found)")),
            _("Firmware cache: {d}", d=display_path(win.core.cache_dir)),
        ]
        info = QLabel("<br>".join(lines), wordWrap=True, objectName="muted")
        info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        c.addWidget(info)
        row = QHBoxLayout()
        self.update_btn = QPushButton(_("Check for app updates"))
        self.update_btn.clicked.connect(lambda: win.updates.check(quiet=False))
        row.addWidget(self.update_btn)
        self.auto_update = QCheckBox(_("Also when the app starts"))
        self.auto_update.setToolTip(_("Asks GitHub for the newest version. Nothing is installed without your click."))
        self.auto_update.setChecked(auto_update_check(win.settings))
        self.auto_update.toggled.connect(lambda on: win.settings.setValue("check_updates", "1" if on else "0"))
        row.addWidget(self.auto_update)
        row.addStretch(1)
        c.addLayout(row)
        if IS_LINUX:
            row = QHBoxLayout()
            self.menu_btn = QPushButton(_("Add to application menu"))
            self.menu_btn.clicked.connect(self.add_to_menu)
            row.addWidget(self.menu_btn)
            row.addStretch(1)
            c.addLayout(row)
        lay.addWidget(f)
        lay.addStretch(1)

        self.lang.currentIndexChanged.connect(self._lang)
        self.restart.clicked.connect(win.restart)

    def add_to_menu(self):
        try:
            path = appcore.install_desktop_entry(appimage=os.environ.get("APPIMAGE"), dark=is_dark())
        except OSError as exc:
            return self.win.error(_("The menu entry could not be created."), str(exc))
        self.win.status(_("Added to the application menu: {p}", p=path))

    def _lang(self):
        self.win.settings.setValue("language", self.lang.currentData())
        self.restart.show()
        self.lang_note.show()

    def refresh(self):
        pass


# =============================================================================
# App-Updates
# =============================================================================
class UpdateBar(QFrame):
    """Leiste über den Seiten: neue Version melden, installieren, neu starten."""

    def __init__(self, win: "MainWindow"):
        super().__init__(objectName="card")
        self.win = win
        self.release: Optional[updater.Release] = None
        self.busy = self.ready = False
        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 6, 18, 6)
        self.text = QLabel(wordWrap=True, openExternalLinks=True)
        self.bar = QProgressBar(textVisible=False)
        self.bar.setFixedWidth(150)
        self.button = primary("")
        self.later = QPushButton(_("Later"))
        lay.addWidget(self.text, 1)
        for w in (self.bar, self.button, self.later):
            lay.addWidget(w)
        self.button.clicked.connect(self._clicked)
        self.later.clicked.connect(self.hide)
        self.bar.hide()
        self.hide()

    def check(self, quiet: bool = True):
        """quiet: beim Start – ohne Internet keine Meldung."""
        if self.busy or self.ready:
            return self.show()
        self.busy = True

        def done(rel):
            self.busy = False
            if rel is not None:
                self.offer(rel)
            elif not quiet:
                self.win.status(_("You have the newest version."))

        def failed(msg):
            self.busy = False
            if not quiet:
                self.win.error(_("The update check failed."), msg)
        run_task(self, lambda report: updater.check(__version__), done, failed)

    def offer(self, rel: updater.Release):
        self.release = rel
        self.text.setText(_("{app} {version} is available.", app=APP_NAME, version=rel.version)
                          + f' <a href="{updater.PAGE_URL}">' + _("What is new?") + "</a>")
        self.button.setText(_("Update now") if self._target() else _("Open download page"))
        self.show()

    def _target(self) -> Optional[str]:
        return updater.appimage_path() if self.release and self.release.url else None

    def _clicked(self):
        if self.ready:
            return self._restart()
        path = self._target()
        if path is None:
            QDesktopServices.openUrl(QUrl(updater.PAGE_URL))
            return
        rel = self.release
        self.busy = True
        self.button.hide()
        self.later.hide()
        self.bar.setRange(0, rel.size)
        self.bar.setValue(0)
        self.bar.show()
        self.text.setText(_("Downloading and checking {version} …", version=rel.version))

        def work(report):
            step = -1
            def progress(n, total):
                nonlocal step
                if n * 100 // rel.size != step:           # höchstens 100 Meldungen
                    step = n * 100 // rel.size
                    report(n)
            return updater.install(rel, path, progress)

        def finish():
            self.busy = False
            self.bar.hide()
            self.button.show()
            self.later.show()

        def done(_path):
            finish()
            self.ready = True
            self.text.setText(_("{app} {version} is installed and starts the next time you open the app.",
                                app=APP_NAME, version=rel.version))
            self.button.setText(_("Restart now"))

        def failed(msg):
            finish()
            self.offer(rel)
            self.win.error(_("The update failed. Your current version is unchanged."), msg)
        run_task(self, work, done, failed, self.bar.setValue)

    def _restart(self):
        s = self.win.core.session
        if s is not None and s.replacements and QMessageBox.question(
                self, APP_NAME, _("Replaced sounds that you have not saved will be lost. Restart anyway?")
                ) != QMessageBox.StandardButton.Yes:
            return
        self.win.restart()


# =============================================================================
# Hauptfenster
# =============================================================================
class MainWindow(QMainWindow):
    def __init__(self, core: appcore.App, settings: QSettings):
        super().__init__()
        self.core = core
        self.settings = settings
        self.dev_info: Optional[dict] = None
        self._last_scan = None
        self.installing: Optional[InstallDialog] = None
        self.player = Player(self)
        self.setWindowTitle(f"{APP_NAME} (Beta)" if IS_BETA else APP_NAME)
        self.setWindowIcon(app_icon())
        self.resize(1080, 760)
        geo = settings.value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)

        central = QWidget()
        h = QHBoxLayout(central)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.nav = QListWidget(objectName="nav")
        self.nav.setFixedWidth(210)
        self.nav.setIconSize(QSize(20, 20))
        self.pages = QStackedWidget()
        self.start = StartPage(self)
        self.firmware = FirmwarePage(self)
        self.prompts = PromptsPage(self)
        self.about = AboutPage(self)
        for title, ic, page in ((_("Start"), "start", self.start),
                                (_("Firmware"), "firmware", self.firmware),
                                (_("Voice prompts"), "prompts", self.prompts),
                                (_("About"), "about", self.about)):
            self.nav.addItem(QListWidgetItem(icon(ic), title))
            self.pages.addWidget(page)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(0)
        sep = QFrame(objectName="sep")
        sep.setFixedWidth(1)
        h.addWidget(self.nav)
        h.addWidget(sep)
        right = QVBoxLayout()
        right.setSpacing(0)
        self.updates = UpdateBar(self)
        self.updates.setStyleSheet("QFrame#card { margin: 10px 28px 0 28px; }")
        right.addWidget(self.updates)
        right.addWidget(self.pages, 1)
        h.addLayout(right, 1)
        self.setCentralWidget(central)
        self.statusBar().setSizeGripEnabled(False)

        self.refresh_all()
        self.refresh_devices()
        self.hotplug = QTimer(self, interval=2000)
        self.hotplug.timeout.connect(self._hotplug)
        if IS_LINUX or sys.platform == "win32":
            self.hotplug.start()

    # --- Allgemein -------------------------------------------------------------
    def goto(self, index: int):
        self.nav.setCurrentRow(index)

    def status(self, msg: str):
        self.statusBar().showMessage(msg, 8000)

    def error(self, msg: str, details: str = ""):
        box = QMessageBox(QMessageBox.Icon.Warning, APP_NAME, msg, parent=self)
        if details:
            box.setInformativeText(details)
        box.exec()

    def refresh_all(self):
        for p in (self.start, self.firmware, self.prompts, self.about):
            p.refresh()

    def run_install(self, dlg: InstallDialog):
        """Zeigt den Dialog; solange er offen ist, fragt niemand sonst das Headset ab."""
        self.installing = dlg
        try:
            dlg.exec()
        finally:
            self.installing = None

    def closeEvent(self, e):
        if self.installing is not None and self.installing.running:
            e.ignore()                                    # nicht mitten in der Übertragung beenden
            return
        self.settings.setValue("geometry", self.saveGeometry())
        self.player.cleanup()
        super().closeEvent(e)

    def restart(self):
        appimage = os.environ.get("APPIMAGE")
        if appimage:
            QProcess.startDetached(appimage, [])
        elif getattr(sys, "frozen", False):            # PyInstaller-Programm (Windows)
            QProcess.startDetached(sys.executable, [])
        else:
            QProcess.startDetached(sys.executable, ["-m", "dmsena", "gui"])
        self.close()

    # --- Modell, Firmware ---------------------------------------------------------
    def set_model(self, key: str):
        with self.core.lock:
            self.core.model = key
            self.firmware.version.clear()
            self.firmware.version.addItem(_("newest"), None)
            pid = appcore.MODELS[key][1]
            if self.core.session is None or self.core.session.model_pid != pid:
                self.core.session = None
                self.core.autoload()
        self.refresh_all()

    def load_firmware(self, path: str):
        def done(info):
            self.status(_("Loaded: {file}", file=info["file"]))
            self.refresh_all()
        run_task(self, lambda report: self.core.load(path), done,
                 lambda m: self.error(_("This file cannot be used."), m))

    def download_latest(self):
        model, lang = self.core.model, self.firmware.server_language()
        fp = self.firmware
        chosen = fp.version.currentData()
        if chosen is not None and (chosen.model != model or fp.version.currentIndex() == 0):
            chosen = None                                 # „neueste“ immer frisch beim Server erfragen
        self.goto(1)
        fp.dl_btn.setEnabled(False)
        fp.prog.setValue(0)
        fp.prog.show()
        fp.say(_("Asking Sena's server …"))

        def work(report):
            e = chosen or fs.latest_for_model(model, language=lang, timeout=20)
            report(("file", e.filename, e.version))
            last = [-1]

            def prog(done, total):
                pct = int(100 * done / total) if total else 0
                if pct != last[0]:
                    last[0] = pct
                    report(("pct", pct))
            r = fs.fetch_firmware(e, self.core.cache_dir, progress=prog)
            if r.get("checksum"):
                install.remember_official(self.core.cache_dir, r["path"])
            self.core.load(r["path"])
            return r

        def progress(ev):
            if ev[0] == "file":
                fp.say(_("Downloading {file} (version {v}) …", file=ev[1], v=ev[2]))
            else:
                fp.prog.setValue(ev[1])

        def done(r):
            fp.dl_btn.setEnabled(True)
            fp.prog.setValue(100)
            QTimer.singleShot(1500, fp.prog.hide)
            fp.say(_("Ready: {file} – size and MD5 checksum verified.", file=os.path.basename(r["path"])))
            self.refresh_all()

        def failed(m):
            fp.dl_btn.setEnabled(True)
            fp.prog.hide()
            fp.say("")
            self.error(_("The download failed."), m)
        run_task(self, work, done, failed, progress)

    # --- Gerät, Zugriff --------------------------------------------------------
    def refresh_devices(self):
        def done(info):
            self.dev_info = info
            models = {d["model"] for d in info.get("devices", []) if d.get("model")}
            if len(models) == 1:
                m = models.pop()
                if m != self.core.model:
                    self.set_model(m)
            self.start.refresh()
        def work(_report):
            info = self.core.devices()
            for d in info.get("devices", []):
                d["installed"] = appcore.read_installed_version(d)
            return info
        run_task(self, work, done,
                 lambda m: self.start.refresh())

    def _hotplug(self):
        if self.installing is not None:
            return
        scan = appcore.quick_scan()
        if scan != self._last_scan:
            self._last_scan = scan
            self.refresh_devices()

    def setup_access(self):
        if not shutil.which("pkexec"):
            cmd = self.dev_info.get("udev", {}).get("command", "") if self.dev_info else ""
            return self.error(_("pkexec is not available. Run this command in a terminal:"), cmd)
        try:
            cmd, tmpdir = appcore.pkexec_udev_command()
        except OSError as exc:
            return self.error(_("Could not prepare the access rule."), str(exc))
        proc = QProcess(self)

        def finished(code, _status):
            shutil.rmtree(tmpdir, ignore_errors=True)
            if code == 0:
                self.status(_("Access rule installed. Unplug the headset and plug it in again."))
            elif code in (126, 127):
                self.status(_("Cancelled."))
            else:
                self.error(_("The access rule could not be installed."),
                           bytes(proc.readAllStandardError()).decode(errors="replace"))
            self.refresh_devices()
        proc.finished.connect(finished)
        proc.start(cmd[0], cmd[1:])


# =============================================================================
# Darstellung
# =============================================================================
def system_prefers_dark(app: QApplication) -> bool:
    if IS_LINUX and shutil.which("gdbus"):
        try:
            out = subprocess.run(
                ["gdbus", "call", "--session", "--dest", "org.freedesktop.portal.Desktop",
                 "--object-path", "/org/freedesktop/portal/desktop", "--method",
                 "org.freedesktop.portal.Settings.Read", "org.freedesktop.appearance", "color-scheme"],
                capture_output=True, text=True, timeout=2).stdout
            if "uint32 1" in out:
                return True
            if "uint32 2" in out:
                return False
        except Exception:
            pass
    try:
        return app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:
        return False


def apply_theme(app: QApplication, dark: Optional[bool] = None) -> None:
    app.setStyle("Fusion")
    if dark is None and os.environ.get("DMSENA_THEME") in ("light", "dark"):   # Hell/Dunkel erzwingen
        dark = os.environ["DMSENA_THEME"] == "dark"
    dark = system_prefers_dark(app) if dark is None else dark
    pal = QPalette()
    if dark:
        c = {QPalette.ColorRole.Window: "#1b1e23", QPalette.ColorRole.WindowText: "#e6e9ed",
             QPalette.ColorRole.Base: "#22262c", QPalette.ColorRole.AlternateBase: "#262b32",
             QPalette.ColorRole.Text: "#e6e9ed", QPalette.ColorRole.Button: "#2a2f36",
             QPalette.ColorRole.ButtonText: "#e6e9ed", QPalette.ColorRole.ToolTipBase: "#2a2f36",
             QPalette.ColorRole.ToolTipText: "#e6e9ed", QPalette.ColorRole.Highlight: "#2bb3a6",
             QPalette.ColorRole.HighlightedText: "#0b1513", QPalette.ColorRole.Link: "#4fc7bb",
             QPalette.ColorRole.PlaceholderText: "#8b96a3", QPalette.ColorRole.Mid: "#3a414b"}
        muted, border, card_bg, nav_sel = "#9aa5b1", "#343b45", "#22262c", "#163a37"
    else:
        c = {QPalette.ColorRole.Window: "#f4f5f7", QPalette.ColorRole.WindowText: "#1c2128",
             QPalette.ColorRole.Base: "#ffffff", QPalette.ColorRole.AlternateBase: "#f6f8fa",
             QPalette.ColorRole.Text: "#1c2128", QPalette.ColorRole.Button: "#ffffff",
             QPalette.ColorRole.ButtonText: "#1c2128", QPalette.ColorRole.Highlight: ACCENT,
             QPalette.ColorRole.HighlightedText: "#ffffff", QPalette.ColorRole.Link: ACCENT,
             QPalette.ColorRole.PlaceholderText: "#6b7480", QPalette.ColorRole.Mid: "#d5dae0"}
        muted, border, card_bg, nav_sel = "#5f6b7a", "#dfe3e8", "#ffffff", "#e2f3f1"
    for role, col in c.items():
        pal.setColor(role, QColor(col))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(muted))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(muted))
    app.setPalette(pal)
    app.setStyleSheet(f"""
        QLabel#h1 {{ font-size: 19pt; font-weight: 650; }}
        QLabel#h2 {{ font-size: 12.5pt; font-weight: 650; }}
        QLabel#h3 {{ font-weight: 650; }}
        QLabel#muted {{ color: {muted}; }}
        QFrame#card {{ background: {card_bg}; border: 1px solid {border}; border-radius: 10px; }}
        QFrame#card QLabel {{ background: transparent; }}
        QFrame#sep {{ background: {border}; }}
        QListWidget#nav {{ border: none; outline: 0; background: palette(window); padding-top: 14px; font-size: 10.5pt; }}
        QListWidget#nav::item {{ padding: 9px 10px; margin: 2px 10px; border-radius: 8px; }}
        QListWidget#nav::item:selected {{ background: {nav_sel}; color: palette(window-text); }}
        QPushButton {{ padding: 6px 14px; border-radius: 6px; border: 1px solid {border}; background: palette(button); }}
        QPushButton:hover {{ border-color: {ACCENT}; }}
        QPushButton#primary {{ background: {ACCENT}; color: white; border: 1px solid {ACCENT}; font-weight: 600; }}
        QPushButton#primary:hover {{ background: #0d5f59; }}
        QPushButton#primary:disabled {{ background: {border}; border-color: {border}; color: {muted}; }}
        QTableWidget {{ border: 1px solid {border}; border-radius: 8px; background: {card_bg}; }}
        QProgressBar {{ border: 1px solid {border}; border-radius: 5px; height: 10px; text-align: center; }}
        QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
    """)


def main(argv: Optional[list[str]] = None, *, lang: Optional[str] = None, selftest: bool = False) -> int:
    QApplication.setApplicationName(APP_NAME)
    QApplication.setOrganizationName("device-manager-for-sena")
    QApplication.setApplicationVersion(__version__)
    QApplication.setDesktopFileName(APP_ID)
    app = QApplication.instance() or QApplication([sys.argv[0], *(argv or [])])
    settings = QSettings()
    if not selftest:
        migrate.cache(fs.DEFAULT_CACHE)
        for old in migrate.OLD:
            migrate.settings(settings, QSettings(*old))
    chosen = lang or settings.value("language", "") or None
    if chosen is None and i18n.env_language() is None and sys.platform != "win32":
        # z. B. macOS: aus dem Finder gestartete Apps haben kein LANG → Systemsprache von Qt
        ui = QLocale.system().uiLanguages()
        chosen = "de" if ui and ui[0].lower().startswith("de") else "en"
    i18n.set_language(chosen)
    if i18n.language() == "de":
        tr = QTranslator(app)
        if tr.load(QLocale(QLocale.Language.German), "qtbase", "_",
                   QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(tr)
    apply_theme(app)
    app.setWindowIcon(app_icon())
    if IS_LINUX and not selftest:
        appcore.sync_desktop_icon(is_dark())       # Taskleiste und Startmenü nehmen das Symbol von dort
    win = MainWindow(appcore.App(), settings)
    win.show()
    if not selftest and auto_update_check(settings):
        QTimer.singleShot(1500, win.updates.check)
    if selftest:                                  # für Paket-Tests: Fenster bauen, kurz laufen, beenden
        shots = os.environ.get("DMSENA_SELFTEST_SHOTS")  # Ordner: Bild jeder Seite speichern

        def grab_pages():
            if shots:
                os.makedirs(shots, exist_ok=True)
                for i, name in enumerate(("start", "firmware", "prompts", "about")):
                    win.goto(i)
                    app.processEvents()
                    win.grab().save(os.path.join(shots, f"{name}-{i18n.language()}.png"))
                win.goto(0)
            app.quit()
        QTimer.singleShot(1500, grab_pages)
        code = app.exec()
        ok = win.nav.count() == 4 and not app_icon().isNull()
        line = (f"selftest {'ok' if ok else 'FAILED'}: platform={app.platformName()} qt={qVersion()} "
                f"lang={i18n.language()} firmware={'yes' if win.core.session else 'no'} "
                f"svg-icon={'yes' if not app_icon().pixmap(32, 32).isNull() else 'no'} "
                f"os={sys.platform}")
        if sys.stdout is not None:                     # Fensterprogramm ohne Konsole: kein stdout
            print(line, flush=True)
        if os.environ.get("DMSENA_SELFTEST_OUT"):
            with open(os.environ["DMSENA_SELFTEST_OUT"], "w", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return code if ok else 1
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
