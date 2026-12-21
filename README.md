# SDM Linux

**An unofficial, open-source companion app for Sena 30K motorcycle headsets – for Linux (and Windows).**
Download the latest firmware straight from Sena, and replace the headset's voice prompts
with your own sounds.

🇩🇪 [Deutsche Anleitung](README.de.md)

![SDM Linux – voice prompts](docs/screenshots/prompts-en.png)

> [!IMPORTANT]
> SDM Linux is **not** made by or affiliated with Sena Technologies.
> **Installing firmware on the headset is disabled** in this version: the update procedure has
> not yet been tested on a real headset. Everything else works on firmware *files* and never
> writes to your headset.

## What it can do

- **Latest firmware from Sena** – checks Sena's update server, downloads the newest firmware
  for your model and verifies size and MD5 checksum.
- **Look inside** – shows the firmware's modules (main program, voice prompts, second chip)
  and their checksums.
- **Custom voice prompts** – listen to every prompt, then drop in your own sound
  (WAV, MP3, OGG, FLAC, …). It is converted to the headset's format (8 kHz IMA-ADPCM),
  matched to the original volume and, if needed, shortened with a fade-out.
- **Save a new firmware file** – all checksums are recalculated; the original stays untouched.
- **Export** all prompts of a language as WAV files.
- **Dry run** – shows step by step what a firmware update would send, without opening a device.
- English and German, light and dark mode (follows your system).

| Model | Firmware files | Device detection | Installing firmware |
|---|---|---|---|
| Sena 30K V2 (firmware 4.5.x) | ✅ | ✅ | 🔒 disabled (not tested yet) |
| Sena 30K (firmware 3.x) | ✅ | ✅ | 🔒 disabled (not tested yet) |
| Other Sena models | – | detected only | – |

## Download and start

1. Download **`SDM_Linux-…-x86_64.AppImage`** from the
   [latest release](../../releases/latest).
2. Make it executable: right-click → *Properties* → *Allow executing as program*, or
   ```bash
   chmod +x SDM_Linux-*-x86_64.AppImage
   ```
3. Double-click it. On the **About** page, *Add to application menu* creates a menu entry.

**Requirements:** a 64-bit PC (x86_64) with a Linux distribution from 2022 or newer
(glibc 2.34+: Ubuntu 22.04, Debian 12, Fedora 36, Linux Mint 21, Arch/Manjaro/CachyOS,
openSUSE Tumbleweed, …).
Optional: `ffmpeg` for MP3/OGG/FLAC (without it, only WAV files can be used).

<details>
<summary>The AppImage does not start?</summary>

- Start it from a terminal to see the error message.
- If FUSE is missing, run it with `--appimage-extract-and-run`, or install `fuse3` (or `fuse`/`libfuse2`).
- On X11 sessions with Ubuntu/Debian, Qt needs `libxcb-cursor0`:
  ```bash
  sudo apt install libxcb-cursor0
  ```
</details>

## Using it

1. **Start** – connect the headset with a USB *data* cable and switch it on. The first time,
   click **Allow access …**: Linux only lets administrators talk to USB devices directly, and a
   small rule (`/etc/udev/rules.d/60-sdm-linux.rules`) fixes that once. You are asked for your
   password.
2. **Firmware** – choose the language and click **Download**. Already downloaded firmware is
   kept in `~/.cache/sdm-linux` and checked again instead of downloaded twice.
3. **Voice prompts** – press ▶ to listen, then **Replace …** or drag an audio file onto a row.
   With *In all languages*, the same sound replaces that prompt in every language.
   **Save new firmware …** writes a new `.img` file.

## Command line

The AppImage also contains the command-line tool:

```bash
./SDM_Linux-*-x86_64.AppImage --help
./SDM_Linux-*-x86_64.AppImage update --check --model 30KV2   # newest version on Sena's server
./SDM_Linux-*-x86_64.AppImage prompts list 30K-v4.5.2-build0.img --lang EN
```

Details (in German): [docs/TECHNIK.de.md](docs/TECHNIK.de.md).

## Windows

There is also a Windows version (Windows 10/11, 64-bit): download
**`SDM_Linux-…-windows-x64.zip`** from the [latest release](../../releases/latest), unzip it and
start **`SDM Linux.exe`** – no installation needed.

> [!NOTE]
> The Windows program is **not signed**. Windows SmartScreen warns the first time you start it:
> click *More info* → *Run anyway*. For MP3/OGG/FLAC prompts install ffmpeg
> (`winget install ffmpeg`); without it, only WAV files can be used.

macOS is not supported yet.

## Building from source

```bash
git clone <this repository> && cd sdm-linux
python3 -m venv .venv && .venv/bin/pip install PySide6-Essentials==6.12.1
.venv/bin/python -m sdm_linux gui                       # start the app
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests
python3 tools/i18n_check.py                             # translations complete?
python3 tools/build_appimage.py                         # → dist/SDM_Linux-<version>-x86_64.AppImage
```

The Windows program is built on Windows (or under Wine with a Windows Python) with
`python tools/build_windows.py` after `pip install PySide6-Essentials==6.12.1 pyinstaller==6.22.3`.
GitHub Actions builds both and attaches them to a release when a tag `v*` is pushed.

The build script downloads pinned, checksum-verified versions of Python
([python-build-standalone](https://github.com/astral-sh/python-build-standalone)),
[appimagetool](https://github.com/AppImage/appimagetool) and the AppImage runtime.
Without PySide6, `python3 -m sdm_linux gui` opens a browser-based interface that needs only the
Python standard library.

Translations live in [`sdm_linux/locale_de.py`](sdm_linux/locale_de.py) (English source text →
German). New languages are welcome.

## Safety

- Never interrupt a firmware update, use a fully charged headset and connect it directly
  (no hub, no VM).
- Custom firmware is used at your own risk and may void your warranty.
- Keep the original firmware file.

## Legal

SDM Linux is an independent project and is not affiliated with, endorsed or supported by
Sena Technologies. "Sena" and "30K" are trademarks of their respective owners.
Sena firmware is copyrighted and is **not** included: the app downloads it from Sena's servers
for your own device. Do not redistribute firmware files, modified or not.

Code: [MIT License](LICENSE).
