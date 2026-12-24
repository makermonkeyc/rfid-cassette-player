"""Plays a cassette's MP3 on the Bluetooth speaker with mpg123, driven through its remote mode.

The sound goes to the speaker through BlueALSA. Taking a cassette out pauses it; putting the same
one back carries on, even after mpg123 was closed. mpg123 closes after 10 minutes paused, so the
speaker can go to sleep.

When the speaker isn't there, a cassette waits for it: the player keeps trying the speaker, and
the cassette starts once it connects. A speaker that drops out mid-song (switched off, flat, out
of range) takes its stream with it, so the song waits for it in the same way and carries on from
where it was.
"""
import subprocess
import threading
import time

IDLE_CLOSE = 600
WATCH_EVERY = 5         # seconds between looks at the speaker
RETRY_EVERY = 15        # seconds between tries to connect a speaker that's away
WAIT_FOR = 1800         # how long a cassette waits for its speaker before it gives up and pauses


class Player:
    def __init__(self, settings, bluetooth, fake=False):
        self.settings = settings
        self.bluetooth = bluetooth
        self.fake = fake
        self._lock = threading.RLock()
        self._proc = None
        self._device = None
        self._paused_at = 0
        self._waiting_since = 0
        self._positions = {}        # UID -> seconds, where each cassette stopped
        self.uid = None
        self.path = None
        self.state = "stopped"      # playing, paused, stopped, or waiting for the speaker
        self.position = 0.0
        self.duration = 0.0
        self.error = ""
        threading.Thread(target=self._watch, daemon=True).start()

    # --- mpg123 ---------------------------------------------------------------------------

    def _device_args(self):
        if self.fake:
            return []                   # the computer's own sound output
        mac = self.settings["speaker"]
        if mac:
            return ["-o", "alsa", "-a", f"bluealsa:DEV={mac},PROFILE=a2dp"]
        return []

    def _start(self):
        args = self._device_args()
        if self._proc and self._proc.poll() is None and args == self._device:
            return
        self._close()
        self._proc = subprocess.Popen(["mpg123", "-R", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True, bufsize=1)
        self._device = args
        threading.Thread(target=self._listen, args=(self._proc,), daemon=True).start()

    def _send(self, command):
        try:
            self._proc.stdin.write(command + "\n")
            self._proc.stdin.flush()
        except (AttributeError, BrokenPipeError, ValueError, OSError):
            self.error = "the player stopped unexpectedly"

    def _close(self):
        proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            try:
                proc.stdin.write("QUIT\n")
                proc.stdin.flush()
                proc.wait(2)
            except Exception:
                proc.kill()

    def _listen(self, proc):
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("@F "):
                # @F <frame> <frames left> <seconds> <seconds left>
                parts = line.split()
                try:
                    self.position = float(parts[3])
                    self.duration = float(parts[3]) + float(parts[4])
                except (IndexError, ValueError):
                    pass
            elif line.startswith("@P "):
                with self._lock:
                    if proc is not self._proc:
                        continue
                    code = line.split()[1]
                    if code == "0":
                        # The end of the MP3 (or a stop): next time it starts from the beginning
                        if self.uid:
                            self._positions.pop(self.uid, None)
                        self.state = "stopped"
                        self.position = 0.0
                    elif code == "1":
                        self.state = "paused"
                        self._paused_at = time.time()
                    elif code == "2":
                        self.state = "playing"
            elif line.startswith("@E "):
                self.error = line[3:]
                print("player:", line)
        with self._lock:
            if proc is self._proc:
                # mpg123 quit by itself. Mid-song with the speaker gone, the song waits for it
                self._proc = None
                if self.state != "stopped" and self.uid:
                    self._positions[self.uid] = self.position
                if self.state == "playing" and not self._speaker_here():
                    self._wait("the speaker went away; waiting for it to come back")
                else:
                    self.state = "stopped"

    # --- the speaker ----------------------------------------------------------------------

    def _speaker_here(self):
        mac = self.settings["speaker"]
        return self.fake or not mac or self.bluetooth.is_connected(mac)

    def _wait(self, why):
        """Keeps the cassette ready to play until the speaker connects; _watch starts it then."""
        self._close()
        if self.state != "waiting":
            self._waiting_since = time.time()
            print("player:", why)
        self.state = "waiting"
        self.error = why

    def _watch(self):
        """Every few seconds: closes mpg123 after a long pause, notices the speaker dropping out,
        and starts a waiting cassette once its speaker is back."""
        last_try = 0
        misses = 0              # looks in a row that found the speaker gone while mpg123 was open
        while True:
            time.sleep(WATCH_EVERY)
            with self._lock:
                if self.state == "paused" and time.time() - self._paused_at > IDLE_CLOSE:
                    if self.uid:
                        self._positions[self.uid] = self.position
                    self._close()
                    self.state = "stopped"
                state, has_proc = self.state, self._proc is not None
            mac = self.settings["speaker"]
            if self.fake or not mac:
                continue
            if state == "waiting":
                with self._lock:
                    if time.time() - self._waiting_since > WAIT_FOR:
                        self.state, self._paused_at = "paused", time.time()
                        self.error = "the speaker didn't come back; put the cassette in again to try again"
                        print("player: gave up waiting for the speaker")
                        continue
                # A speaker that's switched on often connects by itself; if not, ask it now and then
                here = self.bluetooth.is_connected(mac)
                if not here and time.time() - last_try > RETRY_EVERY:
                    last_try = time.time()
                    here = self.bluetooth.ensure_connected(mac)
                if here:
                    with self._lock:
                        if self.state == "waiting":
                            print("player: the speaker is here; carrying on")
                            self.play(self.uid, self.path, resume=True)
            elif has_proc and state in ("playing", "paused"):
                misses = 0 if self.bluetooth.is_connected(mac) else misses + 1
                # Twice in a row, so one slow answer from bluetoothctl doesn't cut a song
                if misses < 2:
                    continue
                misses = 0
                with self._lock:
                    if self._proc and self.state in ("playing", "paused"):
                        if self.uid:
                            self._positions[self.uid] = self.position
                        if self.state == "playing":
                            self._wait("the speaker went away; waiting for it to come back")
                        else:
                            # Paused: its stream is gone, so carrying on starts mpg123 again
                            self._close()

    # --- what the reader, the button and the web page call ----------------------------------

    def play(self, uid, path, resume=True):
        with self._lock:
            if uid == self.uid and self.state in ("paused", "waiting"):
                if self.state == "paused" and self._proc and self._device == self._device_args():
                    self._send("PAUSE")     # toggles back to playing
                    self.state = "playing"
                    return
                # mpg123 was closed, or it was on another speaker: carry on from where it was
                resume = True
            start = self._positions.get(uid, 0) if resume else 0
            self.uid, self.path = uid, path
            mac = self.settings["speaker"]
            if mac and not self.fake and not self.bluetooth.ensure_connected(mac):
                self._positions[uid] = self.position = start
                self._wait("waiting for the speaker; is it on?")
                return
            self.error = ""
            self._start()
            self._send(f"VOLUME {self.settings['volume']}")
            self._send(f"LOAD {path}")
            if start > 3:
                self._send(f"JUMP {int(start)}s")
            self.position = start
            self.state = "playing"

    def speaker_changed(self):
        """Another speaker was picked: what's playing or waiting moves to it now, and something
        paused moves when it carries on."""
        with self._lock:
            if not self.settings["speaker"]:
                return
            if self.state == "playing" and self._proc and self._device != self._device_args():
                self._positions[self.uid] = self.position
                self.play(self.uid, self.path, resume=True)
            elif self.state == "waiting":
                self.play(self.uid, self.path, resume=True)

    def pause(self, uid=None):
        with self._lock:
            if uid and uid != self.uid:
                return
            if self.state == "waiting":
                # Taken out before the speaker came: it carries on from there next time
                self.state, self._paused_at, self.error = "paused", time.time(), ""
            if self.state == "playing" and self._proc:
                self._send("PAUSE")
                self.state = "paused"
                self._paused_at = time.time()
            if self.uid and self.state == "paused":
                self._positions[self.uid] = self.position

    def toggle(self, uid=None, path=None):
        """The button: pause or carry on; with nothing loaded, play the cassette that's in."""
        with self._lock:
            if self.state in ("playing", "waiting"):
                self.pause()
            elif self.state == "paused" and self.uid:
                self.play(self.uid, self.path)
            elif uid and path:
                self.play(uid, path, resume=self.settings["resume"])

    def stop(self):
        with self._lock:
            if self._proc:
                self._send("STOP")
            if self.uid:
                self._positions.pop(self.uid, None)
            self.state = "stopped"
            self.position = 0.0
            self.error = ""

    def forget(self, uid):
        """A cassette's MP3 changed: drop where it stopped, and stop it if it's playing."""
        with self._lock:
            self._positions.pop(uid, None)
            if uid == self.uid:
                self.stop()
                self.uid = None

    def set_volume(self, volume):
        with self._lock:
            if self._proc:
                self._send(f"VOLUME {volume}")

    def status(self):
        return {"uid": self.uid, "state": self.state, "position": round(self.position, 1),
                "duration": round(self.duration, 1), "error": self.error}
