"""Tests für dmsena/updater.py – kein Netz, kein echtes AppImage."""
import hashlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dmsena import updater as up  # noqa: E402

URL = f"https://github.com/{up.REPO}/releases/download/v0.1.0-beta.4/Device-Manager-for-Sena-0.1.0-beta.4-x86_64.AppImage"


def script(version, code=0):
    return f"#!/bin/sh\necho dmsena {version}\nexit {code}\n".encode()


def answer(data, tag="v0.1.0-beta.4", url=URL, **over):
    asset = {"name": url.rsplit("/", 1)[-1], "size": len(data), "browser_download_url": url,
             "digest": "sha256:" + hashlib.sha256(data).hexdigest(), **over}
    return {"tag_name": tag, "body": "Neu", "assets": [{"name": "x.zip", "size": 1}, asset]}


def server(api, data=b""):
    def request(url, method, timeout):
        return io.BytesIO(json.dumps(api).encode() if url == up.API_URL else data)
    return mock.patch.object(up.fs, "_request", request)


class TestVersion(unittest.TestCase):
    def test_order(self):
        v = ["0.1.0-beta.3", "v0.1.0-beta.4", "0.1.0-beta.10", "0.1.0-rc.1", "0.1.0", "0.1.1-beta.1", "0.2.0"]
        self.assertEqual(sorted(reversed(v), key=up.version_key), v)
        self.assertEqual(up.version_key("0.1.0b4"), up.version_key("0.1.0-beta.4"))
        self.assertIsNone(up.version_key("neueste"))

    def test_check(self):
        with server(answer(b"x")):
            self.assertEqual(up.check("0.1.0-beta.3").url, URL)
            self.assertIsNone(up.check("0.1.0-beta.4"))
            self.assertIsNone(up.check("0.1.0"))
        for bad in ({}, {"tag_name": "x"}):
            with server(bad), self.assertRaises(up.UpdateError):
                up.check("0.1.0-beta.3")

    def test_only_own_verifiable_files(self):
        for over in ({"url": "https://example.com/Device-Manager-for-Sena-x86_64.AppImage"}, {"digest": None}, {"digest": "md5:1"}):
            self.assertIsNone(up.parse_release(answer(b"x", **over)).url, over)


@unittest.skipUnless(sys.platform.startswith("linux"), "nur Linux")
class TestInstall(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.app = self.dir / "Device-Manager-for-Sena.AppImage"
        self.app.write_bytes(b"alt")
        self.app.chmod(0o755)

    def run_with(self, data, sent=None, **over):
        rel = up.parse_release(answer(data, **over))
        with server({}, data if sent is None else sent):
            return up.install(rel, str(self.app))

    def assert_untouched(self):
        self.assertEqual(self.app.read_bytes(), b"alt")
        self.assertEqual(os.listdir(self.dir), ["Device-Manager-for-Sena.AppImage"])

    def test_success(self):
        new = script("0.1.0-beta.4")
        self.run_with(new)
        self.assertEqual(self.app.read_bytes(), new)
        self.assertEqual(self.app.stat().st_mode & 0o777, 0o755)
        self.assertEqual(os.listdir(self.dir), ["Device-Manager-for-Sena.AppImage"])

    def test_failures_leave_old_version(self):
        good = script("0.1.0-beta.4")
        cases = [(good, good[:-1]), (good, good[:-1] + b"X"),                       # Größe, Inhalt
                 (script("0.1.0-beta.4", 1), None), (script("0.1.0-beta.40"), None), (b"\x7fELF kaputt", None)]
        for data, sent in cases:
            with self.assertRaises(up.UpdateError):
                self.run_with(data, sent)
            self.assert_untouched()

    def test_path(self):
        with mock.patch.object(up.platform, "machine", lambda: "x86_64"):
            with mock.patch.dict(os.environ, {"APPIMAGE": str(self.app)}):
                self.assertEqual(up.appimage_path(), os.path.realpath(self.app))
                with mock.patch.object(os, "access", lambda *a: False):
                    self.assertIsNone(up.appimage_path())
            with mock.patch.dict(os.environ):
                os.environ.pop("APPIMAGE", None)
                self.assertIsNone(up.appimage_path())


if __name__ == "__main__":
    unittest.main()
