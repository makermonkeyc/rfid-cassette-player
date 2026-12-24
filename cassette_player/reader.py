"""The PN532 reader: watches for a cassette going in and coming out.

Only the tag's ID (UID) is read. Bambu's spool tags are MIFARE Classic, and their UID reads
without keys. A cassette counts as taken out after a few polls in a row find nothing, so one
missed read doesn't pause the music.
"""
import threading
import time

POLL = 0.3          # seconds per poll
MISSES = 4          # polls in a row without the tag before it counts as taken out

# In the player the tag lies about 7 mm over the antenna, so close that its answer overloads the
# PN532's receiver at its default gain of 38 dB. With a cassette in, it read 30 times out of 30 at
# 33 and 23 dB and never at 18, 38 or 43. The reader starts at 33 dB and swaps to the other after
# every poll that finds nothing, so a tag that answers a little louder or softer still reads.
# Each value is the analog settings for MIFARE (106 kbps type A): the PN532's defaults with the
# gain in bits 6-4 of the first byte
RF_CONFIGURATION = 0x32
GAINS = {33: 0x49, 23: 0x19}
ANALOG_106A = [0xF4, 0x3F, 0x11, 0x4D, 0x85, 0x61, 0x6F, 0x26, 0x62, 0x87]


class Reader(threading.Thread):
    def __init__(self, settings, on_insert, on_remove):
        super().__init__(daemon=True)
        self.settings = settings
        self.on_insert = on_insert
        self.on_remove = on_remove
        self.status = "starting"
        self.current = None
        self.gain = None

    def _open(self):
        import board
        import busio
        if self.settings["reader"] == "spi":
            from digitalio import DigitalInOut
            from adafruit_pn532.spi import PN532_SPI
            spi = busio.SPI(board.SCK, board.MOSI, board.MISO)
            cs = DigitalInOut(getattr(board, f"D{self.settings['spi_cs_gpio']}"))
            pn532 = PN532_SPI(spi, cs, debug=False)
        else:
            from adafruit_pn532.i2c import PN532_I2C
            i2c = busio.I2C(board.SCL, board.SDA)
            pn532 = PN532_I2C(i2c, debug=False)
        ic, ver, rev, _ = pn532.firmware_version
        pn532.SAM_configuration()
        self._gain(pn532, 33)
        self.status = f"PN5{ic:02x} firmware {ver}.{rev} over {self.settings['reader'].upper()}"
        print("reader:", self.status)
        return pn532

    def _gain(self, pn532, db):
        pn532.call_function(RF_CONFIGURATION, params=[0x0A, GAINS[db], *ANALOG_106A])
        self.gain = db

    def _read(self, pn532):
        uid = pn532.read_passive_target(timeout=POLL)
        return uid.hex().upper() if uid else None

    def run(self):
        while True:
            try:
                pn532 = self._open()
            except Exception as e:      # wiring, DIP switches or I2C/SPI not enabled
                self.status = f"not found: {e}"
                print("reader:", self.status)
                time.sleep(5)
                continue
            misses = 0
            try:
                while True:
                    uid = self._read(pn532)
                    if uid:
                        misses = 0
                        if uid != self.current:
                            if self.current:
                                self.on_remove(self.current)
                            self.current = uid
                            self.on_insert(uid)
                    else:
                        misses += 1
                        self._gain(pn532, 23 if self.gain == 33 else 33)
                        if self.current and misses >= MISSES:
                            gone, self.current = self.current, None
                            self.on_remove(gone)
                        time.sleep(0.05)
            except Exception as e:
                self.status = f"error: {e}"
                print("reader:", self.status)
                time.sleep(2)


class FakeReader(threading.Thread):
    """Stand-in for trying the web page without a reader: the page's test buttons insert tags."""

    def __init__(self, settings, on_insert, on_remove):
        super().__init__(daemon=True)
        self.on_insert = on_insert
        self.on_remove = on_remove
        self.status = "test mode, no reader"
        self.current = None

    def run(self):
        pass

    def insert(self, uid):
        if self.current:
            self.remove()
        self.current = uid
        self.on_insert(uid)

    def remove(self):
        if self.current:
            gone, self.current = self.current, None
            self.on_remove(gone)
