"""Grafische Oberfläche im Browserfenster – nur Python-Standardbibliothek.

Läuft auf praktisch jeder Linux-Distribution: nötig sind nur Python 3 und
irgendein Browser. Mit Chromium/Chrome/Brave/Edge/Vivaldi öffnet sie sich als
eigenes App-Fenster, sonst im Standardbrowser.

Sicherheit: Der Server lauscht nur auf 127.0.0.1. Jede API-Anfrage braucht ein
zufälliges Token (Header `X-OpenSena-Token` oder `?t=`), und der Host-Header muss
127.0.0.1/localhost mit dem richtigen Port sein (Schutz gegen fremde Webseiten
und DNS-Rebinding). Es wird nichts auf ein Gerät geschrieben.
"""
from __future__ import annotations

import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

from . import firmware_server as fs
from . import hid30k, vp
from .promptedit import EditError, PromptSession

from .appcore import (CACHE, MODELS, PID_TO_MODEL, PROJECT, UDEV_DIRS, UDEV_RULE,  # noqa: F401
                      App, AppError as ApiError, wav_bytes)

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webgui_page.html")
MAX_UPLOAD = 64 << 20
IDLE_EXIT_S = 180          # Seite zu? Nach 3 min ohne Lebenszeichen beenden


# =============================================================================
# HTTP
# =============================================================================
class Handler(BaseHTTPRequestHandler):
    server_version = "opensena"
    app: App
    token: str
    port: int

    def log_message(self, fmt, *args):                 # leise
        if os.environ.get("OPENSENA_GUI_DEBUG"):
            sys.stderr.write("gui: " + fmt % args + "\n")

    # --- Hilfen ----------------------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str, extra: Optional[dict] = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, status: int = 200):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}")

    def _token_ok(self, query: dict) -> bool:
        given = self.headers.get("X-OpenSena-Token") or (query.get("t") or [""])[0]
        return secrets.compare_digest(given, self.token)

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_UPLOAD:
            raise ApiError("Datei zu groß", 413)
        return self.rfile.read(n) if n else b""

    def _jbody(self) -> dict:
        raw = self._body()
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            raise ApiError("Ungültiges JSON") from None

    # --- Verteilen ---------------------------------------------------------------
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method: str):
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        if not self._host_ok():
            return self._send(403, b"Falscher Host", "text/plain; charset=utf-8")
        if method == "GET" and url.path in ("/", "/index.html"):
            with open(PAGE, "rb") as fh:
                page = fh.read()
            return self._send(200, page, "text/html; charset=utf-8", {
                "Content-Security-Policy":
                    "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                    "script-src 'self' 'unsafe-inline'; media-src 'self' blob:; img-src 'self' data:; "
                    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})
        if not url.path.startswith("/api/"):
            return self._send(404, b"Nicht gefunden", "text/plain; charset=utf-8")
        if not self._token_ok(query):
            return self._json({"error": "Zugriff verweigert (Token fehlt)."}, 403)
        if method == "POST" and self.headers.get("Origin") not in (
                None, f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"):
            return self._json({"error": "Fremde Herkunft"}, 403)
        self.app.last_seen = time.time()
        try:
            self._api(method, url.path[5:], query)
        except ApiError as exc:
            self._json({"error": str(exc)}, exc.status)
        except Exception as exc:
            if os.environ.get("OPENSENA_GUI_DEBUG"):
                traceback.print_exc()
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def _q(self, query, key, default=None):
        v = query.get(key)
        return v[0] if v else default

    def _api(self, method: str, name: str, query: dict):
        app = self.app
        if method == "GET" and name == "ping":
            return self._json({"ok": True})
        if method == "GET" and name == "state":
            s = app.session
            return self._json({
                "model": app.model,
                "models": [{"key": k, "name": v[0], "pid": v[1]} for k, v in MODELS.items()],
                "firmware": s.info() if s else None,
                "replacements": [r.to_dict() for r in s.replacements.values()] if s else [],
                "cache": [{k: v for k, v in c.items() if k != "mtime"} for c in app.cached_images()],
                "languages": {k: vp.LANGUAGES.get(k, k) for k in (s.languages() if s else [])},
                "server_languages": list(fs.LANGUAGES),
                "ffmpeg": bool(vp.find_ffmpeg()),
                "flash_enabled": False,
            })
        if method == "POST" and name == "model":
            key = self._jbody().get("model")
            if key not in MODELS:
                raise ApiError("Unbekanntes Modell")
            with app.lock:
                app.model = key
                s = app.session
                if s is None or s.model_pid != MODELS[key][1]:
                    app.session = None
                    app.autoload()
            return self._json({"model": app.model})
        if method == "GET" and name == "devices":
            return self._json(app.devices())
        if method == "GET" and name == "check":
            return self._json(app.check(self._q(query, "model", app.model), self._q(query, "language")))
        if method == "POST" and name == "download":
            b = self._jbody()
            return self._json({"job": app.start_download(b.get("model", app.model), b.get("language"))})
        if method == "GET" and name == "job":
            job = app.jobs.get(self._q(query, "id", ""))
            if not job:
                raise ApiError("Unbekannter Auftrag", 404)
            return self._json(job)
        if method == "POST" and name == "load":
            path = self._jbody().get("path", "")
            allowed = {c["path"] for c in app.cached_images()}
            if path not in allowed:
                raise ApiError("Nur Dateien aus dem Firmware-Cache können so geladen werden.", 403)
            return self._json(app.load(path))
        if method == "POST" and name == "upload":
            body = self._body()
            name_ = os.path.basename(urllib.parse.unquote(self.headers.get("X-Filename") or "firmware.img"))
            if not name_.endswith(".img"):
                name_ += ".img"
            try:
                PromptSession(body)                    # erst prüfen, dann speichern
            except (hid30k.Hid30kError, vp.VpError, EditError) as exc:
                raise ApiError(f"Keine gültige Firmware-Datei: {exc}") from exc
            d = os.path.join(app.cache_dir, "eigene")
            os.makedirs(d, exist_ok=True)
            dest = os.path.join(d, name_)
            with open(dest + ".part", "wb") as fh:
                fh.write(body)
            os.replace(dest + ".part", dest)
            return self._json(app.load(dest))
        if method == "GET" and name == "plan":
            return self._json(app.plan())
        if method == "GET" and name == "prompts":
            s = app.need_session()
            try:
                return self._json({"rows": s.rows(self._q(query, "lang", "EN"))})
            except EditError as exc:
                raise ApiError(str(exc)) from exc
        if method == "GET" and name == "audio":
            s = app.need_session()
            lang, num = self._q(query, "lang", ""), int(self._q(query, "num", "-1"))
            try:
                samples = (s.new_samples(lang, num) if self._q(query, "which") == "new"
                           else s.original_samples(lang, num))
            except EditError as exc:
                raise ApiError(str(exc), 404) from exc
            return self._send(200, wav_bytes(samples), "audio/wav")
        if method == "POST" and name == "replace":
            lang, num = self._q(query, "lang", ""), int(self._q(query, "num", "-1"))
            rep = app.replace(lang, num, self._body(),
                              urllib.parse.unquote(self.headers.get("X-Filename") or "sound"),
                              trim=self._q(query, "trim", "1") == "1",
                              gain=float(self._q(query, "gain", "0")),
                              all_languages=self._q(query, "all", "0") == "1")
            return self._json(rep)
        if method == "POST" and name == "undo":
            b = self._jbody()
            s = app.need_session()
            with app.lock:
                if b.get("all"):
                    s.clear()
                else:
                    try:
                        s.remove(b.get("lang", ""), int(b.get("num", -1)))
                    except EditError as exc:
                        raise ApiError(str(exc)) from exc
            return self._json({"ok": True})
        if method == "GET" and name == "export":
            s = app.need_session()
            lang = self._q(query, "lang", "EN")
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for row in s.rows(lang):
                    z.writestr(f"{lang}/{row['num']}.wav", wav_bytes(s.original_samples(lang, row["num"])))
            name_ = f"ansagen-{lang}-{(s.info().get('version') or 'vp')}.zip"
            return self._send(200, buf.getvalue(), "application/zip",
                              {"Content-Disposition": f'attachment; filename="{name_}"'})
        if method == "GET" and name == "build":
            s = app.need_session()
            if not s.replacements:
                raise ApiError("Noch keine Ansage ersetzt.")
            with app.lock:
                try:
                    out = s.build()
                except (vp.VpError, hid30k.Hid30kError) as exc:
                    raise ApiError(f"Bauen fehlgeschlagen: {exc}") from exc
                report = s.build_report(out)
            name_ = s.output_name()
            return self._send(200, out, "application/octet-stream", {
                "Content-Disposition": f'attachment; filename="{name_}"',
                "X-OpenSena-Report": json.dumps(report)})
        if method == "POST" and name == "quit":
            self._json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        raise ApiError(f"Unbekannte Anfrage {method} /api/{name}", 404)


def make_server(app: App, *, port: int = 0, token: Optional[str] = None):
    token = token or secrets.token_urlsafe(24)
    handler = type("BoundHandler", (Handler,), {"app": app, "token": token, "port": 0})
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    srv.daemon_threads = True
    handler.port = srv.server_address[1]
    url = f"http://127.0.0.1:{handler.port}/?t={token}"
    return srv, url, token


APP_BROWSERS = ("chromium", "chromium-browser", "google-chrome-stable", "google-chrome",
                "brave", "brave-browser", "microsoft-edge-stable", "microsoft-edge", "vivaldi-stable",
                "vivaldi")


def open_window(url: str) -> str:
    """Öffnet die Oberfläche als App-Fenster, wenn ein Chromium-Browser da ist."""
    for exe in APP_BROWSERS:
        path = shutil.which(exe)
        if path:
            profile = os.path.join(CACHE, "browser-profile")
            os.makedirs(profile, exist_ok=True)
            subprocess.Popen([path, f"--app={url}", f"--user-data-dir={profile}",
                              "--no-first-run", "--no-default-browser-check",
                              "--window-size=1100,820"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return f"App-Fenster ({exe})"
    webbrowser.open(url, new=1)
    return "Standardbrowser"


def _watchdog(srv, app: App):
    while True:
        time.sleep(15)
        if app.last_seen and time.time() - app.last_seen > IDLE_EXIT_S:
            srv.shutdown()
            return


def run(*, port: int = 0, open_browser: bool = True, token: Optional[str] = None,
        idle_exit: bool = True) -> int:
    app = App()
    srv, url, _ = make_server(app, port=port, token=token)
    print(f"opensena Oberfläche läuft: {url}")
    print("Beenden: Knopf „Beenden“ in der Oberfläche oder Strg+C hier.")
    if open_browser:
        print(f"Geöffnet im {open_window(url)}.")
    if idle_exit:
        threading.Thread(target=_watchdog, args=(srv, app), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


from .appcore import DESKTOP_ENTRY, install_desktop_entry  # noqa: E402,F401  (alter Ort)
