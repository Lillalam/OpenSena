"""Übersetzung: englische Quelltexte im Code, deutscher Katalog in locale_de.py.

`_("Text {n}", n=3)` liefert den Text in der aktiven Sprache. Die Sprache folgt
der Systemsprache (LANGUAGE, LC_ALL, LC_MESSAGES, LANG) oder `set_language()`.
"""
from __future__ import annotations

import os
import sys

SUPPORTED = ("en", "de")
_lang: str | None = None


def env_language() -> str | None:
    """Sprache aus LANGUAGE/LC_ALL/LC_MESSAGES/LANG oder None, wenn nichts gesetzt ist."""
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        val = os.environ.get(var, "")
        if not val or val in ("C", "POSIX"):
            continue
        first = val.split(":")[0].lower()
        return "de" if first.startswith("de") else "en"
    return None


def detect() -> str:
    env = env_language()
    if env:
        return env
    if sys.platform == "win32":                      # Windows setzt kein LANG
        try:
            import ctypes
            langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            return "de" if langid & 0x3FF == 0x07 else "en"     # LANG_GERMAN
        except (AttributeError, OSError):
            pass
    return "en"


def set_language(code: str | None) -> str:
    global _lang
    _lang = code if code in SUPPORTED else detect()
    return _lang


def language() -> str:
    return _lang or set_language(None)


def _(text: str, **kw) -> str:
    if language() == "de":
        from .locale_de import DE
        text = DE.get(text, text)
    return text.format(**kw) if kw else text


def num(x: float, digits: int = 2) -> str:
    """Zahl mit dem Dezimalzeichen der Sprache."""
    s = f"{x:.{digits}f}"
    return s.replace(".", ",") if language() == "de" else s
