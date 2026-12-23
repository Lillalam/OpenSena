"""Deutsche Übersetzung. Schlüssel = englischer Quelltext im Code.

Vollständigkeit prüfen: ``python3 tools/i18n_check.py``.
"""

#: Namen, die erst zur Laufzeit an _() gehen (Sprachen) – der Prüfer zählt sie als benutzt.
DYNAMIC = ("English", "French", "Spanish", "Italian", "German", "Korean", "Japanese",
           "Dutch", "Russian", "Chinese", "Finnish")

DE: dict[str, str] = {
    # Sprachen
    "English": "Englisch", "French": "Französisch", "Spanish": "Spanisch", "Italian": "Italienisch",
    "German": "Deutsch", "Korean": "Koreanisch", "Japanese": "Japanisch", "Dutch": "Niederländisch",
    "Russian": "Russisch", "Chinese": "Chinesisch", "Finnish": "Finnisch",

    # Ansagen-Editor (promptedit)
    "Language {lang} does not exist": "Sprache {lang} gibt es nicht",
    "Prompt {lang}/{num} does not exist": "Ansage {lang}/{num} gibt es nicht",
    "Prompt {lang}/{num} has not been replaced": "Ansage {lang}/{num} ist nicht ersetzt",
    "The audio file is empty": "Die Audiodatei ist leer",
    "Volume must be between -24 and +24 dB": "Lautstärke muss zwischen -24 und +24 dB liegen",
    "The new sound is {new} s long, but there is only room for {cap} s. Make room with “Space "
    "for longer sounds …”, turn on “Shorten sounds that are too long” or choose a shorter sound.":
        "Der neue Sound ist {new} s lang, Platz ist nur für {cap} s. Mit „Platz für längere Sounds …“ "
        "Platz schaffen, „Zu lange Sounds kürzen“ einschalten oder einen kürzeren Sound wählen.",
    "{lang} cannot give up its space: the other languages play its prompts.":
        "{lang} kann keinen Platz abgeben: Die anderen Sprachen spielen diese Ansagen.",
    "There are own sounds for {lang}. Reset them first.":
        "Für {lang} gibt es eigene Sounds. Bitte zuerst zurücksetzen.",
    "{lang} gives up its space and plays {base}.":
        "{lang} gibt den Platz ab und spielt {base}.",
    "Prompt {lang}/{num} is longer than the original and needs the extra space. Reset it first.":
        "Ansage {lang}/{num} ist länger als das Original und braucht den Zusatzplatz. Bitte zuerst zurücksetzen.",

    # Platz abgeben und Aufspielen
    "Installing voice prompts is not available for this firmware or system.":
        "Ansagen aufspielen geht mit dieser Firmware oder auf diesem System nicht.",
    "Connect exactly one Sena 30K V2 with a USB cable.":
        "Bitte genau ein Sena 30K V2 per USB-Kabel anschließen.",
    "There is no access to the headset yet. Set it up on the start page.":
        "Es fehlt noch der Zugriff auf das Headset. Auf der Startseite einrichten.",
    "The headset does not answer. Unplug it and plug it in again.":
        "Das Headset antwortet nicht. Bitte ab- und wieder anstecken.",
    "The headset runs firmware {have}, but these voice prompts belong to {want}. Load the matching firmware file.":
        "Auf dem Headset läuft Firmware {have}, diese Ansagen gehören aber zu {want}. Bitte die passende Firmware-Datei laden.",
    "Space for longer sounds":
        "Platz für längere Sounds",
    "Space for longer sounds …":
        "Platz für längere Sounds …",
    "Apply":
        "Übernehmen",
    "Cancel":
        "Abbrechen",
    "Close":
        "Schließen",
    "Install voice prompts":
        "Ansagen aufspielen",
    "Install these voice prompts on your 30K V2?":
        "Diese Ansagen auf dein 30K V2 aufspielen?",
    "Install now":
        "Jetzt aufspielen",
    "Installing … do not unplug the headset":
        "Wird aufgespielt … Headset nicht abstecken",
    "Transferring the voice prompts …":
        "Ansagen werden übertragen …",
    "Done":
        "Fertig",
    "The voice prompts are installed. Switch the headset off and on again to hear them.":
        "Die Ansagen sind aufgespielt. Headset aus- und wieder einschalten, dann sind sie zu hören.",
    "The transfer was interrupted. Voice prompts may be missing until it is repeated. The main firmware was not touched. Unplug the headset, plug it in again and try again.":
        "Die Übertragung wurde unterbrochen. Bis sie wiederholt ist, können Ansagen fehlen. Die Haupt-Firmware wurde nicht angefasst. Headset ab- und wieder anstecken, dann noch einmal versuchen.",
    "Nothing was written to the headset.":
        "Auf das Headset wurde nichts geschrieben.",
    "That did not work":
        "Das hat nicht geklappt",
    "Try again":
        "Noch einmal",
    "Languages you do not need can give up their space.":
        "Sprachen, die du nicht brauchst, können ihren Platz abgeben.",
    "Install on headset …":
        "Aufs Headset aufspielen …",
    "Tick the languages you do not need. Their space is used for longer sounds; if one of them is selected on the headset, it plays {base}.":
        "Hake die Sprachen an, die du nicht brauchst. Ihr Platz wird für längere Sounds genutzt. Ist eine davon am Headset eingestellt, spielt es {base}.",
    "One sound can be up to 16 seconds long.":
        "Ein einzelner Sound kann bis zu 16 Sekunden lang sein.",
    "No extra space":
        "Kein zusätzlicher Platz",
    "{s} seconds free":
        "{s} Sekunden frei",
    "Voice prompts from {file}":
        "Ansagen aus {file}",
    "{langs} give up their space":
        "Platz geben ab: {langs}",
    "Not available for this firmware or in this version.":
        "Mit dieser Firmware oder in dieser Version nicht verfügbar.",
    "This language has own sounds.":
        "Für diese Sprache gibt es eigene Sounds.",
    "about {s} s left":
        "noch etwa {s} s",
    "The space could not be changed.":
        "Der Platz konnte nicht geändert werden.",
    "Checking the headset …":
        "Headset wird geprüft …",
    "The headset is making room. This takes about 40 seconds; nothing seems to happen.":
        "Das Headset macht Platz. Das dauert etwa 40 Sekunden, in denen scheinbar nichts passiert.",
    "Finishing …":
        "Wird abgeschlossen …",
    "Takes about 3 minutes. Do not unplug or switch off the headset during this time.":
        "Dauert etwa 3 Minuten. Headset so lange nicht abstecken oder ausschalten.",
    "Only the voice prompts are replaced. The main firmware stays as it is.":
        "Nur die Ansagen werden ersetzt. Die Haupt-Firmware bleibt, wie sie ist.",
    "At your own risk: this is not an official Sena tool.":
        "Auf eigene Gefahr: Das ist kein offizielles Sena-Programm.",

    "Adjusting the sounds …": "Sounds werden angepasst …",
    "Sounds were shortened. “Space for longer sounds …” makes room for them.":
        "Sounds wurden gekürzt. „Platz für längere Sounds …“ macht Platz für sie.",
    "These sounds from your last installation are not in this file and would be lost: {list}. "
    "To keep them, open “{file}” on the Firmware page and continue from there.":
        "Diese Sounds vom letzten Aufspielen sind nicht in dieser Datei und wären weg: {list}. "
        "Zum Behalten auf der Seite „Firmware“ die Datei „{file}“ öffnen und dort weitermachen.",

    # Mehrere Ansagen durch einen Sound ersetzen
    "Tick at least two prompts.": "Mindestens zwei Ansagen anhaken.",
    "silent": "still",
    "silent · sound at {n}": "still · Sound bei {n}",
    "Restore originals ({list})": "Originale wiederherstellen ({list})",
    "Replace several …": "Mehrere ersetzen …",
    "One sound for several prompts, e.g. for the mesh button.":
        "Ein Sound für mehrere Ansagen, z. B. für den Mesh-Knopf.",
    "Replace several prompts": "Mehrere Ansagen ersetzen",
    "Step 1 of 2: Which prompts?": "Schritt 1 von 2: Welche Ansagen?",
    "Tick all prompts that one sound should replace.": "Hake alle Ansagen an, die ein Sound ersetzen soll.",
    "Select mesh button": "Mesh-Knopf auswählen",
    "Ticks the two prompts the headset plays one after the other when you press the mesh button.":
        "Hakt die zwei Ansagen an, die beim Drücken des Mesh-Knopfs direkt nacheinander kommen.",
    "{n} ticked": "{n} angehakt",
    "Step 2 of 2: Which sound?": "Schritt 2 von 2: Welcher Sound?",
    "Choose sound …": "Sound wählen …",
    "Choose a sound": "Sound wählen",
    "No sound chosen yet": "Noch kein Sound gewählt",
    "Play it once for all of them": "Einmal für alle zusammen abspielen",
    "For prompts the headset plays directly one after the other. The sound comes at the first one, the "
    "others become silent.":
        "Für Ansagen, die direkt nacheinander kommen. Der Sound kommt bei der ersten, die anderen werden still.",
    "Comes first:": "Kommt zuerst:",
    "Play it at each of them": "Bei jeder einzeln abspielen",
    "For prompts that come at different times.": "Für Ansagen, die zu verschiedenen Zeiten kommen.",
    "Your sound is {a} s long, but there is only room for {b} s.":
        "Dein Sound ist {a} s lang, Platz ist aber nur für {b} s.",
    "The rest will be cut off.": "Der Rest wird abgeschnitten.",
    "Back": "Zurück",
    "Next": "Weiter",
    "Replace": "Ersetzen",
    "{n} prompts replaced by {file}": "{n} Ansagen durch {file} ersetzt",

    "Type {n}": "Typ {n}",
    "Cannot read the audio file: {err}": "Audiodatei nicht lesbar: {err}",
    "This firmware contains no vp.bin (no voice prompts).":
        "Diese Firmware enthält kein vp.bin (keine Sprachansagen).",
    "Main program": "Hauptprogramm",
    "Voice prompts": "Sprachansagen",
    "Second chip": "Zweiter Chip",

    # Navigation, allgemein
    "Start": "Start",
    "Firmware": "Firmware",
    "About": "Info",
    "Language": "Sprache",
    "Language:": "Sprache:",
    "Download": "Herunterladen",
    "Load": "Laden",
    "Stop": "Stopp",
    "Saved": "Gespeichert",
    "Cancelled.": "Abgebrochen.",
    "unknown": "unbekannt",
    "own": "eigene",
    "not available": "nicht vorhanden",
    "shortened": "gekürzt",
    "{p} places": "{p} Stellen",

    # Start
    "Firmware and voice prompts for Sena 30K headsets – unofficial":
        "Firmware und Sprachansagen für Sena-30K-Headsets – inoffiziell",
    "Headset model": "Headset-Modell",
    "Chosen automatically when a headset is connected.":
        "Wird automatisch gewählt, wenn ein Headset angeschlossen ist.",
    "Getting started": "Erste Schritte",
    "1. Connect the headset": "1. Headset anschließen",
    "2. Allow USB access": "2. USB-Zugriff erlauben",
    "3. Get the latest firmware": "3. Neueste Firmware holen",
    "Searching …": "Suche …",
    "in update mode": "im Update-Modus",
    "Voice prompt": "Sprachansage",
    "installed firmware: {version}": "installierte Firmware: {version}",
    "Switch the headset on and connect it with a USB data cable (a charge-only cable will not work).":
        "Headset einschalten und mit einem USB-Datenkabel anschließen (ein reines Ladekabel "
        "reicht nicht).",
    "Search again": "Erneut suchen",
    "Not needed on this system.": "Auf diesem System nicht nötig.",
    "The headset can be used without administrator rights.":
        "Das Headset kann ohne Administratorrechte benutzt werden.",
    "The access rule is installed. Unplug the headset and plug it in again.":
        "Die Zugriffsregel ist eingerichtet. Headset einmal ab- und wieder anstecken.",
    "The access rule is installed.": "Die Zugriffsregel ist eingerichtet.",
    "Linux only lets administrators talk to USB devices directly. A small rule fixes that once; "
    "you will be asked for your password.":
        "Linux lässt nur Administratoren direkt mit USB-Geräten sprechen. Eine kleine Regel "
        "behebt das einmalig; dabei wird nach deinem Passwort gefragt.",
    "Allow access …": "Zugriff erlauben …",
    "{file} loaded (version {version}).": "{file} geladen (Version {version}).",
    "Downloads the newest firmware directly from Sena and checks it.":
        "Lädt die neueste Firmware direkt von Sena und prüft sie.",
    "On this system you can change voice prompts and save a new firmware file. Installing it on "
    "the headset only works on Linux for now.":
        "Auf diesem System kannst du Ansagen ändern und eine neue Firmware-Datei speichern. "
        "Aufs Headset aufspielen geht bisher nur unter Linux.",
    "You can install voice prompts on the Sena 30K V2. Installing complete firmware is still "
    "disabled in this version.":
        "Ansagen kannst du auf das Sena 30K V2 aufspielen. Das Aufspielen der kompletten Firmware "
        "ist in dieser Version noch gesperrt.",

    # Firmware
    "Latest firmware from Sena": "Neueste Firmware von Sena",
    "Checked and downloaded directly from Sena's update server.":
        "Wird direkt beim Update-Server von Sena geprüft und geladen.",
    "Check for updates": "Nach Updates suchen",
    "Asking Sena's server …": "Frage den Sena-Server …",
    "Newest version: <b>{v}</b> ({file})": "Neueste Version: <b>{v}</b> ({file})",
    "already loaded": "schon geladen",
    "Could not reach Sena's update server.": "Der Update-Server von Sena ist nicht erreichbar.",
    "Downloading {file} (version {v}) …": "Lade {file} (Version {v}) …",
    "Ready: {file} – size and MD5 checksum verified.":
        "Fertig: {file} – Größe und MD5-Prüfsumme stimmen.",
    "The download failed.": "Das Herunterladen ist fehlgeschlagen.",
    "Loaded firmware": "Geladene Firmware",
    "No firmware loaded yet.": "Noch keine Firmware geladen.",
    "Version {v} · {model} · {n} languages × {p} voice prompts":
        "Version {v} · {model} · {n} Sprachen × {p} Ansagen",
    "Module": "Modul",
    "Role": "Aufgabe",
    "Size": "Größe",
    "Checksum": "Prüfsumme",
    "Open file …": "Datei öffnen …",
    "Open firmware file": "Firmware-Datei öffnen",
    "Sena firmware (*.img);;All files (*)": "Sena-Firmware (*.img);;Alle Dateien (*)",
    "Recently used:": "Zuletzt benutzt:",
    "Loaded: {file}": "Geladen: {file}",
    "This file cannot be used.": "Diese Datei kann nicht benutzt werden.",
    "Install on the headset": "Auf das Headset übertragen",
    "The dry run shows step by step what an update would send. No device is opened.":
        "Der Probelauf zeigt Schritt für Schritt, was ein Update senden würde. Dabei wird "
        "kein Gerät geöffnet.",
    "Show dry run …": "Probelauf anzeigen …",
    "All prompts are replaced: sounds you installed earlier are only kept if they are in this file.":
        "Alle Ansagen werden ersetzt: Früher aufgespielte Sounds bleiben nur, wenn sie in dieser Datei sind.",
    "The main firmware cannot be installed with this app yet. Voice prompts can: on the page “Voice prompts”.":
        "Die Haupt-Firmware kann diese App noch nicht aufspielen. Ansagen schon: auf der Seite „Sprachansagen“.",
    "Dry run": "Probelauf",
    "This firmware cannot be installed yet:": "Diese Firmware kann noch nicht übertragen werden:",

    "Version:":
        "Version:",
    "newest":
        "neueste",
    "“Check for updates” also lists the older versions Sena still offers.":
        "„Nach Updates suchen“ zeigt auch die älteren Versionen, die Sena noch anbietet.",
    "Install firmware …":
        "Firmware aufspielen …",
    "Install firmware":
        "Firmware aufspielen",
    "Installs the loaded firmware completely, including your own voice prompts. Newer and older versions are possible.":
        "Spielt die geladene Firmware komplett auf, auch deine eigenen Ansagen. Neuere und ältere Versionen sind möglich.",
    "The main firmware can only be installed on the 30K V2 under Linux.":
        "Die Haupt-Firmware lässt sich nur auf dem 30K V2 unter Linux aufspielen.",
    "{n} steps · no device is opened.":
        "{n} Schritte · es wird kein Gerät geöffnet.",
    "Install firmware {v} on your 30K V2?":
        "Firmware {v} auf dein 30K V2 aufspielen?",
    "Installed now: {v}":
        "Jetzt installiert: {v}",
    "the same version":
        "dieselbe Version",
    "this goes back to an older version":
        "damit gehst du auf eine ältere Version zurück",
    "Takes about 6 minutes. The headset restarts by itself during this time.":
        "Dauert etwa 6 Minuten. Das Headset startet dabei von selbst neu.",
    "After changing the version, check your settings in Sena's phone app.":
        "Nach einem Versionswechsel die Einstellungen in Senas Handy-App prüfen.",
    "Do not unplug or switch off the headset, and keep the computer on. An interruption can leave the headset unusable.":
        "Headset nicht abstecken oder ausschalten und den Computer anlassen. Eine Unterbrechung kann das Headset unbrauchbar machen.",
    "Voice prompts: {n} of your changes are included. Sounds you installed earlier are only kept if they are in this file.":
        "Ansagen: {n} deiner Änderungen sind dabei. Früher aufgespielte Sounds bleiben nur, wenn sie in dieser Datei sind.",
    "The headset is charged and the cable sits firmly.":
        "Das Headset ist geladen und das Kabel sitzt fest.",
    "Transferring the firmware …":
        "Firmware wird übertragen …",
    "The second chip restarts …":
        "Der zweite Chip startet neu …",
    "The headset restarts. This takes about a minute …":
        "Das Headset startet neu. Das dauert etwa eine Minute …",
    "The headset now runs firmware {v}. Switch it off and on again once.":
        "Auf dem Headset läuft jetzt Firmware {v}. Schalte es einmal aus und wieder ein.",
    "Transferred, but not active":
        "Übertragen, aber nicht aktiv",
    "Everything was transferred, but the headset still reports firmware {v}. Switch it off and on again, plug it in and look at the start page.":
        "Alles wurde übertragen, aber das Headset meldet weiter Firmware {v}. Schalte es aus und wieder ein, steck es an und schau auf die Startseite.",
    "Everything was transferred, but the headset did not report its version. Switch it off and on again, plug it in and look at the start page.":
        "Alles wurde übertragen, aber das Headset hat seine Version nicht gemeldet. Schalte es aus und wieder ein, steck es an und schau auf die Startseite.",
    "The transfer was interrupted. Leave the headset plugged in and try again. If it no longer responds, repair it with Sena's own program under Windows.":
        "Die Übertragung wurde unterbrochen. Lass das Headset angesteckt und versuch es noch einmal. Reagiert es nicht mehr, repariere es mit Senas eigenem Programm unter Windows.",
    "Installing this firmware is not available for this headset or system.":
        "Diese Firmware lässt sich auf diesem Headset oder System nicht aufspielen.",
    "This firmware file is built differently from the ones this app knows. It is not installed.":
        "Diese Firmware-Datei ist anders aufgebaut als die, die diese App kennt. Sie wird nicht aufgespielt.",
    "This app has not yet checked this firmware against Sena's server. Choose the version on the Firmware page and click “Download” first.":
        "Diese App hat diese Firmware noch nicht mit Senas Server abgeglichen. Wähle die Version auf der Firmware-Seite und klick zuerst auf „Herunterladen“.",
    "Your headset has {v}: an update is available.":
        "Dein Headset hat {v}: Es gibt ein Update.",
    "Your headset has {v}: up to date.":
        "Dein Headset hat {v}: Das ist aktuell.",

    # Ansagen
    "No firmware loaded": "Keine Firmware geladen",
    "Download the latest firmware first or open an .img file.":
        "Lade zuerst die neueste Firmware herunter oder öffne eine .img-Datei.",
    "Go to firmware": "Zur Firmware",
    "Search text or number": "Text oder Nummer suchen",
    "Shorten sounds that are too long": "Zu lange Sounds kürzen",
    "A sound longer than the original is faded out at the end.":
        "Ein Sound, der länger als das Original ist, wird am Ende ausgeblendet.",
    "In all languages": "In allen Sprachen",
    "Volume:": "Lautstärke:",
    "Tip: drag an audio file (WAV, MP3, OGG, FLAC …) onto a row. It is converted to the headset's "
    "format and matched to the original volume.":
        "Tipp: Eine Audiodatei (WAV, MP3, OGG, FLAC …) auf eine Zeile ziehen. Sie wird ins "
        "Format des Headsets umgewandelt und an die Lautstärke des Originals angepasst.",
    "Without ffmpeg only WAV files can be used.": "Ohne ffmpeg gehen nur WAV-Dateien.",
    "Prompt": "Ansage",
    "Length": "Länge",
    "New sound": "Neuer Sound",
    "Prompt {n}": "Ansage {n}",
    "Shares its sound with {x}": "Teilt sich den Sound mit {x}",
    "Restore original": "Original wiederherstellen",
    "Replace …": "Ersetzen …",
    "Other sound …": "Anderer Sound …",
    "Play original": "Original abspielen",
    "Play new sound (as the headset will play it)":
        "Neuen Sound abspielen (so, wie ihn das Headset spielt)",
    "Cannot play the sound.": "Der Sound kann nicht abgespielt werden.",
    "No audio player found (pw-play, paplay or aplay).":
        "Kein Abspielprogramm gefunden (pw-play, paplay oder aplay).",
    "Choose a sound for prompt {n}": "Sound für Ansage {n} wählen",
    "Converting {file} …": "Wandle {file} um …",
    "Prompt {n}: {file} → {s} s": "Ansage {n}: {file} → {s} s",
    "The sound could not be used.": "Der Sound kann nicht verwendet werden.",
    "{n} prompt(s) changed": "{n} Ansage(n) geändert",
    "the original file stays unchanged": "die Originaldatei bleibt unverändert",
    "Nothing changed yet": "Noch nichts geändert",
    "Export as WAV …": "Als WAV exportieren …",
    "Export voice prompts to …": "Ansagen exportieren nach …",
    "Exported to {d}": "Exportiert nach {d}",
    "Export failed.": "Export fehlgeschlagen.",
    "Reset all": "Alles zurücksetzen",
    "Save new firmware …": "Neue Firmware speichern …",
    "Save new firmware": "Neue Firmware speichern",
    "The new firmware was saved:\n{path}\n\n{b} bytes differ from the original; all checksums were "
    "recalculated. Nothing was written to the headset.":
        "Die neue Firmware wurde gespeichert:\n{path}\n\n{b} Bytes unterscheiden sich vom "
        "Original; alle Prüfsummen wurden neu berechnet. Auf das Headset wurde nichts geschrieben.",
    "Saving failed.": "Speichern fehlgeschlagen.",

    # Info
    "Free, open-source companion app for Sena 30K headsets.":
        "Freie Open-Source-Begleit-App für Sena-30K-Headsets.",
    "This project is not affiliated with, endorsed or supported by Sena Technologies. Sena and 30K "
    "are trademarks of their respective owners. Firmware is downloaded from Sena's servers and is "
    "not part of this app. Use at your own risk.":
        "Dieses Projekt steht in keiner Verbindung zu Sena Technologies und wird von Sena weder "
        "unterstützt noch empfohlen. Sena und 30K sind Marken ihrer jeweiligen Inhaber. Die "
        "Firmware wird von Senas Servern geladen und ist nicht Teil dieser App. Benutzung auf "
        "eigenes Risiko.",
    "System default": "Wie das System",
    "Restart now": "Jetzt neu starten",
    "The new language is used after a restart.": "Die neue Sprache gilt nach einem Neustart.",
    "System": "System",
    "Audio playback: {x}": "Abspielen: {x}",
    "Audio conversion: {x}": "Umwandeln: {x}",
    "WAV only (ffmpeg not found)": "nur WAV (ffmpeg nicht gefunden)",
    "Firmware cache: {d}": "Firmware-Ablage: {d}",

    "Add to application menu": "Ins Anwendungsmenü eintragen",
    "Added to the application menu: {p}": "Ins Anwendungsmenü eingetragen: {p}",
    "The menu entry could not be created.": "Der Menüeintrag konnte nicht angelegt werden.",

    # Zugriff
    "pkexec is not available. Run this command in a terminal:":
        "pkexec ist nicht vorhanden. Bitte diesen Befehl im Terminal ausführen:",
    "Could not prepare the access rule.": "Die Zugriffsregel konnte nicht vorbereitet werden.",
    "Access rule installed. Unplug the headset and plug it in again.":
        "Zugriffsregel eingerichtet. Headset einmal ab- und wieder anstecken.",
    "The access rule could not be installed.": "Die Zugriffsregel konnte nicht eingerichtet werden.",
    # Ordner-Import und Audio (0.2)
    "Folder not found: {path}": "Ordner nicht gefunden: {path}",
    "No sound files found. Expected files like GM/5.wav (as exported).":
        "Keine Sounddateien gefunden. Erwartet werden Dateien wie GM/5.wav (wie beim Export).",
    "Which language? Name the folder after the language (e.g. GM) or choose the language first.":
        "Welche Sprache? Den Ordner nach der Sprache benennen (z. B. GM) oder zuerst die Sprache wählen.",
    "more than one file for this prompt": "mehr als eine Datei für diese Ansage",
    "prompt {num} does not exist": "Ansage {num} gibt es nicht",
    "Saves all prompts of this language as WAV files, e.g. to edit them in Audacity and import the folder again.":
        "Speichert alle Ansagen dieser Sprache als WAV-Dateien, z. B. um sie in Audacity zu bearbeiten "
        "und den Ordner wieder zu importieren.",
    "Import folder …": "Ordner importieren …",
    "Imports all changed sound files from a folder at once (laid out like the export: GM/5.wav, …).":
        "Spielt alle geänderten Sounddateien eines Ordners auf einmal ein (aufgebaut wie der Export: GM/5.wav, …).",
    "Importing …": "Importiere …",
    "{r} replaced, {u} unchanged, {s} skipped": "{r} ersetzt, {u} unverändert, {s} übersprungen",
    "Import sound files from …": "Sounddateien importieren aus …",
    "Importing {i} of {n}: {file}": "Importiere {i} von {n}: {file}",
    "Import failed.": "Import fehlgeschlagen.",
    "Some files were skipped": "Einige Dateien wurden übersprungen",
    "This is not a WAV file.": "Das ist keine WAV-Datei.",
    "The WAV file is damaged (no audio data).": "Die WAV-Datei ist beschädigt (keine Audiodaten).",
    "Install ffmpeg (Windows: winget install ffmpeg, macOS: brew install ffmpeg) or save the sound as WAV.":
        "ffmpeg installieren (Windows: winget install ffmpeg, macOS: brew install ffmpeg) oder den Sound als WAV speichern.",
    "This WAV format is not supported ({bits} bit, format {tag}).":
        "Dieses WAV-Format wird nicht unterstützt ({bits} Bit, Format {tag}).",
    "License: GPL-3.0. Uses Qt and PySide6 (LGPL-3.0), Python (PSF) and other components under their own licenses.":
        "Lizenz: GPL-3.0. Verwendet Qt und PySide6 (LGPL-3.0), Python (PSF) und weitere Bestandteile "
        "unter ihren eigenen Lizenzen.",
    "Third-party licenses": "Lizenzen der Bestandteile",
    "Beta version: tested with one Sena 30K V2 so far, not on every system. Please report problems.":
        "Beta-Version: bisher mit einem Sena 30K V2 getestet, nicht auf jedem System. "
        "Probleme bitte melden.",
    "Report a problem": "Problem melden",

    # App-Updates
    "Later": "Später",
    "{app} {version} is available.": "{app} {version} ist da.",
    "What is new?": "Was ist neu?",
    "Update now": "Jetzt aktualisieren",
    "Open download page": "Download-Seite öffnen",
    "You have the newest version.": "Du hast die neueste Version.",
    "The update check failed.": "Die Suche nach Updates hat nicht geklappt.",
    "Downloading and checking {version} …": "{version} wird geladen und geprüft …",
    "{app} {version} is installed and starts the next time you open the app.":
        "{app} {version} ist installiert und startet beim nächsten Öffnen.",
    "The update failed. Your current version is unchanged.":
        "Das Update hat nicht geklappt. Deine bisherige Version ist unverändert.",
    "Replaced sounds that you have not saved will be lost. Restart anyway?":
        "Ersetzte Sounds, die du nicht gespeichert hast, gehen verloren. Trotzdem neu starten?",
    "Check for app updates": "Nach App-Updates suchen",
    "Also when the app starts": "Auch beim Start der App",
    "Asks GitHub for the newest version. Nothing is installed without your click.":
        "Fragt GitHub nach der neuesten Version. Ohne deinen Klick wird nichts installiert.",
    "The answer from GitHub could not be read.": "Die Antwort von GitHub war nicht lesbar.",
    "GitHub could not be reached: {e}": "GitHub war nicht erreichbar: {e}",
    "There is no verifiable file for this system.": "Für dieses System gibt es keine prüfbare Datei.",
    "The new version does not start on this system.": "Die neue Version startet auf diesem System nicht.",
}
