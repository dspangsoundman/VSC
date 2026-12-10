import json
import os
import threading
import time

import numpy as np
import pytest

from vsc import service as R
from vsc.session import Session


def make(root, sid="t", seconds=60.0, rate=8000):
    ses = Session(str(root), sid, names={}, segment_min=1, silent_db=-60.0)
    x = np.full((int(seconds * rate), 1), 0.1, dtype=np.float32)
    ses.write(x, rate, 0.0)
    ses.close(seconds)


def titles(v):
    return [(x["t"], x["d"], x["title"], x["kind"]) for p in v["parts"] for x in p["sections"]]


def test_split_join_rename(tmp_path, monkeypatch):
    make(tmp_path)
    monkeypatch.setattr(R, "ROOT", str(tmp_path))
    R.cfg.update(archive_path="")
    R._meta_cache.clear()
    assert len(titles(R.catalog_view("t"))) == 1 and not R.catalog_view("t")["custom_sections"]

    v = R.sections_edit("t", {"action": "split", "t": 20})
    assert [(a, b) for a, b, _, _ in titles(v)] == [(0.0, 20.0), (20.0, 40.0)] and v["custom_sections"]
    v = R.sections_edit("t", {"action": "split", "t": 45, "title": "Closing song"})
    v = R.sections_edit("t", {"action": "rename", "t": 20, "title": "  Sermon  ", "kind": "talk"})
    assert titles(v)[1][2:] == ("Sermon", "talk") and titles(v)[2][2] == "Closing song"
    assert os.path.isfile(os.path.join(str(tmp_path), "t", "sections.json"))

    v = R.sections_edit("t", {"action": "join", "t": 45})
    assert [(a, b, n) for a, b, n, _ in titles(v)] == [(0.0, 20.0, titles(v)[0][2]), (20.0, 40.0, "Sermon")]
    for bad in ({"action": "split", "t": 20.4}, {"action": "join", "t": 0}, {"action": "rename", "t": 7, "title": "x"},
                {"action": "rename", "t": 20, "title": " "}, {"action": "nope", "t": 1}):
        with pytest.raises(ValueError):
            R.sections_edit("t", bad)
    with pytest.raises(ValueError):
        R.sections_edit("../t", {"action": "reset"})

    v = R.sections_edit("t", {"action": "reset"})
    assert len(titles(v)) == 1 and not v["custom_sections"]
    assert not os.path.exists(os.path.join(str(tmp_path), "t", "sections.json"))


def test_lines_follow_changed_sections():
    slides = [{"t": 0, "pres": "Song A", "song": True, "text": "one"}, {"t": 10, "pres": "Song A", "song": True, "text": "two"},
              {"t": 30, "pres": "Song A", "song": True, "text": "three"}]
    p = R.build_parts(60, slides, custom=[{"t": 0, "title": "A1", "kind": "song"}, {"t": 20, "title": "A2", "kind": "song"}])
    a, b = p[0]["sections"]
    assert [x["title"] for x in a["lines"]] == ["one", "two"] and [x["title"] for x in b["lines"]] == ["three"]


def test_list_does_not_wait_on_an_archive_that_hangs(tmp_path, monkeypatch):
    make(tmp_path / "local")
    arc = tmp_path / "arc"
    arc.mkdir()
    monkeypatch.setattr(R, "ROOT", str(tmp_path / "local"))
    R.cfg.update(archive_path=str(arc))
    R._meta_cache.clear()
    hold = threading.Event()
    real = os.listdir
    monkeypatch.setattr(os, "listdir", lambda p=".": (hold.wait(20), real(p))[1] if str(p) == str(arc) else real(p))
    R.stop.clear()
    th = threading.Thread(target=R.archive_watch, daemon=True)
    th.start()
    try:
        t0 = time.time()
        assert [s["id"] for s in R.sessions_list()] == ["t"]          # the local one, without the archive
        assert time.time() - t0 < 3
        time.sleep(4.5)
        assert R.arch["why"] == "hang" and not R.state()["archive"]["answering"]
        with pytest.raises(RuntimeError, match="not answering"):
            R.archive_ready()
        hold.set()
        t1 = time.time()
        while not R.arch["ok"] and time.time() - t1 < 8:
            time.sleep(0.1)
        assert R.arch["ok"] and R.state()["archive"]["answering"] and R.archive_dir() == str(arc)
    finally:
        hold.set()
        R.stop.set()
        th.join(8)
        R.stop.clear()
        R.arch.update(ok=None, why="", path=None, watch=False)
        R._asked.clear()
        R.cfg.update(archive_path="")


def test_saved_loops(tmp_path, monkeypatch):
    make(tmp_path)
    monkeypatch.setattr(R, "ROOT", str(tmp_path))
    R.cfg.update(archive_path="")
    R._meta_cache.clear()
    assert R.catalog_view("t")["loops"] == []
    r2 = R.loops_edit("t", {"action": "add", "a": 30, "b": 34.567, "ch": "3"})
    r1 = R.loops_edit("t", {"action": "add", "a": 10, "b": 12})
    assert [(x["a"], x["b"], x.get("ch")) for x in r1["loops"]] == [(10.0, 12.0, None), (30.0, 34.57, 3)]
    assert r1["id"] != r2["id"]
    m = R.loops_edit("t", {"action": "move", "id": r2["id"], "a": 29, "b": 99})          # ends stay inside the recording
    assert [x for x in m["loops"] if x["id"] == r2["id"]][0]["b"] == 60.0
    assert len(R.catalog_view("t")["loops"]) == 2
    for bad in ({"action": "add", "a": 5, "b": 5.2}, {"action": "move", "id": "nope", "a": 1, "b": 3},
                {"action": "remove", "id": "nope"}, {"action": "what"}):
        with pytest.raises(ValueError):
            R.loops_edit("t", bad)
    assert [x["id"] for x in R.loops_edit("t", {"action": "remove", "id": r1["id"]})["loops"]] == [r2["id"]]
