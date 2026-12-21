#!/usr/bin/env python3
"""Durchlauf der Qt-App ohne Bildschirm gegen den echten Sena-Server.

Prüft: Update-Suche, Herunterladen (oder Cache mit MD5-Prüfung), Ansage durch eine
MP3/WAV ersetzen, neue Firmware speichern, Ergebnis unabhängig nachprüfen.
Schreibt nie auf ein Gerät. Aufruf (z. B. mit dem Python aus dem AppImage):

    QT_QPA_PLATFORM=offscreen python3 tools/e2e_check.py [--model 30KV2] [--cache DIR]
"""
from __future__ import annotations

import argparse
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QSettings, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from sdm_linux import appcore, i18n, qtapp, vp  # noqa: E402
from sdm_linux.promptedit import PromptSession  # noqa: E402


def spin(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait(owner, timeout: float = 600) -> None:
    end = time.monotonic() + timeout
    while owner.__dict__.get("_tasks") and time.monotonic() < end:
        spin(50)
    if owner.__dict__.get("_tasks"):
        raise SystemExit("Zeitüberschreitung")


def step(msg: str) -> None:
    print(f"--> {msg}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="30KV2")
    ap.add_argument("--cache", default=appcore.CACHE)
    args = ap.parse_args()
    i18n.set_language("en")
    app = QApplication.instance() or QApplication([])
    tmp = tempfile.mkdtemp(prefix="sdm-e2e-")
    errors: list = []
    try:
        win = qtapp.MainWindow(appcore.App(cache_dir=args.cache, autoload=False),
                               QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat))
        win.error = lambda m, d="": errors.append((m, d))
        win.hotplug.stop()
        wait(win)
        win.set_model(args.model)
        win.core.session = None

        step("Update-Suche beim Sena-Server")
        win.firmware.check()
        wait(win.firmware)
        assert not errors, errors
        print("   ", win.firmware.check_out.text())

        step("Herunterladen / Cache mit MD5-Prüfung")
        win.download_latest()
        wait(win)
        assert not errors, errors
        info = win.core.session.info()
        print("   ", win.firmware.check_out.text())
        assert all(m["md5_ok"] for m in info["modules"]), info["modules"]

        step("Ansage durch eine Audiodatei ersetzen")
        src = os.path.join(tmp, "ton.wav")
        with wave.open(src, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(44100)
            w.writeframes(b"".join(struct.pack("<hh", v, v) for v in
                                   (int(6000 * math.sin(2 * math.pi * 660 * i / 44100))
                                    for i in range(int(0.4 * 44100)))))
        if shutil.which("ffmpeg"):
            mp3 = os.path.join(tmp, "ton.mp3")
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", src, mp3], check=True)
            src = mp3
        p = win.prompts
        lang = "GM" if "GM" in info["languages"] else info["languages"][0]
        p.lang.setCurrentIndex(p.lang.findData(lang))
        num = p.rows[0]["num"]
        p.replace(num, src)
        wait(p)
        assert not errors, errors
        rep = next(iter(win.core.session.replacements.values()))
        print(f"    {lang}/{num} ← {rep.source_name}: {rep.seconds:.2f} s, {len(rep.targets)} Stelle(n)")

        step("Neue Firmware speichern")
        out = os.path.join(tmp, "neu.img")
        orig = win.core.session.blob
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (out, ""))
        QMessageBox.information = staticmethod(lambda *a, **k: None)
        p.save()
        wait(p)
        assert not errors, errors

        step("Ergebnis unabhängig prüfen")
        s2 = PromptSession.open(out)
        s1 = PromptSession(orig)
        new = s2.original_samples(lang, num)
        assert abs(len(new) / vp.RATE - rep.seconds) < 0.01
        changed = [n for n in s1.img.prompt_ids(lang) if n != num
                   and s1.original_samples(lang, n) != s2.original_samples(lang, n)]
        assert not changed, f"andere Ansagen verändert: {changed}"
        for a, b in zip(s1.container.sections, s2.container.sections):
            if a.name != "vp.bin":
                assert a.data == b.data, a.name
        print(f"    {os.path.getsize(out):,} B, nur {lang}/{num} verändert, übrige Module identisch, "
              "Prüfsummen neu berechnet")
        print("E2E OK")
        win.close()
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
