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
import re
from dataclasses import dataclass, field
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
    full: list = field(default_factory=list, repr=False)   # ungekürzt (höchstens MAX_PROMPT), Pegel angepasst
    trim: bool = True                                      # darf bei Platzmangel gekürzt werden
    all_languages: bool = False
    group: tuple = ()                                      # Nummern, die zusammen ersetzt wurden (Reihenfolge)
    silent: bool = False                                   # still, weil der Sound bei group[0] kommt

    def to_dict(self) -> dict:
        return {"lang": self.lang, "num": self.num, "source": self.source_name,
                "targets": list(self.targets), "seconds": round(self.seconds, 3),
                "trimmed": self.trimmed, "gain_db": self.gain_db,
                "group": list(self.group), "silent": self.silent}


#: Dateiendungen, die beim Ordner-Import als Ansage gelten
AUDIO_EXTS = (".wav", ".mp3", ".ogg", ".oga", ".opus", ".flac", ".m4a", ".aac",
              ".aif", ".aiff", ".wma", ".webm")
_NUM_NAME = re.compile(r"^0*(\d+)(?:\D.*)?$")       # „5.wav“, „05.wav“, „5 hallo.mp3“


@dataclass
class ImportResult:
    replaced: list = field(default_factory=list)     # Replacement
    unchanged: int = 0                                # unveränderte Exportdateien
    skipped: list = field(default_factory=list)      # (Datei relativ, Grund)

    def to_dict(self) -> dict:
        return {"replaced": [r.to_dict() for r in self.replaced], "unchanged": self.unchanged,
                "skipped": [{"file": f, "reason": why} for f, why in self.skipped]}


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
        #: Sprachen, die ihren Platz für längere Ansagen abgeben (spielen dann `base_lang`)
        self.give_up: tuple[str, ...] = ()
        langs = self.img.languages()
        self.base_lang = "EN" if "EN" in langs else (langs[0] if langs else "")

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

    # --- Platz -----------------------------------------------------------------
    def _new_data(self) -> dict[str, bytes]:
        """vp-Pfad → neue Daten (spätere Ersetzungen gewinnen, abgegebene Sprachen fallen weg)."""
        gone = {f"/{L}_TARGET/" for L in self.give_up}
        return {t: rep.data for rep in self.replacements.values() for t in rep.targets
                if not any(t.startswith(g) for g in gone)}

    def free_seconds(self, give_up: Optional[tuple[str, ...]] = None) -> float:
        """Freier Platz, wenn die genannten Sprachen (sonst: die gewählten) ihren abgeben."""
        langs = self.give_up if give_up is None else tuple(give_up)
        gone = tuple(f"/{L}_TARGET/" for L in langs)
        new = {t: d for t, d in self._new_data().items() if not t.startswith(gone)} if gone else self._new_data()
        try:
            res = self.img.rearrange(new, give_up=langs, base=self.base_lang, dry_run=True)
        except vp.VpError as exc:
            raise EditError(str(exc)) from exc
        return res["free"] * 2 / vp.RATE

    def own_sound_langs(self) -> set[str]:
        """Sprachen, für die ausdrücklich ein eigener Sound gewählt wurde."""
        return {rep.lang for rep in self.replacements.values()}

    def set_give_up(self, langs) -> float:
        """Legt fest, welche Sprachen Platz abgeben; gibt die freien Sekunden zurück."""
        langs = tuple(dict.fromkeys(self._check_lang(L) for L in langs))
        if self.base_lang in langs:
            raise EditError(_("{lang} cannot give up its space: the other languages play its prompts.",
                              lang=self.base_lang))
        own = sorted(set(langs) & self.own_sound_langs())
        if own:
            raise EditError(_("There are own sounds for {lang}. Reset them first.", lang=", ".join(own)))
        before = self.give_up, self.replacements
        self.give_up, self.replacements = langs, {}
        try:
            for rep in before[1].values():                # der Reihe nach mit dem neuen Platz einsetzen
                self._refit(rep)
            return self.free_seconds() if langs else 0.0
        except EditError:
            self.give_up, self.replacements = before
            raise

    def _refit(self, rep: Replacement) -> None:
        """Ersetzung nach geändertem Platz neu einsetzen: Gekürztes wird wieder so lang wie möglich."""
        targets = self.targets_for(rep.lang, rep.num, all_languages=rep.all_languages)
        cap = self._capacity(targets)
        data, trimmed = rep.data, rep.trimmed
        if rep.trimmed or len(data) > cap:
            if not rep.trim:
                raise EditError(_("Prompt {lang}/{num} is longer than the original and needs the "
                                  "extra space. Reset it first.", lang=rep.lang, num=rep.num))
            data, trimmed = self._encode(rep.full, cap, True)
        self.replacements[(rep.lang, rep.num)] = dataclasses.replace(
            rep, targets=targets, data=data, seconds=len(data) * 2 / vp.RATE, trimmed=trimmed)

    @staticmethod
    def _encode(samples: list[int], cap: int, trim: bool) -> tuple[bytes, bool]:
        trimmed = trim and len(samples) > cap * 2
        return vp.encode_prompt(vp.fit_to(samples, cap) if trimmed else samples), trimmed

    def _capacity(self, targets: list[str]) -> int:
        """Bytes, die eine neue Ansage an diesen Stellen höchstens haben darf."""
        if not self.give_up:
            return min(self.img.capacity(t) for t in targets)
        new = {t: d for t, d in self._new_data().items() if t not in targets}
        # so tun, als wären die Ziele schon winzig: der Rest steht der neuen Ansage zu
        new.update({t: b"\0\0" for t in targets})
        try:
            free = self.img.rearrange(new, give_up=self.give_up, base=self.base_lang, dry_run=True)["free"]
        except vp.VpError as exc:
            raise EditError(str(exc)) from exc
        return min(vp.MAX_PROMPT, free // vp.ALIGN * vp.ALIGN)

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
        if self.give_up:                                 # jede Ansage bekommt ihren eigenen Platz
            if lang.upper() in self.give_up:
                raise EditError(_("{lang} gives up its space and plays {base}.",
                                  lang=lang.upper(), base=self.base_lang))
            langs = [L for L in self.img.languages() if L not in self.give_up] if all_languages \
                else [lang.upper()]
            return [self.img.prompt_path(L, num) for L in langs if num in self.img.prompt_ids(L)]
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
                        all_languages: bool = False, keep_level: bool = False) -> Replacement:
        if not samples:
            raise EditError(_("The audio file is empty"))
        if not -24.0 <= gain_db <= 24.0:
            raise EditError(_("Volume must be between -24 and +24 dB"))
        targets = self.targets_for(lang, num, all_languages=all_languages)
        if keep_level:
            samples = vp.apply_gain(samples, gain_db)
        else:
            samples = vp.match_level(samples, self.original_samples(lang, num), gain_db=gain_db)
        cap = self._capacity(targets)
        data, trimmed = self._encode(samples, cap, trim)
        if len(data) > cap:
            raise EditError(_(
                "The new sound is {new} s long, but there is only room for {cap} s. "
                "Make room with “Space for longer sounds …”, turn on “Shorten sounds that are too long” "
                "or choose a shorter sound.",
                new=f"{len(data) * 2 / vp.RATE:.2f}", cap=f"{cap * 2 / vp.RATE:.2f}"))
        rep = Replacement(lang.upper(), num, source_name, targets, data,
                          len(data) * 2 / vp.RATE, trimmed, gain_db, samples, trim, all_languages)
        before = dict(self.replacements)
        self.replacements.pop((rep.lang, num), None)    # neu ans Ende
        self.replacements[(rep.lang, num)] = rep
        if self.give_up:
            try:
                self.free_seconds()                     # passt alles zusammen wirklich hinein?
            except EditError:
                self.replacements = before
                raise
        return rep

    @staticmethod
    def load_sound(audio_path: str) -> list[int]:
        try:
            return vp.load_audio(audio_path)
        except vp.VpError as exc:
            raise EditError(str(exc)) from exc
        except Exception as exc:                        # z. B. kein WAV ohne ffmpeg
            raise EditError(_("Cannot read the audio file: {err}", err=exc)) from exc

    def prepare_file(self, lang: str, num: int, audio_path: str, *, source_name: Optional[str] = None,
                     **kw) -> Replacement:
        return self.prepare_samples(lang, num, self.load_sound(audio_path),
                                    source_name=source_name or os.path.basename(audio_path), **kw)

    #: Länge einer stillen Ansage (am Headset bewährt)
    SILENCE = 0.3

    def group_room(self, lang: str, nums: list[int], *, once: bool = True,
                   all_languages: bool = False) -> float:
        """Sekunden, die ein gemeinsamer Sound für diese Ansagen etwa lang sein darf."""
        caps = [self._capacity(self.targets_for(lang, n, all_languages=all_languages))
                for n in (nums[:1] if once else nums)]
        room = min(caps) * 2 / vp.RATE
        return min(room, self.free_seconds() / len(nums)) if self.give_up and not once else room

    def replace_group(self, lang: str, nums: list[int], samples: list[int], *, source_name: str,
                      once: bool = True, **kw) -> list[Replacement]:
        """Mehrere Ansagen durch einen Sound ersetzen.

        ``once``: Der Sound kommt bei ``nums[0]``, die übrigen werden still – für Ansagen, die das
        Headset direkt nacheinander spielt. Sonst spielt jede der Ansagen den Sound.
        """
        nums = list(dict.fromkeys(nums))
        if len(nums) < 2:
            raise EditError(_("Tick at least two prompts."))
        lang, group, before = self._check_lang(lang), tuple(nums), dict(self.replacements)
        try:
            for n in nums:                                # alte Ersetzungen (auch alte Gruppen) weg
                self.remove(lang, n)
            # die stillen zuerst: das macht Platz, und bei geteilten Daten gewinnt der Sound
            for n in reversed(nums):
                silent = once and n != nums[0]
                if silent:
                    rep = self.prepare_samples(lang, n, [0] * int(self.SILENCE * vp.RATE),
                                               source_name=_("silent"), keep_level=True,
                                               all_languages=kw.get("all_languages", False))
                else:
                    rep = self.prepare_samples(lang, n, samples, source_name=source_name, **kw)
                self.replacements[(rep.lang, n)] = dataclasses.replace(rep, group=group, silent=silent)
        except EditError:
            self.replacements = before
            raise
        return [self.replacements[(lang, n)] for n in nums]

    # --- Ordner-Import ------------------------------------------------------------
    def scan_folder(self, folder: str, *, lang: Optional[str] = None) -> list[tuple[str, int, str]]:
        """Findet Ansage-Dateien in einem Ordner → ``[(Sprache oder 'ALL', Nummer, Pfad)]``.

        Aufbau wie beim Export: ``ORDNER/<SPRACHE>/<Nummer>.wav`` (auch MP3 usw.),
        ``ORDNER/ALL/<Nummer>.*`` gilt für alle Sprachen. Liegen die Dateien direkt im
        gewählten Ordner, zählt sein Name als Sprache (z. B. „GM“), sonst ``lang``.
        """
        langs = {code.upper() for code in self.img.languages()} | {"ALL"}

        def audio_files(d: str) -> list[tuple[int, str]]:
            out = []
            for name in sorted(os.listdir(d)):
                full = os.path.join(d, name)
                stem, ext = os.path.splitext(name)
                m = _NUM_NAME.match(stem)
                if m and ext.lower() in AUDIO_EXTS and os.path.isfile(full):
                    out.append((int(m.group(1)), full))
            return out

        if not os.path.isdir(folder):
            raise EditError(_("Folder not found: {path}", path=folder))
        found: list[tuple[str, int, str]] = []
        direct = audio_files(folder)
        if direct:
            own = os.path.basename(os.path.normpath(folder)).upper()
            code = own if own in langs else (lang or "").upper()
            if code not in langs:
                raise EditError(_("Which language? Name the folder after the language (e.g. GM) "
                                  "or choose the language first."))
            found += [(code, n, p) for n, p in direct]
        for name in sorted(os.listdir(folder)):
            sub = os.path.join(folder, name)
            if os.path.isdir(sub) and name.upper() in langs:
                found += [(name.upper(), n, p) for n, p in audio_files(sub)]
        found.sort(key=lambda t: (t[0] != "ALL", t[0], t[1]))     # ALL zuerst, Sprachen gewinnen
        return found

    def import_folder(self, folder: str, *, lang: Optional[str] = None, gain_db: float = 0.0,
                      trim: bool = True, keep_level: bool = False, report=None) -> ImportResult:
        """Spielt alle geänderten Dateien eines (Export-)Ordners auf einmal ein.

        Unveränderte Exportdateien (8 kHz mono, gleiche Samples wie das Original) werden
        übersprungen; Fehler einzelner Dateien halten den Rest nicht auf.
        """
        entries = self.scan_folder(folder, lang=lang)
        if not entries:
            raise EditError(_("No sound files found. Expected files like GM/5.wav (as exported)."))
        res = ImportResult()
        seen: set = set()
        for i, (code, num, path) in enumerate(entries):
            rel = os.path.relpath(path, folder)
            if report:
                report((i, len(entries), rel))
            if (code, num) in seen:
                res.skipped.append((rel, _("more than one file for this prompt")))
                continue
            seen.add((code, num))
            all_langs = code == "ALL"
            base = code
            if all_langs:
                base = next((L for L in ("EN", *self.img.languages()) if L in self.img.languages()
                             and num in self.img.prompt_ids(L)), None)
                if base is None:
                    res.skipped.append((rel, _("prompt {num} does not exist", num=num)))
                    continue
            elif num not in self.img.prompt_ids(code):
                res.skipped.append((rel, _("prompt {num} does not exist", num=num)))
                continue
            try:
                if path.lower().endswith(".wav") and not all_langs:
                    try:
                        samples, rate, channels = vp.read_wav(path)
                    except vp.VpError:
                        samples, rate, channels = [], 0, 0
                    if rate == vp.RATE and channels == 1 and samples == self.original_samples(code, num):
                        res.unchanged += 1
                        continue
                res.replaced.append(self.prepare_file(
                    base, num, path, source_name=rel, gain_db=gain_db, trim=trim,
                    all_languages=all_langs, keep_level=keep_level))
            except EditError as exc:
                res.skipped.append((rel, str(exc)))
        return res

    def remove(self, lang: str, num: int) -> None:
        """Original wiederherstellen; gemeinsam ersetzte Ansagen gehören zusammen."""
        path = self._path(lang, num)
        hit = [r for r in self.replacements.values() if path in r.targets]
        groups = {(r.lang, r.group) for r in hit if r.group}
        for key, rep in list(self.replacements.items()):
            if rep in hit or (rep.lang, rep.group) in groups:
                del self.replacements[key]

    def clear(self) -> None:
        self.replacements.clear()

    # --- Bauen -----------------------------------------------------------------
    def build(self) -> bytes:
        img = vp.VpImage(self.vpdata)
        if self.give_up:
            try:
                img.rearrange(self._new_data(), give_up=self.give_up, base=self.base_lang)
            except vp.VpError as exc:
                raise EditError(str(exc)) from exc
        else:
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
