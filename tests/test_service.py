import os as _os
_os.environ["VSC_KEYCHAIN_FILE"] = "1"
"""Checks for the recorder service, with no audio device and no network. Needs numpy + soundfile."""
import json
import os
import tempfile

import numpy as np
import soundfile as sf

from vsc.session import Session
from vsc import service as R


def run(rate, channels=6, seconds=5.0, segment_min=2 / 60, block=4410):
    """A ramp on every live channel, so any lost or doubled sample shows. Channel 3 has no
    input at all, channel 5 only one-bit noise, channel 6 only in the second half."""
    root = tempfile.mkdtemp()
    ses = Session(root, "t", names={"1": "KICK"}, segment_min=segment_min, silent_db=-90.0)
    n = int(seconds * rate)
    x = np.zeros((n, channels), dtype=np.float32)
    ramp = (np.arange(n) % 1000) / 2000.0
    for c in (0, 1, 3):
        x[:, c] = ramp * (c + 1) / 4
    x[:, 4] = np.random.default_rng(1).integers(-1, 2, n) / 8388608.0
    x[n // 2:, 5] = ramp[n // 2:]
    for i in range(0, n, block):
        ses.write(x[i:i + block], rate, 1000.0 + i / rate)
    ses.close(1000.0 + seconds)
    return root, x, json.load(open(os.path.join(root, "t", "session.json")))


def check(rate):
    root, x, m = run(rate)
    segs = m["segments"]
    assert m["state"] == "closed" and len(segs) == 3, len(segs)
    assert [s["frames"] for s in segs] == [2 * rate, 2 * rate, rate], [s["frames"] for s in segs]
    assert abs(segs[1]["start"] - 1002.0) < 1e-3 and all(s["rate"] == rate for s in segs)
    pos = 0
    for s in segs:
        d = os.path.join(root, "t", s["dir"])
        assert 3 in s["silent"] and 5 in s["silent"], s["silent"]         # no input, and 1-bit noise
        assert (6 in s["silent"]) == (s["n"] == 1), (s["n"], s["silent"])   # ch 6 only sang later
        for c in range(1, 7):
            p = os.path.join(d, "ch%02d.flac" % c)
            assert os.path.exists(p) == (c not in s["silent"]), (s["n"], c)
            if c not in s["silent"]:
                y, r = sf.read(p, dtype="float32")
                assert r == rate and len(y) == s["frames"]
                assert np.abs(y - x[pos:pos + s["frames"], c - 1]).max() < 2 / 8388608.0   # 24-bit exact
        pos += s["frames"]
    assert pos == len(x)                                                  # nothing lost between segments
    print("%d Hz: 3 segments, sample-exact across the cuts, silent channels left out" % rate)


def check_rate_change():
    root = tempfile.mkdtemp()
    ses = Session(root, "t", segment_min=1)
    ses.write(np.full((48000, 4), 0.1, dtype=np.float32), 48000, 0.0)
    ses.write(np.full((96000, 4), 0.1, dtype=np.float32), 96000, 1.0)     # the device went to 96 kHz
    ses.write(np.full((96000, 8), 0.1, dtype=np.float32), 96000, 2.0)     # and then got wider
    ses.close(3.0)
    segs = json.load(open(os.path.join(root, "t", "session.json")))["segments"]
    assert [(s["rate"], s["channels"], s["seconds"]) for s in segs] == [(48000, 4, 1.0), (96000, 4, 1.0), (96000, 8, 1.0)], segs
    print("rate or channel count changing mid-recording starts a new segment")


def check_schedule():
    import datetime as dt
    from vsc.service import next_window, window_at
    W = [{"day": "sun", "start": "05:30", "stop": "13:00"}, {"day": "thu", "start": "18:30", "stop": "21:00"}]
    sun = dt.datetime(2026, 12, 6)                       # a Sunday
    assert window_at(sun.replace(hour=5, minute=29), W) is None
    k = window_at(sun.replace(hour=5, minute=30), W)
    assert k and k[0] == "2026-12-06_0530" and k[2].hour == 13
    assert window_at(sun.replace(hour=12, minute=59), W)[0] == "2026-12-06_0530"
    assert window_at(sun.replace(hour=13, minute=0), W) is None
    assert window_at(dt.datetime(2026, 12, 7, 9, 0), W) is None                       # Monday
    assert next_window(sun.replace(hour=14), W) == dt.datetime(2026, 12, 10, 18, 30)  # Thursday rehearsal
    assert next_window(dt.datetime(2026, 12, 10, 22, 0), W) == dt.datetime(2026, 12, 13, 5, 30)
    assert next_window(sun.replace(hour=6), W) == dt.datetime(2026, 12, 10, 18, 30)   # inside a window: the one after
    assert window_at(sun.replace(hour=6), [{"day": "sun", "start": "bad", "stop": "13:00"}]) is None
    # ending early on Walkout: only after the time, and only once something else has been up since
    import time as _t
    from vsc import service as R
    w = {"day": "sun", "start": "07:00", "stop": "13:00", "stop_after": "10:50", "stop_on": "Walkout"}
    def pp(name): R.ppn.update(name=name, t=_t.time(), ok=True)
    R.ppn["other_since"] = 0.0
    pp("Walkout"); assert not R.walkout(w, sun.replace(hour=10, minute=20))      # first service's walkout
    pp("Walkout"); assert not R.walkout(w, sun.replace(hour=10, minute=51))      # still the old one at 10:51
    pp("Who You Say I Am"); assert not R.walkout(w, sun.replace(hour=11, minute=0))
    pp("Benediction"); assert not R.walkout(w, sun.replace(hour=12, minute=10))
    pp("Walkout"); assert R.walkout(w, sun.replace(hour=12, minute=13))           # the real one
    R.ppn.update(ok=False); assert not R.walkout(w, sun.replace(hour=12, minute=14))   # ProPresenter not answering
    pp("Walkout"); assert not R.walkout({"day": "sun", "start": "07:00", "stop": "13:00"}, sun.replace(hour=12, minute=13))
    print("schedule: windows open and close on the minute; Walkout ends it only after 10:50 and after something else was up")


def check_jumps():
    from vsc.service import jumps
    log = [{"t": 1, "pres": "Call To Worship", "index": 0, "text": "", "song": False},
           {"t": 5, "pres": "Who You Say I Am", "index": 0, "text": "", "song": True},
           {"t": 9, "pres": "Who You Say I Am", "index": 1, "text": "Who am I that\nthe highest King", "song": True},
           {"t": 20, "pres": "Who You Say I Am", "index": 2, "text": "I was lost but", "song": True},
           {"t": 40, "pres": "Giving Moment", "index": 0, "text": "", "song": False},
           {"t": 44, "pres": "Giving Moment", "index": 1, "text": "", "song": False},
           {"t": 60, "pres": "Sermon Slides", "index": 0, "text": "Hebrews 4", "song": False},
           {"t": 90, "pres": "Sermon Slides", "index": 1, "text": "Point one", "song": False},
           {"t": 120, "pres": "Who You Say I Am", "index": 26, "text": "Who the Son sets free"},   # an old row: no song flag
           ]
    j = [(x["t"], x["kind"], x["title"]) for x in jumps(log)]
    assert j == [(1, "item", "Call To Worship"), (5, "song", "Who You Say I Am"), (9, "line", "Who am I that"),
                 (20, "line", "I was lost but"), (40, "item", "Giving Moment"), (60, "item", "Sermon Slides"),
                 (120, "item", "Who You Say I Am")], j
    print("jump points: every lyric line of a song, one point for anything else")


SUNDAY_SLIDES = [
    {"t": 2, "pres": "Countdown", "song": False, "text": ""},
    {"t": 300, "pres": "Holy, Holy, Holy", "song": True, "text": ""},
    {"t": 310, "pres": "Holy, Holy, Holy", "song": True, "text": "Holy, holy, holy\nLord God Almighty"},
    {"t": 400, "pres": "Holy, Holy, Holy", "song": True, "text": "Early in the morning"},
    {"t": 900, "pres": "Countdown", "song": False, "text": ""},                       # first service
    {"t": 1000, "pres": "Welcome", "song": False, "text": ""},
    {"t": 1100, "pres": "Holy, Holy, Holy", "song": True, "text": "Holy, holy, holy\nLord God Almighty"},
    {"t": 1300, "pres": "Sermon Slides", "song": False, "text": "Hebrews 4"},
    {"t": 1400, "pres": "Sermon Slides", "song": False, "text": "Point one"},
    {"t": 2000, "pres": "Walkout", "song": False, "text": ""},
    {"t": 2100, "pres": "Holy, Holy, Holy", "song": True, "text": "Holy, holy, holy\nLord God Almighty"},  # second service
    {"t": 2300, "pres": "Benediction", "song": False, "text": ""},
]
SUNDAY_TL = [{"t": 1000, "title": "Welcome", "service": "First service", "at": "2026-11-29T09:00:00-05:00"},
             {"t": 1300, "title": "Sermon", "service": "First service"},
             {"t": 2050, "title": "Holy, Holy, Holy", "service": "Second service", "at": "2026-11-29T10:45:00-05:00", "song": "Holy"}]


def check_parts():
    from vsc.service import build_parts
    parts = build_parts(2500, SUNDAY_SLIDES, SUNDAY_TL, label="Sunday")
    assert [p["name"] for p in parts] == ["Rehearsal", "First service", "Second service"], [p["name"] for p in parts]
    assert parts[1]["at"] == "9:00 AM" and parts[2]["at"] == "10:45 AM", (parts[1]["at"], parts[2]["at"])
    reh, first, second = (p["sections"] for p in parts)
    assert [(x["title"], x["kind"]) for x in reh] == [("Countdown", "item"), ("Holy, Holy, Holy", "song"), ("Countdown", "item")], reh   # first slide at 2 s: counts from 0
    assert reh[0]["t"] == 0 and reh[1]["t"] == 300 and reh[1]["d"] == 600 and reh[-1]["t"] + reh[-1]["d"] == 1000
    assert [ln["title"] for ln in reh[1]["lines"]] == ["Holy, holy, holy", "Early in the morning"]
    assert [(x["title"], x["kind"], x["t"]) for x in first] == [("Welcome", "talk", 1000), ("Holy, Holy, Holy", "song", 1100),
                                                               ("Sermon Slides", "talk", 1300), ("Walkout", "item", 2000)], first
    assert first[-1]["d"] == 50                       # cut where the second service begins
    assert [(x["title"], x["t"]) for x in second] == [("Walkout", 2050), ("Holy, Holy, Holy", 2100), ("Benediction", 2300)], second
    assert second[-1]["t"] + second[-1]["d"] == 2500 and second[1]["lines"][0]["t"] == 2100
    # no slide log: sections from the timeline; one service only: one part
    p = build_parts(1500, [], SUNDAY_TL[:2], label="x")
    assert len(p) == 1 and p[0]["name"] == "First service" and [(x["title"], x["kind"]) for x in p[0]["sections"]] == \
        [("Start", "item"), ("Welcome", "talk"), ("Sermon", "talk")], p
    # neither: one section over the whole recording
    p = build_parts(149.3, [], [], label="Test")
    assert p == [{"name": "Recording", "at": "", "sections": [{"t": 0.0, "d": 149.3, "title": "Test", "kind": "item", "lines": []}]}], p
    # not split by ProPresenter: one piece, whatever the slide log and timeline say
    p = build_parts(2500, SUNDAY_SLIDES, SUNDAY_TL, split=False, label="Choir")
    assert len(p) == 1 and len(p[0]["sections"]) == 1 and p[0]["sections"][0]["title"] == "Choir" and p[0]["sections"][0]["d"] == 2500
    print("parts: rehearsal + two services cut at the first item of each; songs/talk/item; lyric lines; fallbacks; not split = one piece")


def check_pause():
    """Pause = silence with the position held (after one faded block); resume fades back in
    and carries on from the same sample."""
    import collections
    from vsc import service as R
    R.pl.update(rate_out=48000, position=0.0)
    blk = np.ones((4800, 2), dtype=np.float32)
    R.pb.update(fifo=collections.deque([(blk, 10.0), (blk * 2, 10.1)]), off=0, queued=9600, faded=False, fading=False,
                pausing=False, paused=False, fadein=False, ended=False, starved=False)
    out = np.zeros((1000, 2), dtype=np.float32)
    R.play_cb(out, 1000, None, None); assert out[0, 0] == 1 and R.pb["queued"] == 8600
    R.pb["pausing"] = True
    R.play_cb(out, 1000, None, None)
    assert out[0, 0] == 1 and out[-1, 0] == 0 and R.pb["paused"] and R.pb["queued"] == 8600   # faded, nothing used up
    for _ in range(5):
        out[:] = 7; R.play_cb(out, 1000, None, None); assert not out.any()                   # silence, position held
    assert R.pb["queued"] == 8600 and R.pl["underruns"] == 0
    R.pb.update(paused=False, fadein=True)
    R.play_cb(out, 1000, None, None)
    assert out[0, 0] == 0 and abs(out[-1, 0] - 1) < 1e-6 and R.pb["off"] == 2000 and abs(R.pl["position"] - (10.0 + 1000 / 48000)) < 0.01
    out = np.zeros((3000, 2), dtype=np.float32); R.play_cb(out, 3000, None, None)
    assert out[2799, 0] == 1 and out[2800, 0] == 2                                         # straight on into the next block
    print("pause: one faded block, then silence with nothing used up; resume fades in from the same sample")


def check_starved():
    """A jump empties the read-ahead: the callback must play silence (and the tail of a short
    block), not raise. It used to raise NameError, which killed the output stream."""
    import collections
    from vsc import service as R
    R.pl.update(rate_out=48000, position=0.0, underruns=0)
    R.pb.update(fifo=collections.deque(), off=0, queued=0, faded=False, fading=False,
                pausing=False, paused=False, fadein=False, ended=False, starved=True)
    out = np.full((1000, 2), 7, dtype=np.float32)
    R.play_cb(out, 1000, None, None); assert not out.any()                  # empty after a jump: silence
    R.pb.update(fifo=collections.deque([(np.ones((400, 2), dtype=np.float32), 5.0)]), queued=400, starved=False)
    out[:] = 7; R.play_cb(out, 1000, None, None)
    assert (out[:400] == 1).all() and not out[400:].any() and R.pl["underruns"] == 1   # short: the rest silent
    R.pb.update(fifo=collections.deque([(np.ones((4800, 2), dtype=np.float32), 6.0)]), queued=4800, off=0)
    out[:] = 7; R.play_cb(out, 1000, None, None); assert (out == 1).all()   # the read caught up: sound again
    print("starved: silence while the jump's read catches up, then sound, no exception")




def check_map():
    rows = R.clean_map([{"ch": "2", "console": " 24 ", "name": "Kick   In"}, {"ch": 1, "console": "1", "name": "Vox"},
                        {"ch": 0, "name": "bad"}, {"ch": "x"}, {"ch": 2, "console": "25", "name": "Kick Out"}])
    assert rows == [{"ch": 1, "console": "1", "name": "Vox"}, {"ch": 2, "console": "25", "name": "Kick Out"}], rows
    assert R.map_names(rows + [{"ch": 3, "console": "", "name": ""}]) == {"1": {"name": "Vox", "console": "1"},
                                                                        "2": {"name": "Kick Out", "console": "25"}}
    assert R.name_of({"name": "KI"}) == "KI" and R.name_of("Old") == "Old" and R.name_of(None) == ""
    print("map: one row per recorded channel, cleaned and sorted; empty rows dropped")


def check_settings():
    R.HOME = tempfile.mkdtemp(); R.ROOT = os.path.join(R.HOME, "sessions"); R.CONF = os.path.join(R.HOME, "config.json")
    os.makedirs(R.ROOT)
    R.st["state"], R.pl["state"] = "idle", "stopped"
    ok, msg = R.settings_update({"device": "SoundGrid", "channels": 54, "propresenter": "192.168.1.20:1025",
                                 "channel_map": [{"ch": 1, "console": "24", "name": "Kick"}],
                                 "pco": {"service_types": [{"id": "77", "name": "Sunday"}, {"id": "x"}]}})
    assert ok, msg
    assert R.cfg["propresenter"] == "http://192.168.1.20:1025" and R.cfg["channels"] == 54
    assert R.cfg["pco"]["service_types"] == [{"id": "77", "name": "Sunday"}]
    assert json.load(open(R.CONF))["device"] == "SoundGrid"                     # saved
    assert R.settings_update({"propresenter": "pp.local"})[0] and R.cfg["propresenter"] == "http://pp.local:50001"
    assert not R.settings_update({"propresenter": "http://a/b"})[0]
    assert not R.settings_update({"channels": 9999})[0]
    assert not R.settings_update({"archive_path": "Volumes/x"})[0]
    R.st["state"] = "recording"
    assert not R.settings_update({"device": "Other"})[0]                        # not while recording
    R.st["state"] = "idle"
    v = R.settings_view()
    assert v["pco"]["token_set"] is False and "secret" not in json.dumps(v)
    print("settings: validated, saved, no device change while busy, the token never shown")


def check_pco_shape():
    from vsc import pco
    assert pco.local_day("2026-12-06T14:00:00Z") == "2026-12-06" and pco.local_day(None) is None
    c = pco.Client("a", "b")
    pages = {
        "/service_types": {"data": [{"id": "77", "attributes": {"name": "Sunday"}}]},
        "/service_types/77/plans": {"data": [
            {"id": "1", "attributes": {"title": "Week 1", "dates": "Dec 6", "sort_date": "2026-12-06T15:00:00Z"}},
            {"id": "2", "attributes": {"title": "Far", "dates": "Mar 1", "sort_date": "2027-03-01T15:00:00Z"}}]},
        "/service_types/77/plans/1/items": {"data": [{"attributes": {"title": "Opening", "item_type": "header"}},
                                                     {"attributes": {"title": "Holy", "item_type": "song", "length": 300}}]},
        "/service_types/77/plans/1/team_members": {"data": [
            {"attributes": {"name": "A B", "team_position_name": "Bass", "status": "C"}},
            {"attributes": {"name": "C D", "team_position_name": "Keys", "status": "D"}}]},
    }
    pages["/service_types/77/plans/1/plan_times"] = {"data": [
        {"id": "9", "attributes": {"name": "", "time_type": "service", "starts_at": "2026-12-06T12:00:00", "ends_at": "2026-12-06T13:15:00"}},
        {"id": "8", "attributes": {"name": "Run", "time_type": "rehearsal", "starts_at": "2026-12-06T10:30:00", "ends_at": None}}]}
    c.get = lambda path, **kw: pages[path]
    import datetime as dt
    plans = c.plans_around(["77"], today=dt.date(2026, 12, 8))
    assert [p["id"] for p in plans] == ["1"], plans                              # outside the window: left out
    p = plans[0]
    assert p["service_type"] == "Sunday" and p["service_type_id"] == "77" and p["day"] == "2026-12-06"
    assert p["items"] == [{"title": "Holy", "song": True, "kind": "song", "length": 300}]
    assert p["people"][1] == {"name": "C D", "position": "Keys", "status": "declined"}
    assert p["times"] == [{"id": "8", "name": "Run", "type": "rehearsal", "day": "2026-12-06", "start": "10:30", "stop": None},
                          {"id": "9", "name": "", "type": "service", "day": "2026-12-06", "start": "12:00", "stop": "13:15"}]
    print("pco: plans in the window, headers dropped, statuses spelled out")


def check_start_linked():
    """A plan from the cache links a recording: preliminary catalog at once, names from the map.
    No audio device: the stream is faked."""
    import time as _t
    R.HOME = tempfile.mkdtemp(); R.ROOT = os.path.join(R.HOME, "sessions"); R.CONF = os.path.join(R.HOME, "config.json")
    os.makedirs(R.ROOT)
    R.st.update(state="idle"); R.pl.update(state="stopped")
    R.cfg.update(channel_map=[{"ch": 1, "console": "24", "name": "KI"}], propresenter=None,
                 pco={"service_types": [{"id": "5", "name": "Main"}, {"id": "6", "name": "Other"}]})
    today = _t.strftime("%Y-%m-%d")
    R.cache_put("plans.json", {"received": _t.time(), "plans": [
        {"id": "800", "title": "Other plan", "day": today, "service_type_id": "6", "people": [], "items": []},
        {"id": "900", "title": "Week 9", "day": today, "service_type_id": "5",
         "people": [{"name": "P One", "position": "Electric 1", "status": "confirmed"},
                    {"name": "Nobody", "position": "Bass", "status": "declined"}],
         "items": [{"title": "Holy", "song": True}]}]})
    assert R.plan_of_today()["id"] == "900"                                      # the first service type wins
    def fake_open():
        R.st.update(rate=48000.0, channels=4)
        R.rec.update(frames=0, off=None, last_block=_t.time() + 60)
        return "fake device"
    R.open_stream = fake_open
    assert R.start_recording("x", plan="nope")[0] is False
    ok, sid = R.start_recording("", tags=["choir"], plan="900")
    assert ok, sid
    st = R.state()["recording"]
    assert st["label"] == "Week 9" and st["plan"]["id"] == "900" and st["names"] == {"1": "KI"}
    assert st["people"] == [{"name": "P One", "position": "Electric 1"}]
    R.cfg["channel_map"] = [{"ch": 1, "console": "24", "name": "KICK IN"}]
    R.stop_recording(by_hand=True)
    m = json.load(open(os.path.join(R.ROOT, sid, "session.json")))
    assert m["state"] == "closed" and m["names"]["1"] == {"name": "KICK IN", "console": "24"}   # refreshed at close
    print("start: today's plan by service type order, catalog with people, names from the map at start and close")


def test_all():
    for f in (check_parts, check_pause, check_starved, check_schedule, check_jumps, check_map, check_settings,
              check_pco_shape, check_start_linked, check_rate_change):
        f()
    check(48000)
    check(96000)


def test_dlive_settings_and_read_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("VSC_HOME", str(tmp_path))
    for bad in ("example.com", "8.8.8.8", "::1"):
        ok, msg = R.settings_update({"dlive": {"host": bad}})
        assert not ok
    monkeypatch.setattr(R, "save_cfg", lambda up: None)
    monkeypatch.setattr(R, "log", lambda *a, **k: None)
    monkeypatch.setitem(R.cfg, "dlive", {"host": "", "first_port": 0})
    assert R.dlive_read()[0] == 400                                   # no address yet
    assert R.settings_update({"dlive": {"host": " 192.168.1.70 ", "first_port": 75}})[0]
    assert R.cfg["dlive"] == {"host": "192.168.1.70", "first_port": 75}
    called = []
    monkeypatch.setattr(R.dlive, "read_vsc_patch", lambda host: called.append(host) or {"ident": "x V2.12", "map": [], "notes": []})
    monkeypatch.setitem(R.st, "state", "recording")
    assert R.dlive_read()[0] == 409 and not called                    # never while recording
    monkeypatch.setitem(R.st, "state", "idle")
    assert R.dlive_read()[0] == 200 and called == ["192.168.1.70"]

    def fail(host):
        raise R.dlive.Failed("no answer", sent=True)
    monkeypatch.setattr(R.dlive, "read_vsc_patch", fail)
    code, body = R.dlive_read()
    assert code == 409 and "no answer" in body["detail"]


def test_port_plan_and_setting(tmp_path, monkeypatch):
    import socket
    saved = {}
    monkeypatch.setattr(R, "save_cfg", lambda up: (saved.update(up), R.cfg.update(up)))
    monkeypatch.setattr(R, "log", lambda *a, **k: None)
    busy = socket.socket(); busy.bind(("127.0.0.1", 0)); busy.listen(1)
    taken = busy.getsockname()[1]
    monkeypatch.setitem(R.cfg, "bind", "127.0.0.1")
    monkeypatch.setitem(R.cfg, "port", taken)
    assert not R.port_free("127.0.0.1", taken)
    what, port = R.port_plan()                       # someone else has it: move to the next free port, saved
    assert what == "moved" and port > taken and saved == {"port": port} and R.port_free("127.0.0.1", port)
    assert R.port_plan() == ("ok", port)
    monkeypatch.setattr(R, "port_is_vsc", lambda b, p: True)
    monkeypatch.setitem(R.cfg, "port", taken)
    assert R.port_plan() == ("running", taken)       # VSC is already open there
    assert not R.settings_update({"port": 80})[0]
    assert not R.settings_update({"port": taken + 0})[0] or R.cfg["port"] == taken   # unchanged port is fine
    monkeypatch.setitem(R.cfg, "port", port)
    ok, msg = R.settings_update({"port": taken})
    assert not ok and "using port" in msg
    busy.close()


def test_archive_folder_choice(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "ROOT", str(tmp_path / "home" / "sessions"))
    monkeypatch.setattr(R, "HOME", str(tmp_path / "home"))
    os.makedirs(R.ROOT)
    a = tmp_path / "drive" / "Recordings"
    a.mkdir(parents=True)
    assert R.clean_archive_path("") is None
    for bad in ("Recordings", R.ROOT, R.ROOT + "/x", R.HOME):
        try:
            R.clean_archive_path(bad)
            assert False, bad
        except ValueError:
            pass
    assert R.clean_archive_path(str(a) + "/") == str(a) and (a / R.MARKER).exists()     # chosen: marked
    monkeypatch.setitem(R.cfg, "archive_path", str(a))
    monkeypatch.setitem(R.cfg, "archive_url", None)
    monkeypatch.setitem(R.cfg, "archive_must_be_mount", True)
    assert R.archive_ready() == str(a)
    (a / R.MARKER).unlink()                    # the drive is gone and a plain folder sits in its place
    try:
        R.archive_ready()
        assert False
    except RuntimeError as e:
        assert "not the folder chosen" in str(e)
    assert R.same_computer("127.0.0.1", "192.168.1.5") and R.same_computer("192.168.1.5", "192.168.1.5")
    assert not R.same_computer("192.168.1.9", "192.168.1.5")


def test_meters_and_dlive_apply(tmp_path, monkeypatch):
    saved = {}
    monkeypatch.setattr(R, "save_cfg", lambda up: saved.update(up))
    monkeypatch.setattr(R, "log", lambda *a, **k: None)
    monkeypatch.setitem(R.cfg, "channels", 4)
    monkeypatch.setitem(R.cfg, "channel_map", [{"ch": 2, "console": "24", "name": "Kick"}])
    monkeypatch.setitem(R.cfg, "dlive", {"host": "192.168.1.70", "first_port": 33})
    opened = []
    monkeypatch.setattr(R, "mon_open", lambda: (opened.append(1), R.mon.update(stream=object(), rate=48000.0, channels=4)))
    monkeypatch.setattr(R, "mon_close", lambda: R.mon.update(stream=None))
    R.mon.update(stream=None, retry_at=0.0)
    R.mon["blocks"].clear()
    m = R.meters()                                   # looking at the page starts listening
    assert opened == [1] and m["on"] and m["peaks_db"] == []
    R.mon["blocks"].append((R.time.time(), np.array([0.5, 0.0, 1.0, 0.1], dtype=np.float32)))
    R.mon["blocks"].append((R.time.time(), np.array([0.1, 0.0, 0.5, 0.1], dtype=np.float32)))
    R.mon["blocks"].append((R.time.time() - 5, np.array([1, 1, 1, 1], dtype=np.float32)))    # old: ignored
    m = R.meters()
    assert opened == [1] and m["peaks_db"] == [-6.0, -180.0, 0.0, -20.0]
    assert m["rows"][1] == {"ch": 2, "console": "24", "name": "Kick", "port": 34} and len(m["rows"]) == 4
    assert m["dlive"]["set"]
    R.mon["last_poll"] = R.time.time() - 10           # nobody looking: stop listening
    R.mon_tick()
    assert R.mon["stream"] is None
    monkeypatch.setitem(R.pl, "state", "playing")
    m = R.meters()
    assert not m["on"] and "playback" in m["error"] and opened == [1]
    monkeypatch.setitem(R.pl, "state", "stopped")
    monkeypatch.setattr(R.dlive, "read_vsc_patch", lambda host: {"ident": "x V2.12", "notes": [], "map": [
        {"port": 33, "input": 1, "name": "Kick In"}, {"port": 35, "input": 9, "name": "Keys L"}, {"port": 20, "input": 3, "name": "x"}]})
    code, body = R.dlive_read(apply=True)
    assert code == 200 and body["applied"] == 2
    assert saved["channel_map"] == [{"ch": 1, "console": "1", "name": "Kick In"}, {"ch": 3, "console": "9", "name": "Keys L"}]
    R.mon["blocks"].clear()


def test_pause_resume_and_notes(tmp_path, monkeypatch):
    import queue, threading, time
    monkeypatch.setattr(R, "ROOT", str(tmp_path))
    monkeypatch.setattr(R, "log", lambda *a, **k: None)
    monkeypatch.setattr(R, "free_gb", lambda: 100.0)
    monkeypatch.setattr(R, "close_stream", lambda: None)
    monkeypatch.setitem(R.cfg, "archive_path", None)
    rate = 48000.0
    ses = Session(str(tmp_path), "p1", segment_min=15, silent_db=-90.0)
    R.rec.update(session=ses, q=queue.Queue(), stopping=False, frames=0, off=time.time(), last_block=time.time(),
                 pause_at=None, resume_at=0.0, pause_done=True, remark=False, auto_key=None)
    R.st.update(state="recording", session="p1", rate=rate, channels=2, paused=False, paused_since=None, error=None)
    th = threading.Thread(target=R.writer, daemon=True)
    R.rec["thread"] = th
    th.start()
    feeding = [True]

    def feed():                                  # the device never stops: 0.05 s blocks in real time
        f0, blk = 0, np.full((2400, 2), 0.5, dtype=np.float32)
        while feeding[0]:
            R.rec["last_block"] = time.time()
            R.rec["q"].put((f0, blk.copy()))
            f0 += 2400
            time.sleep(0.05)
    ft = threading.Thread(target=feed, daemon=True)
    ft.start()
    time.sleep(1.0)
    assert R.add_note("  kick   sounds thin ")[1]["text"] == "kick sounds thin"
    assert R.pause_recording(True)[0] and not R.pause_recording(True)[0]
    time.sleep(1.5)                              # dead space
    a = ses.seconds()
    ok, n2 = R.add_note("during the pause")
    assert ok and abs(n2["t"] - a) < 0.3         # a note while paused sits at the pause point
    assert R.pause_recording(False)[0] and R.rec["remark"]
    time.sleep(1.0)
    ok, n3 = R.add_note("after")
    feeding[0] = False
    ft.join()
    R.rec["stopping"] = True
    th.join(10)
    m = ses.meta
    assert m["state"] == "closed" and len(m["segments"]) == 2 and len(m["pauses"]) == 1
    total = sum(x["seconds"] for x in m["segments"])
    assert 1.6 < total < 2.6, total              # about 2 s of audio, not the 3.5 s that passed
    assert abs(m["pauses"][0]["at"] - m["segments"][0]["seconds"]) < 0.01
    assert 1.3 < m["pauses"][0]["to"] - m["pauses"][0]["from"] < 1.9
    assert a - 0.3 < n3["t"] - 1.0 < a + 0.4     # the note after the pause is on the audio's clock
    assert [n["text"] for n in R.notes_get("p1")] == ["kick sounds thin", "during the pause", "after"]
    assert not R.st["paused"] and R.st["state"] == "idle"


def test_delete_session(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "ROOT", str(tmp_path / "local"))
    monkeypatch.setattr(R, "log", lambda *a, **k: None)
    arch = tmp_path / "arch"
    monkeypatch.setitem(R.cfg, "archive_path", str(arch))
    for root in (tmp_path / "local", arch):
        for sid in ("a1", "k1"):
            (root / sid).mkdir(parents=True)
            (root / sid / "session.json").write_text("{}")
    (arch / "k1" / "keep.json").write_text("{}")
    monkeypatch.setitem(R.cfg, "allow_delete", False)
    assert R.delete_session("a1") == (False, "deleting is turned off in Setup") and (arch / "a1").exists()
    monkeypatch.setitem(R.cfg, "allow_delete", True)
    for bad in ("", "..", "../x", "nope", ".hidden"):
        assert not R.delete_session(bad)[0]
    assert not R.delete_session("k1")[0] and (arch / "k1").exists()         # kept: never
    monkeypatch.setitem(R.st, "session", "a1"); monkeypatch.setitem(R.st, "state", "recording")
    assert not R.delete_session("a1")[0]
    monkeypatch.setitem(R.st, "state", "idle")
    assert R.delete_session("a1")[0]
    assert not (arch / "a1").exists() and not (tmp_path / "local" / "a1").exists() and (tmp_path / "local" / "k1").exists()


def test_remote_control_port_and_companion_page(tmp_path, monkeypatch):
    import socket, time
    monkeypatch.setattr(R, "log", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(R, "start_recording", lambda name="": (calls.append(("record", name)), R.st.update(state="recording"))[0] or (True, "x"))
    monkeypatch.setattr(R, "stop_recording", lambda by_hand=False: (calls.append(("stop", by_hand)), R.st.update(state="idle"))[0] or (True, "x"))
    monkeypatch.setattr(R, "pause_recording", lambda on: (calls.append(("pause", on)), R.st.update(paused=on))[0] or (True, "x"))
    monkeypatch.setattr(R, "add_note", lambda t: (calls.append(("note", t)), (True, {}))[1])
    monkeypatch.setitem(R.st, "state", "idle"); monkeypatch.setitem(R.st, "paused", False)
    monkeypatch.setitem(R.pl, "state", "stopped")
    monkeypatch.setitem(R.rec, "session", None)
    assert R.control_do("status") == "READY"
    assert R.control_do("Record Sunday AM") == "RECORDING 0:00:00" and calls[-1] == ("record", "Sunday AM")
    assert R.control_do("pause_toggle").startswith("PAUSED") and R.control_do("pause_toggle").startswith("RECORDING")
    assert R.control_do("note  Check this ").startswith("RECORDING") and calls[-1] == ("note", "Check this")
    assert R.control_do("record_toggle") == "READY" and calls[-1] == ("stop", True)
    assert R.control_do("format c:").startswith("ERR")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    monkeypatch.setitem(R.cfg, "bind", "127.0.0.1")
    monkeypatch.setitem(R.cfg, "control", {"enabled": True, "port": port})
    R.control_apply()
    assert R.ctl["error"] is None
    c = socket.create_connection(("127.0.0.1", port), timeout=3)
    c.sendall(b"status\r\n")
    assert c.recv(100) == b"READY\n"
    assert c.recv(100) == b"READY\n"                      # pushed again within about a second
    monkeypatch.setitem(R.cfg, "control", {"enabled": False, "port": port})
    R.control_apply()                                     # switched off: the port closes
    time.sleep(1.3)
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        assert False, "still listening"
    except OSError:
        pass
    c.close()
    page = R.companion_page("192.168.1.50")
    inst = list(page["instances"].values())[0]
    assert inst["moduleId"] == "generic-tcp-udp" and inst["config"]["host"] == "192.168.1.50" and inst["config"]["port"] == str(port)
    cid = list(page["instances"])[0]
    acts = [a for row in page["page"]["controls"].values() for b in row.values() for k in b["steps"]["0"]["action_sets"].values() for a in k]
    assert {a["options"]["id_send"]["value"] for a in acts} >= {"record", "pause", "resume", "stop", "play_stop"}
    assert all(a["connectionId"] == cid and a["definitionId"] == "send" for a in acts)
    recb = page["page"]["controls"]["0"]["2"]
    assert [f["options"]["expression"]["value"] for f in recb["feedbacks"]] == [
        "includes($(vsc:tcp_response), 'RECORDING')", "includes($(vsc:tcp_response), 'PAUSED')"]
    assert recb["feedbacks"][0]["styleOverrides"][0]["elementId"] in [l["id"] for l in recb["style"]["layers"]]
    stopb = page["page"]["controls"]["0"]["5"]["steps"]["0"]
    assert stopb["action_sets"]["down"] == [] and stopb["options"]["runWhileHeld"] == [1000]


def test_calendar_planned_recordings(tmp_path, monkeypatch):
    import datetime as dt
    import pytest
    monkeypatch.setattr(R, "CONF", str(tmp_path / "config.json"))
    monkeypatch.setattr(R, "ROOT", str(tmp_path))
    monkeypatch.setattr(R, "log", lambda *a, **k: None)
    day = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    today = dt.date.today().isoformat()
    plan = {"id": "1", "title": "Week 1", "day": day, "service_type": "Sunday", "times": [
        {"id": "9", "name": "", "type": "service", "day": day, "start": "09:00", "stop": "10:15"},
        {"id": "8", "name": "", "type": "rehearsal", "day": day, "start": "07:30", "stop": None}]}
    monkeypatch.setattr(R, "plans_get", lambda: [plan])
    monkeypatch.setitem(R.cfg, "calendar", {"items": [], "pco": {}, "pco_default": False, "lead_min": 10, "tail_min": 5})
    monkeypatch.setitem(R.cfg, "auto", {"enabled": False, "windows": []})
    e = R.calendar_entries()
    assert [(x["id"], x["start"], x["stop"], x["on"], x["label"]) for x in e] == [
        ("pco:1:8", "07:20", "09:30", False, "Week 1 · Rehearsal"), ("pco:1:9", "08:50", "10:20", False, "Week 1")]
    v = R.calendar_update({"action": "update", "id": "pco:1:9", "on": True, "start": "08:30", "stop": "10:30"})
    x = [q for q in v["entries"] if q["id"] == "pco:1:9"][0]
    assert x["on"] and x["start"] == "08:30" and x["changed"] and x["pco_start"] == "08:50"
    assert R.calendar_update({"action": "update", "id": "pco:1:9", "reset": True})["entries"][1]["start"] == "08:50"
    v = R.calendar_update({"action": "add", "day": today, "start": "00:00", "stop": "23:59", "label": "Band night", "tags": ["x"]})
    hid = [q for q in v["entries"] if q["source"] == "hand"][0]["id"]
    for bad in ({"action": "add", "day": today, "start": "10:00", "stop": "09:00", "label": "x"},
                {"action": "add", "day": today, "start": "10:00", "stop": "11:00"},
                {"action": "add", "day": "soon", "start": "10:00", "stop": "11:00", "label": "x"},
                {"action": "delete", "id": "pco:1:9"}):
        with pytest.raises(ValueError):
            R.calendar_update(bad)
    assert json.load(open(R.CONF))["calendar"]["pco"]["1:9"]["on"] is True
    now = dt.datetime.now().replace(hour=12, minute=0)
    assert R.calendar_at(now)["label"] == "Band night"
    assert R.calendar_next(now) == dt.datetime.fromisoformat(day + "T08:50")
    # the schedule starts it with its own name, and stops it when its time is over
    calls = []
    monkeypatch.setitem(R.st, "state", "idle"); monkeypatch.setitem(R.pl, "state", "stopped")
    monkeypatch.setattr(R, "start_recording", lambda label="", **k: (calls.append((label, k)), R.st.update(state="recording"))[0] or (True, "sid"))
    monkeypatch.setitem(R.rec, "auto_key", None)
    R.auto_tick()
    assert calls[0][0] == "Band night" and calls[0][1]["tags"] == ["x"] and calls[0][1]["plan"] is None
    assert R.rec["auto_key"].startswith("cal:") and R.auto["planned"] is True
    R.calendar_update({"action": "update", "id": hid, "day": today, "start": "00:00", "stop": "23:59", "label": "Band night", "on": False})
    stopped = []
    monkeypatch.setattr(R, "stop_recording", lambda by_hand=False: stopped.append(1))
    R.auto_tick()
    import time as _t; _t.sleep(0.2)
    assert stopped == [1] and R.rec["auto_key"] is None
    R.calendar_update({"action": "delete", "id": hid})
    assert all(q["source"] == "pco" for q in R.calendar_entries())
    from vsc import __version__
    assert 'version="%s"' % __version__ in open(os.path.join(os.path.dirname(R.__file__), "..", "VSC.spec")).read()
