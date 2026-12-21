# SDM Linux

**Inoffizielle Open-Source-Begleit-App für Sena-30K-Motorrad-Headsets – für Linux (und Windows).**
Lädt die neueste Firmware direkt von Sena und ersetzt die Sprachansagen des Headsets durch
eigene Sounds.

🇬🇧 [English](README.md)

![SDM Linux – Sprachansagen](docs/screenshots/prompts-de.png)

> [!IMPORTANT]
> SDM Linux stammt **nicht** von Sena Technologies und hat nichts mit Sena zu tun.
> **Das Aufspielen auf das Headset ist in dieser Version gesperrt**, weil der Ablauf noch
> nicht an einem echten Headset getestet ist. Alles andere arbeitet mit Firmware-*Dateien* und
> schreibt nie auf dein Headset.

## Was die App kann

- **Neueste Firmware von Sena** – fragt den Update-Server von Sena, lädt die neueste Firmware
  für dein Modell und prüft Größe und MD5-Prüfsumme.
- **Hineinschauen** – zeigt die Bestandteile (Hauptprogramm, Sprachansagen, zweiter Chip) mit
  Prüfsummen.
- **Eigene Sprachansagen** – jede Ansage anhören und durch einen eigenen Sound ersetzen
  (WAV, MP3, OGG, FLAC …). Er wird ins Format des Headsets umgewandelt (8 kHz IMA-ADPCM),
  an die Lautstärke des Originals angepasst und bei Bedarf mit Ausblenden gekürzt.
- **Neue Firmware-Datei speichern** – alle Prüfsummen werden neu berechnet, das Original
  bleibt unverändert.
- **Exportieren** aller Ansagen einer Sprache als WAV.
- **Probelauf** – zeigt Schritt für Schritt, was ein Update senden würde, ohne ein Gerät zu
  öffnen.
- Deutsch und Englisch, hell und dunkel (folgt dem System).

| Modell | Firmware-Dateien | Erkennung | Aufspielen |
|---|---|---|---|
| Sena 30K V2 (Firmware 4.5.x) | ✅ | ✅ | 🔒 gesperrt (noch nicht getestet) |
| Sena 30K (Firmware 3.x) | ✅ | ✅ | 🔒 gesperrt (noch nicht getestet) |
| Andere Sena-Modelle | – | nur Erkennung | – |

## Herunterladen und starten

1. **`SDM_Linux-…-x86_64.AppImage`** aus dem [neuesten Release](../../releases/latest)
   herunterladen.
2. Ausführbar machen: Rechtsklick → *Eigenschaften* → *Als Programm ausführen erlauben*, oder
   ```bash
   chmod +x SDM_Linux-*-x86_64.AppImage
   ```
3. Doppelklicken. Auf der Seite **Info** legt *Ins Anwendungsmenü eintragen* einen Menüeintrag an.

**Voraussetzungen:** 64-Bit-PC (x86_64) mit einer Linux-Distribution ab 2022
(glibc 2.34+: Ubuntu 22.04, Debian 12, Fedora 36, Linux Mint 21, Arch/Manjaro/CachyOS,
openSUSE Tumbleweed …).
Optional: `ffmpeg` für MP3/OGG/FLAC (ohne geht nur WAV).

<details>
<summary>Das AppImage startet nicht?</summary>

- Im Terminal starten, dann steht dort die Fehlermeldung.
- Fehlt FUSE: mit `--appimage-extract-and-run` starten oder `fuse3` (bzw. `fuse`/`libfuse2`) installieren.
- Unter X11 mit Ubuntu/Debian braucht Qt `libxcb-cursor0`:
  ```bash
  sudo apt install libxcb-cursor0
  ```
</details>

## Bedienung

1. **Start** – Headset mit einem USB-*Daten*kabel anschließen und einschalten. Beim ersten Mal
   **Zugriff erlauben …** klicken: Linux lässt nur Administratoren direkt mit USB-Geräten
   sprechen; eine kleine Regel (`/etc/udev/rules.d/60-sdm-linux.rules`) behebt das einmalig.
   Dabei wird nach deinem Passwort gefragt.
2. **Firmware** – Sprache wählen und **Herunterladen** klicken. Geladene Firmware liegt in
   `~/.cache/sdm-linux` und wird beim nächsten Mal nur geprüft statt neu geladen.
3. **Sprachansagen** – mit ▶ anhören, dann **Ersetzen …** oder eine Audiodatei auf die Zeile
   ziehen. Mit *In allen Sprachen* ersetzt derselbe Sound die Ansage in jeder Sprache.
   **Neue Firmware speichern …** schreibt eine neue `.img`-Datei.

## Kommandozeile

Im AppImage steckt auch das Kommandozeilenwerkzeug:

```bash
./SDM_Linux-*-x86_64.AppImage --help
./SDM_Linux-*-x86_64.AppImage update --check --model 30KV2   # neueste Version bei Sena
./SDM_Linux-*-x86_64.AppImage prompts list 30K-v4.5.2-build0.img --lang GM
```

Details: [docs/TECHNIK.de.md](docs/TECHNIK.de.md).

## Windows

Es gibt auch eine Windows-Version (Windows 10/11, 64 Bit): **`SDM_Linux-…-windows-x64.zip`** aus
dem [neuesten Release](../../releases/latest) herunterladen, entpacken und **`SDM Linux.exe`**
starten – ohne Installation.

> [!NOTE]
> Das Windows-Programm ist **nicht signiert**. Windows SmartScreen warnt deshalb beim ersten
> Start: *Weitere Informationen* → *Trotzdem ausführen*. Für MP3/OGG/FLAC als Ansage ffmpeg
> installieren (`winget install ffmpeg`); ohne geht nur WAV.

macOS wird noch nicht unterstützt.

## Selbst bauen

Siehe [README (englisch)](README.md#building-from-source).

## Sicherheit

- Ein Firmware-Update nie unterbrechen, Akku voll laden, direkt anschließen (kein Hub, keine VM).
- Eigene Firmware auf eigenes Risiko; die Garantie kann verfallen.
- Die Original-Firmware-Datei aufheben.

## Rechtliches

SDM Linux ist ein unabhängiges Projekt und steht in keiner Verbindung zu Sena Technologies.
„Sena“ und „30K“ sind Marken ihrer Inhaber. Die Sena-Firmware ist urheberrechtlich geschützt
und **nicht** enthalten: Die App lädt sie für dein eigenes Gerät von Senas Servern. Firmware-
Dateien bitte nicht weitergeben, auch nicht verändert.

Code: [MIT-Lizenz](LICENSE).
