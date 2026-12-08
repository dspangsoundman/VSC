"""Checks for player.py (no audio device). Needs numpy + soundfile."""
import json
import os
import tempfile

import numpy as np

from vsc.player import Converter, Reader, Regions
from vsc.session import Session


def make(rate=48000, seconds=5.0):
    root = tempfile.mkdtemp()
    ses = Session(root, "t", segment_min=2 / 60, silent_db=-60.0)
    n = int(seconds * rate)
    x = np.zeros((n, 4), dtype=np.float32)
    ramp = (np.arange(n) % 997) / 2000.0 + 0.01
    x[:, 0], x[:, 1] = ramp, -ramp / 2
    x[n // 2:, 3] = ramp[n // 2:]                      # channel 4 only in the second half; 3 never
    for i in range(0, n, 4000):
        ses.write(x[i:i + 4000], rate, i / rate)
    ses.close(seconds)
    d = os.path.join(root, "t")
    return d, json.load(open(os.path.join(d, "session.json"))), x


def read_all(r, rate, start=0.0, until=None, step=0.1):
    r.seek(start)
    out = []
    while True:
        b, pos = r.read(step, rate, until)
        if b is None:
            break
        out.append(b)
    return np.concatenate(out)


def test_exact():
    d, m, x = make()
    r = Reader(d, m, out_channels=6)                   # the device is wider than the recording
    y = read_all(r, 48000)
    assert y.shape == (len(x), 6) and abs(r.duration - 5.0) < 1e-6
    q = 2 / 8388608.0
    assert np.abs(y[480:, :4] - x[480:]).max() < q     # sample for sample across segment joins
    assert not y[:, 2].any() and not y[:, 4:].any()    # no-input channel and extra outputs: silence
    assert y[0, 0] == 0 and abs(y[479, 0] - x[479, 0]) < 0.01     # 10 ms fade-in at the start
    print("whole session back sample for sample, 3 segments, silent channels as silence")


def test_seek_and_loop():
    d, m, x = make()
    r = Reader(d, m, out_channels=4)
    y = read_all(r, 48000, start=3.7)
    assert abs(len(y) - int(1.3 * 48000)) <= 1
    a = int(round(3.7 * 48000))
    assert np.abs(y[480:] - x[a + 480:a + len(y)]).max() < 2 / 8388608.0
    y = read_all(r, 48000, start=1.9, until=2.3)       # a loop region across the first join
    assert abs(len(y) - int(0.4 * 48000)) <= 1, len(y)
    a = int(round(1.9 * 48000))
    assert np.abs(y[480:] - x[a + 480:a + len(y)]).max() < 2 / 8388608.0
    r.seek(99); assert r.read(0.1, 48000)[0] is None
    print("seek into the middle of a segment, and a loop region across a join: exact")


def test_loop_goes_round():
    d, m, x = make()
    r = Reader(d, m, 4); r.seek(1.0)
    lp, seen = [1.5, 2.6], []
    for _ in range(60):                                # what the play thread does
        b, pos = r.read(0.1, 48000, until=lp[1])
        if b is None:
            r.seek(lp[0]); continue
        seen.append(round(pos, 2))
    assert max(seen) < 2.6 and seen.count(1.5) >= 4, seen
    print("a loop keeps going round (%d times)" % seen.count(1.5))


def test_regions():
    """Songs only: regions played in turn, cut exactly at each end, wrapping, no gap."""
    d, m, x = make()
    q, F = 2 / 8388608.0, 480                          # 24-bit step; 10 ms fades at each cut
    regs = [[3.2, 3.9], [0.5, 1.25], [1.9, 2.6]]       # given out of order: played in time order
    r = Reader(d, m, 4); r.seek(0.0)
    g = Regions(regs, cycle=True)
    out = []
    while sum(len(b) for b in out) < int(2.5 * 2.15 * 48000):      # two and a half times round
        b, pos = g.read(r, 0.1, 48000)
        out.append(b)
    y = np.concatenate(out)
    want = np.concatenate([x[int(round(a * 48000)):int(round(b * 48000))] for a, b in sorted(regs)])
    n = len(want)
    assert n == int(round(2.15 * 48000)), n
    for k in range(2):                                 # each pass is exactly the regions, back to back
        z, cut = y[k * n:(k + 1) * n], 0
        for a, b in sorted(regs):
            L = int(round(b * 48000)) - int(round(a * 48000))
            assert np.abs(z[cut + F:cut + L - F] - want[cut + F:cut + L - F]).max() < q, (k, a)
            assert abs(z[cut, 0]) < 1e-6 and abs(z[cut + L - 1, 0]) < 0.01     # fades in and out: no click
            cut += L
    print("regions: played in order, cut exactly, wrapped round twice, no gap (%d samples a pass)" % n)
    # a seek into the middle of region 2 carries on there; a seek outside goes to the next region
    r.seek(2.0); b, pos = g.read(r, 0.1, 48000); assert abs(pos - 2.0) < 1e-6, pos
    r.seek(2.8); b, pos = g.read(r, 0.1, 48000); assert abs(pos - 3.2) < 1e-6, pos
    r.seek(4.5); b, pos = g.read(r, 0.1, 48000); assert abs(pos - 0.5) < 1e-6, pos       # past them all: wraps
    one = Regions([[3.2, 3.9], [0.5, 1.25]], cycle=False); r.seek(3.5)
    seen = []
    while True:
        b, pos = one.read(r, 0.1, 48000)
        if b is None:
            break
        seen.append(pos)
    assert min(seen) >= 3.5 and max(seen) < 3.9, seen   # no cycle: stops after the last region
    g1 = Regions([[1.5, 2.6]]); r.seek(1.0); seen = []
    for _ in range(60):
        b, pos = g1.read(r, 0.1, 48000); seen.append(round(pos, 2))
    assert seen[0] == 1.5 and max(seen) < 2.6 and seen.count(1.5) >= 4, seen
    print("regions: seek inside / outside, no cycle stops, one region is a loop")


def tone_level(y, rate, hz):
    t = np.arange(len(y)) / rate
    return 2 * abs(np.mean(y * np.exp(-2j * np.pi * hz * t)))


def test_convert():
    for rin, rout in ((96000, 48000), (48000, 96000)):
        t = np.arange(rin * 2) / rin
        x = (0.5 * np.sin(2 * np.pi * 1000 * t) + 0.25 * np.sin(2 * np.pi * 15000 * t)).astype(np.float32)[:, None]
        c = Converter(rin, rout, 1)
        y = np.concatenate([c.run(x[i:i + 4801]) for i in range(0, len(x), 4801)])[:, 0]   # odd-sized blocks
        assert abs(len(y) - rout * 2) <= 1, len(y)
        y = y[2000:-2000]
        assert abs(tone_level(y, rout, 1000) - 0.5) < 0.005 and abs(tone_level(y, rout, 15000) - 0.25) < 0.01
        if rout > rin:                                 # nothing mirrored above the old limit
            assert tone_level(y, rout, 96000 - 48000 - 15000) < 0.002
        print("%d -> %d Hz: 1 kHz and 15 kHz keep their level" % (rin, rout))
    try:
        Converter(44100, 96000, 1); raise SystemExit("accepted 44.1 -> 96")
    except ValueError:
        pass


def test_play_other_rate():
    d, m, x = make(rate=96000, seconds=3.0)
    r = Reader(d, m, out_channels=4)
    y = read_all(r, 48000)
    assert abs(len(y) - 3 * 48000) <= 2 and abs(float(np.abs(y[:, 0]).max()) - float(np.abs(x[:, 0]).max())) < 0.05
    print("a 96 kHz session read out at 48 kHz: right length")


if __name__ == "__main__":
    test_exact(); test_seek_and_loop(); test_loop_goes_round(); test_regions(); test_convert(); test_play_other_rate()
    print("ok")
