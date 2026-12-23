"""Übernahme von den früheren Namen: „SDM Linux“ (bis 0.1.0-beta.3) und kurz „OpenSena“.

Beim ersten Start unter dem neuen Namen ziehen Firmware-Ablage (mit den eigenen Sounds) und
Einstellungen um. Am alten Platz bleibt, wo möglich, ein Verweis, damit eine noch vorhandene
alte Version weiter dieselben Dateien findet. Schlägt etwas fehl, bleibt alles, wie es war.
"""
from __future__ import annotations

import os

#: (Kennung, angezeigter Name), neueste zuerst
OLD = (("opensena", "OpenSena"), ("sdm-linux", "SDM Linux"))
OLD_UDEV_RULES = tuple(f"60-{name}.rules" for name, _app in OLD)


def _old_dir(new: str, name: str) -> str:
    """…/<neu> → …/<alt> (Windows: …/<neu>/cache → …/<alt>/cache)."""
    head, tail = os.path.split(new)
    if tail == "cache":
        return os.path.join(os.path.dirname(head), name, tail)
    return os.path.join(head, name)


def cache(new: str) -> bool:
    """Alte Ablage umbenennen, wenn es die neue noch nicht gibt."""
    if os.path.lexists(new):
        return False
    old = next((p for p in (_old_dir(new, name) for name, _app in OLD)
                if os.path.isdir(p) and not os.path.islink(p)), None)
    if old is None:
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
    """Alte Menüeinträge samt Symbolen entfernen, nachdem der neue angelegt ist (~/.local/share)."""
    icons = os.path.join(home, "icons", "hicolor", "scalable", "apps")
    for name, app in OLD:
        entry = os.path.join(home, "applications", name + ".desktop")
        try:
            with open(entry, encoding="utf-8") as fh:
                if f"\nName={app}\n" not in fh.read():
                    continue                              # nicht von dieser App
            os.unlink(entry)
        except OSError:
            continue
        for icon in (name + ".svg", name + "-dark.svg"):
            try:
                os.unlink(os.path.join(icons, icon))
            except OSError:
                pass
