"""Settings, kept in <data>/settings.json and changed from the web page.

CASSETTE_DATA sets the data folder (default /var/lib/cassette-player). CASSETTE_FAKE=1 swaps the
reader, Wi-Fi and Bluetooth for stand-ins, to try the web page on a computer without a Pi.
"""
import json
import os
import threading
from pathlib import Path

DATA = Path(os.environ.get("CASSETTE_DATA", "/var/lib/cassette-player"))
FAKE = os.environ.get("CASSETTE_FAKE") == "1"

DEFAULTS = {
    # The player's own Wi-Fi, started when it can't join a known network
    "hotspot_ssid": "Cassette Player",
    "hotspot_password": "cassette",
    # Bluetooth speaker the music goes to, by address; set on the Speaker tab
    "speaker": "",
    "speaker_name": "",
    "volume": 80,
    # PN532 wiring: "i2c" (SDA, SCL) or "spi" (SCK, MOSI, MISO and a chip-select pin)
    "reader": "i2c",
    "spi_cs_gpio": 5,
    # Play/pause button between this GPIO and ground
    "button_gpio": 17,
    # Taking a cassette out pauses it; putting the same one back carries on where it stopped
    "resume": True,
}

# Settings that only take effect after a restart
RESTART_KEYS = {"reader", "spi_cs_gpio", "button_gpio"}


class Settings:
    def __init__(self):
        self._lock = threading.Lock()
        self._path = DATA / "settings.json"
        self._values = dict(DEFAULTS)
        if self._path.exists():
            try:
                self._values.update(json.loads(self._path.read_text()))
            except ValueError:
                print("settings.json is unreadable; using defaults")

    def __getitem__(self, key):
        with self._lock:
            return self._values[key]

    def all(self):
        with self._lock:
            return dict(self._values)

    def update(self, changes):
        """Checks and saves changes; returns the keys that need a restart."""
        clean = {}
        for key, value in changes.items():
            if key not in DEFAULTS:
                raise ValueError(f"unknown setting {key}")
            kind = type(DEFAULTS[key])
            if kind is bool:
                value = bool(value)
            elif kind is int:
                value = int(value)
            else:
                value = str(value).strip()
            clean[key] = value
        if "volume" in clean:
            clean["volume"] = max(0, min(100, clean["volume"]))
        if "reader" in clean and clean["reader"] not in ("i2c", "spi"):
            raise ValueError("reader must be i2c or spi")
        if "hotspot_password" in clean and not 8 <= len(clean["hotspot_password"]) <= 63:
            raise ValueError("the hotspot password needs 8 to 63 characters")
        if "hotspot_ssid" in clean and not 1 <= len(clean["hotspot_ssid"]) <= 32:
            raise ValueError("the hotspot name needs 1 to 32 characters")
        with self._lock:
            changed = {k for k, v in clean.items() if self._values.get(k) != v}
            self._values.update(clean)
            write_json(self._path, self._values)
        return sorted(changed & RESTART_KEYS)


def write_json(path, value):
    """Writes through a temporary file, so a power cut can't leave half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2))
    os.replace(tmp, path)
