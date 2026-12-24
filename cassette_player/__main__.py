"""Starts the cassette player: reader, button, player, Wi-Fi watchdog and web page.

    python3 -m cassette_player [--port 80]

With CASSETTE_FAKE=1 it runs on a computer with stand-ins for the reader, Wi-Fi and Bluetooth,
and mpg123 plays through the computer's own speakers, to try the web page.
"""
import argparse
import shutil
import sys

from .bluetooth import Bluetooth, FakeBluetooth
from .config import DATA, FAKE, Settings
from .library import Library
from .player import Player
from .reader import FakeReader, Reader
from .web import serve
from .wifi import FakeWifi, Watchdog, Wifi


class App:
    pass


def start_button(gpio, on_press):
    try:
        from gpiozero import Button
    except ImportError:
        print("button: gpiozero is missing")
        return None
    try:
        button = Button(gpio, pull_up=True, bounce_time=0.05)
    except Exception as e:
        print(f"button: GPIO {gpio} unavailable: {e}")
        return None
    button.when_pressed = on_press
    print(f"button: GPIO {gpio}")
    return button


def main():
    parser = argparse.ArgumentParser(description="RFID cassette player")
    parser.add_argument("--port", type=int, default=80)
    args = parser.parse_args()
    if not shutil.which("mpg123"):
        sys.exit("mpg123 is missing; run install.sh")

    app = App()
    app.fake = FAKE
    app.settings = settings = Settings()
    app.library = library = Library()
    app.bluetooth = FakeBluetooth() if FAKE else Bluetooth()
    app.bluetooth.power_on()
    app.wifi = FakeWifi(settings) if FAKE else Wifi(settings)
    app.player = player = Player(settings, app.bluetooth, fake=FAKE)
    print(f"data: {DATA}" + ("  (test mode)" if FAKE else ""))

    def on_insert(uid):
        library.seen(uid)
        path = library.audio_path(uid)
        print(f"cassette in: {uid} {library.name(uid)}" + ("" if path else " (no MP3 yet)"))
        if path:
            library.played(uid)
            player.play(uid, path, resume=settings["resume"])

    def on_remove(uid):
        print(f"cassette out: {uid}")
        player.pause(uid)

    app.reader = (FakeReader if FAKE else Reader)(settings, on_insert, on_remove)
    app.reader.start()

    def on_button():
        # Only with a cassette in: taking it out pauses, and the button mustn't start it again
        uid = app.reader.current
        if not uid:
            print("button: no cassette in, ignored")
            return
        player.toggle(uid, library.audio_path(uid))

    app.button = None if FAKE else start_button(settings["button_gpio"], on_button)
    if not FAKE:
        Watchdog(app.wifi).start()
    serve(app, args.port)


if __name__ == "__main__":
    main()
