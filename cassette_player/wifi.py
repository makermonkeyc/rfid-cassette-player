"""Wi-Fi through NetworkManager (nmcli), and the player's own Wi-Fi when there's no network.

The watchdog starts the hotspot when the Pi can't join a known network: 60 s after starting up,
or 2 minutes after losing the network. On the hotspot the web page is at http://10.42.0.1, and
phones open it by themselves (every name resolves to the Pi, see install.sh). While nobody is
connected to the hotspot, it tries the known networks again every 5 minutes, so the player
finds the home network after a power cut where the router starts up slower than the Pi.
"""
import re
import subprocess
import threading
import time

IFACE = "wlan0"
HOTSPOT = "cassette-hotspot"
HOTSPOT_IP = "10.42.0.1"


def _nm(*args, timeout=20):
    try:
        r = subprocess.run(["nmcli", *args], capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except subprocess.TimeoutExpired:
        return 1, "", "timed out"
    except FileNotFoundError:
        return 1, "", "nmcli is missing"


def _fields(line):
    """Splits nmcli's terse output, where a ':' inside a value is written '\\:'."""
    return [f.replace("\\:", ":").replace("\\\\", "\\") for f in re.split(r"(?<!\\):", line)]


class Wifi:
    def __init__(self, settings):
        self.settings = settings
        self.busy = False
        self.message = ""
        self.networks = []
        self._cache = (0, None)

    def status(self, max_age=0):
        if self._cache[1] and time.time() - self._cache[0] < max_age:
            return self._cache[1]
        _, out, _ = _nm("-t", "-f", "GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS", "device", "show", IFACE)
        info = {}
        for line in out.splitlines():
            key, _, value = line.partition(":")
            info[key] = value
        connection = info.get("GENERAL.CONNECTION", "")
        connected = info.get("GENERAL.STATE", "").startswith("100")
        mode = "offline"
        ssid = ""
        if connected and connection == HOTSPOT:
            mode, ssid = "hotspot", self.settings["hotspot_ssid"]
        elif connected:
            mode = "client"
            _, out, _ = _nm("-t", "-f", "ACTIVE,SSID", "device", "wifi", "list", "--rescan", "no")
            ssid = next((f[1] for f in map(_fields, out.splitlines()) if len(f) > 1 and f[0] == "yes"), connection)
        status = {"mode": mode, "ssid": ssid, "ip": info.get("IP4.ADDRESS[1]", "").split("/")[0],
                  "busy": self.busy, "message": self.message}
        self._cache = (time.time(), status)
        return status

    def scan(self):
        """Networks in range, strongest first. On the hotspot a scan may not work; then the list
        from before the hotspot started is kept."""
        _, out, _ = _nm("-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list", "--rescan", "yes",
                        "ifname", IFACE, timeout=30)
        found = {}
        for f in map(_fields, out.splitlines()):
            if len(f) < 3 or not f[0] or f[0] == self.settings["hotspot_ssid"]:
                continue
            signal = int(f[1]) if f[1].isdigit() else 0
            if f[0] not in found or found[f[0]]["signal"] < signal:
                found[f[0]] = {"ssid": f[0], "signal": signal, "secure": f[2] not in ("", "--")}
        if found:
            self.networks = sorted(found.values(), key=lambda n: -n["signal"])
        return self.networks

    def saved(self):
        """Wi-Fi networks NetworkManager knows, by connection name."""
        _, out, _ = _nm("-t", "-f", "NAME,TYPE", "connection", "show")
        return [f[0] for f in map(_fields, out.splitlines())
                if len(f) > 1 and f[1] == "802-11-wireless" and f[0] != HOTSPOT]

    def forget(self, name):
        if name == HOTSPOT or name not in self.saved():
            raise ValueError("no such network")
        _nm("connection", "delete", name)

    def connect(self, ssid, password):
        """Joins a network in the background: the page asking for it may be on the hotspot,
        which goes away while the Pi tries."""
        if self.busy:
            raise RuntimeError("already busy with Wi-Fi")
        if not ssid:
            raise ValueError("pick a network")
        if password and not 8 <= len(password) <= 63:
            raise ValueError("Wi-Fi passwords have 8 to 63 characters")
        self.busy = True
        threading.Thread(target=self._connect, args=(ssid, password), daemon=True).start()

    def _connect(self, ssid, password):
        try:
            self.message = f"Joining {ssid}…"
            was_hotspot = self.status()["mode"] == "hotspot"
            _nm("connection", "delete", ssid)
            args = ["connection", "add", "type", "wifi", "ifname", IFACE, "con-name", ssid, "ssid", ssid,
                    "connection.autoconnect", "yes"]
            if password:
                args += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
            _nm(*args)
            if was_hotspot:
                _nm("connection", "down", HOTSPOT)
                time.sleep(2)
            code, out, err = _nm("--wait", "40", "connection", "up", ssid, timeout=60)
            if code == 0:
                self.message = f"Connected to {ssid}"
            else:
                _nm("connection", "delete", ssid)
                self.message = f"Couldn't join {ssid}; check the password"
                if was_hotspot:
                    self.start_hotspot()
        finally:
            self.busy = False
            self._cache = (0, None)

    def _hotspot_profile(self):
        ssid, password = self.settings["hotspot_ssid"], self.settings["hotspot_password"]
        _, out, _ = _nm("-t", "-f", "NAME", "connection", "show")
        if HOTSPOT in out.splitlines():
            _nm("connection", "modify", HOTSPOT, "802-11-wireless.ssid", ssid, "wifi-sec.psk", password)
            return
        # WPA2 with CCMP and PMF off: what phones join reliably on the Pi's Wi-Fi chip
        _nm("connection", "add", "type", "wifi", "ifname", IFACE, "con-name", HOTSPOT, "ssid", ssid,
            "connection.autoconnect", "no", "802-11-wireless.mode", "ap", "802-11-wireless.band", "bg",
            "802-11-wireless.channel", "6", "ipv4.method", "shared", "ipv4.addresses", f"{HOTSPOT_IP}/24",
            "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password, "wifi-sec.proto", "rsn",
            "wifi-sec.pairwise", "ccmp", "wifi-sec.group", "ccmp", "wifi-sec.pmf", "disable")

    def start_hotspot(self):
        self._hotspot_profile()
        code, _, err = _nm("--wait", "30", "connection", "up", HOTSPOT, timeout=45)
        self._cache = (0, None)
        if code != 0:
            self.message = f"Couldn't start the player's own Wi-Fi: {err}"
        return code == 0

    def hotspot_in_background(self):
        if self.busy:
            raise RuntimeError("already busy with Wi-Fi")
        self.busy = True

        def run():
            try:
                self.scan()
                self.message = "Started the player's own Wi-Fi"
                self.start_hotspot()
            finally:
                self.busy = False
        threading.Thread(target=run, daemon=True).start()

    def hotspot_clients(self):
        try:
            out = subprocess.run(["iw", "dev", IFACE, "station", "dump"], capture_output=True, text=True,
                                 timeout=10).stdout
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return 0
        return out.count("Station ")

    def retry_saved(self):
        """Leaves the hotspot to look for a known network; comes back if none answers."""
        self.busy = True
        try:
            _nm("connection", "down", HOTSPOT)
            time.sleep(2)
            code, _, _ = _nm("--wait", "40", "device", "connect", IFACE, timeout=60)
            self._cache = (0, None)
            if code != 0 or self.status()["mode"] != "client":
                self.scan()
                self.start_hotspot()
        finally:
            self.busy = False


class Watchdog(threading.Thread):
    BOOT_WAIT = 60
    LOST_WAIT = 120
    RETRY_EVERY = 300

    def __init__(self, wifi):
        super().__init__(daemon=True)
        self.wifi = wifi

    def run(self):
        started = time.time()
        offline_since = None
        hotspot_since = None
        while True:
            time.sleep(10)
            if self.wifi.busy:
                continue
            mode = self.wifi.status()["mode"]
            now = time.time()
            if mode == "client":
                offline_since = hotspot_since = None
            elif mode == "hotspot":
                hotspot_since = hotspot_since or now
                if (now - hotspot_since > self.RETRY_EVERY and self.wifi.saved()
                        and self.wifi.hotspot_clients() == 0):
                    print("wifi: nobody on the hotspot; looking for a known network")
                    self.wifi.retry_saved()
                    hotspot_since = now
            else:
                offline_since = offline_since or now
                wait = self.BOOT_WAIT if now - started < self.BOOT_WAIT + 30 else self.LOST_WAIT
                if now - offline_since > wait:
                    print("wifi: no network; starting the player's own Wi-Fi")
                    self.wifi.scan()
                    self.wifi.start_hotspot()
                    hotspot_since = now


class FakeWifi:
    """Stand-in for trying the web page on a computer."""

    def __init__(self, settings):
        self.settings = settings
        self.busy = False
        self.message = ""
        self.mode = "client"
        self.ssid = "Home Wi-Fi"
        self.networks = [{"ssid": "Home Wi-Fi", "signal": 82, "secure": True},
                         {"ssid": "Neighbour 5G", "signal": 40, "secure": True},
                         {"ssid": "Cafe Free", "signal": 22, "secure": False}]
        self._saved = ["Home Wi-Fi"]

    def status(self, max_age=0):
        ip = HOTSPOT_IP if self.mode == "hotspot" else "192.168.1.50"
        ssid = self.settings["hotspot_ssid"] if self.mode == "hotspot" else self.ssid
        return {"mode": self.mode, "ssid": ssid, "ip": ip, "busy": self.busy, "message": self.message}

    def scan(self):
        return self.networks

    def saved(self):
        return list(self._saved)

    def forget(self, name):
        self._saved.remove(name)

    def connect(self, ssid, password):
        self.mode, self.ssid = "client", ssid
        if ssid not in self._saved:
            self._saved.append(ssid)
        self.message = f"Connected to {ssid}"

    def hotspot_in_background(self):
        self.mode = "hotspot"
        self.message = "Started the player's own Wi-Fi"
