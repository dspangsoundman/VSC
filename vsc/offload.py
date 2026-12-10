"""Move a finished session to the archive: copy, verify, and only then delete the local audio.

    offload_session(session_dir, archive_root)  ->  {"files", "bytes", "archive"}

The rule that matters: nothing local is deleted until every file of the session has been
read back from the archive and its SHA-256 matches what was read from the local disk. The
read-back bypasses the Mac's file cache (F_NOCACHE), so it is the archive's copy that is
checked, not a copy still in memory.

A copy can stop at any point (the archive went away, a recording started) and carry on
later: files already verified are not copied again (offload.json in the session folder).

Afterwards the local session folder keeps only session.json and offloaded.json; the archive
has the session, checksums.sha256 (sha256sum format) and archive.json.
"""
import hashlib
import json
import os
import shutil
import time

try:
    import fcntl
    NOCACHE = getattr(fcntl, "F_NOCACHE", None)
except ImportError:                       # not a Mac
    fcntl, NOCACHE = None, None

CHUNK = 4 << 20


class Paused(Exception):
    """Stopped on purpose (a recording started): carry on later."""


class VerifyError(Exception):
    pass


def sha_read(path, nocache=True):
    """SHA-256 of a file as it is on its disk."""
    h = hashlib.sha256()
    with open(path, "rb", buffering=0) as f:
        if nocache and NOCACHE is not None:
            fcntl.fcntl(f.fileno(), NOCACHE, 1)
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def sha_copy(src, dst, mb_s=None, should_pause=None):
    """Copy src to dst (through dst.part), returning (sha256 of what was read, bytes)."""
    h, n, t0 = hashlib.sha256(), 0, time.time()
    part = dst + ".part"
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        with open(src, "rb") as fi, open(part, "wb") as fo:
            while True:
                if should_pause and should_pause():
                    raise Paused()
                b = fi.read(CHUNK)
                if not b:
                    break
                h.update(b)
                fo.write(b)
                n += len(b)
                if mb_s:                              # stay polite on the network
                    ahead = n / (mb_s * 1e6) - (time.time() - t0)
                    if ahead > 0:
                        time.sleep(min(ahead, 1.0))
            fo.flush()
            os.fsync(fo.fileno())
        os.replace(part, dst)
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise
    return h.hexdigest(), n


def session_files(sdir, meta):
    """Relative paths of everything that belongs to a closed session, audio first."""
    out = []
    for s in meta["segments"]:
        d = os.path.join(sdir, s["dir"])
        for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if fn.endswith(".flac"):
                out.append(os.path.join(s["dir"], fn))
    extra = [f for f in ("catalog.json", "sections.json", "loops.json", "keep.json", "slides.jsonl", "notes.jsonl") if os.path.isfile(os.path.join(sdir, f))]
    return out + extra + ["session.json"]


def offloaded(sdir):
    return os.path.exists(os.path.join(sdir, "offloaded.json"))


def offload_session(sdir, archive_root, mb_s=None, should_pause=None, progress=None, _sha_read=sha_read):
    with open(os.path.join(sdir, "session.json")) as f:
        meta = json.load(f)
    if meta.get("state") != "closed":
        raise ValueError("session is not closed")
    dest = os.path.join(archive_root, meta["id"])
    spath = os.path.join(sdir, "offload.json")
    try:
        with open(spath) as f:
            status = json.load(f)
    except (FileNotFoundError, ValueError):
        status = {"files": {}}
    files = session_files(sdir, meta)
    total = sum(os.path.getsize(os.path.join(sdir, r)) for r in files)
    free = shutil.disk_usage(archive_root).free
    todo = [r for r in files if r not in status["files"]]
    need = sum(os.path.getsize(os.path.join(sdir, r)) for r in todo)
    if free < need + (1 << 30):
        raise OSError("archive has %.1f GB free, session needs %.1f GB" % (free / 1e9, need / 1e9))
    done = total - need
    for rel in files:
        src, dst = os.path.join(sdir, rel), os.path.join(dest, rel)
        rec = status["files"].get(rel)
        if rec and os.path.exists(dst) and os.path.getsize(dst) == rec["size"]:
            continue                                  # verified on an earlier pass
        sha, size = sha_copy(src, dst, mb_s, should_pause)
        back = _sha_read(dst)
        if back != sha:
            try:
                os.remove(dst)
            except OSError:
                pass
            raise VerifyError("%s: the archive's copy does not match (%s… vs %s…)" % (rel, back[:12], sha[:12]))
        status["files"][rel] = {"sha256": sha, "size": size}
        tmp = spath + ".tmp"
        with open(tmp, "w") as f:
            json.dump(status, f)
        os.replace(tmp, spath)
        done += size
        if progress:
            progress(rel, done, total)
    # every file is verified. One last look that the archive holds all of them at full size.
    for rel in files:
        dst = os.path.join(dest, rel)
        if not os.path.exists(dst) or os.path.getsize(dst) != status["files"][rel]["size"]:
            raise VerifyError("%s is missing or short in the archive" % rel)
    with open(os.path.join(dest, "checksums.sha256"), "w") as f:
        for rel in files:
            f.write("%s  %s\n" % (status["files"][rel]["sha256"], rel.replace(os.sep, "/")))
    info = {"id": meta["id"], "verified": round(time.time(), 2), "files": len(files), "bytes": total,
            "archive": dest}
    with open(os.path.join(dest, "archive.json"), "w") as f:
        json.dump(info, f, indent=1)
    # only now: the local audio goes. session.json stays so this Mac knows what it recorded.
    for s in meta["segments"]:
        shutil.rmtree(os.path.join(sdir, s["dir"]), ignore_errors=True)
    with open(os.path.join(sdir, "offloaded.json"), "w") as f:
        json.dump(info, f, indent=1)
    try:
        os.remove(spath)
    except OSError:
        pass
    return info


# ---- the size cap -----------------------------------------------------------------------
def archive_sessions(root):
    """Sessions in the archive, oldest first: id, folder, bytes of audio, kept, pruned, verified."""
    out = []
    for sid in sorted(os.listdir(root)):
        d = os.path.join(root, sid)
        if not os.path.isfile(os.path.join(d, "session.json")):
            continue
        info = None
        try:
            with open(os.path.join(d, "archive.json")) as f:
                info = json.load(f)
        except (FileNotFoundError, ValueError):
            pass
        pruned = os.path.isfile(os.path.join(d, "pruned.json"))
        out.append({"id": sid, "dir": d, "bytes": 0 if pruned or not info else int(info.get("bytes") or 0),
                    "kept": os.path.isfile(os.path.join(d, "keep.json")), "pruned": pruned,
                    "verified": info is not None})
    return out


def prune(root, cap_bytes, protect=(), dry=False):
    """Bring the archive under its cap by removing the AUDIO of the oldest sessions that are
    not marked kept. session.json and catalog.json stay, with pruned.json, so the record of
    who played what survives. Never touched: kept sessions, the newest session, anything in
    `protect` (what is playing), and sessions whose copy was never verified.
    Returns {"total", "kept", "pruned": [ids], "over": True if kept sessions alone exceed the cap}."""
    ses = archive_sessions(root)
    total = sum(x["bytes"] for x in ses)
    kept = sum(x["bytes"] for x in ses if x["kept"])
    newest = ses[-1]["id"] if ses else None
    gone = []
    for x in ses:
        if total <= cap_bytes:
            break
        if x["kept"] or x["pruned"] or not x["verified"] or x["id"] == newest or x["id"] in protect or not x["bytes"]:
            continue
        if not dry:
            for name in os.listdir(x["dir"]):
                if name.startswith("seg") and os.path.isdir(os.path.join(x["dir"], name)):
                    shutil.rmtree(os.path.join(x["dir"], name), ignore_errors=True)
            with open(os.path.join(x["dir"], "pruned.json"), "w") as f:
                json.dump({"pruned": round(time.time(), 2), "bytes": x["bytes"],
                           "why": "archive over its %.0f GB cap" % (cap_bytes / 1e9)}, f, indent=1)
        total -= x["bytes"]
        gone.append(x["id"])
    return {"total": total, "kept": kept, "pruned": gone, "over": total > cap_bytes}
