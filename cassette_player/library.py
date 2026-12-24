"""Cassettes: every tag the reader has seen, its name, and its MP3.

Tags are kept in <data>/tags.json and their MP3s in <data>/audio/<UID>.mp3. A UID is the tag's
ID in upper-case hex, such as 04A1B2C3D4E5F6. Nothing is ever dropped: a cassette with an MP3
stays in the library however long ago it was last put in.
"""
import json
import os
import re
import shutil
import threading
import time

from .config import DATA, write_json

RECENT = 10
UID_RE = re.compile(r"^[0-9A-F]{8,20}$")
MAX_UPLOAD = 1024 * 1024 * 1024        # 1 GB, about 18 hours at 128 kbit/s


def looks_like_mp3(head):
    """An ID3 tag or an MPEG audio frame header at the start."""
    return head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)


class Library:
    def __init__(self):
        self._lock = threading.Lock()
        self._path = DATA / "tags.json"
        self.audio_dir = DATA / "audio"
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self._tags = {}
        if self._path.exists():
            try:
                self._tags = json.loads(self._path.read_text())
            except ValueError:
                print("tags.json is unreadable; starting with no tags")

    def _save(self):
        write_json(self._path, self._tags)

    def audio_path(self, uid):
        path = self.audio_dir / f"{uid}.mp3"
        return path if path.exists() else None

    def seen(self, uid):
        with self._lock:
            tag = self._tags.setdefault(uid, {"name": "", "file": "", "scans": 0})
            tag["last_seen"] = time.time()
            tag["scans"] = tag.get("scans", 0) + 1
            self._save()

    def known(self, uid):
        with self._lock:
            return uid in self._tags

    def name(self, uid):
        with self._lock:
            return self._tags.get(uid, {}).get("name", "")

    def title(self, uid):
        """What the page calls a cassette: its name, else its MP3's file name, else its ID."""
        with self._lock:
            tag = self._tags.get(uid, {})
            return tag.get("name") or tag.get("file") or uid

    def _info(self, uid, tag):
        path = self.audio_path(uid)
        return {
            "uid": uid,
            "name": tag.get("name", ""),
            "file": tag.get("file", "") if path else "",
            "size": path.stat().st_size if path else 0,
            "last_seen": tag.get("last_seen", 0),
            "scans": tag.get("scans", 0),
            "last_played": tag.get("last_played", 0),
            "plays": tag.get("plays", 0),
        }

    def recent(self):
        """The last 10 tags scanned, newest first."""
        with self._lock:
            uids = sorted(self._tags, key=lambda u: self._tags[u].get("last_seen", 0), reverse=True)
            return [self._info(u, self._tags[u]) for u in uids[:RECENT]]

    def music(self):
        """Every cassette with an MP3: named ones A to Z, then unnamed ones, newest first."""
        with self._lock:
            tags = [self._info(u, t) for u, t in self._tags.items() if self.audio_path(u)]
        return sorted(tags, key=lambda t: (t["name"] == "", t["name"].lower(), -t["last_seen"]))

    def played(self, uid):
        with self._lock:
            if uid in self._tags:
                self._tags[uid]["last_played"] = time.time()
                self._tags[uid]["plays"] = self._tags[uid].get("plays", 0) + 1
                self._save()

    def storage(self):
        """Space the MP3s take, and what's left on the SD card."""
        used = sum(f.stat().st_size for f in self.audio_dir.glob("*.mp3"))
        free = int(os.environ.get("CASSETTE_FAKE_FREE") or shutil.disk_usage(self.audio_dir).free)
        return {"used": used, "free": free}

    def rename(self, uid, name):
        with self._lock:
            if uid not in self._tags:
                raise KeyError(uid)
            self._tags[uid]["name"] = name.strip()[:60]
            self._save()

    def save_audio(self, uid, stream, length, filename):
        """Copies an upload to disk in pieces, then swaps it in, replacing any earlier MP3."""
        if length > MAX_UPLOAD:
            raise ValueError("that file is bigger than 1 GB")
        tmp = self.audio_dir / f"{uid}.upload"
        try:
            with open(tmp, "wb") as out:
                left = length
                head = b""
                while left > 0:
                    chunk = stream.read(min(65536, left))
                    if not chunk:
                        raise ValueError("the upload stopped before the end")
                    if len(head) < 4:
                        head += chunk[:4]
                        if len(head) >= 4 and not looks_like_mp3(head):
                            raise ValueError("that doesn't look like an MP3 file")
                    out.write(chunk)
                    left -= len(chunk)
            if not looks_like_mp3(head):
                raise ValueError("that doesn't look like an MP3 file")
            os.replace(tmp, self.audio_dir / f"{uid}.mp3")
        finally:
            if tmp.exists():
                tmp.unlink()
        with self._lock:
            tag = self._tags.setdefault(uid, {"name": "", "scans": 0, "last_seen": 0})
            tag["file"] = os.path.basename(filename)[:120]
            self._save()

    def delete_audio(self, uid):
        path = self.audio_path(uid)
        if path:
            path.unlink()
        with self._lock:
            if uid in self._tags:
                self._tags[uid]["file"] = ""
                self._save()

    def forget(self, uid):
        """Removes a tag and its MP3."""
        self.delete_audio(uid)
        with self._lock:
            self._tags.pop(uid, None)
            self._save()
