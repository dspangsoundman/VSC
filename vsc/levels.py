"""How loud one channel was through a recording, for the page's heatmap.

A segment's file for the channel is read once and reduced to one peak every BIN_S seconds,
kept as a small file beside VSC's other working files (never inside the recording). From
those: the levels of any stretch, and the stretches where the channel is "hot".
"""
import os
import time

import numpy as np
import soundfile as sf

BIN_S = 0.1          # one value every tenth of a second
QUIET = 120          # stored as whole dB below full scale, 0..QUIET
HOT_DB = 15.0        # hot = within this many dB of the channel's loudest moment in the recording
GAP_S = 2.5          # hot moments closer together than this are one stretch
PAD_S = 0.3          # a stretch starts a little before its first hit and ends a little after its last
MIN_S = 1.5          # a single hit on its own is not a stretch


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
    try:
        a = np.fromfile(cp, dtype=np.uint8)
        if len(a) == n:
            return a
    except (FileNotFoundError, OSError):
        pass
    if not compute:
        return None
    p = os.path.join(sdir, seg["dir"], "ch%02d.flac" % ch)
    if not os.path.isfile(p):
        return np.full(n, QUIET, dtype=np.uint8)
    a = read_segment(p, seg["rate"])
    a = a[:n] if len(a) >= n else np.concatenate([a, np.full(n - len(a), QUIET, dtype=np.uint8)])
    os.makedirs(cache_dir, exist_ok=True)
    tmp = cp + ".tmp%d" % os.getpid()
    a.tofile(tmp)
    os.replace(tmp, cp)
    return a


def reference_db(meta, ch):
    """The channel's loudest moment in the whole recording, from the peaks every segment keeps."""
    pk = [s["peaks_db"][ch - 1] for s in meta.get("segments") or []
          if len(s.get("peaks_db") or []) >= ch and ch not in (s.get("silent") or [])]
    return max(pk) if pk else None


def hot_regions(db, t0, ref_db, bin_s=BIN_S):
    """Stretches of `db` (one value per bin, starting at t0 seconds) where the channel is hot."""
    if ref_db is None or not len(db):
        return []
    hot = np.flatnonzero(np.asarray(db) >= ref_db - HOT_DB)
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
    (None where not worked out yet), with the hot stretches. Reading stops after budget_s and
    says pending, so a long recording arrives a piece at a time."""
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
    pending, t_start = False, time.time()
    for s0, s1, s in segs:
        if s1 <= a or s0 >= b:
            continue
        over = time.time() - t_start > budget_s
        lv = segment_levels(sdir, s, ch, cache_dir, compute=compute and not over)
        if lv is None:
            pending = True
            continue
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
    return {"ch": ch, "a": round(a, 3), "b": round(b, 3), "db": vals, "ref_db": ref, "hot_db": HOT_DB,
            "regions": hot_regions(known, a, ref), "pending": pending}
