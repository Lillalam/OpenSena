"""Übernahme von „SDM Linux“ (so hieß die App bis 0.1.0-beta.3).

Beim ersten Start unter dem neuen Namen ziehen Firmware-Ablage (mit den eigenen Sounds) und
Einstellungen um. Am alten Platz bleibt, wo möglich, ein Verweis, damit eine noch vorhandene
alte Version weiter dieselben Dateien findet. Schlägt etwas fehl, bleibt alles, wie es war.
"""
from __future__ import annotations

import os

OLD_NAME = "sdm-linux"
OLD_APP_NAME = "SDM Linux"
OLD_UDEV_RULE = "60-sdm-linux.rules"


def _old_dir(new: str) -> str:
    """…/opensena → …/sdm-linux (Windows: …/opensena/cache → …/sdm-linux/cache)."""
    head, tail = os.path.split(new)
    if tail == "cache":
        return os.path.join(os.path.dirname(head), OLD_NAME, tail)
    return os.path.join(head, OLD_NAME)


def cache(new: str) -> bool:
    """Alte Ablage umbenennen, wenn es die neue noch nicht gibt."""
    old = _old_dir(new)
    if os.path.lexists(new) or os.path.islink(old) or not os.path.isdir(old):
        return False
    try:
        os.makedirs(os.path.dirname(new), exist_ok=True)
        os.rename(old, new)
    except OSError:
        return False
    try:
        os.symlink(new, old, target_is_directory=True)
    except (OSError, NotImplementedError):                # z. B. Windows ohne Rechte dafür
        pass
    return True


def settings(new, old) -> bool:
    """Einstellungen (QSettings) kopieren, wenn die neuen noch leer sind."""
    if new.allKeys() or not old.allKeys():
        return False
    for key in old.allKeys():
        new.setValue(key, old.value(key))
    new.sync()
    return True


def desktop_entry(home: str) -> None:
    """Alten Menüeintrag samt Symbol entfernen, nachdem der neue angelegt ist (~/.local/share)."""
    entry = os.path.join(home, "applications", OLD_NAME + ".desktop")
    try:
        with open(entry, encoding="utf-8") as fh:
            if f"\nName={OLD_APP_NAME}\n" not in fh.read():
                return                                    # nicht von dieser App
        os.unlink(entry)
        os.unlink(os.path.join(home, "icons", "hicolor", "scalable", "apps", OLD_NAME + ".svg"))
    except OSError:
        pass
