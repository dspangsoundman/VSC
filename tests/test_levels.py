import json
import os

import numpy as np

from vsc import levels as L
from vsc.session import Session


def make(root, rate=48000, seconds=40.0):
    """Channel 1: a 'snare' that only plays from 10 to 20 s (a hit every half second) over quiet
    bleed, and one lone hit at 32 s. Channel 2: steady. Channel 3: nothing."""
    ses = Session(str(root), "t", names={"1": "Snare"}, segment_min=15 / 60, silent_db=-60.0)
    n = int(seconds * rate)
    x = np.zeros((n, 3), dtype=np.float32)
    x[:, 0] = 0.003                                   # bleed, about -50 dB
    for t in list(np.arange(10.0, 20.0, 0.5)) + [32.0]:
        i = int(t * rate)
        x[i:i + 480, 0] = 0.5
    x[:, 1] = 0.1
    for i in range(0, n, 24000):
        ses.write(x[i:i + 24000], rate, i / rate)
    ses.close(seconds)
    d = os.path.join(str(root), "t")
    return d, json.load(open(os.path.join(d, "session.json")))


def test_levels_and_hot_stretches(tmp_path):
    d, meta = make(tmp_path / "s")
    cache = str(tmp_path / "cache")
    assert len(meta["segments"]) == 3 and meta["segments"][0]["silent"] == [3]
    assert abs(L.reference_db(meta, 1) - (-6.0)) < 0.2 and L.reference_db(meta, 3) is None

    r = L.channel_levels(d, meta, 1, cache, 0, 40, n=400)
    assert not r["pending"] and len(r["db"]) == 400
    assert r["db"][50] < -45 and max(r["db"][100:200]) > -7        # bleed at 5 s, hits from 10 s
    assert len(r["regions"]) == 1, r["regions"]                    # the lone hit at 32 s is not a stretch
    a, b = r["regions"][0]
    assert 9.5 <= a <= 10.0 and 19.5 <= b <= 20.2, (a, b)

    # asked for one stretch only: times are still those of the whole recording
    r2 = L.channel_levels(d, meta, 1, cache, 12, 30, n=50)
    assert r2["regions"] and abs(r2["regions"][0][0] - 12.0) < 0.01 and 19.5 <= r2["regions"][0][1] <= 20.2
    # kept on disk: a second look reads no audio
    assert sorted(os.listdir(cache)) == ["seg0001-ch01.u8", "seg0002-ch01.u8", "seg0003-ch01.u8"]
    r3 = L.channel_levels(d, meta, 1, cache, 0, 40, n=400, compute=False)
    assert r3["db"] == r["db"] and not r3["pending"]

    steady = L.channel_levels(d, meta, 2, cache, 0, 40, n=10)
    assert steady["regions"] == [[0.0, 40.0]] and all(abs(v + 20) < 0.6 for v in steady["db"])
    silent = L.channel_levels(d, meta, 3, cache, 0, 40, n=10)
    assert silent["regions"] == [] and silent["ref_db"] is None and set(silent["db"]) == {-120.0}

    # nothing worked out and not allowed to read: pending, with gaps
    cold = L.channel_levels(d, meta, 2, str(tmp_path / "cold"), 0, 40, n=10, compute=False)
    assert cold["pending"] and cold["db"] == [None] * 10 and cold["regions"] == []
    # out of time: what was read so far, and pending
    slow = L.channel_levels(d, meta, 2, str(tmp_path / "slow"), 0, 40, n=10, budget_s=-1)
    assert slow["pending"]


def test_levels_api(tmp_path, monkeypatch):
    from vsc import service as R
    d, meta = make(tmp_path)
    monkeypatch.setattr(R, "ROOT", str(tmp_path))
    R.cfg.update(archive_path="")
    R._meta_cache.clear()
    ch = R.session_channels(meta)
    assert [(c["ch"], c["name"]) for c in ch] == [(1, "Snare"), (2, "")]
    v = R.levels_view("t", "1", "0", "40", "100")
    assert len(v["db"]) == 100 and len(v["regions"]) == 1
    assert os.path.isdir(os.path.join(str(tmp_path), "levels", "t"))
    assert "levels" not in [s["id"] for s in R.sessions_list()]
    R.st["state"] = "recording"                      # a recording is running: nothing new is read
    try:
        v2 = R.levels_view("t", "2", "0", "40", "100")
        assert v2["pending"] and v2["detail"]
        assert not R.levels_view("t", "1", "0", "40", "100")["pending"]
    finally:
        R.st["state"] = "idle"
    for bad in ("../t", ".x", "nope"):
        try:
            R.levels_view(bad, "1", "0", "1")
            assert False, bad
        except ValueError:
            pass


def test_each_channel_gets_its_own_line():
    """A loud kick and a quiet keyboard on a noisy stage: each is 'playing' only where its own
    source is, not where it merely hears the stage."""
    rng = np.random.default_rng(1)
    def chan(src, bleed, room=75):
        # 60 s quiet room, 60 s band playing without this source (bleed), 60 s source playing
        return np.clip(np.concatenate([rng.normal(room, 2, 600), rng.normal(bleed, 3, 600), rng.normal(src, 3, 600)]), 0, 119).astype(np.uint8)
    kick, keys = chan(10, 38), chan(34, 50)
    for v in (kick, keys):
        st = L.signal_stats(v, -float(v.min()))
        assert st["split"]
        r = L.hot_regions(-v.astype(float), 0.0, st["thr_db"])
        assert len(r) == 1 and 119 <= r[0][0] <= 121 and r[0][1] >= 179, (st, r)
    assert L.signal_stats(kick)["thr_db"] > L.signal_stats(keys)["thr_db"] + 10
    # nothing but an unpatched input: nothing to go on
    assert L.signal_stats(np.full(500, 120, dtype=np.uint8)) is None


def test_waveform(tmp_path):
    d, meta = make(tmp_path / "s")
    cache = str(tmp_path / "cache")
    w = L.channel_wave(d, meta, 1, cache, 0, 40, n=4000)          # one column per hundredth of a second
    assert not w["pending"] and len(w["hi"]) == 4000 and w["full"] == 32767
    assert abs(w["hi"][1000] - 16384) < 40 and w["hi"][1001] < 200      # the hit at 10.00 s lasts 10 ms
    assert abs(w["hi"][500] - 98) <= 2 and w["lo"][500] >= 0             # bleed: a steady 0.003
    z = L.channel_wave(d, meta, 1, cache, 9.9, 10.6, n=7)
    assert max(z["hi"]) > 16000 and z["hi"].index(max(z["hi"])) == 1 and z["hi"][6] > 16000   # hits at 10.0 and 10.5
    # the heatmap's levels came along for free and say the same as a read of their own
    assert sorted(f for f in os.listdir(cache) if f.endswith(".u8")) == ["seg0001-ch01.u8", "seg0002-ch01.u8", "seg0003-ch01.u8"]
    r = L.channel_levels(d, meta, 1, cache, 0, 40, n=400, compute=False)
    r2 = L.channel_levels(d, meta, 1, str(tmp_path / "c2"), 0, 40, n=400)
    assert not r["pending"] and r["db"] == r2["db"] and r["regions"] == r2["regions"]
    assert set(L.channel_wave(d, meta, 3, cache, 0, 40, n=10)["hi"]) == {0}
    cold = L.channel_wave(d, meta, 2, str(tmp_path / "cold"), 0, 40, n=10, compute=False)
    assert cold["pending"] and cold["hi"] == [None] * 10


def test_two_readers_at_once(tmp_path):
    """The page asks for the same stretch twice at the same moment; neither may fail."""
    import threading
    d, meta = make(tmp_path / "s")
    cache, res = str(tmp_path / "cache"), []
    def go():
        try:
            res.append(L.channel_wave(d, meta, 1, cache, 0, 40, n=100)["hi"])
        except Exception as e:
            res.append(e)
    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(res) == 6 and all(r == res[0] for r in res) and isinstance(res[0], list)
    assert not [f for f in os.listdir(cache) if ".tmp" in f]
