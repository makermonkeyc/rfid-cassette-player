# Cassette player: the Pi side

Runs on a Raspberry Pi Zero 2 W inside the printed player. A PN532 reads the Bambu spool tag in
each cassette, and the cassette's MP3 plays on a Bluetooth speaker. Everything is set up on a web
page:

- **History:** the last 10 cassettes put in, each with its own MP3. You can name them, and
  upload an MP3 or replace the one already there.
- **Library:** every cassette that has an MP3, however long ago it was last put in. It shows when
  each was last played, has a search box, and shows how much of the SD card the music uses.
- **Speaker:** scans for Bluetooth speakers, pairs one and connects it.
- **Settings:** Wi-Fi, the player's own Wi-Fi, volume, resuming, and the wiring.
  - Wi-Fi joins a network. When the Pi can't find one it knows, it starts its own Wi-Fi
    (default name **Cassette Player**, password **cassette**), and the page is at
    http://10.42.0.1. Phones usually open it by themselves, on Settings.

How it plays:
- Putting a cassette in plays its MP3, and taking it out pauses.
- Putting the same cassette back carries on where it stopped (this can be turned off in Settings).
- The red button pauses and plays the cassette that's in. With no cassette in, it does nothing.

## Wiring

PN532: set its two DIP switches to I2C (1 on, 2 off). It's 4 jumper wires. Some boards label
the same four pins GND, VCC, TXD, RXD on one side: TXD is SDA and RXD is SCL.

| PN532 | Pi pin |
|---|---|
| VCC | 1 (3.3 V) |
| GND | 6 |
| SDA | 3 (GPIO 2) |
| SCL | 5 (GPIO 3) |

Play/pause button: one leg to pin 11 (GPIO 17) and the other to pin 9 (GND).

If the reader turns out flaky over I2C (the Pi's I2C doesn't like the PN532 stretching the
clock), switch to SPI. Set the DIP switches to 1 off, 2 on, choose SPI under Settings, and wire:

| PN532 | Pi pin |
|---|---|
| VCC | 17 (3.3 V) |
| GND | 20 |
| SCK | 23 (GPIO 11) |
| MISO | 21 (GPIO 9) |
| MOSI | 19 (GPIO 10) |
| SS | 29 (GPIO 5) |

## Installing

1. Use Raspberry Pi Imager to write **Raspberry Pi OS Lite (64-bit)** to the SD card. Use Lite,
   not the desktop: the desktop's sound system takes over Bluetooth audio. In Imager's settings:
   - set a hostname, e.g. `cassette`
   - your Wi-Fi and its country
   - turn on SSH
2. Log in to the Pi with the user name you set in Imager, download this repository and run the
   installer:

   ```sh
   ssh you@cassette.local
   sudo apt install -y git
   git clone https://github.com/makermonkeyc/rfid-cassette-player.git
   cd rfid-cassette-player && sudo bash install.sh && sudo reboot
   ```
3. Open **http://cassette.local** and set it up:
   - **Speaker:** put the speaker in pairing mode, Scan, then Pair. An Echo goes into pairing mode
     when you say "Alexa, pair Bluetooth". To change speakers, Pair or Use another one; what's
     playing moves over to it.
   - **History:** put each cassette in once, then upload its MP3.

To update the player, run `git pull` in the `rfid-cassette-player` folder and `sudo bash install.sh`
again. Settings, cassettes and MP3s stay in `/var/lib/cassette-player`.

## When something doesn't work

- **Watch the log:** `journalctl -u cassette-player -f`. It shows each cassette going in and out,
  and any errors.
- **"Reader not found" at the top of the page:** check the DIP switches and wires.
  `sudo i2cdetect -y 1` should show `24`.
- **The speaker doesn't play:** check it's on and shows as connected on the Speaker tab. With a
  cassette in, the player keeps trying the speaker for 30 minutes and starts as soon as it
  connects, so you can switch the speaker on after putting the cassette in. If the speaker drops
  out mid-song, the song waits and carries on from the same spot when it's back.
- **Can't find the player's own Wi-Fi:** it starts 1 minute after power-on when no known network
  is around, or 2 minutes after the network drops. While nobody is connected to it, it looks for
  the home network again every 5 minutes, so it gets back online after a power cut.

The page has no login: anyone on the same Wi-Fi can use it.

## Trying the page on a computer

No Pi needed: test mode swaps the reader, Wi-Fi and Bluetooth for stand-ins. The page gets an
Insert box to put a cassette in by its ID, and MP3s play through the computer's speakers. It needs
Python 3.9+ and `mpg123`.

```sh
CASSETTE_FAKE=1 CASSETTE_DATA=/tmp/cassette-test python3 -m cassette_player --port 8099
```

Then open http://localhost:8099.
