<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="dmsena/data/device-manager-for-sena-dark.svg">
    <img src="dmsena/data/device-manager-for-sena.svg" width="112" alt="Device Manager for Sena">
  </picture>
</p>

# Device Manager for Sena – Linux-App für das Sena 30K (inoffiziell)

**Eigene Sprachansagen für das Sena 30K – und endlich ein Sena Device Manager für Linux.**

- 🎙️ **Eigene Ansagen:** die gesprochenen Ansagen des Headsets durch beliebige Sounds ersetzen –
  deine eigene Stimme, einen Soundeffekt, eine andere Sprache.
- 🐧 **Für Linux gemacht:** Senas eigenen Device Manager gibt es nur für Windows und macOS. Device Manager for Sena
  ist eine echte Linux-App (AppImage) – und läuft auch unter **Windows und macOS**.
- ⬇️ **Neueste Firmware direkt von Sena**, vor der Benutzung geprüft.

Kostenlos und Open Source. 🇬🇧 [English](README.md)

Eine quelloffene Alternative zum Sena Bluetooth Device Manager für das Motorrad-Headset Sena 30K und
30K V2, für Arch, CachyOS, Ubuntu, Debian, Fedora, Mint und andere.

![Device Manager for Sena – Sprachansagen](docs/screenshots/prompts-de.png)

| Start | Firmware |
|---|---|
| ![Startseite: Headset erkannt](docs/screenshots/start-de.png) | ![Firmware-Seite: neueste Version von Sena](docs/screenshots/firmware-de.png) |

> [!WARNING]
> **Beta.** Bisher nur unter Linux mit einem Sena 30K V2 (Firmware 4.5.2) getestet, die Windows- und
> Mac-Version noch nicht auf echten Rechnern. Bitte [Probleme melden](../../issues) – das hilft sehr.

> [!IMPORTANT]
> Device Manager for Sena ist ein **inoffizielles** Projekt und stammt nicht von Sena Technologies.
> **Aufs Headset aufspielen geht unter Linux mit dem Sena 30K V2** – auf eigene Gefahr, bisher an einem
> Headset getestet (Firmware 4.5.1 → 4.5.2 → 4.2 → 4.5.2). Bricht das Aufspielen der Firmware ab, kann das
> Headset unbrauchbar werden: vorher laden und nicht abstecken.

## Eigene Ansagen in vier Schritten

1. **Firmware holen** – die App lädt die neueste Firmware für dein Headset direkt vom
   Update-Server von Sena und prüft sie (Größe und MD5-Prüfsumme).
2. **Ansagen ersetzen** – bei jeder Ansage steht, was sie sagt; danach suchen (z. B. „Kanal“), mit ▶
   anhören (beim 30K V2: 94 pro Sprache), dann eine eigene
   Audiodatei auf die Zeile ziehen oder **Ersetzen …** klicken. WAV, MP3, OGG, FLAC und mehr werden
   automatisch ins Format des Headsets umgewandelt (8 kHz IMA-ADPCM), an die Lautstärke des
   Originals angepasst und – wenn zu lang – mit Ausblenden gekürzt. *In allen Sprachen* ersetzt die
   Ansage in jeder Sprache auf einmal.
3. **Speichern** – **Neue Firmware speichern …** schreibt eine neue `.img`-Datei, alle Prüfsummen
   werden neu berechnet. Das Original bleibt unverändert.
4. **Aufspielen** (Linux, 30K V2) – Headset per USB anschließen und **Aufs Headset aufspielen …**
   klicken. Ein Balken zeigt den Fortschritt; es dauert etwa 3 Minuten, die ersten 40 Sekunden ohne
   sichtbaren Fortschritt. Danach das Headset aus- und wieder einschalten. Es werden immer alle Ansagen
   ersetzt: Für weitere Sounds die in Schritt 3 gespeicherte Datei öffnen und dort weitermachen.

**Firmware aktualisieren oder zurückgehen** (Linux, 30K V2): Auf der Seite *Firmware* eine Version wählen,
**Herunterladen** und dann **Firmware aufspielen …** klicken. Zur Wahl stehen die neueste Version und die
älteren, die Sena noch anbietet; deine eigenen Ansagen können gleich mit drauf. Das dauert etwa 6 Minuten.
Danach die Einstellungen in Senas Handy-App prüfen.

**Ein Sound für mehrere Ansagen:** Unter *Mehrere ersetzen …* hakst du Ansagen an und wählst einen
Sound dafür, z. B. für die zwei Ansagen, die der Mesh-Knopf nacheinander abspielt.

**Längere Sounds:** Normalerweise darf ein neuer Sound nur so lang sein wie
das Original. Mit *Platz für längere Sounds …* wählst du Sprachen, die du nicht brauchst, z. B.
Chinesisch und Spanisch – das macht über 200 Sekunden frei. Ist eine dieser Sprachen am Headset
eingestellt, spielt es stattdessen Englisch. Ein einzelner Sound kann bis zu 16 Sekunden lang sein.

**Viele Ansagen auf einmal:** *Als WAV exportieren …* speichert alle Ansagen einer Sprache als
`GM/0.wav`, `GM/1.wav`, … – in Audacity oder einem anderen Audioprogramm bearbeiten oder ersetzen,
dann holt *Ordner importieren …* alle geänderten Dateien auf einmal zurück (ein Ordner `ALL/` gilt
für alle Sprachen).

Klangqualität: Sounds werden mit sauberem Anti-Aliasing-Filter umgerechnet und mit einem
vorausschauenden (Trellis-)ADPCM-Kodierer kodiert – weniger Rauschen als mit einem einfachen
Kodierer. Für WAV-Dateien (8–32 Bit, Float) braucht es keine Zusatzsoftware, auf dem Mac auch nicht
für MP3/M4A.

Außerdem: in die Firmware hineinschauen (Bestandteile und Prüfsummen), Probelauf des Updates,
Deutsch und Englisch, hell und dunkel.

| Headset | Eigene Ansagen | Neueste Firmware von Sena | Aufspielen aufs Headset |
|---|---|---|---|
| Sena 30K V2 (Firmware 4.5.x) | ✅ am Headset getestet | ✅ | ✅ Firmware und Ansagen, nur Linux |
| Sena 30K (Firmware 3.x) | ✅ | ✅ | 🔒 noch nicht (ungetestet) |

## Herunterladen

Die Datei für dein System von der [Release-Seite](../../releases) laden (derzeit eine **Beta**-Version).
Bis Beta 3 hieß die App „SDM Linux“, die Dateien dort beginnen noch mit `SDM_Linux-`:

| System | Datei | Starten |
|---|---|---|
| **Linux** (x86_64, Distributionen ab 2022) | `Device-Manager-for-Sena-…-x86_64.AppImage` | ausführbar machen, doppelklicken |
| **Windows** 10/11 (64 Bit) | `Device-Manager-for-Sena-…-windows-x64.zip` | entpacken, `Device Manager for Sena.exe` starten |
| **macOS** (Apple-Chip, M1 und neuer) | `Device-Manager-for-Sena-…-macos-arm64.dmg` | öffnen, App in *Programme* ziehen |

Für MP3/OGG/FLAC braucht es **ffmpeg** (Linux: Paketverwaltung, Windows: `winget install ffmpeg`,
macOS: `brew install ffmpeg`). Ohne ffmpeg gehen WAV-Dateien.

### Linux

```bash
chmod +x Device-Manager-for-Sena-*-x86_64.AppImage
./Device-Manager-for-Sena-*-x86_64.AppImage
```
Oder Rechtsklick → *Eigenschaften* → *Als Programm ausführen erlauben*. Auf der Seite **Info**
legt *Ins Anwendungsmenü eintragen* einen Menüeintrag an. Braucht glibc 2.34 oder neuer
(Ubuntu 22.04, Debian 12, Fedora 36, Linux Mint 21, Arch/Manjaro/CachyOS, openSUSE Tumbleweed …).

Damit die App mit einem angeschlossenen Headset sprechen kann, fragt sie einmal nach deinem
Passwort und richtet eine kleine USB-Regel ein (`/etc/udev/rules.d/60-device-manager-for-sena.rules`) – Knopf
**Zugriff erlauben …** auf der Startseite.

<details>
<summary>Das AppImage startet nicht?</summary>

- Im Terminal starten, dann steht dort die Fehlermeldung.
- Fehlt FUSE: mit `--appimage-extract-and-run` starten oder `fuse3` (bzw. `fuse`/`libfuse2`) installieren.
- Unter X11 mit Ubuntu/Debian braucht Qt `libxcb-cursor0`: `sudo apt install libxcb-cursor0`
</details>

### Windows

Entpacken und **`Device Manager for Sena.exe`** starten – ohne Installation.

> [!NOTE]
> Das Programm ist **nicht signiert**. Windows SmartScreen warnt beim ersten Start:
> *Weitere Informationen* → *Trotzdem ausführen*.

### macOS

Die `.dmg` öffnen und **Device Manager for Sena** in *Programme* ziehen.

> [!NOTE]
> Die App ist **nicht bei Apple notarisiert**. macOS blockiert sie beim ersten Start:
> *Systemeinstellungen* → *Datenschutz & Sicherheit* → unten **Dennoch öffnen**
> (ältere macOS-Versionen: Rechtsklick auf die App → *Öffnen*). Für Macs mit Apple-Chip (M1 und neuer).

## Updates

Ab Beta 4 sucht die App beim Start nach einer neuen Version (abschaltbar auf der Seite **Info**). Dafür
fragt sie nur GitHub nach der neuesten Version. Ohne deinen Klick wird nichts installiert.

- **Linux (AppImage):** *Jetzt aktualisieren* lädt die neue Version, prüft ihre SHA-256-Prüfsumme und ob
  sie startet, und ersetzt dann die AppImage-Datei. Der Dateiname bleibt gleich, damit Menüeintrag und
  Verknüpfungen weiter funktionieren. Schlägt etwas fehl, bleibt deine bisherige Version.
- **Windows und macOS:** Die App öffnet die Download-Seite.

## Kommandozeile

Im Linux-AppImage steckt auch das Kommandozeilenwerkzeug:

```bash
./Device-Manager-for-Sena-*-x86_64.AppImage --help
./Device-Manager-for-Sena-*-x86_64.AppImage update --check --model 30KV2      # neueste Version bei Sena
./Device-Manager-for-Sena-*-x86_64.AppImage prompts list 30K-v4.5.2-build0.img --lang GM
./Device-Manager-for-Sena-*-x86_64.AppImage prompts extract 30K-v4.5.2-build0.img ansagen/ --lang GM
#   … ansagen/GM/*.wav bearbeiten …
./Device-Manager-for-Sena-*-x86_64.AppImage prompts import 30K-v4.5.2-build0.img ansagen/ meine-firmware.img --trim
```

Details: [docs/TECHNIK.de.md](docs/TECHNIK.de.md).

## Selbst bauen

Siehe [README (englisch)](README.md#building-from-source).

## Verwandte Projekte

- [SenaFirmwareUtils](https://github.com/masterX244/SenaFirmwareUtils) von masterX244 – Java-Kommandozeilen-
  werkzeuge, die Sena-Firmware samt Sprachansagen zerlegen und neu bauen. Danke für die Vorarbeit!

## Sicherheit

- Die Original-Firmware-Datei aufheben.
- Eigene Firmware auf eigenes Risiko; die Garantie kann verfallen.
- Eine Übertragung nie unterbrechen, vorher den Akku laden und das Headset direkt
  anschließen (kein Hub, keine virtuelle Maschine).

## Rechtliches

Device Manager for Sena ist ein unabhängiges Projekt und steht in keiner Verbindung zu Sena Technologies.
„Sena“ und „30K“ sind Marken ihrer Inhaber. Die Sena-Firmware ist urheberrechtlich geschützt
und **nicht** enthalten: Die App lädt sie für dein eigenes Gerät von Senas Servern. Firmware-
Dateien bitte nicht weitergeben, auch nicht verändert.

Copyright (C) 2026 Device Manager for Sena contributors. Der Code ist freie Software unter der
[GNU General Public License, Version 3](LICENSE) (GPL-3.0-only): Du darfst ihn benutzen, ändern und
weitergeben. Gibst du ihn weiter, auch geändert, muss er unter derselben Lizenz bleiben, samt
Quellcode. Es gibt keine Garantie. Bis Beta 3 stand der Code unter der MIT-Lizenz.

Die fertigen Pakete enthalten außerdem Qt und PySide6 (LGPL-3.0),
Python (PSF-Lizenz) und weitere Bestandteile unter ihren eigenen Lizenzen – siehe
[licenses/THIRD-PARTY-NOTICES.md](licenses/THIRD-PARTY-NOTICES.md) (englisch).
