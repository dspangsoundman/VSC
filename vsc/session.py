"""One recording on disk: one mono 24-bit FLAC per channel, cut into segments.

No audio device in here: the recorder feeds it blocks. See DESIGN.md "Files".
"""
import json
import os
import shutil
import threading
import time

import numpy as np
import soundfile as sf


def db(x):
    return 20.0 * np.log10(np.maximum(x, 1e-9))


class Session:
    """The files of one recording. No audio device in here: feed it blocks."""

    def __init__(self, root, sid, names=None, segment_min=15, silent_db=-90.0, label="", device=""):
        self.dir = os.path.join(root, sid)
        os.makedirs(self.dir, exist_ok=True)
        self.meta = {"id": sid, "label": label, "device": device, "state": "recording",
                     "started": None, "ended": None, "names": names or {},
                     "silent_db": silent_db, "segments": []}
        self.segment_min, self.silent_db = segment_min, silent_db
        self.seg = None            # the open segment
        self.files = []
        self.frames_total = 0
        self.lock = threading.Lock()

    # ---- writing ----------------------------------------------------------------
    def write(self, block, rate, t0):
        """block: (frames, channels) float32 at `rate`; t0: clock time of its first sample."""
        while len(block):
            if self.seg is not None and (self.seg["rate"] != rate or self.seg["channels"] != block.shape[1]):
                self._close_segment()      # the device changed rate or width: a new segment
            if self.seg is None:
                self._open_segment(rate, block.shape[1], t0)
            room = int(self.segment_min * 60 * rate) - self.seg["frames"]
            part = block[:room]
            for ch, f in enumerate(self.files):
                f.write(part[:, ch])
            self._peak = np.maximum(self._peak, np.abs(part).max(axis=0))
            self.seg["frames"] += len(part)
            self.frames_total += len(part)
            block = block[room:]
            t0 += len(part) / rate
            if self.seg["frames"] >= int(self.segment_min * 60 * rate):
                self._close_segment()

    def _open_segment(self, rate, channels, t0):
        n = len(self.meta["segments"]) + 1
        name = "seg%04d" % n
        os.makedirs(os.path.join(self.dir, name), exist_ok=True)
        self.files = [sf.SoundFile(os.path.join(self.dir, name, "ch%02d.flac" % (c + 1)), "w",
                                   samplerate=int(rate), channels=1, format="FLAC", subtype="PCM_24")
                      for c in range(channels)]
        self._peak = np.zeros(channels, dtype=np.float32)
        self.seg = {"n": n, "dir": name, "rate": int(rate), "channels": channels,
                    "start": round(t0, 4), "frames": 0}
        if self.meta["started"] is None:
            self.meta["started"] = round(t0, 4)
        self._save()

    def _close_segment(self):
        seg, self.seg = self.seg, None
        if seg is None:
            return
        for f in self.files:
            f.close()
        self.files = []
        peaks = [round(float(x), 1) for x in db(self._peak)]
        silent = [c + 1 for c, p in enumerate(peaks) if p < self.silent_db]
        for c in silent:               # no input on this channel in this segment: no file
            try:
                os.remove(os.path.join(self.dir, seg["dir"], "ch%02d.flac" % c))
            except FileNotFoundError:
                pass
        seg.update(peaks_db=peaks, silent=silent, seconds=round(seg["frames"] / seg["rate"], 3))
        if seg["frames"]:
            self.meta["segments"].append(seg)
        else:
            shutil.rmtree(os.path.join(self.dir, seg["dir"]), ignore_errors=True)
        self._save()

    def pause(self, t):
        """Stop writing for a while: the open segment is closed, the next write starts a new one.
        The pause is noted with where it falls in the audio."""
        self._close_segment()
        self.meta.setdefault("pauses", []).append({"at": round(self.seconds(), 3), "from": round(t, 4), "to": None})
        self._save()

    def resume(self, t):
        for p in self.meta.get("pauses") or []:
            if p["to"] is None:
                p["to"] = round(t, 4)
        self._save()

    def paused_s(self, now=None):
        """Clock time spent paused so far (an open pause counts up to `now`)."""
        return sum((p["to"] if p["to"] is not None else (now or time.time())) - p["from"] for p in self.meta.get("pauses") or [])

    def close(self, t=None):
        self.resume(t if t is not None else time.time())
        self._close_segment()
        self.meta.update(state="closed", ended=round(t if t is not None else time.time(), 4))
        self._save()

    def _save(self):
        with self.lock:
            m = dict(self.meta)
            if self.seg is not None:
                m["open_segment"] = dict(self.seg)
            tmp = os.path.join(self.dir, "session.json.tmp")
            with open(tmp, "w") as f:
                json.dump(m, f, indent=1)
            os.replace(tmp, os.path.join(self.dir, "session.json"))

    def seconds(self):
        done = sum(s["seconds"] for s in self.meta["segments"])
        return done + (self.seg["frames"] / self.seg["rate"] if self.seg else 0.0)
