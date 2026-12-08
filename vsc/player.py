"""Read a recorded session back as blocks of audio, at any position, at the output's rate.

No audio device in here:
    r = Reader(session_dir, meta, out_channels=64)
    r.seek(seconds)
    block, pos = r.read(seconds=0.1, out_rate=96000)   # (frames, out_channels) float32, or None at the end

Channel N of the recording comes back on channel N. A channel with no file in a segment (no
input when it was recorded) is silence. Segments are joined sample for sample. When the
output runs at a different rate from the recording (the desk moved between 48 and 96 kHz),
Converter halves or doubles the rate; other ratios are refused.
"""
import os

import numpy as np
import soundfile as sf


def _lowpass(taps=95):
    n = np.arange(taps) - (taps - 1) / 2
    h = np.sinc(n / 2) / 2 * np.blackman(taps)        # passes below a quarter of the high rate
    return (h / h.sum()).astype(np.float32)


class Converter:
    """Stream rate conversion by exactly 2 (either way), or none. Keeps its place between blocks."""

    def __init__(self, rate_in, rate_out, channels):
        self.rate_in, self.rate_out = int(rate_in), int(rate_out)
        if self.rate_in == self.rate_out:
            self.mode = 0
        elif self.rate_in == 2 * self.rate_out:
            self.mode = -1
        elif 2 * self.rate_in == self.rate_out:
            self.mode = 1
        else:
            raise ValueError("cannot play a %d Hz recording at %d Hz" % (self.rate_in, self.rate_out))
        self.h = _lowpass()
        self.tail = np.zeros((len(self.h) - 1, channels), dtype=np.float32)
        self.n = 0                                     # input frames so far (for the 2:1 phase)

    def run(self, x):
        if self.mode == 0 or not len(x):
            return x
        if self.mode == 1:                             # 48 -> 96: a zero between samples, then smooth
            z = np.zeros((2 * len(x), x.shape[1]), dtype=np.float32)
            z[::2] = x
            x, gain = z, 2.0
        else:
            gain = 1.0
        buf = np.concatenate([self.tail, x])
        self.tail = buf[-(len(self.h) - 1):]
        y = np.empty((len(x), x.shape[1]), dtype=np.float32)
        for c in range(x.shape[1]):
            col = buf[:, c]
            y[:, c] = np.convolve(col, self.h, mode="valid") * gain if col.any() else 0.0
        if self.mode == -1:                            # 96 -> 48: smooth, then every other sample
            first = self.n % 2
            self.n += len(x)
            return y[first::2]
        return y


class Reader:
    def __init__(self, sdir, meta, out_channels):
        self.dir, self.out_channels = sdir, out_channels
        self.segs, t = [], 0.0
        for s in meta["segments"]:
            self.segs.append(dict(s, t0=t))
            t += s["frames"] / s["rate"]
        self.duration = t
        self.i = 0                # segment being read
        self.frame = 0            # next frame in it
        self.files = {}
        self.conv = None
        self._fade = True

    # ---- position --------------------------------------------------------------------
    def seek(self, seconds):
        seconds = max(0.0, min(float(seconds), self.duration))
        self._close()
        self.i = len(self.segs)
        for k, s in enumerate(self.segs):
            if seconds < s["t0"] + s["frames"] / s["rate"]:
                self.i, self.frame = k, int(round((seconds - s["t0"]) * s["rate"]))
                break
        self.conv = None          # a jump: the converter starts clean
        self._fade = True         # and the audio comes in over a few ms, not with a click

    def position(self):
        if self.i >= len(self.segs):
            return self.duration
        s = self.segs[self.i]
        return s["t0"] + self.frame / s["rate"]

    def _close(self):
        for f in self.files.values():
            f.close()
        self.files = {}

    def _open(self):
        s = self.segs[self.i]
        self._close()
        for c in range(1, s["channels"] + 1):
            if c in s["silent"] or c > self.out_channels:
                continue
            p = os.path.join(self.dir, s["dir"], "ch%02d.flac" % c)
            if os.path.exists(p):
                f = sf.SoundFile(p)
                if self.frame:
                    f.seek(self.frame)
                self.files[c] = f

    # ---- audio -----------------------------------------------------------------------
    def read(self, seconds, out_rate, until=None, fade_end=False):
        """Next stretch of audio at out_rate: (block, position of its first frame), or
        (None, position) at the end. `until` (seconds) stops short of that point (a loop's end);
        with fade_end the block that reaches it fades out over 10 ms (the jump that follows
        does not click)."""
        while self.i < len(self.segs) and self.frame >= self.segs[self.i]["frames"]:
            self.i, self.frame = self.i + 1, 0
            self._close()
        pos = self.position()
        if self.i >= len(self.segs) or (until is not None and pos >= until - 1e-9):
            return None, pos
        s = self.segs[self.i]
        if not self.files and self.frame < s["frames"]:
            self._open()
        n = min(int(seconds * s["rate"]), s["frames"] - self.frame)
        hit = False
        if until is not None:
            left = max(1, int(round((until - pos) * s["rate"])))
            hit = n >= left
            n = min(n, left)
        x = np.zeros((n, self.out_channels), dtype=np.float32)
        for c, f in self.files.items():
            d = f.read(n, dtype="float32")
            x[:len(d), c - 1] = d
        self.frame += n
        if self._fade:
            k = min(n, int(0.01 * s["rate"]))
            x[:k] *= np.linspace(0.0, 1.0, k, dtype=np.float32)[:, None]
            self._fade = False
        if hit and fade_end:
            k = min(n, int(0.01 * s["rate"]))
            x[n - k:] *= np.linspace(1.0, 0.0, k, dtype=np.float32)[:, None]
        if self.conv is None or self.conv.rate_in != s["rate"] or self.conv.rate_out != int(out_rate):
            self.conv = Converter(s["rate"], out_rate, self.out_channels)
        return self.conv.run(x), pos

    def close(self):
        self._close()


class Regions:
    """Play stretches of a session one after another: region 1, then 2, ... and (cycle) back to
    the first. One region is a loop. Each region is cut exactly at its end and the next one
    follows in the very next block, so the output has no gap (the play thread's read-ahead
    carries it). A seek into a region carries on from there; a seek outside every region goes to
    the next region after that point."""

    def __init__(self, regions, cycle=True):
        self.r = sorted((float(a), float(b)) for a, b in regions if float(b) - float(a) >= 0.5)
        if not self.r:
            raise ValueError("a region needs to be at least half a second long")
        self.cycle, self.k = bool(cycle), None

    def where(self, pos):
        """(index of the region holding pos, True), or (the next region after pos, False),
        or (None, False) when pos is past them all."""
        for i, (a, b) in enumerate(self.r):
            if a - 1e-6 <= pos < b - 1e-6:
                return i, True
        for i, (a, b) in enumerate(self.r):
            if a > pos:
                return i, False
        return None, False

    def read(self, reader, seconds, out_rate):
        for _ in range(2 * len(self.r) + 2):
            pos = reader.position()
            if self.k is None or not (self.r[self.k][0] - 1e-6 <= pos < self.r[self.k][1] - 1e-6):
                i, inside = self.where(pos)           # first read, a seek, or the end of a region
                if i is None:
                    if not self.cycle:
                        return None, pos
                    i, inside = 0, False
                self.k = i
                if not inside:
                    reader.seek(self.r[i][0])
            blk, p = reader.read(seconds, out_rate, until=self.r[self.k][1], fade_end=True)
            if blk is not None:
                return blk, p
            if self.k + 1 >= len(self.r) and not self.cycle:
                return None, reader.position()
            self.k = (self.k + 1) % len(self.r)
            reader.seek(self.r[self.k][0])
        return None, reader.position()
