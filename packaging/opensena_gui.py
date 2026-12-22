"""Startdatei des Windows- und Mac-Programms (PyInstaller): öffnet das Qt-Fenster.

Optionen: --lang en|de, --selftest (Fenster bauen, kurz laufen, beenden;
Ergebnis zusätzlich in die Datei aus OPENSENA_SELFTEST_OUT, da ohne Konsole).
"""
import sys

from opensena.qtapp import main

if __name__ == "__main__":
    args = sys.argv[1:]
    lang = args[args.index("--lang") + 1] if "--lang" in args[:-1] else None
    raise SystemExit(main(lang=lang if lang in ("en", "de") else None, selftest="--selftest" in args))
