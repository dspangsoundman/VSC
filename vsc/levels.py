"""How loud one channel was through a recording, for the page's heatmap.

A segment's file for the channel is read once and reduced to one peak every BIN_S seconds,
kept as a small file beside VSC's other working files (never inside the recording). From
those: the levels of any stretch, and the stretches where the channel is "hot".
"""
import os
import threading
import time

import numpy as np
import soundfile as sf

BIN_S = 0.1          # one value every tenth of a second
QUIET = 120          # stored as whole dB below full scale, 0..QUIET
NOTHING = 80         # this far below full scale or more is nothing at all (unpatched, muted): never counted
SPLIT_DB = 8.0       # playing and not playing must sit at least this far apart to be told apart
VALLEY = 0.6         # a second line needs a dip this deep between the source and the bleed under it
SHARE = 0.05         # and each side of it at least this share of the loud levels
ONE_LEVEL_DB = 25.0  # a channel at one level throughout is "playing" within this of its loudest moment
GAP_S = 2.5          # hot moments closer together than this are one stretch
PAD_S = 0.3          # a stretch starts a little before its first hit and ends a little after its last
MIN_S = 1.5          # a single hit on its own is not a stretch


_locks, _locks_guard = {}, threading.Lock()


def _file_lock(path):
    """One reader per kept file: a second request for the same one waits and then finds it kept,
    in place of reading the same audio twice and tripping over the first one's file."""
    with _locks_guard:
        return _locks.setdefault(path, threading.Lock())


def _keep(arr, path):
    tmp = "%s.tmp%d-%d" % (path, os.getpid(), threading.get_ident())
    arr.tofile(tmp)
    os.replace(tmp, path)


def _bins(frames, rate):
    return int(np.ceil(frames / max(1, int(rate * BIN_S))))


def read_segment(path, rate):
    """One peak per BIN_S of a mono file, as whole dB below full scale (uint8)."""
    step = max(1, int(rate * BIN_S))
    out = []
    with sf.SoundFile(path) as f:
        while True:
            d = f.read(step * 100, dtype="float32")
            if not len(d):
                break
            pad = (-len(d)) % step
            if pad:
                d = np.concatenate([d, np.zeros(pad, dtype=np.float32)])
            out.append(np.abs(d).reshape(-1, step).max(axis=1))
    pk = np.concatenate(out) if out else np.zeros(0, dtype=np.float32)
    return np.clip(np.round(-20.0 * np.log10(np.maximum(pk, 1e-9))), 0, QUIET).astype(np.uint8)


def segment_levels(sdir, seg, ch, cache_dir, compute=True):
    """The stored levels of one channel in one segment; None when they are not worked out yet
    and compute is off. A channel with no file in the segment is all quiet."""
    n = _bins(seg["frames"], seg["rate"])
    if ch in (seg.get("silent") or []) or ch > seg["channels"]:
        return np.full(n, QUIET, dtype=np.uint8)
    cp = os.path.join(cache_dir, "%s-ch%02d.u8" % (seg["dir"], ch))

    def kept():
        try:
            a = np.fromfile(cp, dtype=np.uint8)
            return a if len(a) == n else None
        except (FileNotFoundError, OSError):
            return None
    a = kept()
    if a is not None or not compute:
        return a
    with _file_lock(cp):
        a = kept()
        if a is not None:
            return a
        p = os.path.join(sdir, seg["dir"], "ch%02d.flac" % ch)
        if not os.path.isfile(p):
            return np.full(n, QUIET, dtype=np.uint8)
        a = read_segment(p, seg["rate"])
        a = a[:n] if len(a) >= n else np.concatenate([a, np.full(n - len(a), QUIET, dtype=np.uint8)])
        os.makedirs(cache_dir, exist_ok=True)
        _keep(a, cp)
        return a


def reference_db(meta, ch):
    """The channel's loudest moment in the whole recording, from the peaks every segment keeps."""
    pk = [s["peaks_db"][ch - 1] for s in meta.get("segments") or []
          if len(s.get("peaks_db") or []) >= ch and ch not in (s.get("silent") or [])]
    return max(pk) if pk else None


def _otsu(h, lo, hi):
    """The best line between two heaps of h[lo:hi] (index = dB below full scale, so the loud
    heap is the low indexes): (k, loud mean, quiet mean), the loud heap being lo..k. None when
    everything sits in one place."""
    w = h[lo:hi].astype(np.float64)
    if w.sum() <= 0:
        return None
    w /= w.sum()
    x = np.arange(lo, hi, dtype=np.float64)
    cw, cm = np.cumsum(w), np.cumsum(w * x)
    tot = cm[-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        between = (tot * cw - cm) ** 2 / (cw * (1.0 - cw))
    between[~np.isfinite(between)] = -1.0
    k = int(np.argmax(between))
    if between[k] <= 0:
        return None
    return lo + k, cm[k] / cw[k], (tot - cm[k]) / (1.0 - cw[k])


def signal_stats(vals, ref_db=None):
    """Where one channel's own line between playing and not playing is.

    vals: its stored levels (whole dB below full scale), as much of the recording as is worked
    out. A mic that is not being played still hears the stage, so its levels fall in heaps: the
    source itself, the bleed from the stage under it, and the hiss of a quiet room under that.
      1. The line is first put where it parts the levels into two heaps best (Otsu's method on
         the histogram). That alone separates "something" from the quiet room.
      2. If the loud side is itself two heaps with a clear dip between them (the dip no higher
         than VALLEY of the smaller heap's peak, each heap at least SHARE of it), the line moves
         up to that dip: the source on top, the bleed below.
    So a quiet keyboard and a loud kick each get their own line. With one heap only the channel
    was the same throughout: playing if that level is near its loudest moment in the recording,
    else background.

    -> {thr_db, floor_db, top_db, split} or None when there is nothing to go on."""
    v = np.asarray(vals)
    v = v[v < NOTHING]
    if len(v) < 10:
        return None
    h = np.bincount(v, minlength=NOTHING).astype(np.float64)
    top = -float(np.percentile(v, 5))
    first = _otsu(h, 0, NOTHING)
    if first and first[2] - first[1] >= SPLIT_DB:
        k, loud, quiet = first
        sm = np.convolve(h, np.ones(5) / 5.0, mode="same")
        second = _otsu(h, 0, k + 1)
        if second and second[2] - second[1] >= SPLIT_DB:
            k2 = second[0]
            mass = h[:k + 1].sum()
            if min(h[:k2 + 1].sum(), h[k2 + 1:k + 1].sum()) >= SHARE * mass:
                pa, pb = int(np.argmax(sm[:k2 + 1])), k2 + 1 + int(np.argmax(sm[k2 + 1:k + 1]))
                if pb - pa >= 2:
                    dip = pa + int(np.argmin(sm[pa:pb + 1]))
                    if sm[dip] <= VALLEY * min(sm[pa], sm[pb]):
                        k, loud, quiet = dip, second[1], second[2]
        return {"thr_db": -(k + 0.5), "floor_db": round(-float(quiet), 1),
                "top_db": round(max(top, -float(loud)), 1), "split": True}
    med = -float(np.median(v))
    ref = ref_db if ref_db is not None else top
    thr = ref - ONE_LEVEL_DB
    return {"thr_db": round(thr, 1), "floor_db": round(min(med, thr) - 12.0, 1), "top_db": round(max(top, thr + 1.0), 1),
            "split": False}


def hot_regions(db, t0, thr_db, bin_s=BIN_S):
    """Stretches of `db` (one value per bin, starting at t0 seconds) at or above thr_db."""
    if thr_db is None or not len(db):
        return []
    hot = np.flatnonzero(np.asarray(db) >= thr_db)
    if not len(hot):
        return []
    out, a, b = [], hot[0], hot[0]
    for i in hot[1:]:
        if (i - b) * bin_s > GAP_S:
            out.append((a, b))
            a = i
        b = i
    out.append((a, b))
    end = t0 + len(db) * bin_s
    res = []
    for a, b in out:
        x, y = max(t0, t0 + a * bin_s - PAD_S), min(end, t0 + (b + 1) * bin_s + PAD_S)
        if y - x >= MIN_S:
            res.append([round(x, 2), round(y, 2)])
    return res


def channel_levels(sdir, meta, ch, cache_dir, a, b, n=400, budget_s=6.0, compute=True):
    """Levels of channel `ch` between a and b seconds of the recording, as n values in dB
    (None where not worked out yet), with the stretches where the channel is playing. The line
    between playing and background comes from every level of this channel worked out so far in
    the recording (see signal_stats). Reading stops after budget_s and says pending, so a long
    recording arrives a piece at a time."""
    segs, t = [], 0.0
    for s in meta.get("segments") or []:
        d = s["frames"] / s["rate"]
        segs.append((t, t + d, s))
        t += d
    a = max(0.0, min(float(a), t))
    b = max(a, min(float(b), t))
    ref = reference_db(meta, ch)
    nb = max(1, int(round((b - a) / BIN_S)))
    full = np.full(nb, np.nan, dtype=np.float32)          # the stretch at full resolution
    pending, t_start, seen = False, time.time(), []
    for s0, s1, s in segs:
        if s1 <= a or s0 >= b:
            lv = segment_levels(sdir, s, ch, cache_dir, compute=False)   # looked at before: it counts too
            if lv is not None:
                seen.append(lv)
            continue
        over = time.time() - t_start > budget_s
        lv = segment_levels(sdir, s, ch, cache_dir, compute=compute and not over)
        if lv is None:
            pending = True
            continue
        seen.append(lv)
        step = max(1, int(s["rate"] * BIN_S)) / s["rate"]     # this segment's real bin length
        for k in range(nb):                                 # nearest stored bin for each of ours
            tt = a + (k + 0.5) * BIN_S
            if s0 <= tt < s1:
                i = min(len(lv) - 1, int((tt - s0) / step))
                full[k] = -float(lv[i])
    n = max(1, min(int(n), nb))
    edges = np.linspace(0, nb, n + 1).astype(int)
    vals = []
    for i in range(n):
        part = full[edges[i]:max(edges[i] + 1, edges[i + 1])]
        ok = part[~np.isnan(part)]
        vals.append(round(float(ok.max()), 1) if len(ok) else None)
    known = np.where(np.isnan(full), -float(QUIET), full)
    stats = signal_stats(np.concatenate(seen), ref) if seen and ref is not None else None
    out = {"ch": ch, "a": round(a, 3), "b": round(b, 3), "db": vals, "ref_db": ref,
           "thr_db": None, "floor_db": None, "top_db": None, "split": False,
           "regions": hot_regions(known, a, stats["thr_db"]) if stats else [], "pending": pending}
    out.update(stats or {})
    return out


# ---- the waveform: lowest and highest sample of every hundredth of a second ----------------
WAVE_S = 0.01
FULL = 32767


def read_wave(path, rate):
    """(lowest, highest) sample per WAVE_S of a mono file, as int16 (full scale = FULL): shape (n, 2)."""
    step = max(1, int(rate * WAVE_S))
    lo, hi = [], []
    with sf.SoundFile(path) as f:
        while True:
            d = f.read(step * 1000, dtype="float32")
            if not len(d):
                break
            pad = (-len(d)) % step
            if pad:
                d = np.concatenate([d, np.zeros(pad, dtype=np.float32)])
            d = d.reshape(-1, step)
            lo.append(d.min(axis=1))
            hi.append(d.max(axis=1))
    if not lo:
        return np.zeros((0, 2), dtype=np.int16)
    w = np.stack([np.concatenate(lo), np.concatenate(hi)], axis=1)
    return np.clip(np.round(w * FULL), -FULL, FULL).astype(np.int16)


def segment_wave(sdir, seg, ch, cache_dir, compute=True):
    """The stored waveform of one channel in one segment ((n, 2) int16); None when it is not
    worked out yet and compute is off. Reading it also leaves the heatmap's levels behind."""
    step = max(1, int(seg["rate"] * WAVE_S))
    n = int(np.ceil(seg["frames"] / step))
    if ch in (seg.get("silent") or []) or ch > seg["channels"]:
        return np.zeros((n, 2), dtype=np.int16)
    cp = os.path.join(cache_dir, "%s-ch%02d.w16" % (seg["dir"], ch))

    def kept():
        try:
            a = np.fromfile(cp, dtype=np.int16)
            return a.reshape(n, 2) if len(a) == n * 2 else None
        except (FileNotFoundError, OSError):
            return None
    a = kept()
    if a is not None or not compute:
        return a
    with _file_lock(cp):
        a = kept()
        if a is not None:
            return a
        a = _read_and_keep_wave(sdir, seg, ch, cache_dir, cp, n, step)
    return a


def _read_and_keep_wave(sdir, seg, ch, cache_dir, cp, n, step):
    p = os.path.join(sdir, seg["dir"], "ch%02d.flac" % ch)
    if not os.path.isfile(p):
        return np.zeros((n, 2), dtype=np.int16)
    a = read_wave(p, seg["rate"])
    a = a[:n] if len(a) >= n else np.concatenate([a, np.zeros((n - len(a), 2), dtype=np.int16)])
    os.makedirs(cache_dir, exist_ok=True)
    _keep(a, cp)
    lstep, lp = max(1, int(seg["rate"] * BIN_S)), os.path.join(cache_dir, "%s-ch%02d.u8" % (seg["dir"], ch))
    if lstep == 10 * step and not os.path.exists(lp):          # ten of ours make one of the heatmap's
        m = _bins(seg["frames"], seg["rate"])
        pk = np.abs(a.astype(np.int32)).max(axis=1)
        pk = np.concatenate([pk, np.zeros((-len(pk)) % 10, dtype=pk.dtype)]).reshape(-1, 10).max(axis=1)[:m] / float(FULL)
        lv = np.clip(np.round(-20.0 * np.log10(np.maximum(pk, 1e-9))), 0, QUIET).astype(np.uint8)
        if len(lv) == m:
            _keep(lv, lp)
    return a


def channel_wave(sdir, meta, ch, cache_dir, a, b, n=1500, budget_s=6.0, compute=True):
    """The waveform of channel `ch` between a and b seconds, as n columns: lo and hi (whole
    numbers, full scale = FULL; None where not worked out yet). Reading stops after budget_s
    and says pending, like the levels."""
    segs, t = [], 0.0
    for s in meta.get("segments") or []:
        d = s["frames"] / s["rate"]
        segs.append((t, t + d, s))
        t += d
    a = max(0.0, min(float(a), t))
    b = max(a, min(float(b), t))
    nb = max(1, int(round((b - a) / WAVE_S)))
    lo, hi = np.zeros(nb, dtype=np.int32), np.zeros(nb, dtype=np.int32)
    known = np.zeros(nb, dtype=bool)
    tt = a + (np.arange(nb) + 0.5) * WAVE_S
    pending, t_start = False, time.time()
    for s0, s1, s in segs:
        if s1 <= a or s0 >= b:
            continue
        over = time.time() - t_start > budget_s
        w = segment_wave(sdir, s, ch, cache_dir, compute=compute and not over)
        if w is None:
            pending = True
            continue
        step = max(1, int(s["rate"] * WAVE_S)) / s["rate"]
        k = np.flatnonzero((tt >= s0) & (tt < s1))
        if not len(k) or not len(w):
            continue
        i = np.minimum(len(w) - 1, ((tt[k] - s0) / step).astype(int))
        lo[k], hi[k], known[k] = w[i, 0], w[i, 1], True
    n = max(1, min(int(n), nb))
    e = np.linspace(0, nb, n + 1).astype(int)[:-1]
    ok = np.add.reduceat(known.astype(np.int32), e) > 0
    lo_n = np.minimum.reduceat(np.where(known, lo, FULL), e)
    hi_n = np.maximum.reduceat(np.where(known, hi, -FULL), e)
    return {"ch": ch, "a": round(a, 3), "b": round(b, 3), "full": FULL, "pending": pending,
            "lo": [int(v) if o else None for v, o in zip(lo_n, ok)],
            "hi": [int(v) if o else None for v, o in zip(hi_n, ok)]}
