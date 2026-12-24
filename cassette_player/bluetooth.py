"""Bluetooth speakers, through bluetoothctl: scan, pair, connect, forget."""
import re
import subprocess
import threading
import time

MAC_RE = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m|\x01|\x02")
DEVICE_RE = re.compile(r"Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2}) (.*)")


def check_mac(mac):
    mac = (mac or "").upper()
    if not MAC_RE.match(mac):
        raise ValueError("not a Bluetooth address")
    return mac


def _ctl(*args, timeout=10, agent=False):
    """Runs one bluetoothctl command and returns its output.

    bluetoothctl's own --timeout makes it wait out the whole time even when the command is done
    (BlueZ 5.82: one `info` took 10 s instead of 0.06 s), so it's left off and the time limit is
    kept here instead."""
    command = ["bluetoothctl"]
    if agent:
        # Speakers pair without a PIN; this agent answers for them
        command += ["--agent", "NoInputNoOutput"]
    try:
        result = subprocess.run(command + list(args), capture_output=True, text=True, timeout=timeout,
                                stdin=subprocess.DEVNULL)
        return ANSI_RE.sub("", result.stdout + result.stderr)
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        return str(e)


class Bluetooth:
    def __init__(self):
        self._lock = threading.Lock()
        self.scanning = False
        self._cache = {}

    def power_on(self):
        _ctl("power", "on")

    def info(self, mac):
        out = _ctl("info", mac)
        return {
            "paired": "Paired: yes" in out,
            "connected": "Connected: yes" in out,
            "trusted": "Trusted: yes" in out,
            "audio": "Icon: audio" in out or "Audio Sink" in out,
        }

    def is_connected(self, mac, max_age=0):
        """Whether the speaker is connected; max_age lets the web page reuse a recent answer."""
        hit = self._cache.get(mac)
        if hit and time.time() - hit[0] < max_age:
            return hit[1]
        connected = self.info(mac)["connected"]
        self._cache[mac] = (time.time(), connected)
        return connected

    def devices(self):
        """Devices bluetoothctl knows, paired and audio ones first. Unnamed ones are left out."""
        found = []
        for mac, name in DEVICE_RE.findall(_ctl("devices")):
            name = name.strip()
            info = self.info(mac)
            if name.replace("-", ":") == mac and not info["paired"]:
                continue
            found.append({"mac": mac, "name": name, **info})
        return sorted(found, key=lambda d: (not d["paired"], not d["audio"], d["name"].lower()))

    def scan(self, seconds=12, want=None):
        """Looks for speakers, stopping early once `want` turns up.

        Classic Bluetooth only: speakers play over it, and a mixed scan spends most of its time on
        the phones and gadgets nearby (25 of them in one test) and can miss the speaker."""
        with self._lock:
            self.scanning = True
            scan = subprocess.Popen(["bluetoothctl", "--timeout", str(seconds), "scan", "bredr"],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            try:
                end = time.time() + seconds + 5
                while scan.poll() is None and time.time() < end:
                    time.sleep(1)
                    if want and f"Device {want} " in _ctl("devices"):
                        break
            finally:
                scan.terminate()
                scan.wait()
                self.scanning = False
        return self.devices()

    def pair(self, mac):
        if "not available" in _ctl("info", mac):
            # BlueZ forgets found devices 30 s after a scan; look for this one again
            self.scan(seconds=20, want=mac)
        out = _ctl("pair", mac, timeout=45, agent=True)
        if "Pairing successful" not in out and "AlreadyExists" not in out:
            raise RuntimeError(f"pairing failed: {out.strip().splitlines()[-1] if out.strip() else 'no answer'}")
        _ctl("trust", mac)
        return self.connect(mac)

    def connect(self, mac):
        out = _ctl("connect", mac, timeout=30)
        ok = "Connection successful" in out or self.info(mac)["connected"]
        self._cache[mac] = (time.time(), ok)
        if not ok:
            raise RuntimeError("couldn't connect; is the speaker on and nearby?")
        return True

    def ensure_connected(self, mac):
        if self.is_connected(mac):
            return True
        try:
            return self.connect(mac)
        except RuntimeError:
            return False

    def disconnect(self, mac):
        _ctl("disconnect", mac)
        self._cache.pop(mac, None)

    def remove(self, mac):
        _ctl("remove", mac)
        self._cache.pop(mac, None)


class FakeBluetooth:
    """Stand-in for trying the web page on a computer."""

    def __init__(self):
        self.scanning = False
        self._devices = {"11:22:33:44:55:66": {"name": "Kitchen Speaker", "paired": True, "connected": True,
                                                  "trusted": True, "audio": True}}

    def power_on(self):
        pass

    def is_connected(self, mac, max_age=0):
        return self._devices.get(mac, {}).get("connected", False)

    def devices(self):
        return sorted(({"mac": m, **d} for m, d in self._devices.items()),
                      key=lambda d: (not d["paired"], not d["audio"], d["name"].lower()))

    def scan(self, seconds=12):
        self.scanning = True
        time.sleep(2)
        self._devices.setdefault("AA:BB:CC:DD:EE:FF", {"name": "JBL Go 3", "paired": False, "connected": False,
                                                        "trusted": False, "audio": True})
        self._devices.setdefault("77:88:99:AA:BB:CC", {"name": "Someone's Phone", "paired": False,
                                                        "connected": False, "trusted": False, "audio": False})
        self.scanning = False
        return self.devices()

    def pair(self, mac):
        self._devices[mac].update(paired=True, trusted=True)
        return self.connect(mac)

    def connect(self, mac):
        for d in self._devices.values():
            d["connected"] = False
        self._devices[mac]["connected"] = True
        return True

    def ensure_connected(self, mac):
        return mac in self._devices and self.connect(mac)

    def disconnect(self, mac):
        self._devices[mac]["connected"] = False

    def remove(self, mac):
        self._devices.pop(mac, None)
