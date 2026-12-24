"""The web page and its JSON API, on Python's own HTTP server.

MP3 uploads come as the raw body of a PUT and go to disk in pieces, so a big audiobook doesn't
have to fit in the Pi Zero's memory.
"""
import json
import os
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .bluetooth import check_mac
from .library import UID_RE
from .wifi import HOTSPOT_IP

STATIC = Path(__file__).parent / "static"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css",
         ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}


def route(method, pattern):
    """Marks an Api method as the handler for a method and path."""
    def mark(fn):
        fn.route = (method, pattern)
        return fn
    return mark


class HttpError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Api:
    """Every route the page uses; app holds the settings, library, player, reader, Wi-Fi and
    Bluetooth objects."""

    def __init__(self, app):
        self.app = app
        self.routes = []
        for name in dir(self):
            fn = getattr(self, name)
            if hasattr(fn, "route"):
                method, pattern = fn.route
                self.routes.append((method, re.compile(f"^{pattern}$"), fn))

    def find(self, method, path):
        for m, pattern, fn in self.routes:
            match = pattern.match(path)
            if m == method and match:
                return fn, match.groups()
        return None, None

    def _tag(self, uid):
        if not UID_RE.match(uid) or not self.app.library.known(uid):
            raise HttpError(404, "no such cassette")
        return uid

    # --- state ---------------------------------------------------------------------------

    @route("GET", "/api/state")
    def state(self, body):
        a = self.app
        mac = a.settings["speaker"]
        player = a.player.status()
        player["title"] = a.library.title(player["uid"]) if player["uid"] else ""
        return {
            "player": player,
            "volume": a.settings["volume"],
            "reader": {"status": a.reader.status, "current": a.reader.current},
            "recent": a.library.recent(),
            "music_count": len(a.library.music()),
            "wifi": a.wifi.status(max_age=5),
            "speaker": {"mac": mac, "name": a.settings["speaker_name"],
                        "connected": bool(mac) and a.bluetooth.is_connected(mac, max_age=10)},
            "test_mode": a.fake,
        }

    # --- cassettes -------------------------------------------------------------------------

    @route("GET", "/api/library")
    def library(self, body):
        return {"music": self.app.library.music(), "storage": self.app.library.storage()}

    @route("PUT", "/api/tags/([0-9A-F]+)/audio")
    def upload(self, body, uid):
        raise AssertionError("handled by the request handler, which streams the body")

    @route("DELETE", "/api/tags/([0-9A-F]+)/audio")
    def delete_audio(self, body, uid):
        self.app.player.forget(self._tag(uid))
        self.app.library.delete_audio(uid)
        return {"ok": True}

    @route("DELETE", "/api/tags/([0-9A-F]+)")
    def forget_tag(self, body, uid):
        self.app.player.forget(self._tag(uid))
        self.app.library.forget(uid)
        return {"ok": True}

    @route("POST", "/api/tags/([0-9A-F]+)/name")
    def rename(self, body, uid):
        self.app.library.rename(self._tag(uid), str(body.get("name", "")))
        return {"ok": True}

    @route("POST", "/api/tags/([0-9A-F]+)/play")
    def play(self, body, uid):
        path = self.app.library.audio_path(self._tag(uid))
        if not path:
            raise HttpError(400, "this cassette has no MP3 yet")
        self.app.library.played(uid)
        threading.Thread(target=self.app.player.play, args=(uid, path, False), daemon=True).start()
        return {"ok": True}

    # --- player ----------------------------------------------------------------------------

    @route("POST", "/api/player/toggle")
    def toggle(self, body):
        current = self.app.reader.current
        path = self.app.library.audio_path(current) if current else None
        threading.Thread(target=self.app.player.toggle, args=(current, path), daemon=True).start()
        return {"ok": True}

    @route("POST", "/api/player/stop")
    def stop(self, body):
        self.app.player.stop()
        return {"ok": True}

    @route("POST", "/api/player/volume")
    def volume(self, body):
        self.app.settings.update({"volume": body.get("volume", 80)})
        self.app.player.set_volume(self.app.settings["volume"])
        return {"ok": True}

    # --- Wi-Fi -----------------------------------------------------------------------------

    @route("GET", "/api/wifi")
    def wifi(self, body):
        w = self.app.wifi
        return {"status": w.status(), "networks": w.networks, "saved": w.saved(),
                "hotspot": {"ssid": self.app.settings["hotspot_ssid"], "ip": HOTSPOT_IP}}

    @route("POST", "/api/wifi/scan")
    def wifi_scan(self, body):
        if self.app.wifi.busy:
            raise HttpError(409, "busy with Wi-Fi, try again in a minute")
        return {"networks": self.app.wifi.scan()}

    @route("POST", "/api/wifi/connect")
    def wifi_connect(self, body):
        self.app.wifi.connect(str(body.get("ssid", "")).strip(), str(body.get("password", "")))
        return {"ok": True}

    @route("POST", "/api/wifi/forget")
    def wifi_forget(self, body):
        self.app.wifi.forget(str(body.get("name", "")))
        return {"ok": True}

    @route("POST", "/api/wifi/hotspot")
    def wifi_hotspot(self, body):
        self.app.wifi.hotspot_in_background()
        return {"ok": True}

    # --- Bluetooth -------------------------------------------------------------------------

    @route("GET", "/api/bluetooth")
    def bluetooth(self, body):
        return {"devices": self.app.bluetooth.devices(), "scanning": self.app.bluetooth.scanning,
                "speaker": self.app.settings["speaker"]}

    @route("POST", "/api/bluetooth/scan")
    def bluetooth_scan(self, body):
        return {"devices": self.app.bluetooth.scan()}

    def _use(self, mac, name):
        self.app.settings.update({"speaker": mac, "speaker_name": name})
        threading.Thread(target=self.app.player.speaker_changed, daemon=True).start()

    @route("POST", "/api/bluetooth/pair")
    def bluetooth_pair(self, body):
        mac = check_mac(body.get("mac"))
        self.app.bluetooth.pair(mac)
        self._use(mac, str(body.get("name", "")))
        return {"ok": True}

    @route("POST", "/api/bluetooth/connect")
    def bluetooth_connect(self, body):
        mac = check_mac(body.get("mac"))
        self.app.bluetooth.connect(mac)
        self._use(mac, str(body.get("name", "")))
        return {"ok": True}

    @route("POST", "/api/bluetooth/disconnect")
    def bluetooth_disconnect(self, body):
        self.app.bluetooth.disconnect(check_mac(body.get("mac")))
        return {"ok": True}

    @route("POST", "/api/bluetooth/remove")
    def bluetooth_remove(self, body):
        mac = check_mac(body.get("mac"))
        self.app.bluetooth.remove(mac)
        if self.app.settings["speaker"] == mac:
            self._use("", "")
        return {"ok": True}

    # --- settings --------------------------------------------------------------------------

    @route("GET", "/api/settings")
    def settings(self, body):
        return self.app.settings.all()

    @route("POST", "/api/settings")
    def save_settings(self, body):
        body = {k: v for k, v in body.items() if k not in ("speaker", "speaker_name", "volume")}
        restart = self.app.settings.update(body)
        return {"ok": True, "restart": restart}

    @route("POST", "/api/restart")
    def restart(self, body):
        # systemd starts the service again
        threading.Timer(1, lambda: os._exit(0)).start()
        return {"ok": True}

    # --- test mode only: stand-ins for putting a cassette in and taking it out -------------

    @route("POST", "/api/test/insert")
    def test_insert(self, body):
        if not self.app.fake:
            raise HttpError(404, "only in test mode")
        uid = str(body.get("uid", "")).upper()
        if not UID_RE.match(uid):
            raise HttpError(400, "a UID is 8 to 20 hex digits")
        self.app.reader.insert(uid)
        return {"ok": True}

    @route("POST", "/api/test/remove")
    def test_remove(self, body):
        if not self.app.fake:
            raise HttpError(404, "only in test mode")
        self.app.reader.remove()
        return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    api = None
    server_version = "CassettePlayer"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, content_type, extra=()):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, value):
        self._send(code, json.dumps(value).encode(), "application/json")

    def _captive(self):
        """On the hotspot, phones check a known site to see if they're online; answering with
        the page makes them open it."""
        if self.api.app.wifi.status(max_age=5)["mode"] != "hotspot":
            return False
        host = (self.headers.get("Host") or "").split(":")[0]
        if host in ("", HOTSPOT_IP, "localhost", "127.0.0.1") or host.endswith(".local"):
            return False
        self.send_response(302)
        self.send_header("Location", f"http://{HOTSPOT_IP}/")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return True

    def _static(self, path):
        name = "index.html" if path in ("/", "/index.html") else path[len("/static/"):]
        file = (STATIC / name).resolve()
        if STATIC.resolve() not in file.parents or not file.is_file():
            return self._json(404, {"error": "not found"})
        self._send(200, file.read_bytes(), TYPES.get(file.suffix, "application/octet-stream"))

    def _handle(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
            if self._captive():
                return
            if self.command in ("GET", "HEAD") and (path in ("/", "/index.html") or path.startswith("/static/")):
                return self._static(path)
            fn, args = self.api.find(self.command, path)
            if not fn:
                return self._json(404, {"error": "not found"})
            if fn.__name__ == "upload":
                return self._upload(*args)
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            self._json(200, fn(body, *args))
        except HttpError as e:
            self._json(e.code, {"error": str(e)})
        except (ValueError, KeyError, RuntimeError) as e:
            self._json(400, {"error": str(e)})
        except Exception as e:
            print("web:", repr(e))
            self._json(500, {"error": "something went wrong; see the log"})

    def _upload(self, uid):
        app = self.api.app
        if not UID_RE.match(uid) or not app.library.known(uid):
            raise HttpError(404, "no such cassette")
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            raise HttpError(411, "empty upload")
        name = urllib.parse.unquote(self.headers.get("X-Filename") or "audio.mp3")
        if not name.lower().endswith(".mp3"):
            raise HttpError(415, "only MP3 files")
        app.player.forget(uid)
        app.library.save_audio(uid, self.rfile, length, name)
        print(f"web: new MP3 for {uid}: {name} ({length // 1024} KB)")
        self._json(200, {"ok": True})

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = _handle


def serve(app, port):
    Handler.api = Api(app)
    server = ThreadingHTTPServer(("", port), Handler)
    server.daemon_threads = True
    print(f"web: http://0.0.0.0:{port}/")
    server.serve_forever()
