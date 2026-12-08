"""Checks for offload.py with plain folders standing in for the Mac and the archive."""
import hashlib
import json
import os
import tempfile

import numpy as np

from vsc import offload
from vsc.session import Session


def make(root, sid="s1", state="closed"):
    ses = Session(root, sid, segment_min=1 / 60, silent_db=-60.0)
    x = (np.random.default_rng(3).standard_normal((48000 * 3, 4)) * 0.1).astype(np.float32)
    x[:, 2] = 0
    ses.write(x, 48000, 0.0)
    if state == "closed":
        ses.close(3.0)
    return os.path.join(root, sid)


def tree(d):
    return sorted(os.path.relpath(os.path.join(r, f), d) for r, _, fs in os.walk(d) for f in fs)


def test_ok():
    local, arch = tempfile.mkdtemp(), tempfile.mkdtemp()
    sdir = make(local)
    before = {r: hashlib.sha256(open(os.path.join(sdir, r), "rb").read()).hexdigest() for r in tree(sdir)}
    info = offload.offload_session(sdir, arch)
    assert tree(sdir) == ["offloaded.json", "session.json"], tree(sdir)       # audio gone locally
    got = tree(os.path.join(arch, "s1"))
    assert info["files"] == 10 and len(got) == 12, got                        # 3 segs x 3 live channels + session.json
    for line in open(os.path.join(arch, "s1", "checksums.sha256")):
        sha, rel = line.strip().split("  ")
        assert hashlib.sha256(open(os.path.join(arch, "s1", rel), "rb").read()).hexdigest() == sha == before[rel]
    print("copy, verify, delete: %d files, local audio removed, archive checksums match" % info["files"])


def test_bad_copy_keeps_local():
    local, arch = tempfile.mkdtemp(), tempfile.mkdtemp()
    sdir = make(local)
    files = tree(sdir)
    n = [0]
    def bad(path, nocache=True):
        n[0] += 1
        return "0" * 64 if n[0] == 4 else offload.sha_read(path, nocache)      # the 4th read-back is wrong
    try:
        offload.offload_session(sdir, arch, _sha_read=bad)
        raise SystemExit("a bad copy was accepted")
    except offload.VerifyError:
        pass
    assert [f for f in tree(sdir) if f != "offload.json"] == files, "local files were touched"
    assert not offload.offloaded(sdir)
    assert len([f for f in tree(os.path.join(arch, "s1")) if f.endswith(".flac")]) == 3   # the bad one was removed
    info = offload.offload_session(sdir, arch)                                 # next try finishes the job
    assert tree(sdir) == ["offloaded.json", "session.json"] and info["files"] == 10
    print("a copy that does not verify: nothing local deleted, the retry completes")


def test_pause_and_resume():
    local, arch = tempfile.mkdtemp(), tempfile.mkdtemp()
    sdir = make(local)
    seen = []
    try:
        offload.offload_session(sdir, arch, should_pause=lambda: len(seen) >= 2, progress=lambda r, d, t: seen.append(r))
        raise SystemExit("did not pause")
    except offload.Paused:
        pass
    assert len(seen) == 2 and os.path.isdir(os.path.join(sdir, "seg0001")) and not offload.offloaded(sdir)
    assert not [f for f in tree(arch) if f.endswith(".part")]
    again = []
    offload.offload_session(sdir, arch, progress=lambda r, d, t: again.append(r))
    assert len(again) == 8 and not set(again) & set(seen), again               # verified files are not copied twice
    print("paused after 2 files, resumed with the other 8")


def test_open_session_untouched():
    local, arch = tempfile.mkdtemp(), tempfile.mkdtemp()
    sdir = make(local, state="recording")
    try:
        offload.offload_session(sdir, arch)
        raise SystemExit("offloaded a session that is still recording")
    except ValueError:
        pass
    assert not os.listdir(arch)
    print("a session still recording is left alone")


def test_cap():
    local, arch = tempfile.mkdtemp(), tempfile.mkdtemp()
    for sid in ("2026-01-04", "2026-01-11", "2026-01-18", "2026-01-25"):
        sdir = make(local, sid)
        if sid == "2026-01-11":
            json.dump({"kept": True}, open(os.path.join(sdir, "keep.json"), "w"))
        offload.offload_session(sdir, arch)
    ses = offload.archive_sessions(arch)
    one = ses[0]["bytes"]
    assert [x["kept"] for x in ses] == [False, True, False, False] and one > 0
    assert offload.prune(arch, 10 * one)["pruned"] == []                       # under the cap: nothing happens
    assert offload.prune(arch, int(2.5 * one), dry=True)["pruned"] == ["2026-01-04", "2026-01-18"]
    assert os.path.isdir(os.path.join(arch, "2026-01-04", "seg0001"))          # a dry run deletes nothing
    r = offload.prune(arch, int(2.5 * one))
    assert r["pruned"] == ["2026-01-04", "2026-01-18"] and not r["over"], r    # oldest first, the kept one skipped
    left = tree(os.path.join(arch, "2026-01-04"))
    assert "session.json" in left and "pruned.json" in left and not [f for f in left if f.endswith(".flac")], left
    assert [f for f in tree(os.path.join(arch, "2026-01-11")) if f.endswith(".flac")]      # kept: untouched
    assert [f for f in tree(os.path.join(arch, "2026-01-25")) if f.endswith(".flac")]      # the newest is never removed
    r = offload.prune(arch, int(0.5 * one))                                    # kept + newest alone exceed it
    assert r["pruned"] == [] and r["over"], r
    assert offload.prune(arch, int(2.5 * one), protect=("2026-01-25",))["pruned"] == []
    print("cap: oldest unkept audio removed first; kept, newest and the record of each session stay")


if __name__ == "__main__":
    test_ok(); test_bad_copy_keeps_local(); test_pause_and_resume(); test_open_session_untouched(); test_cap()
    print("ok")
