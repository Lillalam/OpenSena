#!/usr/bin/env python3
"""Erzeugt docs/screenshots/*.png (EN + DE) mit einem simulierten Sena 30K V2.

Aufruf: python tools/screenshots.py FIRMWARE.img   (z. B. 30K-v4.5.2-build0.img von Sena)
Eigene Dateien, Einstellungen und ein angeschlossenes Headset bleiben außen vor.
"""
import os
import shutil
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from PySide6.QtCore import QEventLoop, QSettings, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from dmsena import appcore, i18n, qtapp  # noqa: E402

INSTALLED = (4, 5, 2, 2, 0)                                # = 4.5.2
DEVICE = {"pid": 0x3211, "model": "30KV2", "name": "30K V2", "usb_id": "092b:3211", "hidraw": [],
          "access": True, "update_mode": False, "installed": INSTALLED,
          "companion": {"hidraw": [], "access": True}}
INFO = {"devices": [DEVICE], "udev": {"installed": ["x"]}}


def spin(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def main() -> int:
    out = os.path.join(ROOT, "docs", "screenshots")
    app = QApplication([])
    appcore.read_installed_version = lambda d: INSTALLED
    qtapp.display_path = lambda p: "~/.cache/device-manager-for-sena"
    for lang in ("en", "de"):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(sys.argv[1], tmp)
            i18n.set_language(lang)
            qtapp.apply_theme(app, dark=True)
            core = appcore.App(tmp)
            core.devices = lambda: INFO
            win = qtapp.MainWindow(core, QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat))
            win.hotplug.stop()
            win.dev_info = INFO
            win.resize(1080, 760)
            win.show()
            win.refresh_all()
            for i, name in enumerate(("start", "firmware", "prompts", "about")):
                win.goto(i)
                if name == "firmware":
                    win.firmware.check()                   # fragt Senas Server nach den Versionen
                    spin(6000)
                spin(300)
                win.statusBar().clearMessage()
                win.grab().save(os.path.join(out, f"{name}-{lang}.png"))
            win.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
