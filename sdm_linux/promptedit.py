"""Bearbeitungssitzung für Sprachansagen – gemeinsame Logik der Oberfläche.

Eine `PromptSession` hält eine geladene Firmware (.img-Container oder nackte
vp.bin) unverändert im Speicher und sammelt die gewünschten Ersetzungen.
Erst `build()` erzeugt daraus eine neue Datei; das Original wird nie verändert
und es wird nie etwas auf ein Gerät geschrieben.
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
from dataclasses import dataclass
from typing import Optional

from . import hid30k, vp
from .i18n import _


class EditError(Exception):
    pass


@dataclass
class Replacement:
    lang: str
    num: int
    source_name: str            # Name der Audiodatei (nur zur Anzeige)
    targets: list[str]          # betroffene vp-Pfade
    data: bytes                 # fertiges IMA-ADPCM
    seconds: float
    trimmed: bool
    gain_db: float

    def to_dict(self) -> dict:
        return {"lang": self.lang, "num": self.num, "source": self.source_name,
                "targets": list(self.targets), "seconds": round(self.seconds, 3),
                "trimmed": self.trimmed, "gain_db": self.gain_db}


def _short(path: str) -> str:
    """'/GM_TARGET/5.prm' -> 'GM/5'."""
    parts = path.strip("/").split("/")
    if len(parts) == 2 and parts[0].endswith("_TARGET") and parts[1].endswith(".prm"):
        return f"{parts[0][:-7]}/{parts[1][:-4]}"
    return path


class PromptSession:
    def __init__(self, blob: bytes, source_path: Optional[str] = None):
        self.source_path = source_path
        self.blob = bytes(blob)
        if self.blob[:4] == vp.MAGIC:
            self.container = None
            self.vpdata = self.blob
        else:
            self.container = hid30k.parse_container(self.blob)
            try:
                self.vpdata = self.container.section("vp.bin").data
            except KeyError:
                raise EditError(_("This firmware contains no vp.bin (no voice prompts).")) from None
        self.img = vp.VpImage(self.vpdata)          # nur lesen
        self.replacements: dict[tuple[str, int], Replacement] = {}

    @classmethod
    def open(cls, path: str) -> "PromptSession":
        with open(path, "rb") as fh:
            return cls(fh.read(), source_path=path)

    # --- Beschreibung ----------------------------------------------------------
    @property
    def model_pid(self) -> Optional[int]:
        return self.container.model if self.container else None

    def info(self) -> dict:
        c = self.container
        mods = []
        if c:
            for s in c.sections:
                target = int.from_bytes(s.raw_long[0x24:0x26], "little") if s.raw_long else None
                role = {0: _("Main program"), 1: _("Voice prompts"), 3: _("Second chip")}.get(
                    s.type, _("Type {n}", n=s.type))
                mods.append({"name": s.name, "size": s.length, "type": s.type, "role": role,
                             "target": target, "version": ".".join(map(str, s.version[:4])),
                             "md5_ok": True})          # parse_container hat jedes MD5 geprüft
        return {
            "path": self.source_path,
            "file": os.path.basename(self.source_path) if self.source_path else None,
            "size": len(self.blob),
            "version": c.version_string if c else None,
            "model_pid": c.model if c else None,
            "modules": mods,
            "languages": self.img.languages(),
            "prompts_per_language": {L: len(self.img.prompt_ids(L)) for L in self.img.languages()},
            "vp_size": len(self.vpdata),
            "vp_signed": False,
        }

    def languages(self) -> list[str]:
        return self.img.languages()

    def _check_lang(self, lang: str) -> str:
        lang = lang.upper()
        if lang not in self.img.languages():
            raise EditError(_("Language {lang} does not exist", lang=lang))
        return lang

    def _path(self, lang: str, num: int) -> str:
        lang = self._check_lang(lang)
        if num not in self.img.prompt_ids(lang):
            raise EditError(_("Prompt {lang}/{num} does not exist", lang=lang, num=num))
        return self.img.prompt_path(lang, num)

    def replacement_for(self, path: str) -> Optional[Replacement]:
        found = None
        for rep in self.replacements.values():            # spätere gewinnen
            if path in rep.targets:
                found = rep
        return found

    def rows(self, lang: str) -> list[dict]:
        lang = self._check_lang(lang)
        out = []
        for n in self.img.prompt_ids(lang):
            p = self.img.prompt_path(lang, n)
            e = self.img.entry(p)
            rep = self.replacement_for(p)
            out.append({
                "lang": lang, "num": n,
                "seconds": round(e.size * 2 / vp.RATE, 3),
                "capacity_seconds": round(self.img.capacity(p) * 2 / vp.RATE, 3),
                "shared_with": [_short(x) for x in self.img.sharers(p)],
                "replacement": rep.to_dict() if rep else None,
            })
        return out

    # --- Audio -----------------------------------------------------------------
    def original_samples(self, lang: str, num: int) -> list[int]:
        return vp.decode_prompt(self.img.read(self._path(lang, num)))

    def new_samples(self, lang: str, num: int) -> list[int]:
        rep = self.replacement_for(self._path(lang, num))
        if rep is None:
            raise EditError(_("Prompt {lang}/{num} has not been replaced", lang=lang, num=num))
        return vp.decode_prompt(rep.data)

    # --- Ändern ----------------------------------------------------------------
    def targets_for(self, lang: str, num: int, *, all_languages: bool = False) -> list[str]:
        base = self._path(lang, num)
        langs = self.img.languages() if all_languages else [lang.upper()]
        paths: list[str] = []
        for L in langs:
            if num in self.img.prompt_ids(L):
                p = self.img.prompt_path(L, num)
                paths += [p] + self.img.sharers(p)      # geteilte Daten gemeinsam ersetzen
        if base not in paths:
            paths.insert(0, base)
        return list(dict.fromkeys(paths))

    def prepare_samples(self, lang: str, num: int, samples: list[int], *, source_name: str,
                        gain_db: float = 0.0, trim: bool = True,
                        all_languages: bool = False) -> Replacement:
        if not samples:
            raise EditError(_("The audio file is empty"))
        if not -24.0 <= gain_db <= 24.0:
            raise EditError(_("Volume must be between -24 and +24 dB"))
        targets = self.targets_for(lang, num, all_languages=all_languages)
        ref = self.original_samples(lang, num)
        samples = vp.match_level(samples, ref, gain_db=gain_db)
        cap = min(self.img.capacity(t) for t in targets)
        trimmed = False
        if trim and len(samples) > cap * 2:
            samples = vp.fit_to(samples, cap)
            trimmed = True
        data = vp.encode_prompt(samples)
        if len(data) > cap:
            raise EditError(_(
                "The new sound is {new} s long, but there is only room for {cap} s. "
                "Turn on “Shorten sounds that are too long” or choose a shorter sound.",
                new=f"{len(data) * 2 / vp.RATE:.2f}", cap=f"{cap * 2 / vp.RATE:.2f}"))
        rep = Replacement(lang.upper(), num, source_name, targets, data,
                          len(data) * 2 / vp.RATE, trimmed, gain_db)
        self.replacements.pop((rep.lang, num), None)    # neu ans Ende
        self.replacements[(rep.lang, num)] = rep
        return rep

    def prepare_file(self, lang: str, num: int, audio_path: str, *, source_name: Optional[str] = None,
                     **kw) -> Replacement:
        try:
            samples = vp.load_audio(audio_path)
        except vp.VpError as exc:
            raise EditError(str(exc)) from exc
        except Exception as exc:                        # z. B. kein WAV ohne ffmpeg
            raise EditError(_("Cannot read the audio file: {err}", err=exc)) from exc
        return self.prepare_samples(lang, num, samples,
                                    source_name=source_name or os.path.basename(audio_path), **kw)

    def remove(self, lang: str, num: int) -> None:
        path = self._path(lang, num)
        for key, rep in list(self.replacements.items()):
            if path in rep.targets:
                del self.replacements[key]

    def clear(self) -> None:
        self.replacements.clear()

    # --- Bauen -----------------------------------------------------------------
    def build(self) -> bytes:
        img = vp.VpImage(self.vpdata)
        for rep in self.replacements.values():
            img.replace_all(rep.targets, rep.data)
        new_vp = img.to_bytes()                         # prüft Struktur + XOR
        if self.container is None:
            return new_vp
        secs = [dataclasses.replace(s, data=new_vp) if s.name == "vp.bin" else s
                for s in self.container.sections]
        out = self.container.rebuild(secs)
        hid30k.parse_container(out)                     # Gegenprobe: MD5 & Tabellen
        return out

    def output_name(self) -> str:
        base = os.path.basename(self.source_path or "firmware.img")
        stem, ext = os.path.splitext(base)
        return f"{stem}-eigene-ansagen{ext or '.img'}"

    def build_report(self, out: bytes) -> dict:
        changed = sum(a != b for a, b in zip(out, self.blob)) + abs(len(out) - len(self.blob))
        return {"size": len(out), "sha256": hashlib.sha256(out).hexdigest(),
                "changed_bytes": changed, "replacements": len(self.replacements)}
