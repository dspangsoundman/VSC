#!/usr/bin/env python3
"""VSC: every channel of an audio device to one FLAC per channel, for virtual soundcheck.

Runs on a Mac in the desktop login session (a LaunchAgent; macOS gives silence to audio
capture started outside it). The device may be shared with a program processing live audio:
VSC opens it at whatever rate and channel count it already has and never asks it to change.

It idles with the device closed until told to record or play:
    GET  /                 the control page          GET /settings   the setup page
    GET  /api/state        GET /api/sessions         GET /api/catalog/<id>
    GET|POST /api/settings  POST /api/test {"what": "propresenter"|"pco"|"archive"|"device"}
    POST /api/pco/token    {"app_id", "secret"} | {"clear": true}   (kept in the login keychain)
    GET  /api/plans        Planning Center plans, read with the church's own token
    POST /api/record       {"action": "start", "name", "tags": [..], "plan": id | null, "split": true} | {"action": "stop"}
    POST /api/play         {"action": "start", "session": id, "position": s, ...} | stop | pause | resume | seek | loop | regions
Settings live in ~/VSC/config.json and recordings in ~/VSC/sessions (VSC_HOME moves both).

On disk:  sessions/<id>/session.json                 what was recorded (rate, names, segments)
          sessions/<id>/seg0001/ch01.flac ...        24-bit, the device's rate, one per channel
A session is cut into segments (15 min by default) at exact sample boundaries. A channel that
never rose above the "no input" level in a segment has no file for it; playback sends silence.
"""
import collections
import datetime
import ipaddress
import json
import os
import queue
import re
import shutil
import signal
import socket
import socketserver
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import soundfile as sf

from vsc import __version__, keychain, offload, pco
from vsc import dlive, levels, update
from vsc.player import Converter, Reader, Regions
from vsc.session import Session, db

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser(os.environ.get("VSC_HOME", "~/VSC"))
ROOT = os.path.join(HOME, "sessions")
CONF = os.path.join(HOME, "config.json")
UI = os.path.join(HERE, "ui")
PRIVATE = ["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7"]
DEFAULTS = {
    "device": "",              # part of the audio device's name; "" = not set up yet
    "channels": 0,             # how many channels to record from channel 1; 0 = all the device has
    "segment_min": 15,
    "silent_db": -60.0,        # a channel that never passes this in a segment is "no input"
    "min_free_gb": 8.0,        # stop recording before the disk is full
    "control": {"enabled": False, "port": 8772},   # plain-text TCP commands, for Bitfocus Companion and the like
    "update_check": True,      # look for a newer VSC on GitHub once a day
    "allow_delete": True,      # the page may delete a recording (after asking); off = nobody can from the page
    "port": 8770,
    "bind": "0.0.0.0",
    "allow": PRIVATE,          # who may use the page: private networks only
    # channel map: recorded channel -> the console channel that feeds it and its name
    "channel_map": [],         # [{"ch": 1, "console": "24", "name": "Kick In"}]
    "map_presets": {},         # {"Sunday band": [...same rows...]}
    # offload: finished sessions go to the archive while the recorder is idle
    "dlive": {"host": "", "first_port": 0},   # EXPERIMENTAL: read the patch from a dLive MixRack (vsc/dlive.py)
    "archive_path": None,      # a NAS share, an external drive or a folder on this computer; None = offload is off
    "archive_url": None,       # e.g. "smb://user@nas/Recordings": mounted from the keychain if the path is missing
    "archive_must_be_mount": True,   # the folder must carry VSC's marker (or be a mount point): see archive_ready
    "offload_after_s": 120,    # a session is left alone this long after it closes
    "offload_mb_s": 60,        # copy speed limit
    "archive_cap_gb": 0,       # above this the oldest sessions not marked kept lose their audio; 0 = no cap
    # automatic recording: weekly windows in this Mac's local time. A window may end early:
    # "stop_on": "Walkout", "stop_after": "10:50" stops when ProPresenter moves to a presentation
    # with that name after that time ("stop" stays the backstop).
    "auto": {"enabled": False, "label": "Service", "windows": []},
    # the calendar: recordings set up ahead of time. items = added by hand; pco = what was chosen for a
    # Planning Center time ({"<plan>:<time>": {"on", "start", "stop"}}); pco_default = record new ones
    "calendar": {"items": [], "pco": {}, "pco_default": False, "lead_min": 10, "tail_min": 10},
    "propresenter": None,      # "http://<address>:<port>" of ProPresenter's Network API (read only); None = do not look
    "song_path_contains": "/Songs/",             # a presentation from this library folder is a song
    # Planning Center (optional): the token is in the login keychain, never here
    "pco": {"service_types": []},                # [{"id": "123", "name": "Sunday Morning"}], first = today's main plan
    "exclusive_with": [],      # state URLs of other recorders on this Mac: no playback while one of them plays
}

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

# A presentation whose name contains one of these is spoken, not sung or played (section kind "talk").
TALK_WORDS = ("sermon", "message", "greeting", "welcome", "prayer", "benediction", "announcement")


def section_kind(title, song=False):
    if song:
        return "song"
    t = (title or "").lower()
    return "talk" if any(w in t for w in TALK_WORDS) else "item"


def clock_label(epoch):
    lt = time.localtime(epoch)
    return "%d:%02d %s" % (lt.tm_hour % 12 or 12, lt.tm_min, "AM" if lt.tm_hour < 12 else "PM")


def build_parts(seconds, slides=(), timeline=(), split=True, label="", started=None, custom=None):
    """The sections of a recording, grouped into parts, as the page draws them:
    [{name, at, sections: [{t, d, title, kind, lines: [{t, title}]}]}], times in seconds from
    the start of the recording.
      - sections come from the ProPresenter slide log (one per presentation; a song's lines are
        its lyric slides); without a slide log from the catalog's timeline (Live Link item
        times); with neither, or when the recording was not split, one section for the whole.
      - parts: when the timeline shows more than one service, a new part starts at the first item
        of each service and everything before the first service is "Rehearsal"; else one part.
      - custom: the sections as someone changed them afterwards ([{t, title, kind}]); they
        replace the automatic ones, and a song's lyric lines fall into whichever holds them."""
    seconds = max(0.0, float(seconds or 0))
    whole = [{"t": 0.0, "d": round(seconds, 2), "title": label or "Recording", "kind": "item", "lines": []}]
    tl = sorted(({**m, "t": max(0.0, float(m.get("t") or 0))} for m in timeline or [] if m.get("t") is not None),
                key=lambda m: m["t"])
    flat = []
    if custom:
        flat = [{"t": max(0.0, float(c["t"])), "title": c.get("title") or "", "kind": c.get("kind") or "item",
                 "lines": [], "pres": None} for c in sorted(custom, key=lambda c: float(c["t"]))
                if float(c["t"]) < seconds or not seconds]
        for j in (jumps(slides) if split and slides else []):
            if j["kind"] == "line":
                own = [x for x in flat if x["t"] <= j["t"] + 1e-6]
                if own:
                    own[-1]["lines"].append({"t": j["t"], "title": j["title"]})
    elif split and slides:
        for j in jumps(slides):
            if j["kind"] == "line":
                if flat and flat[-1]["pres"] == j.get("pres"):
                    flat[-1]["lines"].append({"t": j["t"], "title": j["title"]})
            else:
                flat.append({"t": float(j["t"]), "title": j["title"], "kind": section_kind(j["title"], j["kind"] == "song"),
                             "lines": [], "pres": j["title"]})
    elif split and tl:
        for m in tl:
            flat.append({"t": m["t"], "title": m.get("title") or "", "kind": section_kind(m.get("title"), bool(m.get("song"))),
                         "lines": [], "pres": None})
    if not flat:
        secs = whole
    else:
        if flat[0]["t"] > 5:
            flat.insert(0, {"t": 0.0, "title": "Start", "kind": "item", "lines": [], "pres": None})
        flat[0]["t"] = 0.0
        secs = []
        for i, x in enumerate(flat):
            end = flat[i + 1]["t"] if i + 1 < len(flat) else max(seconds, x["t"])
            if end - x["t"] < 0.05 and i + 1 < len(flat):
                continue                                   # two presentations at the same moment: keep the later
            secs.append({"t": round(x["t"], 2), "d": round(end - x["t"], 2), "title": x["title"], "kind": x["kind"],
                         "lines": [ln for ln in x["lines"] if ln["t"] < end] if custom else x["lines"]})
    # parts, at the first item of each service
    firsts = []
    for m in tl:
        sv = (m.get("service") or "").strip()
        if sv and sv not in [f[0] for f in firsts]:
            firsts.append((sv, m["t"], m.get("at")))
    def at_of(t, iso=None):
        try:
            return clock_label(datetime.datetime.fromisoformat(iso).timestamp()) if iso else (clock_label(started + t) if started else "")
        except ValueError:
            return clock_label(started + t) if started else ""
    if len(firsts) < 2 or not split:
        name = firsts[0][0] if len(firsts) == 1 and split else "Recording"
        return [{"name": name, "at": at_of(0.0), "sections": secs}]
    bounds = [("Rehearsal", 0.0, None)] if firsts[0][1] > 30 else []
    bounds += firsts
    if not bounds[0][1] == 0.0:
        bounds[0] = (bounds[0][0], 0.0, bounds[0][2])
    parts = []
    for k, (name, a, iso) in enumerate(bounds):
        b = bounds[k + 1][1] if k + 1 < len(bounds) else float("inf")
        cut = []
        for x in secs:
            s0, s1 = max(x["t"], a), min(x["t"] + x["d"], b)
            if s1 - s0 >= 1.0:
                cut.append(dict(x, t=round(s0, 2), d=round(s1 - s0, 2),
                                lines=[ln for ln in x["lines"] if s0 - 1e-6 <= ln["t"] < s1]))
        if cut:
            parts.append({"name": name, "at": at_of(a, iso), "sections": cut})
    return parts or [{"name": "Recording", "at": at_of(0.0), "sections": secs}]


# ---- channel names (the channel map) and the Planning Center plans cache -------------------
def _cache_path(name):
    return os.path.join(ROOT, name)


def cache_get(name):
    try:
        with open(_cache_path(name)) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def cache_put(name, data):
    os.makedirs(ROOT, exist_ok=True)
    tmp = _cache_path(name) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, _cache_path(name))


def name_of(v):
    """A session's channel name: a plain string or {"name", "console"}."""
    if isinstance(v, dict):
        return v.get("name") or ""
    return v or ""


def clean_map(rows):
    """The channel map as stored: [{"ch", "console", "name"}], one row per recorded channel, sorted."""
    out = {}
    for r in rows if isinstance(rows, list) else []:
        try:
            ch = int(r.get("ch"))
        except (TypeError, ValueError, AttributeError):
            continue
        if 1 <= ch <= 512:
            out[ch] = {"ch": ch, "console": " ".join(str(r.get("console") or "").split())[:12],
                       "name": " ".join(str(r.get("name") or "").split())[:32]}
    return [out[k] for k in sorted(out)]


def map_names(rows):
    """{"<recorded channel>": {"name", "console"}} kept with each session."""
    return {str(r["ch"]): {"name": r["name"], "console": r["console"]} for r in clean_map(rows) if r["name"] or r["console"]}


def current_names():
    return map_names(cfg.get("channel_map"))


def plans_get():
    return (cache_get("plans.json") or {}).get("plans") or []


def plan_by_id(pid):
    return next((p for p in plans_get() if str(p.get("id")) == str(pid)), None)


def plan_of_today():
    """Today's main plan: the first service type in the settings that has a plan today."""
    today = time.strftime("%Y-%m-%d")
    order = [str(x.get("id")) for x in (cfg.get("pco") or {}).get("service_types") or []]
    todays = [p for p in plans_get() if p.get("day") == today]
    todays.sort(key=lambda p: order.index(str(p.get("service_type_id"))) if str(p.get("service_type_id")) in order else 99)
    return todays[0] if todays else None


def plan_summary(p):
    return {k: p.get(k) for k in ("id", "title", "dates", "day", "service_type", "service_type_id") if p.get(k) is not None}


def preliminary_catalog(p):
    """What Planning Center says about a plan, written the moment a linked recording starts so
    the recording screen can show who is scheduled; written again when it closes."""
    return {"built": int(time.time()), "preliminary": True, "day": p.get("day"), "plan": plan_summary(p),
            "people": [{"name": x.get("name"), "position": x.get("position"), "status": x.get("status")}
                       for x in p.get("people") or [] if x.get("status") != "declined"],
            "items": p.get("items") or [], "timeline": []}


def _hm(x):
    h, m = x.split(":")
    return int(h), int(m)


def window_at(now, windows):
    """The recording window `now` falls in: (key, start, stop), or None. Windows do not cross midnight."""
    for w in windows or []:
        try:
            if DAYS.index(str(w["day"]).lower()[:3]) != now.weekday():
                continue
            a = now.replace(hour=_hm(w["start"])[0], minute=_hm(w["start"])[1], second=0, microsecond=0)
            b = now.replace(hour=_hm(w["stop"])[0], minute=_hm(w["stop"])[1], second=0, microsecond=0)
        except (KeyError, ValueError, IndexError):
            continue
        if a <= now < b:
            return a.strftime("%Y-%m-%d_%H%M"), a, b
    return None


def next_window(now, windows):
    """Start of the next window after now, or None."""
    best = None
    for w in windows or []:
        try:
            d = DAYS.index(str(w["day"]).lower()[:3])
            h, m = _hm(w["start"])
        except (KeyError, ValueError, IndexError):
            continue
        a = (now + datetime.timedelta(days=(d - now.weekday()) % 7)).replace(hour=h, minute=m, second=0, microsecond=0)
        if a <= now:
            a += datetime.timedelta(days=7)
        best = a if best is None or a < best else best
    return best


# ---- the service ---------------------------------------------------------------------
cfg = dict(DEFAULTS)
stop = threading.Event()
lock = threading.RLock()
st = {"state": "idle", "session": None, "rate": None, "channels": None, "error": None,
      "overflows": 0, "queue_s": 0.0, "peaks_db": [], "started": None, "label": "", "paused": False, "paused_since": None}
rec = {"stream": None, "session": None, "q": None, "thread": None, "frames": 0, "off": None,
       "stopping": False, "last_block": 0.0, "live_peak": None,
       "pause_at": None, "resume_at": 0.0, "pause_done": True, "remark": False}


off = {"state": "off", "session": None, "file": None, "done_gb": 0.0, "total_gb": 0.0,
       "last_error": None, "failing_since": None, "pending": 0, "pending_gb": 0.0, "last_ok": None,
       "archive_gb": None, "kept_gb": None, "cap_gb": None, "over_cap": False}
auto = {"enabled": False, "active": None, "note": "", "next": None, "until": None, "planned": False}
ppn = {"name": None, "t": 0.0, "ok": False, "other_since": 0.0}   # what ProPresenter is showing


def pp_get(path):
    with urllib.request.urlopen(cfg["propresenter"].rstrip("/") + path, timeout=2) as r:
        return json.loads(r.read().decode("utf-8"))


def pp_thread():
    """While recording: follow ProPresenter (read only) and write every slide change
    into the session (slides.jsonl: seconds into the recording, presentation, slide number,
    its text), so a recording can be found by song and by lyric line. Also tells the
    schedule which presentation is up (to stop on Walkout)."""
    seen, fails, songs = None, 0, {}
    while not stop.is_set():
        ses = rec["session"]
        if rec["remark"]:                 # after a pause: note the slide that is up now again
            seen, rec["remark"] = None, False
        if st.get("paused") and st["state"] == "recording":
            stop.wait(0.4)
            continue
        if not cfg.get("propresenter") or st["state"] != "recording" or ses is None:
            seen = None
            ppn["ok"] = False
            stop.wait(1.0)
            continue
        try:
            cur = (pp_get("/v1/status/slide").get("current") or {})
            key = (cur.get("uuid"), cur.get("text"))
            if key != seen or time.time() - ppn["t"] > 5:
                pi = pp_get("/v1/presentation/slide_index").get("presentation_index") or {}
                pid = pi.get("presentation_id") or {}
                name = pid.get("name") or ""
                ppn.update(name=name, t=time.time(), ok=True)
                if pid.get("uuid") and pid["uuid"] not in songs:     # song or not: by its library folder
                    try:
                        path = (pp_get("/v1/presentation/active").get("presentation") or {}).get("presentation_path") or ""
                        songs[pid["uuid"]] = cfg["song_path_contains"] in path
                    except Exception:
                        pass
                started = ses.meta.get("started")
                if key != seen and started is not None:     # (before the first audio is written: next time round)
                    seen = key
                    # seconds into the audio: time paused is not in the files
                    row = {"t": round(max(0.0, time.time() - started - ses.paused_s()), 2), "pres": name, "index": pi.get("index"),
                           "text": (cur.get("text") or "").strip(), "song": bool(songs.get(pid.get("uuid")))}
                    with open(os.path.join(ses.dir, "slides.jsonl"), "a") as f:
                        f.write(json.dumps(row, ensure_ascii=False) + "\n")
            fails = 0
            stop.wait(0.4)
        except Exception as e:
            fails += 1
            ppn["ok"] = False
            if fails == 3:
                log("error", where="propresenter", msg=str(e))
            stop.wait(10.0 if fails >= 3 else 1.0)


def _shift(hm, minutes):
    """'HH:MM' moved by minutes, kept inside the same day."""
    h, m = _hm(hm)
    t = max(0, min(23 * 60 + 59, h * 60 + m + minutes))
    return "%02d:%02d" % (t // 60, t % 60)


def _okday(d):
    try:
        datetime.date.fromisoformat(str(d))
        return True
    except ValueError:
        return False


def calendar_entries(today=None):
    """Every planned recording from today on: the ones added by hand and one per Planning Center
    time. Each: {id, source, day, start, stop, label, plan, split, on} (+ pco_start/pco_stop, type)."""
    c = cfg.get("calendar") or {}
    today = today or datetime.date.today().isoformat()
    out = []
    for x in c.get("items") or []:
        if x.get("day", "") >= today:
            out.append(dict(x, source="hand", on=x.get("on", True) is not False))
    lead, tail = int(c.get("lead_min") or 0), int(c.get("tail_min") or 0)
    ov = c.get("pco") or {}
    for p in plans_get():
        for t in p.get("times") or []:
            if t.get("day", "") < today:
                continue
            key = "%s:%s" % (p.get("id"), t.get("id"))
            o = ov.get(key) or {}
            try:
                a = _shift(t["start"], -lead)
                b = _shift(t["stop"], tail) if t.get("stop") else _shift(t["start"], 120)
            except (ValueError, KeyError):
                continue
            nm = " · ".join(x for x in (p.get("title") or p.get("service_type") or "", t.get("name") or
                                        ("Rehearsal" if t.get("type") == "rehearsal" else "")) if x)
            out.append({"id": "pco:" + key, "source": "pco", "day": t["day"], "start": o.get("start") or a,
                        "stop": o.get("stop") or b, "pco_start": a, "pco_stop": b,
                        "changed": bool(o.get("start") or o.get("stop")), "label": nm, "plan": str(p.get("id")),
                        "split": o.get("split", True) is not False, "type": t.get("type") or "service",
                        "service_type": p.get("service_type") or "", "on": bool(o.get("on", c.get("pco_default")))})
    return sorted(out, key=lambda e: (e["day"], e["start"], e["id"]))


def calendar_at(now):
    """The planned recording that is on and that `now` falls in, or None."""
    day, hm = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
    for e in calendar_entries(day):
        if e["on"] and e["day"] == day and e["start"] <= hm < e["stop"]:
            return e
    return None


def calendar_next(now):
    day, hm = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
    for e in calendar_entries(day):
        if e["on"] and (e["day"], e["start"]) > (day, hm):
            return datetime.datetime.fromisoformat("%sT%s" % (e["day"], e["start"]))
    return None


def calendar_view():
    c = cfg.get("calendar") or {}
    pc = cache_get("plans.json") or {}
    today = datetime.date.today().isoformat()
    return {"entries": calendar_entries(), "pco_default": bool(c.get("pco_default")),
            "lead_min": int(c.get("lead_min") or 0), "tail_min": int(c.get("tail_min") or 0),
            "weekly": dict(enabled=bool((cfg.get("auto") or {}).get("enabled")),
                           windows=(cfg.get("auto") or {}).get("windows") or []),
            "plans": [plan_summary(p) for p in plans_get() if p.get("day", "") >= today],
            "pco": {"set": pco_ready(), "error": pc.get("error"), "read": pc.get("received")}, "today": today}


def calendar_update(b):
    """Add, change or remove a planned recording, or change the calendar's own settings."""
    c = json.loads(json.dumps(cfg.get("calendar") or {}))
    c.setdefault("items", [])
    c.setdefault("pco", {})
    act = b.get("action")

    def times(x, need=True):
        a, z = x.get("start"), x.get("stop")
        if not a and not z and not need:
            return None, None
        try:
            ok = _hm(str(a)) < _hm(str(z))
        except (ValueError, AttributeError):
            raise ValueError("give a start and a stop time, like 09:00")
        if not ok:
            raise ValueError("the stop time must be after the start time (a recording cannot cross midnight)")
        return "%02d:%02d" % _hm(str(a)), "%02d:%02d" % _hm(str(z))

    if act == "settings":
        if "pco_default" in b:
            c["pco_default"] = bool(b["pco_default"])
        for k in ("lead_min", "tail_min"):
            if k in b:
                v = int(b[k])
                if not 0 <= v <= 120:
                    raise ValueError("minutes before and after must be between 0 and 120")
                c[k] = v
    elif act in ("add", "update") and not str(b.get("id") or "").startswith("pco:"):
        if not _okday(b.get("day")):
            raise ValueError("pick a date")
        a, z = times(b)
        plan = str(b.get("plan") or "") or None
        if plan and not plan_by_id(plan):
            raise ValueError("that plan is not in the plans cache")
        e = {"id": b.get("id") or "h%d" % int(time.time() * 1000), "day": str(b["day"]), "start": a, "stop": z,
             "label": str(b.get("label") or "").strip()[:80], "tags": clean_tags(b.get("tags")), "plan": plan,
             "split": b.get("split", True) is not False, "on": b.get("on", True) is not False}
        if not e["label"] and not plan:
            raise ValueError("give it a name, or link it to a plan")
        if act == "update":
            if not any(x["id"] == e["id"] for x in c["items"]):
                raise ValueError("that planned recording is gone")
            c["items"] = [e if x["id"] == e["id"] else x for x in c["items"]]
        else:
            c["items"].append(e)
    elif act == "update":                                   # a Planning Center time: only on/off, times, split
        key = str(b["id"])[4:]
        o = dict(c["pco"].get(key) or {})
        if "on" in b:
            o["on"] = bool(b["on"])
        if "split" in b:
            o["split"] = bool(b["split"])
        if b.get("reset"):
            o.pop("start", None)
            o.pop("stop", None)
        else:
            a, z = times(b, need=False)
            if a:
                o["start"], o["stop"] = a, z
        c["pco"][key] = o
    elif act == "delete":
        n = len(c["items"])
        c["items"] = [x for x in c["items"] if x["id"] != b.get("id")]
        if len(c["items"]) == n:
            raise ValueError("only a recording added by hand can be removed; turn a Planning Center one off instead")
    else:
        raise ValueError("unknown action")
    today = datetime.date.today().isoformat()
    c["items"] = [x for x in c["items"] if x.get("day", "") >= today]          # past ones drop off
    live = {"%s:%s" % (p.get("id"), t.get("id")) for p in plans_get() for t in p.get("times") or []}
    if live:
        c["pco"] = {k: v for k, v in c["pco"].items() if k in live}
    cfg["calendar"] = c
    save_cfg({"calendar": c})
    log("calendar_set", action=act, id=b.get("id"))
    return calendar_view()


def walkout(win_cfg, now):
    """True when this window's early-stop condition is met: after `stop_after`, ProPresenter
    went to something else and then to the `stop_on` presentation."""
    name = (win_cfg.get("stop_on") or "").strip().lower()
    if not name or not ppn["ok"] or time.time() - ppn["t"] > 15:
        return False
    try:
        h, m = _hm(win_cfg.get("stop_after") or "00:00")
    except ValueError:
        return False
    if now < now.replace(hour=h, minute=m, second=0, microsecond=0):
        ppn["other_since"] = 0.0
        return False
    if name not in (ppn["name"] or "").lower():
        ppn["other_since"] = time.time()         # something else is up after the time: now Walkout counts
        return False
    return bool(ppn["other_since"])


def auto_file():
    return os.path.join(ROOT, "auto.json")


def auto_mem(update=None):
    """What the schedule has done, kept on disk so a restart mid-window carries on correctly."""
    try:
        with open(auto_file()) as f:
            m = json.load(f)
    except (FileNotFoundError, ValueError):
        m = {}
    if update:
        m.update(update)
        with open(auto_file(), "w") as f:
            json.dump(m, f)
    return m


def auto_tick():
    """Start a recording when a window opens and stop it when the window closes. It only stops
    recordings it started, never one started by hand, and if someone stops its recording
    during a window it stays stopped for the rest of that window."""
    a = cfg.get("auto") or {}
    now = datetime.datetime.now()
    pe = calendar_at(now)                         # a planned recording comes before the weekly times
    cn = calendar_next(now)
    nx = [x for x in (next_window(now, a.get("windows")) if a.get("enabled") else None, cn) if x]
    nx = min(nx) if nx else None
    auto.update(enabled=bool(a.get("enabled")), next=nx.isoformat(timespec="minutes") if nx else None,
                planned=bool(cn or pe))
    if pe:
        day = datetime.datetime.fromisoformat(pe["day"])
        win = ("cal:%s_%s_%s" % (pe["id"], pe["day"], pe["start"]),
               day.replace(hour=_hm(pe["start"])[0], minute=_hm(pe["start"])[1]),
               day.replace(hour=_hm(pe["stop"])[0], minute=_hm(pe["stop"])[1]))
    else:
        win = window_at(now, a.get("windows")) if a.get("enabled") else None
    if not win:
        auto.update(active=None, until=None, note="" if a.get("enabled") or cn else "off")
        if st["state"] == "recording" and rec.get("auto_key"):
            rec["auto_key"] = None
            log("auto_stop", session=st["session"])
            threading.Thread(target=stop_recording, daemon=True).start()
        return
    key, _, stop_at = win
    auto.update(active=key, until=stop_at.isoformat(timespec="minutes"))
    if st["state"] == "recording":
        auto["note"] = "recording" if rec.get("auto_key") else "a recording started by hand is running"
        wc = {} if pe else next((w for w in a.get("windows") or [] if window_at(now, [w])), {})
        if rec.get("auto_key") and walkout(wc, now):
            auto_mem({"stopped": key})                 # the service is over: done for this window
            rec["auto_key"] = None
            auto["note"] = "stopped on %s" % wc.get("stop_on")
            log("auto_stop", session=st["session"], why="ProPresenter went to %s" % ppn["name"])
            threading.Thread(target=stop_recording, daemon=True).start()
        elif rec.get("auto_key") and wc.get("stop_on"):
            auto["note"] = "recording until %s%s" % (wc["stop_on"], " (after %s)" % wc["stop_after"] if wc.get("stop_after") else "")
        return
    if st["state"] != "idle":
        return
    if auto_mem().get("stopped") == key:
        auto["note"] = "stopped by hand: no more automatic recording in this window"
        return
    if pl["state"] == "paused":
        # a paused player is nobody listening (Daniel, 2026-11-30): it gives way to the schedule
        log("auto_stop_playback", session=pl["session"], window=key)
        auto["note"] = "stopping paused playback to record"
        threading.Thread(target=play_stop, daemon=True).start()
        return                                    # the recording starts on the next look, 5 s on
    if pl["state"] != "stopped":
        auto["note"] = "waiting for playback to stop"
        return
    if pe:
        wc = {"day": DAYS[now.weekday()], "start": pe["start"], "stop": pe["stop"]}
        linked = pe.get("plan") if pe.get("plan") and plan_by_id(pe["plan"]) else None
        ok, msg = start_recording(pe.get("label") or "", tags=pe.get("tags"), plan=linked, split=pe.get("split", True), auto=wc)
    else:
        wc = next((w for w in a.get("windows") or [] if window_at(now, [w])), {})
        tp = plan_of_today()
        ok, msg = start_recording("" if tp else (a.get("label") or "Service"), plan=tp and tp["id"], split=True, auto=wc)
    if ok:
        rec["auto_key"] = key
        auto["note"] = "recording"
        log("auto_start", session=msg, window=key)
    else:
        auto["note"] = "could not start: %s" % msg


def keep_set(sid, kept):
    dirs = catalog_dirs(sid)
    if not dirs:
        raise RuntimeError("session %s was not found" % sid)
    for d in dirs:
        p = os.path.join(d, "keep.json")
        if kept:
            with open(p, "w") as f:
                json.dump({"kept": round(time.time(), 2)}, f)
        elif os.path.exists(p):
            os.remove(p)
    log("keep", session=sid, kept=bool(kept))


def retention():
    """Keep the archive under its cap (see offload.prune). Runs while idle, after offloads."""
    cap = float(cfg.get("archive_cap_gb") or 0)
    if not cap or not cfg.get("archive_path"):
        return
    root = archive_ready()
    protect = (pl["session"],) if pl["state"] != "stopped" and pl["session"] else ()
    r = offload.prune(root, int(cap * 1e9), protect=protect)
    off.update(archive_gb=round(r["total"] / 1e9, 1), kept_gb=round(r["kept"] / 1e9, 1), cap_gb=cap, over_cap=r["over"])
    for sid in r["pruned"]:
        log("pruned", session=sid, cap_gb=cap)


def pending_sessions():
    """Closed sessions whose audio is still on this Mac, oldest first: [(dir, bytes)]."""
    out = []
    for sid in sorted(os.listdir(ROOT)) if os.path.isdir(ROOT) else []:
        d = os.path.join(ROOT, sid)
        if not os.path.isfile(os.path.join(d, "session.json")) or offload.offloaded(d):
            continue
        try:
            with open(os.path.join(d, "session.json")) as f:
                m = json.load(f)
        except ValueError:
            continue
        if m.get("state") != "closed" or time.time() - (m.get("ended") or 0) < cfg["offload_after_s"]:
            continue
        size = sum(os.path.getsize(os.path.join(r, fn)) for r, _, fs in os.walk(d) for fn in fs)
        out.append((d, size))
    return out


arch = {"ok": None, "why": "", "path": None, "watch": False}
NOT_ANSWERING = ("the archive is not answering. If macOS is asking whether VSC may use that drive or "
                 "network volume, choose Allow")


def archive_watch():
    """Looks at the archive folder every few seconds from a thread of its own, so nothing else
    has to wait on a drive or share that does not answer (a share that dropped, or macOS holding
    the folder until someone answers its permission question)."""
    arch["watch"] = True
    while not stop.is_set():
        p = cfg.get("archive_path")
        if not p:
            arch.update(ok=None, why="", path=None)
            stop.wait(2)
            continue
        box = {}

        def look(p=p, box=box):
            try:
                box["there"] = os.path.isdir(p)
                if box["there"]:
                    os.listdir(p)
            except OSError as e:
                box["err"] = str(e)
            box["done"] = True
        th = threading.Thread(target=look, daemon=True)
        th.start()
        th.join(4)
        if not box.get("done"):
            if not (arch["path"] == p and arch["why"] == "hang"):
                log("error", where="archive", msg="not answering")
            arch.update(ok=False, why="hang", path=p)
            while th.is_alive() and not stop.is_set():
                th.join(1)
            continue
        ok = bool(box.get("there")) and "err" not in box
        arch.update(ok=ok, why="" if ok else (box.get("err") or "missing"), path=p)
        stop.wait(5)


_asked = {}


def archive_dir():
    """The archive folder when it is there and answering, else None. Never waits long."""
    p = cfg.get("archive_path")
    if not p:
        return None
    if not arch["watch"]:
        return p if os.path.isdir(p) else None
    t0 = _asked.setdefault(p, time.time())   # just started, or the folder was just changed: one short wait, once
    while (arch["path"] != p or arch["ok"] is None) and time.time() - t0 < 1.5:
        time.sleep(0.05)
    return p if arch["path"] == p and arch["ok"] else None


def archive_ready():
    """The archive folder, mounted and writable, or raise saying why not."""
    p = cfg.get("archive_path")
    if not p:
        raise RuntimeError("no archive is set")
    if arch["watch"] and arch["path"] == p and arch["why"] == "hang":
        raise RuntimeError(NOT_ANSWERING)
    if not os.path.isdir(p) and cfg.get("archive_url"):
        # the share's password is in the login keychain (saved once by hand in Finder)
        os.system("/usr/bin/osascript -e 'mount volume \"%s\"' >/dev/null 2>&1" % cfg["archive_url"].replace('"', ""))
        time.sleep(3)
    if not os.path.isdir(p):
        raise RuntimeError("the archive is not reachable (%s)" % p)
    if not os.access(p, os.W_OK):
        raise RuntimeError("the archive is read-only (%s)" % p)
    # A drive or share that is not connected can leave a plain folder of the same name behind.
    # The marker, written when the folder is chosen in Setup, tells the real one from that.
    if cfg.get("archive_must_be_mount") and not os.path.exists(os.path.join(p, MARKER)):
        if not os.path.ismount(p):
            raise RuntimeError("%s is not the folder chosen in Setup: its drive or share may not be connected. "
                               "If it is the right folder, choose it again in Setup." % p)
        mark_archive(p)
    return p


MARKER = ".vsc-archive"


def mark_archive(p):
    with open(os.path.join(p, MARKER), "w") as f:
        f.write("VSC keeps finished recordings in this folder. Leave this file here.\n")


def clean_archive_path(v):
    """The archive folder as typed or picked: a full path, not inside VSC's own folder. Marks it when it is there."""
    p = os.path.expanduser(str(v or "").strip())
    if not p:
        return None
    if not p.startswith("/"):
        raise ValueError("the archive must be a full path, like /Volumes/Recordings")
    p = os.path.normpath(p)
    real, own = os.path.realpath(p), os.path.realpath(ROOT)
    if real == own or real.startswith(own + os.sep) or own.startswith(real + os.sep) and real == os.path.realpath(HOME):
        raise ValueError("choose a folder outside VSC's own folder (%s)" % HOME)
    if os.path.isdir(p):
        if not os.access(p, os.W_OK):
            raise ValueError("VSC cannot write to %s" % p)
        mark_archive(p)
    return p


def pick_folder(prompt="Where should VSC keep finished recordings?"):
    """Open Finder's folder chooser on this Mac. The path, or None when cancelled."""
    import subprocess
    import sys
    if sys.platform != "darwin":
        raise RuntimeError("the folder chooser works on a Mac only: type the folder's path")
    r = subprocess.run(["/usr/bin/osascript", "-e", "try", "-e", "tell current application to activate", "-e", "end try",
                        "-e", 'POSIX path of (choose folder with prompt "%s")' % prompt.replace('"', "")],
                       capture_output=True, text=True, timeout=600)
    p = r.stdout.strip()
    if r.returncode != 0 or not p:
        return None
    return p.rstrip("/") or "/"


def same_computer(client_ip, server_ip):
    """Is the browser on the computer VSC runs on? (the chooser opens on VSC's screen)"""
    try:
        return ipaddress.ip_address(client_ip).is_loopback or client_ip == server_ip
    except ValueError:
        return False


def offload_thread():
    """While the recorder is idle: copy each finished session to the archive, verify it, then
    delete its local audio. Stops at once when a recording starts and carries on afterwards."""
    while not stop.is_set():
        stop.wait(30)
        if not cfg.get("archive_path"):
            off.update(state="off")
            continue
        try:
            pend = pending_sessions()
        except Exception as e:
            log("error", where="offload-scan", msg=str(e))
            continue
        off.update(pending=len(pend), pending_gb=round(sum(b for _, b in pend) / 1e9, 2))
        if not pend:
            off.update(state="idle", session=None, file=None, last_error=None, failing_since=None)
            if st["state"] == "idle" and time.time() - off.get("_ret_t", 0) > 1800:
                off["_ret_t"] = time.time()
                try:
                    retention()
                except Exception as e:
                    log("error", where="retention", msg=str(e))
            continue
        if st["state"] != "idle":
            off.update(state="waiting for the recording to end")
            continue
        for d, size in pend:
            sid = os.path.basename(d)
            try:
                root = archive_ready()
                off.update(state="copying", session=sid, total_gb=round(size / 1e9, 2), done_gb=0.0)
                t0 = time.time()
                info = offload.offload_session(
                    d, root, mb_s=cfg.get("offload_mb_s"), should_pause=lambda: st["state"] != "idle" or stop.is_set(),
                    progress=lambda rel, done, total: off.update(file=rel, done_gb=round(done / 1e9, 2)))
                log("offloaded", session=sid, files=info["files"], gb=round(info["bytes"] / 1e9, 2),
                    seconds=round(time.time() - t0, 1), archive=info["archive"])
                off.update(last_ok={"session": sid, "t": round(time.time(), 2)}, last_error=None, failing_since=None)
                off["_ret_t"] = 0          # the archive grew: check the cap on the next quiet pass
            except offload.Paused:
                off.update(state="waiting for the recording to end")
                break
            except Exception as e:
                if off["failing_since"] is None:
                    off["failing_since"] = round(time.time(), 2)
                    log("error", where="offload", session=sid, msg=str(e))
                off.update(state="failing", last_error=str(e))
                break
        else:
            off.update(state="idle", session=None, file=None, pending=0, pending_gb=0.0)


def log(kind, **kw):
    os.makedirs(ROOT, exist_ok=True)
    with open(os.path.join(ROOT, "recorder.log"), "a") as f:
        f.write(json.dumps({"t": round(time.time(), 3), "kind": kind, **kw}) + "\n")


def load_cfg():
    try:
        with open(CONF) as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        pass


def save_cfg(update):
    """Change settings in config.json (only what differs from the defaults is kept there)."""
    try:
        with open(CONF) as f:
            c = json.load(f)
    except (FileNotFoundError, ValueError):
        c = {}
    c.update(update)
    tmp = CONF + ".tmp"
    with open(tmp, "w") as f:
        json.dump(c, f, indent=1)
    os.replace(tmp, CONF)


def free_gb():
    return shutil.disk_usage(ROOT).free / 1e9


def list_devices():
    """Every audio device as it is right now: [{name, inputs, outputs, rate}]. PortAudio is
    restarted so a device plugged in or a rate changed since the last look is seen."""
    import sounddevice as sd
    sd._terminate()
    sd._initialize()
    return [{"name": d["name"], "inputs": int(d["max_input_channels"]), "outputs": int(d["max_output_channels"]),
             "rate": float(d["default_samplerate"])} for d in sd.query_devices()]


def find_device():
    """(name, channels to record, rate) as the device is right now."""
    if not cfg.get("device"):
        raise RuntimeError("no audio device is set up (Settings)")
    for d in list_devices():
        if cfg["device"].lower() in d["name"].lower() and d["inputs"] > 0:
            n = int(cfg.get("channels") or 0)
            return d["name"], min(n, d["inputs"]) if n > 0 else d["inputs"], d["rate"]
    raise RuntimeError("audio device not found: %s" % cfg["device"])


# ---- settings ---------------------------------------------------------------------------
PCO_SERVICE = "VSC Planning Center"
pco_wake = threading.Event()


def pco_ready():
    return bool(keychain.get(PCO_SERVICE, "app_id") and keychain.get(PCO_SERVICE, "secret"))


def pco_client():
    a, b = keychain.get(PCO_SERVICE, "app_id"), keychain.get(PCO_SERVICE, "secret")
    return pco.Client(a, b) if a and b else None


def pco_refresh():
    """Read this week's plans (7 days back, 14 ahead) for the chosen service types into the cache."""
    c = pco_client()
    types = (cfg.get("pco") or {}).get("service_types") or []
    if not c or not types:
        return
    try:
        plans = c.plans_around([str(t.get("id")) for t in types], back_days=7, ahead_days=35)
        cache_put("plans.json", {"received": round(time.time(), 2), "plans": plans[:60], "error": None})
    except Exception as e:
        old = cache_get("plans.json") or {}
        cache_put("plans.json", dict(old, error=str(e)[:200]))
        log("error", where="pco", msg=str(e)[:200])


def pco_thread():
    """Planning Center, read only: every 15 minutes, at once after the token or service types
    change, and every minute on a day with a recording window."""
    while not stop.is_set():
        pco_refresh()
        now = datetime.datetime.now()
        pco_wake.wait(60 if window_at(now, (cfg.get("auto") or {}).get("windows")) or calendar_at(now) else 900)
        pco_wake.clear()


def settings_view():
    out = {k: cfg.get(k) for k in ("device", "channels", "channel_map", "map_presets", "dlive", "archive_path", "archive_url",
                                   "archive_cap_gb", "auto", "propresenter", "song_path_contains", "port", "silent_db",
                                   "segment_min", "min_free_gb", "exclusive_with", "allow_delete", "control")}
    out["pco"] = dict(cfg.get("pco") or {}, token_set=pco_ready())     # never the token itself
    out["dlive"] = dict(out.get("dlive") or {"host": "", "first_port": 0}, hold=dlive.latch())
    out["control"] = dict(out.get("control") or {}, error=ctl["error"], clients=len(ctl["clients"]))
    out["home"] = HOME
    return out


def _url(host_port, default_port):
    v = str(host_port or "").strip().rstrip("/")
    if not v:
        return None
    if "://" not in v:
        v = "http://" + v
    if not re.match(r"^https?://[^/:]+(:\d+)?$", v):
        raise ValueError("an address like 192.168.1.20:%d" % default_port)
    return v if re.search(r":\d+$", v) else "%s:%d" % (v, default_port)


def port_free(bind, port):
    """Could the page listen on this port right now?"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)     # as the web server does
        s.bind((bind or "0.0.0.0", int(port)))
        s.listen(1)
        return True
    except OSError:
        return False
    finally:
        s.close()


def port_is_vsc(bind, port):
    """Is the program already listening on this port another copy of VSC?"""
    host = bind if bind and bind not in ("0.0.0.0", "::") else "127.0.0.1"
    try:
        with urllib.request.urlopen("http://%s:%d/api/settings" % (host, int(port)), timeout=2) as r:
            d = json.loads(r.read().decode())
        return isinstance(d, dict) and "home" in d and "channel_map" in d
    except Exception:
        return False


def port_plan():
    """What to do about the page's port before starting: ("ok", port), ("running", port) when
    VSC is already open on it, or ("moved", new port) when another program has it; the new
    port is the next free one and is saved."""
    bind, port = cfg["bind"], int(cfg["port"])
    if port_free(bind, port):
        return "ok", port
    if port_is_vsc(bind, port):
        return "running", port
    for n in range(port + 1, min(port + 200, 65535)):
        if port_free(bind, n):
            save_cfg({"port": n})
            log("port_moved", was=port, now=n)
            return "moved", n
    raise OSError("no free port found near %d" % port)


def settings_update(b):
    """Change some settings (only the keys given). Returns (ok, message)."""
    up = {}
    try:
        if "device" in b:
            up["device"] = str(b["device"] or "").strip()[:80]
        if "channels" in b:
            n = int(b["channels"] or 0)
            if not 0 <= n <= 512:
                raise ValueError("channels must be 0 (all) to 512")
            up["channels"] = n
        if "port" in b:
            n = int(b["port"] or 0)
            if not 1024 <= n <= 65535:
                raise ValueError("the port must be a number from 1024 to 65535")
            if n != int(cfg["port"]) and not port_free(cfg["bind"], n):
                raise ValueError("another program on this computer is using port %d" % n)
            up["port"] = n
        if "channel_map" in b:
            up["channel_map"] = clean_map(b["channel_map"])
        if "map_presets" in b:
            if not isinstance(b["map_presets"], dict):
                raise ValueError("presets must be an object")
            up["map_presets"] = {str(k)[:40]: clean_map(v) for k, v in list(b["map_presets"].items())[:50] if str(k).strip()}
        if "propresenter" in b:
            up["propresenter"] = _url(b["propresenter"], 50001)
        if "archive_url" in b:
            up["archive_url"] = str(b["archive_url"] or "").strip() or None
        if "archive_path" in b:
            up["archive_path"] = clean_archive_path(b["archive_path"])
        if "archive_cap_gb" in b:
            up["archive_cap_gb"] = max(0.0, float(b["archive_cap_gb"] or 0))
        if "song_path_contains" in b:
            up["song_path_contains"] = str(b["song_path_contains"] or "")[:80] or "/Songs/"
        if "silent_db" in b:
            up["silent_db"] = max(-120.0, min(0.0, float(b["silent_db"])))
        if "pco" in b:
            t = (b["pco"] or {}).get("service_types") or []
            up["pco"] = {"service_types": [{"id": str(x.get("id")), "name": str(x.get("name") or "")[:80]}
                                           for x in t if isinstance(x, dict) and str(x.get("id") or "").isdigit()][:10]}
        if "dlive" in b:
            d = b["dlive"] or {}
            up["dlive"] = {"host": dlive_host(d.get("host")), "first_port": max(0, min(512, int(d.get("first_port") or 0)))}
        if "control" in b:
            c = b["control"] or {}
            n = int(c.get("port") or 8772)
            if not 1024 <= n <= 65535 or n == int(cfg["port"]):
                raise ValueError("the control port must be 1024 to 65535 and not the page's own port")
            up["control"] = {"enabled": bool(c.get("enabled")), "port": n}
        if "allow_delete" in b:
            up["allow_delete"] = bool(b["allow_delete"])
        if "exclusive_with" in b:
            up["exclusive_with"] = [str(u)[:200] for u in b["exclusive_with"] or [] if str(u).startswith("http")][:5]
    except (TypeError, ValueError) as e:
        return False, str(e)
    if "channels" in up or "device" in up:
        if st["state"] != "idle" or pl["state"] != "stopped":
            return False, "stop recording and playback before changing the audio device"
    cfg.update(up)
    save_cfg(up)
    log("settings", keys=sorted(up))
    if "control" in up:
        control_apply()
    if "pco" in up:
        pco_wake.set()
    return True, "saved"


def dlive_host(v):
    """A MixRack address as typed: empty, or an IPv4 address on a private network."""
    v = str(v or "").strip()
    if not v:
        return ""
    try:
        ip = ipaddress.ip_address(v)
    except ValueError:
        raise ValueError("the MixRack address must be an IP address, like 192.168.1.70")
    if ip.version != 4 or not ip.is_private:
        raise ValueError("the MixRack address must be on your own network")
    return str(ip)


def dlive_read(apply=False):
    """One read-only session with the MixRack in Settings. (http status, body).
    apply: also replace the channel map with what was read."""
    host = (cfg.get("dlive") or {}).get("host")
    if not host:
        return 400, {"detail": "enter the MixRack's address and save it first"}
    if st["state"] != "idle" or pl["state"] != "stopped":
        return 409, {"detail": "stop recording and playback before reading from the console"}
    try:
        r = dlive.read_vsc_patch(host)
    except dlive.Failed as e:
        log("dlive_read", ok=False, sent=e.sent, msg=str(e))
        return 409, {"detail": str(e), "hold": dlive.latch()}
    log("dlive_read", ok=True, ports=len(r["map"]), ident=r["ident"], apply=bool(apply))
    out = {"ok": True, "ident": r["ident"], "map": r["map"], "notes": r["notes"]}
    if apply and r["map"]:
        d = cfg.get("dlive") or {}
        first = int(d.get("first_port") or 0) or min(x["port"] for x in r["map"])
        rows = clean_map([{"ch": x["port"] - first + 1, "console": str(x["input"]), "name": x.get("name") or ""}
                          for x in r["map"] if x["port"] >= first])
        up = {"channel_map": rows, "dlive": dict(d, first_port=first)}
        cfg.update(up)
        save_cfg(up)
        out["applied"] = len(rows)
    return 200, out


def run_test(what, b):
    """Settings' Test buttons. Read only: nothing is changed anywhere."""
    try:
        if what == "propresenter":
            base = _url(b.get("value"), 50001) if b.get("value") else cfg.get("propresenter")
            if not base:
                return False, "no ProPresenter address"
            with urllib.request.urlopen(base + "/version", timeout=3) as r:
                v = json.loads(r.read().decode("utf-8"))
            what = v.get("host_description") or "ProPresenter"
            return True, "answering: %s%s" % (what, " (%s)" % v["name"] if v.get("name") and v["name"] not in what else "")
        if what == "pco":
            c = pco_client()
            if not c:
                return False, "no Planning Center token yet"
            return True, "connected: %d service types" % len(c.service_types())
        if what == "archive":
            return True, "ready: %s" % archive_ready()
        if what == "device":
            name, ch, rate = find_device()
            return True, "%s: %d channels at %g Hz" % (name, ch, rate)
    except Exception as e:
        return False, str(e)
    return False, "unknown test"


# ---- playback ---------------------------------------------------------------------------
pl = {"state": "stopped", "session": None, "label": "", "position": 0.0, "duration": 0.0,
      "rate_file": None, "rate_out": None, "underruns": 0, "buffer_s": 0.0, "loop": None, "error": None,
      "source": None, "regions": None, "cycle": True}
pb = {"stream": None, "reader": None, "fifo": collections.deque(), "off": 0, "queued": 0, "gen": 0,
      "lock": threading.Lock(), "thread": None, "stop": False, "ended": False, "starved": False,
      "seek": None, "fading": False, "faded": False, "regions": None,
      "pausing": False, "paused": False, "fadein": False}


def session_dir(sid):
    """Where a session's audio is right now: (folder, "local" | "archive")."""
    d = os.path.join(ROOT, sid)
    if os.path.isfile(os.path.join(d, "session.json")) and not offload.offloaded(d):
        return d, "local"
    a = os.path.join(archive_ready(), sid)
    if os.path.isfile(os.path.join(a, "session.json")):
        return a, "archive"
    raise RuntimeError("session %s was not found" % sid)


_meta_cache = {}


def _meta(path):
    mt = os.path.getmtime(path)
    c = _meta_cache.get(path)
    if not c or c[0] != mt:
        with open(path) as f:
            c = _meta_cache[path] = (mt, json.load(f))
    return c[1]


def catalog_dirs(sid):
    """Every folder that holds this session right now (the Mac's and the archive's)."""
    out = []
    for root in (ROOT, archive_dir()):
        if root and os.path.isfile(os.path.join(root, sid, "session.json")):
            out.append(os.path.join(root, sid))
    return out


def catalog_get(sid):
    for d in reversed(catalog_dirs(sid)):          # the archive's copy first
        p = os.path.join(d, "catalog.json")
        if os.path.isfile(p):
            try:
                return _meta(p)
            except (ValueError, OSError):
                pass
    return None


def jumps(slides):
    """Jump points from the slide log. A song: its name where it begins, then each lyric slide
    by its first line. Anything else (sermon, giving, a video): one point with its name where
    it begins, however many slides it has."""
    out, prev = [], None
    for r in slides:
        pres = r.get("pres") or ""
        if pres != prev:
            prev = pres
            if pres:
                out.append({"t": r["t"], "title": pres, "kind": "song" if r.get("song") else "item"})
        if r.get("song") and r.get("text"):
            out.append({"t": r["t"], "title": r["text"].split("\n")[0].strip(), "kind": "line", "pres": pres})
    return out


_slides_cache = {}


def slides_get(sid):
    """Slide changes logged while the session was recorded: [{"t", "pres", "index", "text"}]."""
    for d in reversed(catalog_dirs(sid)):
        p = os.path.join(d, "slides.jsonl")
        if os.path.isfile(p):
            mt = os.path.getmtime(p)
            c = _slides_cache.get(p)
            if not c or c[0] != mt:
                rows = []
                with open(p) as f:
                    for line in f:
                        try:
                            rows.append(json.loads(line))
                        except ValueError:
                            pass
                c = _slides_cache[p] = (mt, rows)
            return c[1]
    return []


def session_meta(sid):
    for d in reversed(catalog_dirs(sid)):
        try:
            return _meta(os.path.join(d, "session.json"))
        except (ValueError, OSError):
            pass
    return None


# ---- remote control: plain text over TCP -------------------------------------------------
# One command per line; every answer is one line: the status, or "ERR why". The status is also
# sent once a second, so a Companion button can show it ($(vsc:tcp_response)).
ctl = {"srv": None, "error": None, "clients": [], "port": None, "thread": None}
CTL_HELP = "record [name] | stop | pause | resume | pause_toggle | record_toggle | note <text> | play_stop | status"


def control_status():
    def hms(x):
        x = int(x)
        return "%d:%02d:%02d" % (x // 3600, x // 60 % 60, x % 60)
    ses = rec["session"]
    if st["state"] == "recording":
        return "%s %s" % ("PAUSED" if st["paused"] else "RECORDING", hms(ses.seconds() if ses else 0))
    if st["state"] == "closing":
        return "SAVING"
    if pl["state"] != "stopped":
        return "PLAYING"
    return "READY"


def control_do(line):
    """Run one command line. The answer line."""
    cmd, _, arg = line.strip().partition(" ")
    cmd, arg = cmd.lower(), arg.strip()
    if cmd in ("", "status"):
        return control_status()
    if cmd == "help":
        return CTL_HELP
    if cmd == "record_toggle":
        cmd = "stop" if st["state"] == "recording" else "record"
    if cmd == "pause_toggle":
        cmd = "resume" if st["paused"] else "pause"
    if cmd == "record":
        ok, msg = start_recording(arg[:80])
    elif cmd == "stop":
        ok, msg = stop_recording(by_hand=True)
    elif cmd in ("pause", "resume"):
        ok, msg = pause_recording(cmd == "pause")
    elif cmd == "note":
        ok, msg = add_note(arg)
    elif cmd == "play_stop":
        ok, msg = play_stop() if pl["state"] != "stopped" else (True, "")
    else:
        return "ERR unknown command (%s)" % CTL_HELP
    log("control", cmd=cmd, ok=bool(ok))
    return control_status() if ok else "ERR %s" % msg


def control_client(conn, addr):
    wlock = threading.Lock()

    def send(text):
        with wlock:
            conn.sendall((text + "\n").encode("utf-8", "replace"))
    ctl["clients"].append(conn)
    try:
        ip = ipaddress.ip_address(addr[0])
        if not any(ip in ipaddress.ip_network(n) for n in cfg["allow"]):
            return
        conn.settimeout(1.0)
        buf = b""
        while not stop.is_set() and ctl["srv"] is not None and conn in ctl["clients"]:
            try:
                data = conn.recv(1024)
                if not data:
                    return
                buf += data
                if len(buf) > 4096:
                    return
                while b"\n" in buf or b"\r" in buf:
                    i = min(x for x in (buf.find(b"\n"), buf.find(b"\r")) if x >= 0)
                    line, buf = buf[:i].decode("utf-8", "replace"), buf[i + 1:]
                    if line.strip():
                        send(control_do(line))
            except socket.timeout:
                send(control_status())              # once a second, so a display never goes stale
    except OSError:
        pass
    finally:
        if conn in ctl["clients"]:
            ctl["clients"].remove(conn)
        try:
            conn.close()
        except OSError:
            pass


def control_apply():
    """Start, stop or move the control port to match Setup."""
    c = cfg.get("control") or {}
    old, ctl["srv"] = ctl.get("thread"), None
    if old is not None:
        old.join(2.0)                      # its accept loop closes the old port
    for x in list(ctl["clients"]):
        try:
            x.close()
        except OSError:
            pass
    ctl.update(error=None, port=None)
    if not c.get("enabled"):
        return
    try:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((cfg["bind"], int(c["port"])))
        srv.listen(8)
        srv.settimeout(0.3)
    except OSError as e:
        ctl["error"] = "port %s could not be opened: %s" % (c.get("port"), e)
        log("error", where="control", msg=str(e))
        return
    ctl.update(srv=srv, port=int(c["port"]))

    def accept():
        while ctl["srv"] is srv and not stop.is_set():
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if len(ctl["clients"]) >= 16:
                conn.close()
                continue
            threading.Thread(target=control_client, args=(conn, addr), daemon=True).start()
        try:
            srv.close()
        except OSError:
            pass
    ctl["thread"] = threading.Thread(target=accept, daemon=True)
    ctl["thread"].start()


def companion_page(host):
    """A ready-made Bitfocus Companion page (5.x page export) wired to this VSC's control port."""
    import copy
    import secrets
    import string
    with open(os.path.join(UI, "companion_template.json")) as f:
        T = json.load(f)
    alph = string.ascii_letters + string.digits + "_-"

    def nid():
        return "".join(secrets.choice(alph) for _ in range(21))

    def v(x):
        return {"value": x, "isExpression": False}
    conn = nid()

    def send(cmd):
        return {"id": nid(), "definitionId": "send", "connectionId": conn, "type": "action",
                "options": {"id_send": v(cmd), "id_end": v("\n")}}

    def lit(word, color):
        """Feedback: the button's background turns `color` while VSC's status contains `word`."""
        return {"id": nid(), "definitionId": "check_expression", "connectionId": "internal", "type": "feedback",
                "options": {"expression": {"isExpression": True, "value": "includes($(vsc:tcp_response), '%s')" % word}},
                "isInverted": v(False), "children": {},
                "styleOverrides": [{"overrideId": nid(), "elementId": "box0", "elementProperty": "color", "override": v(color)}]}

    def button(text, color, down=(), hold=(), size=100, fb=()):
        b = copy.deepcopy(T["button"])
        for layer in b["style"]["layers"]:
            if layer["type"] == "text":
                layer["text"] = v(text)
                layer["fontsize"] = v(size)
            elif layer["type"] == "box":
                layer["color"] = v(color)
        sets = b["steps"]["0"]["action_sets"]
        sets["down"] = list(down)
        if hold:
            sets["1000"] = list(hold)
            b["steps"]["0"]["options"]["runWhileHeld"] = [1000]
        b["feedbacks"] = list(fb)
        b["options"]["notes"] = "VSC remote control"
        return b
    grey, blue, dark = 0x3a3a3a, 0x1f4e8c, 0x202020
    red, red_on, amber, amber_on, green, green_on = 0x5a1616, 0xe01b1b, 0x5a3c00, 0xe09a00, 0x174d2a, 0x1fa34a
    grid = {
        (0, 1): button("VSC\n$(vsc:tcp_response)", dark, size=40,
                       fb=[lit("RECORDING", red_on), lit("PAUSED", amber_on), lit("PLAYING", green_on)]),
        (0, 2): button("RECORD", red, [send("record")], size=60, fb=[lit("RECORDING", red_on), lit("PAUSED", red_on)]),
        (0, 3): button("PAUSE", amber, [send("pause")], size=60, fb=[lit("PAUSED", amber_on)]),
        (0, 4): button("RESUME", green, [send("resume")], size=60, fb=[lit("PAUSED", green_on)]),
        (0, 5): button("HOLD 1 s\nSTOP +\nSAVE", grey, hold=[send("stop")], size=60,
                       fb=[lit("RECORDING", red), lit("PAUSED", red)]),
        (1, 1): button("NOTES", dark, size=60),
        (1, 2): button("Note:\ncheck\nthis", blue, [send("note Check this")], size=60),
        (1, 3): button("Note:\ngood\ntake", blue, [send("note Good take")], size=60),
        (1, 4): button("Note:\nproblem", blue, [send("note Problem here")], size=50),
        (1, 5): button("Stop\nplayback", grey, [send("play_stop")], size=45, fb=[lit("PLAYING", green_on)]),
    }
    controls = {}
    for (r, c), b in grid.items():
        controls.setdefault(str(r), {})[str(c)] = b
    port = int((cfg.get("control") or {}).get("port") or 8772)
    inst = {"moduleInstanceType": "connection", "moduleId": "generic-tcp-udp", "moduleVersionId": "2.1.3",
            "updatePolicy": "stable", "sortOrder": 0, "label": "vsc", "isFirstInit": False,
            "config": {"host": host, "port": str(port), "prot": "tcp", "saveresponse": True, "convertresponse": "string"},
            "lastUpgradeIndex": -1, "enabled": True}
    return {**T["meta"], "page": {"id": nid(), "name": "VSC", "controls": controls, "gridSize": T["gridSize"]},
            "instances": {conn: inst}, "connectionCollections": [], "oldPageNumber": 1,
            "imageLibrary": [], "imageLibraryCollections": []}


def delete_session(sid):
    """Remove a recording for good, from this computer and from the archive. (ok, message)"""
    sid = str(sid or "")
    if not cfg.get("allow_delete"):
        return False, "deleting is turned off in Setup"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", sid) or sid.startswith("."):
        return False, "no such recording"
    with lock:
        if st["session"] == sid and st["state"] != "idle":
            return False, "that recording is still running"
        if pl["state"] != "stopped" and pl["session"] == sid:
            return False, "stop playback of that recording first"
        dirs = catalog_dirs(sid)
        if not dirs:
            return False, "no such recording"
        if any(os.path.isfile(os.path.join(d, "keep.json")) for d in dirs):
            return False, "that recording is marked Keep: unstar it first"
        for d in dirs:
            shutil.rmtree(d)
        shutil.rmtree(os.path.join(ROOT, "levels", sid), ignore_errors=True)
        _meta_cache.clear()
        log("deleted", session=sid, places=len(dirs))
    return True, "deleted"


def notes_get(sid):
    """Notes typed while the session was recorded: [{"t": seconds into the audio, "text", "at": clock time}]."""
    for d in reversed(catalog_dirs(sid)):
        p = os.path.join(d, "notes.jsonl")
        if os.path.isfile(p):
            rows = []
            with open(p) as f:
                for line in f:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
            return rows
    return []


def add_note(text):
    """A note on the recording in progress, at this moment of the audio."""
    text = " ".join(str(text or "").split())[:300]
    if not text:
        return False, "the note is empty"
    with lock:
        ses = rec["session"]
        if st["state"] != "recording" or ses is None:
            return False, "not recording"
        now = time.time()
        started = ses.meta.get("started") or now
        row = {"t": round(max(0.0, now - started - ses.paused_s(now)), 2), "text": text, "at": round(now, 2)}
        with open(os.path.join(ses.dir, "notes.jsonl"), "a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return True, row


def sections_get(sid):
    """The sections as someone changed them, or None while they are still the automatic ones."""
    for d in reversed(catalog_dirs(sid)):
        p = os.path.join(d, "sections.json")
        if os.path.isfile(p):
            try:
                return _meta(p).get("sections") or None
            except (ValueError, OSError):
                pass
    return None


def _session_parts(sid, m, custom):
    c, sl = catalog_get(sid), slides_get(sid)
    secs = sum(x.get("seconds") or 0 for x in m.get("segments") or [])
    return secs, build_parts(secs, sl, (c or {}).get("timeline"), split=m.get("split", True), label=m.get("label") or "",
                             started=m.get("started"), custom=custom)


SECTION_KINDS = ("song", "talk", "item")


def sections_edit(sid, b):
    """POST /api/sections {session, action, ...}: change a finished recording's sections.
      split  {t, title?}       a new section starts at t (at least a second from either end)
      join   {t}               the section that starts at t becomes part of the one before it
      rename {t, title, kind?} the section that starts at t gets a new name (and kind)
      reset                    back to the automatic sections
    The changed list is kept in sections.json beside the recording; the audio is not touched."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", sid) or sid.startswith("."):
        raise ValueError("no such recording")
    with lock:
        m = session_meta(sid)
        dirs = catalog_dirs(sid)
        if m is None or not dirs:
            raise ValueError("that recording is not reachable right now")
        if m.get("state") != "closed":
            raise ValueError("that recording is still running")
        act = b.get("action")
        if act == "reset":
            new = None
        else:
            total, parts = _session_parts(sid, m, sections_get(sid))
            flat = []
            for p in parts:
                for x in p["sections"]:
                    if not flat or x["t"] - flat[-1]["t"] > 0.02:
                        flat.append({"t": x["t"], "title": x["title"], "kind": x["kind"]})
            t = float(b.get("t"))
            at = [i for i, x in enumerate(flat) if abs(x["t"] - t) <= 0.02]
            title = " ".join(str(b.get("title") or "").split())[:80]
            if act == "split":
                i = max(k for k, x in enumerate(flat) if x["t"] <= t)
                end = flat[i + 1]["t"] if i + 1 < len(flat) else total
                if t - flat[i]["t"] < 1.0 or end - t < 1.0:
                    raise ValueError("move the playhead at least a second into the section to split it there")
                flat.insert(i + 1, {"t": round(t, 2), "title": title or flat[i]["title"], "kind": flat[i]["kind"]})
            elif act == "join":
                if not at or at[0] == 0:
                    raise ValueError("there is no section before that one")
                del flat[at[0]]
            elif act == "rename":
                if not at:
                    raise ValueError("no section starts there")
                if not title:
                    raise ValueError("give the section a name")
                flat[at[0]]["title"] = title
                if b.get("kind") in SECTION_KINDS:
                    flat[at[0]]["kind"] = b["kind"]
            else:
                raise ValueError("unknown action")
            new = flat
        for d in dirs:
            p = os.path.join(d, "sections.json")
            if new is None:
                if os.path.isfile(p):
                    os.remove(p)
                continue
            with open(p + ".tmp", "w") as f:
                json.dump({"sections": new, "changed": round(time.time(), 2)}, f, indent=1)
            os.replace(p + ".tmp", p)
        _meta_cache.clear()
        log("sections", session=sid, action=act, count=len(new or []))
    return catalog_view(sid)


def loops_get(sid):
    """Loops someone saved on this recording: [{id, a, b, ch}], seconds from its start."""
    for d in reversed(catalog_dirs(sid)):
        p = os.path.join(d, "loops.json")
        if os.path.isfile(p):
            try:
                return list(_meta(p).get("loops") or [])
            except (ValueError, OSError):
                pass
    return []


def loops_edit(sid, b):
    """POST /api/loops {session, action, ...}: the saved loops of a finished recording.
      add    {a, b, ch?}   keep the stretch a..b (ch: the channel it was made on)
      move   {id, a, b}    change its ends
      remove {id}
    Kept in loops.json beside the recording (every copy). -> {loops, id}"""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", sid) or sid.startswith("."):
        raise ValueError("no such recording")
    with lock:
        m = session_meta(sid)
        dirs = catalog_dirs(sid)
        if m is None or not dirs:
            raise ValueError("that recording is not reachable right now")
        total = sum(x.get("seconds") or 0 for x in m.get("segments") or [])
        loops, act, lid = loops_get(sid), b.get("action"), str(b.get("id") or "")
        if act in ("add", "move"):
            a, e = max(0.0, float(b.get("a"))), min(total, float(b.get("b")))
            if e - a < 0.5:
                raise ValueError("that loop would be shorter than half a second")
            if act == "add":
                if len(loops) >= 500:
                    raise ValueError("this recording already has 500 saved loops")
                lid = "%x" % int(time.time() * 1000)
                while any(x["id"] == lid for x in loops):
                    lid += "a"
                row = {"id": lid, "a": round(a, 2), "b": round(e, 2)}
                try:
                    row["ch"] = int(b["ch"])
                except (KeyError, TypeError, ValueError):
                    pass
                loops.append(row)
            else:
                hit = [x for x in loops if x["id"] == lid]
                if not hit:
                    raise ValueError("that saved loop is gone")
                hit[0].update(a=round(a, 2), b=round(e, 2))
        elif act == "remove":
            if not any(x["id"] == lid for x in loops):
                raise ValueError("that saved loop is gone")
            loops = [x for x in loops if x["id"] != lid]
        else:
            raise ValueError("unknown action")
        loops.sort(key=lambda x: x["a"])
        for d in dirs:
            p = os.path.join(d, "loops.json")
            with open(p + ".tmp", "w") as f:
                json.dump({"loops": loops}, f, indent=1)
            os.replace(p + ".tmp", p)
        _meta_cache.clear()
    return {"loops": loops, "id": lid}


def catalog_view(sid):
    """GET /api/catalog/<id>: the catalog (if any), the slide log, its jump points and the parts
    and sections the page draws. None when there is no such session."""
    m = session_meta(sid)
    c, sl = catalog_get(sid), slides_get(sid)
    if m is None and not c and not sl:
        return None
    m = m or {}
    split = m.get("split", True)
    secs = sum(x.get("seconds") or 0 for x in m.get("segments") or [])
    out = dict(c or {}, slides=sl, jumps=jumps(sl) if split else [])
    custom = sections_get(sid)
    out["parts"] = build_parts(secs, sl, (c or {}).get("timeline"), split=split, label=m.get("label") or "",
                               started=m.get("started"), custom=custom)
    out["custom_sections"] = bool(custom)
    out["loops"] = loops_get(sid)
    out["notes"] = notes_get(sid)
    out["pauses"] = m.get("pauses") or []
    out["channels"] = session_channels(m)
    out["session"] = {"id": sid, "label": m.get("label") or "", "tags": m.get("tags") or [], "plan": m.get("plan"),
                      "split": split, "seconds": round(secs, 2), "started": m.get("started"),
                      "names": {k: name_of(v) for k, v in (m.get("names") or {}).items()}}
    return out


def session_channels(m):
    """The channels a recording really holds: [{ch, name, peak_db}], loudest moment of each."""
    names, out = m.get("names") or {}, []
    for ch in range(1, max((s["channels"] for s in m.get("segments") or []), default=0) + 1):
        ref = levels.reference_db(m, ch)
        if ref is not None:
            out.append({"ch": ch, "name": name_of(names.get(str(ch)) or names.get(ch) or ""), "peak_db": ref})
    return out


def levels_view(sid, ch, a, b, n=400):
    """GET /api/levels/<id>?ch=&a=&b=&n=: one channel's levels over a stretch, and where it is hot.
    Nothing new is read from disk while a recording is running: only what is already worked out."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", sid) or sid.startswith("."):
        raise ValueError("no such recording")
    try:
        sdir, _ = session_dir(sid)
    except RuntimeError as e:
        raise ValueError(str(e))
    meta = _meta(os.path.join(sdir, "session.json"))
    out = levels.channel_levels(sdir, meta, int(ch), os.path.join(ROOT, "levels", sid), float(a), float(b), int(n),
                                compute=st["state"] == "idle")
    if out["pending"] and st["state"] != "idle":
        out["detail"] = "Levels are worked out when no recording is running."
    return out


def wave_view(sid, ch, a, b, n=1500):
    """GET /api/wave/<id>?ch=&a=&b=&n=: one channel's waveform over a stretch. Like the levels,
    nothing new is read while a recording is running."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", sid) or sid.startswith("."):
        raise ValueError("no such recording")
    try:
        sdir, _ = session_dir(sid)
    except RuntimeError as e:
        raise ValueError(str(e))
    meta = _meta(os.path.join(sdir, "session.json"))
    out = levels.channel_wave(sdir, meta, int(ch), os.path.join(ROOT, "levels", sid), float(a), float(b),
                              max(10, min(int(n), 6000)), compute=st["state"] == "idle")
    if out["pending"] and st["state"] != "idle":
        out["detail"] = "The waveform is worked out when no recording is running."
    return out


def catalog_put(sid, cat):
    """Who played and what happened when. Kept beside the session wherever the session is."""
    dirs = catalog_dirs(sid)
    if not dirs:
        raise RuntimeError("session %s was not found" % sid)
    for d in dirs:
        tmp = os.path.join(d, "catalog.json.tmp")
        with open(tmp, "w") as f:
            json.dump(cat, f, indent=1)
        os.replace(tmp, os.path.join(d, "catalog.json"))
    log("catalog", session=sid, plan=(cat.get("plan") or {}).get("id"), marks=len(cat.get("timeline") or []))


def sessions_list():
    seen = {}
    for root, where in ((archive_dir(), "archive"), (ROOT, "local")):
        if not root:
            continue
        for sid in os.listdir(root):
            p = os.path.join(root, sid, "session.json")
            if not os.path.isfile(p) or (where == "local" and offload.offloaded(os.path.join(root, sid)) and sid in seen):
                continue
            try:
                m = _meta(p)
            except (ValueError, OSError):
                continue
            segs = m.get("segments") or []
            gone = where == "local" and offload.offloaded(os.path.join(root, sid))
            seen[sid] = {"id": sid, "label": m.get("label") or "", "started": m.get("started"),
                         "state": m.get("state"), "seconds": round(sum(x["seconds"] for x in segs), 1),
                         "rate": segs[0]["rate"] if segs else None,
                         "channels": max((x["channels"] - len(x["silent"]) for x in segs), default=0),
                         "where": "missing" if gone else where,
                         "kept": os.path.isfile(os.path.join(root, sid, "keep.json")),
                         "pruned": os.path.isfile(os.path.join(root, sid, "pruned.json")),
                         "tags": m.get("tags") or [], "plan": m.get("plan"), "split": m.get("split", True),
                         "linked_plan": (m.get("plan") or {}).get("id"), "started_by": m.get("started_by") or "hand"}
    for sid, x in seen.items():
        c = catalog_get(sid)
        x["slides"] = len(slides_get(sid))
        x["catalog"] = None if c is None else {
            "plan": c.get("plan"), "people": len(c.get("people") or []), "preliminary": bool(c.get("preliminary")),
            "songs": len([i for i in c.get("items") or [] if i.get("song")]), "marks": len(c.get("timeline") or [])}
        x["people"] = [{"name": p.get("name"), "position": p.get("position")} for p in (c or {}).get("people") or []]
    return sorted(seen.values(), key=lambda x: x["id"], reverse=True)


def _fill(outdata, frames, consume):
    """Copy what is read ahead into the output; returns how many frames it was short. With
    consume False it only looks (the block a pause fades out over is played again on resume)."""
    need, o, i, off, fifo = frames, 0, 0, pb["off"], pb["fifo"]
    while need and i < len(fifo):
        blk, pos = fifo[i]
        k = min(need, len(blk) - off)
        outdata[o:o + k] = blk[off:off + k]
        if consume:
            pl["position"] = round(pos + off / pl["rate_out"], 2)
        off += k
        o += k
        need -= k
        if off >= len(blk):
            i, off = i + 1, 0
    if consume:
        for _ in range(i):
            fifo.popleft()
        pb["off"] = off
        pb["queued"] -= frames - need
    return need


def play_cb(outdata, frames, tinfo, status):
    with pb["lock"]:
        if pb["paused"] and not pb["pausing"]:
            outdata[:] = 0                 # paused: silence, the position holds, the stream stays open
            return
        if pb["pausing"]:                  # pausing: this block once more, faded down to nothing
            need = _fill(outdata, frames, consume=False)
            if need:
                outdata[frames - need:] = 0
            outdata[:] *= np.linspace(1.0, 0.0, frames, dtype=np.float32)[:, None]
            pb.update(pausing=False, paused=True)
            return
        need = frames if pb["faded"] else _fill(outdata, frames, consume=True)
    if pb["fadein"] and not need:          # resuming: come back up over this block
        outdata[:] *= np.linspace(0.0, 1.0, frames, dtype=np.float32)[:, None]
        pb["fadein"] = False
    if need:
        outdata[frames - need:] = 0        # nothing ready (a slow read, a jump): silence, and no track gets ahead
        if not pb["ended"] and not pb["starved"] and not pb["faded"]:
            pl["underruns"] += 1
        pb["starved"] = True
    else:
        pb["starved"] = False
    if pb["fading"] and not pb["faded"]:   # stopping: down to nothing over this block, then silence
        outdata[:] *= np.linspace(1.0, 0.0, frames, dtype=np.float32)[:, None]
        pb["faded"] = True


def play_thread():
    r, rate = pb["reader"], pl["rate_out"]
    while not pb["stop"]:
        with pb["lock"]:
            sk, pb["seek"] = pb["seek"], None
            if sk is not None:
                pb["fifo"].clear()
                pb["off"] = pb["queued"] = 0
                pb["gen"] += 1
                pb["starved"] = True       # the moment of silence after a jump is not a gap
            gen = pb["gen"]
        if sk is not None:
            r.seek(sk)
            pb["ended"] = False
            if pb["paused"]:
                pl["position"] = round(r.position(), 2)    # nothing is consumed while paused: show where it will go on
        pl["buffer_s"] = round(pb["queued"] / rate, 2)
        if pb["ended"]:
            if not pb["fifo"]:
                break                      # played to the end
            time.sleep(0.02)
            continue
        if pb["queued"] > 2.0 * rate:
            time.sleep(0.02)
            continue
        rg = pb["regions"]
        try:
            blk, pos = rg.read(r, 0.1, rate) if rg else r.read(0.1, rate)
        except Exception as e:
            pl["error"] = "read failed: %s" % e
            log("error", where="play-read", msg=str(e))
            time.sleep(1.0)                # the archive hiccupped: keep trying, the output plays silence
            continue
        if blk is None:
            if rg is not pb["regions"]:
                continue                   # the regions changed under this read: try again with the new ones
            pb["ended"] = True
            continue
        pl["error"] = None
        with pb["lock"]:
            if gen == pb["gen"]:           # not overtaken by a seek
                pb["fifo"].append((blk, pos))
                pb["queued"] += len(blk)
    if not pb["stop"]:
        threading.Thread(target=play_stop, daemon=True).start()


def set_regions(regs, cycle=True, start=False):
    """Play only these stretches, in turn (cycle: wrap to the first). None = the whole session.
    One region is a loop. Raises ValueError for a region under half a second."""
    if not regs:
        pb["regions"] = None
        pl.update(regions=None, loop=None, cycle=True)
        return
    rg = Regions(regs, cycle)
    pos = pl["position"]
    i, inside = rg.where(pos)
    pb["regions"] = rg
    pl.update(regions=[[a, b] for a, b in rg.r], cycle=rg.cycle, loop=list(rg.r[0]) if len(rg.r) == 1 else None)
    if start:
        return                             # nothing is read ahead yet: the first read finds its place
    # what is already read ahead may lie outside the new regions: read again from the right place
    if inside and pos + pl["buffer_s"] + 0.2 < rg.r[i][1]:
        return
    pb["seek"] = pos if inside else rg.r[i if i is not None else 0][0]


def play_start(sid, position=0.0, loop=None, regions=None, cycle=True):
    import sounddevice as sd
    with lock:
        if st["state"] != "idle":
            return False, "the recorder is %s" % st["state"]
        if pl["state"] != "stopped":
            return False, "already playing"
        busy = other_playing()
        if busy:
            return False, busy
        mon_close()
        try:
            sdir, where = session_dir(sid)
            meta = _meta(os.path.join(sdir, "session.json"))
            if meta.get("state") != "closed":
                return False, "that session is still being recorded"
            sd._terminate()
            sd._initialize()
            dev = [d for d in sd.query_devices() if cfg.get("device") and cfg["device"].lower() in d["name"].lower() and d["max_output_channels"] > 0]
            if not dev:
                return False, "audio device not found: %s" % cfg["device"]
            name, ch, rate = dev[0]["name"], int(dev[0]["max_output_channels"]), float(dev[0]["default_samplerate"])
            for s_ in meta["segments"]:
                Converter(s_["rate"], rate, 1)        # refuses a rate it cannot convert, before any sound
            r = Reader(sdir, meta, ch)
            r.seek(position)
        except Exception as e:
            pl["error"] = str(e)
            return False, str(e)
        pb.update(reader=r, off=0, queued=0, stop=False, ended=False, starved=False, seek=None,
                  fading=False, faded=False, pausing=False, paused=False, fadein=False, regions=None)
        pb["fifo"].clear()
        segs = meta["segments"]
        pl.update(state="playing", session=sid, label=meta.get("label") or "", position=round(r.position(), 2),
                  duration=round(r.duration, 2), rate_file=segs[0]["rate"] if segs else None, rate_out=rate,
                  underruns=0, buffer_s=0.0, error=None, source=where, loop=None, regions=None, cycle=True)
        try:
            set_regions(regions or ([loop] if loop else None), cycle, start=True)
        except (TypeError, ValueError, IndexError) as e:
            return False, "bad regions: %s" % e
        pb["thread"] = threading.Thread(target=play_thread, daemon=True)
        pb["thread"].start()
        t0 = time.time()
        while pb["queued"] < 0.5 * rate and not pb["ended"] and time.time() - t0 < 5:
            time.sleep(0.02)                          # half a second in hand before the first sound
        try:
            # the device's own rate and a relaxed buffer, as for recording: nothing another program on it would feel
            pb["stream"] = sd.OutputStream(device=name, channels=ch, samplerate=rate, dtype="float32",
                                           latency="high", callback=play_cb, finished_callback=play_finished)
            pb["stream"].start()
        except Exception as e:
            pb["stop"] = True
            pl.update(state="stopped", error=str(e))
            log("error", where="play-open", msg=str(e))
            return False, str(e)
        log("play", session=sid, position=position, rate_file=pl["rate_file"], rate_out=rate, source=where)
        return True, sid


def play_finished():
    """The output stream ended. Normal after Stop; otherwise it died (an error in the callback):
    stop properly so the page does not show "playing" over silence."""
    if not pb["stop"] and pl["state"] in ("playing", "paused"):
        log("error", where="play-stream", msg="the output stream stopped by itself")
        pl["error"] = "playback stopped unexpectedly"
        pb["faded"] = True
        threading.Thread(target=play_stop, daemon=True).start()


def other_playing():
    """A message when another recorder on this Mac (exclusive_with) is playing, else None."""
    for u in cfg.get("exclusive_with") or []:
        try:
            with urllib.request.urlopen(u, timeout=2) as r:
                ps = (json.loads(r.read().decode("utf-8")).get("play") or {}).get("state")
            if ps in ("playing", "paused", "stopping"):
                return "another recorder on this Mac is playing (%s): stop it first" % u
        except Exception:
            pass                       # not running: nothing to clash with
    return None


def play_pause(on):
    with lock:
        if on and pl["state"] == "playing":
            pb["pausing"] = True
            pl["state"] = "paused"
            log("pause", session=pl["session"], position=pl["position"])
            return True, "paused"
        if not on and pl["state"] == "paused":
            t0 = time.time()
            while pb["pausing"] and time.time() - t0 < 0.5:
                time.sleep(0.01)               # the fade down has not gone out yet
            pb.update(paused=False, fadein=True)
            pl["state"] = "playing"
            return True, "playing"
    return False, "nothing is %s" % ("playing" if on else "paused")


def play_stop():
    with lock:
        if pl["state"] not in ("playing", "paused"):
            return False, "not playing"
        if pl["state"] == "paused":
            pb["faded"] = True                 # already silent
        pl["state"] = "stopping"
    pb["fading"] = True
    t0 = time.time()
    while not pb["faded"] and time.time() - t0 < 0.5:
        time.sleep(0.01)
    time.sleep(0.05)
    pb["stop"] = True
    s_, pb["stream"] = pb["stream"], None
    try:
        if s_ is not None:
            s_.stop()
            s_.close()
    except Exception as e:
        log("error", where="play-close", msg=str(e))
    if pb["reader"]:
        pb["reader"].close()
    log("play_stop", session=pl["session"], position=pl["position"], underruns=pl["underruns"])
    pl.update(state="stopped", buffer_s=0.0)
    return True, pl["session"]


# ---- meters -----------------------------------------------------------------------------
# Levels for the Meters page. While recording they come from the recording's own stream. While
# idle, looking at the page opens the device for listening only (same gentle settings as a
# recording, nothing written); it closes a few seconds after the page stops asking.
mon = {"stream": None, "blocks": collections.deque(maxlen=64), "last_poll": 0.0, "last_block": 0.0,
       "rate": None, "channels": None, "error": None, "retry_at": 0.0}


def mon_cb(indata, frames, tinfo, status):
    now = time.time()
    mon["last_block"] = now
    mon["blocks"].append((now, np.abs(indata).max(axis=0)))


def mon_close():
    s, mon["stream"] = mon["stream"], None
    if s is not None:
        try:
            s.stop()
            s.close()
        except Exception as e:
            log("error", where="meters_close", msg=str(e))
        mon["blocks"].clear()


def mon_open():
    """Call with the lock held, idle and not playing."""
    import sounddevice as sd
    name, channels, rate = find_device()
    mon.update(rate=rate, channels=channels, last_block=time.time(), error=None)
    mon["blocks"].clear()
    mon["stream"] = sd.InputStream(device=name, channels=channels, samplerate=rate, dtype="float32",
                                   latency="high", callback=mon_cb)
    mon["stream"].start()


def mon_tick():
    """From the main loop: stop listening when nobody is looking, or when the device went quiet."""
    if mon["stream"] is None:
        return
    now = time.time()
    if now - mon["last_poll"] > 5 or now - mon["last_block"] > 3 or st["state"] != "idle" or pl["state"] != "stopped":
        with lock:
            mon_close()


def meters():
    """What the Meters page shows: one row per channel with its patch, name and level now."""
    now = time.time()
    mon["last_poll"] = now
    out = {"state": st["state"], "playing": pl["state"] != "stopped", "on": False, "error": None,
           "rate": None, "channels": 0, "peaks_db": []}
    if st["state"] == "recording":
        out.update(on=True, rate=st["rate"], channels=st["channels"])
    elif out["playing"]:
        out["error"] = "Meters pause during playback."
    else:
        with lock:
            if mon["stream"] is None and st["state"] == "idle" and pl["state"] == "stopped" and now >= mon["retry_at"]:
                try:
                    mon_open()
                except Exception as e:
                    mon["error"] = str(e)
                    mon["retry_at"] = now + 5
                    mon["stream"] = None
        out.update(on=mon["stream"] is not None, rate=mon["rate"], channels=mon["channels"] or 0,
                   error=None if mon["stream"] is not None else mon["error"])
    if out["on"]:
        recent = [pk for t, pk in list(mon["blocks"]) if now - t < 0.3]
        if recent:
            n = min(len(x) for x in recent)
            out["peaks_db"] = [round(float(x), 1) for x in db(np.max([x[:n] for x in recent], axis=0))]
    d = cfg.get("dlive") or {}
    first = int(d.get("first_port") or 0)
    by = {r["ch"]: r for r in cfg.get("channel_map") or []}
    n = max(out["channels"] or 0, int(cfg.get("channels") or 0), max(by) if by else 0)
    out["rows"] = [{"ch": c, "console": by.get(c, {}).get("console", ""), "name": by.get(c, {}).get("name", ""),
                    "port": first + c - 1 if first else None} for c in range(1, n + 1)]
    out["dlive"] = {"set": bool(d.get("host")), "hold": dlive.latch()}
    out["silent_db"] = cfg["silent_db"]
    return out


def audio_cb(indata, frames, tinfo, status):
    if status:
        st["overflows"] += 1
    mon["blocks"].append((time.time(), np.abs(indata).max(axis=0)))
    f0 = rec["frames"]
    rec["frames"] = f0 + frames
    rate = st["rate"]
    # the newest sample was captured just before now; the smallest offset seen is the truest
    x = time.time() - rec["frames"] / rate
    rec["off"] = x if rec["off"] is None or x < rec["off"] else rec["off"] + 0.00002
    rec["last_block"] = time.time()
    try:
        rec["q"].put_nowait((f0, indata.copy()))
    except queue.Full:
        st["overflows"] += 1


def open_stream():
    import sounddevice as sd
    name, channels, rate = find_device()
    st.update(rate=rate, channels=channels)
    rec.update(frames=0, off=None, last_block=time.time())
    # latency="high" and the device's own rate: nothing is asked of the driver that the
    # other program using it would feel
    rec["stream"] = sd.InputStream(device=name, channels=channels, samplerate=rate, dtype="float32",
                                   latency="high", callback=audio_cb)
    rec["stream"].start()
    return name


def close_stream():
    s, rec["stream"] = rec["stream"], None
    if s is not None:
        try:
            s.stop()
            s.close()
        except Exception as e:
            log("error", where="close", msg=str(e))


def writer():
    """Queue -> files, half a second at a time. Also watches for a stalled device and a full disk."""
    ses, q = rec["session"], rec["q"]
    buf, n, f_first, last_check = [], 0, None, time.time()
    while True:
        try:
            f0, block = q.get(timeout=0.25)
            bt = (rec["off"] or time.time()) + f0 / st["rate"]          # when this block was captured
            pa = rec["pause_at"]
            if (pa is not None and bt >= pa) or bt < rec["resume_at"]:
                block = None                                           # captured while paused: not kept
            else:
                if f_first is None:
                    f_first = f0
                buf.append(block)
                n += len(block)
        except queue.Empty:
            block = None
        rate = st["rate"]
        if rec["pause_at"] is not None and not rec["pause_done"] and block is None and not rec["stopping"]:
            if buf:                                                    # write what was captured before the pause
                data = np.concatenate(buf)
                try:
                    ses.write(data, rate, (rec["off"] or time.time()) + f_first / rate)
                except Exception as e:
                    st["error"] = "write failed: %s" % e
                    log("error", where="write", msg=str(e))
                    rec["stopping"] = True
                buf, n, f_first = [], 0, None
            ses.pause(rec["pause_at"])
            rec["pause_done"] = True
            st["peaks_db"] = []
        st["queue_s"] = round(q.qsize() * (len(buf[-1]) if buf else 0) / rate, 2) if rate else 0.0
        if buf and (n >= rate / 2 or rec["stopping"]):
            data = np.concatenate(buf)
            try:
                ses.write(data, rate, (rec["off"] or time.time()) + f_first / rate)
            except Exception as e:
                st["error"] = "write failed: %s" % e
                log("error", where="write", msg=str(e))
                rec["stopping"] = True
            pk = np.abs(data).max(axis=0)
            rec["live_peak"] = pk
            st["peaks_db"] = [round(float(x), 1) for x in db(pk)]
            buf, n, f_first = [], 0, None
        now = time.time()
        if rec["stopping"] and q.empty() and not buf:
            break
        if now - last_check > 5:
            last_check = now
            if free_gb() < cfg["min_free_gb"]:
                st["error"] = "stopped: less than %.0f GB free" % cfg["min_free_gb"]
                log("error", where="disk", free_gb=round(free_gb(), 1))
                rec["stopping"] = True
                close_stream()
        if not rec["stopping"] and now - rec["last_block"] > 3.0:
            # no audio for 3 s: the device stopped or changed its rate. Open it again as it is
            # now; a different rate just starts a new segment.
            log("error", where="stream", msg="no audio for 3 s, reopening")
            close_stream()
            try:
                open_stream()
                log("reopened", rate=st["rate"], channels=st["channels"])
            except Exception as e:
                st["error"] = "audio device lost: %s" % e
                log("error", where="reopen", msg=str(e))
                rec["last_block"] = now + 7          # try again in 10 s
    try:
        ses.meta["names"] = current_names()        # the names at the end of a service are the truest
    except Exception as e:
        log("error", where="names", msg=str(e))
    pid = (ses.meta.get("plan") or {}).get("id")
    if pid:                                        # who actually served: Planning Center as it is now
        try:
            pco_refresh()
            p = plan_by_id(pid)
            if p:
                with open(os.path.join(ses.dir, "catalog.json"), "w") as f:
                    json.dump(dict(preliminary_catalog(p), preliminary=False), f, indent=1)
        except Exception as e:
            log("error", where="catalog", msg=str(e))
    ses.close()
    log("closed", session=ses.meta["id"], seconds=round(ses.seconds(), 1),
        segments=len(ses.meta["segments"]), overflows=st["overflows"])
    with lock:
        rec.update(session=None, thread=None, stopping=False, pause_at=None, resume_at=0.0, pause_done=True)
        st.update(state="idle", peaks_db=[], paused=False, paused_since=None)


def clean_tags(tags):
    out = []
    for t in tags if isinstance(tags, list) else []:
        t = " ".join(str(t).split())[:40]
        if t and t.lower() not in [x.lower() for x in out]:
            out.append(t)
    return out[:20]


def start_recording(label="", tags=None, plan=None, split=True, auto=None):
    """label: the name; tags: free text (the date is always added); plan: a plan id from the
    plans cache (the recording is linked to it); split: sections by ProPresenter (False = one
    piece); auto: the schedule window that started it (None = by hand)."""
    p = None
    if plan:
        p = plan_by_id(plan)
        if not p:
            return False, "that plan is not in the plans cache"
    label = (label or "").strip() or (p.get("title") if p else "") or "Recording"
    tags = clean_tags(tags)
    day = time.strftime("%Y-%m-%d")
    if day not in tags:
        tags.append(day)
    with lock:
        if st["state"] != "idle":
            return False, "already %s" % st["state"]
        if pl["state"] != "stopped":
            return False, "playing back: stop playback first"
        os.makedirs(ROOT, exist_ok=True)
        if free_gb() < cfg["min_free_gb"]:
            return False, "less than %.0f GB free" % cfg["min_free_gb"]
        st.update(error=None, overflows=0)
        mon_close()                                 # the meters were listening: the recording takes over
        rec["q"] = queue.Queue(maxsize=3000)        # about two minutes of blocks
        try:
            name = open_stream()
        except Exception as e:
            st["error"] = str(e)
            log("error", where="open", msg=str(e))
            return False, str(e)
        sid = time.strftime("%Y-%m-%d_%H%M%S")
        ses = rec["session"] = Session(ROOT, sid, names=current_names(), segment_min=cfg["segment_min"],
                                       silent_db=cfg["silent_db"], label=label, device=name)
        ses.meta.update(tags=tags, plan=plan_summary(p) if p else None, split=bool(split),
                        auto={k: auto[k] for k in ("day", "start", "stop", "stop_after", "stop_on") if auto.get(k)} if auto is not None else None,
                        started_by="schedule" if auto is not None else "hand")
        ses._save()
        if p:
            try:
                with open(os.path.join(ses.dir, "catalog.json"), "w") as f:
                    json.dump(preliminary_catalog(p), f, indent=1)
            except OSError as e:
                log("error", where="catalog", msg=str(e))
        rec["stopping"] = False
        rec["auto_key"] = None             # the schedule sets this for the recordings it starts
        st.update(state="recording", session=sid, started=round(time.time(), 2), label=label)
        rec["thread"] = threading.Thread(target=writer, daemon=True)
        rec["thread"].start()
        log("start", session=sid, rate=st["rate"], channels=st["channels"], label=label, plan=(p or {}).get("id"),
            split=bool(split), auto=auto is not None)
        return True, sid


def pause_recording(on):
    """Pause: the recording stays open but nothing is written until it is resumed. The files
    simply continue after the pause; the dead time is not in them."""
    with lock:
        if st["state"] != "recording":
            return False, "not recording"
        ses, now = rec["session"], time.time()
        if on:
            if st["paused"]:
                return False, "already paused"
            rec.update(pause_at=now, pause_done=False)
            st.update(paused=True, paused_since=round(now, 2))
            log("paused", session=st["session"])
        else:
            if not st["paused"]:
                return False, "not paused"
            for _ in range(40):                      # the writer closes the open files first
                if rec["pause_done"]:
                    break
                time.sleep(0.05)
            if not rec["pause_done"]:
                return False, "still pausing: try again in a moment"
            ses.resume(now)
            rec.update(pause_at=None, resume_at=now, remark=True)
            st.update(paused=False, paused_since=None)
            log("resumed", session=st["session"])
    return True, st["session"]


def stop_recording(by_hand=False):
    with lock:
        if st["state"] != "recording":
            return False, "not recording"
        if by_hand and rec.get("auto_key"):
            auto_mem({"stopped": rec["auto_key"]})      # stays stopped for the rest of this window
        rec["auto_key"] = None
        st["state"] = "closing"
        close_stream()
        rec["stopping"] = True
        th = rec["thread"]
    if th:
        th.join(timeout=120)
    return True, st["session"]


upd = {"state": "idle", "checked": None, "latest": None, "error": None, "progress": 0.0, "quit": False}


def update_view():
    """GET /api/update: this version, the newest release, and whether it can be installed here."""
    ok, why = update.can_install()
    l = upd["latest"]
    if ok and l and not l.get("asset"):
        ok, why = False, "That release has no Mac download yet."
    return {"version": __version__, "auto": bool(cfg.get("update_check", True)), "state": upd["state"],
            "checked": upd["checked"], "latest": l, "available": bool(l and l["newer"]), "can_install": ok,
            "why_not": why, "error": upd["error"], "progress": upd["progress"], "page": update.PAGE}


def update_check():
    if upd["state"] != "idle":
        return
    upd.update(state="checking", error=None)
    try:
        upd["latest"] = update.check(__version__)
        upd["checked"] = round(time.time())
    except Exception as e:
        upd["error"] = "Could not ask GitHub for the newest version: %s" % e
    finally:
        upd["state"] = "idle"


def _update_busy():
    if st["state"] != "idle":
        return "VSC is recording. Update when the recording is finished."
    if pl["state"] != "stopped":
        return "Stop playback first."
    return None


def update_install():
    """Download the newest release, swap the app and open it again. (started, message)"""
    with lock:
        l = upd["latest"]
        if upd["state"] != "idle":
            return False, "an update is already under way"
        if not l or not l["newer"]:
            return False, "there is no newer version"
        ok, why = update.can_install()
        if not ok or not l.get("asset"):
            return False, why or "that release has no Mac download yet"
        busy = _update_busy()
        if busy:
            return False, busy
        upd.update(state="downloading", error=None, progress=0.0)

    def work():
        d = os.path.join(HOME, "update")
        try:
            os.makedirs(d, exist_ok=True)
            z = os.path.join(d, l["asset"]["name"])
            update.download(l["asset"], z, lambda n, total: upd.update(progress=round(n / total, 3) if total else 0.0))
            upd["state"] = "installing"
            new = update.unpack(z, os.path.join(d, "new"), l["version"])
            bundle = update.app_bundle()
            with lock:
                busy = _update_busy()            # a scheduled recording may have started meanwhile
                if busy:
                    raise RuntimeError(busy)
                update.swap(new, bundle, os.path.join(d, "VSC-previous.app"))
            os.remove(z)
            log("updated", frm=__version__, to=l["version"])
            update.reopen_later(bundle, os.getpid(), {k: os.environ[k] for k in ("VSC_HOME", "VSC_NO_OPEN") if os.environ.get(k)})
            upd.update(state="restarting", quit=True)
        except Exception as e:
            log("error", where="update", msg=str(e))
            upd.update(state="idle", error="The update was not installed: %s" % e)

    threading.Thread(target=work, daemon=True).start()
    return True, "downloading"


def update_thread():
    """Once shortly after starting and then once a day, when that is switched on."""
    stop.wait(20)
    while not stop.is_set():
        if cfg.get("update_check", True):
            update_check()
        stop.wait(86400)


def state():
    ses = rec["session"]
    out = dict(st)
    out.update(version=__version__, update=upd["latest"]["version"] if upd["latest"] and upd["latest"]["newer"] else None, t=round(time.time(), 2), seconds=round(ses.seconds(), 1) if ses else 0.0,
               free_gb=round(free_gb(), 1) if os.path.isdir(ROOT) else None,
               segments=len(ses.meta["segments"]) if ses else 0, play=dict(pl),
               auto=dict(auto, windows=(cfg.get("auto") or {}).get("windows") or []),
               propresenter={"set": bool(cfg.get("propresenter")), "ok": ppn["ok"], "name": ppn["name"] if ppn["ok"] else None},
               offload={k: v for k, v in off.items() if not k.startswith("_")},
               archive={"set": bool(cfg.get("archive_path")), "ok": arch["ok"] if arch["path"] == cfg.get("archive_path") else None,
                        "answering": not (arch["path"] == cfg.get("archive_path") and arch["why"] == "hang")})
    pc = cache_get("plans.json") or {}
    out["setup"] = {"device": cfg.get("device") or None, "channels": cfg.get("channels") or None,
                    "mapped": len(current_names()), "archive": cfg.get("archive_path"),
                    "allow_delete": bool(cfg.get("allow_delete")),
                    "pco": {"set": pco_ready(), "plans": len(pc.get("plans") or []), "read": pc.get("received"),
                            "error": pc.get("error")}}
    if ses:
        m = ses.meta
        split = m.get("split", True)
        secs = []
        if split:
            secs = [{"t": j["t"], "title": j["title"], "kind": section_kind(j["title"], j["kind"] == "song")}
                    for j in jumps(slides_get(m["id"])) if j["kind"] != "line"]
        c = catalog_get(m["id"]) or {}
        out["recording"] = {
            "label": m.get("label") or "", "tags": m.get("tags") or [], "plan": m.get("plan"), "split": split,
            "started_by": m.get("started_by") or "hand", "stop_rule": m.get("auto"),
            "sections": secs, "now": ppn["name"] if ppn["ok"] else None,
            "live_channels": sum(1 for x in st["peaks_db"] if x > cfg["silent_db"]),
            "notes": notes_get(m["id"]), "pauses": len(m.get("pauses") or []),
            "people": [{"name": p.get("name"), "position": p.get("position")} for p in c.get("people") or []],
            "names": {k: name_of(v) for k, v in (m.get("names") or {}).items()}}
    return out


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        try:
            self.end_headers()
            self.wfile.write(b)
        except (BrokenPipeError, ConnectionResetError):
            pass                           # the browser went away mid-answer

    def _allowed(self):
        try:
            ip = ipaddress.ip_address(self.client_address[0])
            if any(ip in ipaddress.ip_network(n) for n in cfg["allow"]):
                return True
        except ValueError:
            pass
        self._send(403, {"detail": "VSC answers only on private networks (Settings: allow)"})
        return False

    def do_GET(self):
        if not self._allowed():
            return
        p = self.path.split("?")[0]
        if p == "/companion/vsc.companionconfig":
            b = json.dumps(companion_page(self.connection.getsockname()[0]), indent=1).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Disposition", 'attachment; filename="vsc.companionconfig"')
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if p == "/api/meters":
            return self._send(200, meters())
        if p == "/api/calendar":
            return self._send(200, calendar_view())
        if p in ("/", "/index.html", "/settings", "/meters", "/calendar"):
            pages = {"/settings": "settings.html", "/meters": "meters.html", "/calendar": "calendar.html"}
            with open(os.path.join(UI, pages.get(p, "index.html")), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if p == "/v3.css":
            with open(os.path.join(UI, "v3.css"), "rb") as f:
                return self._send(200, f.read(), "text/css; charset=utf-8")
        if p == "/api/settings":
            return self._send(200, settings_view())
        if p == "/api/pco/service_types":
            c = pco_client()
            if not c:
                return self._send(409, {"detail": "no Planning Center token yet"})
            try:
                return self._send(200, {"service_types": c.service_types()})
            except Exception as e:
                return self._send(502, {"detail": str(e)})
        if p == "/api/devices":
            try:
                return self._send(200, {"devices": list_devices()})
            except Exception as e:
                return self._send(500, {"detail": str(e)})
        if p == "/api/state":
            return self._send(200, state())
        if p.startswith("/api/catalog/"):
            sid = p.rsplit("/", 1)[1]
            v = catalog_view(sid)
            if v is None:
                return self._send(404, {"detail": "no such session"})
            return self._send(200, v)
        if p.startswith("/api/levels/"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            try:
                return self._send(200, levels_view(p.rsplit("/", 1)[1], q["ch"][0], q.get("a", ["0"])[0],
                                                   q["b"][0], q.get("n", ["400"])[0]))
            except (KeyError, ValueError, IndexError, FileNotFoundError, OSError) as e:
                return self._send(400, {"detail": "no levels: %s" % e})
        if p.startswith("/api/wave/"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            try:
                return self._send(200, wave_view(p.rsplit("/", 1)[1], q["ch"][0], q.get("a", ["0"])[0],
                                                 q["b"][0], q.get("n", ["1500"])[0]))
            except (KeyError, ValueError, IndexError, FileNotFoundError, OSError) as e:
                return self._send(400, {"detail": "no waveform: %s" % e})
        if p == "/api/update":
            return self._send(200, update_view())
        if p == "/api/plans":
            c = cache_get("plans.json") or {"plans": [], "received": None}
            return self._send(200, dict(c, age_s=round(time.time() - c["received"]) if c.get("received") else None))
        if p == "/api/sessions":
            try:
                return self._send(200, {"sessions": sessions_list()})
            except Exception as e:
                return self._send(500, {"detail": str(e)})
        self._send(404, {"detail": "not found"})

    def do_POST(self):
        if not self._allowed():
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except Exception:
            return self._send(400, {"detail": "bad JSON"})
        if self.path == "/api/record":
            a = body.get("action")
            if a == "start":
                ok, msg = start_recording(str(body.get("name") or "")[:80], tags=body.get("tags"),
                                          plan=body.get("plan") or None, split=body.get("split", True) is not False)
            elif a == "stop":
                ok, msg = stop_recording(by_hand=True)
            elif a in ("pause", "resume"):
                ok, msg = pause_recording(a == "pause")
            else:
                return self._send(400, {"detail": "action must be start, stop, pause or resume"})
            return self._send(200 if ok else 409, {"ok": ok, "detail": msg, **state()})
        if self.path == "/api/note":
            ok, msg = add_note(body.get("text"))
            return self._send(200 if ok else 409, {"ok": ok, "note": msg} if ok else {"ok": ok, "detail": msg})
        if self.path == "/api/update":
            a = body.get("action")
            if a == "check":
                update_check()
            elif a == "auto":
                save_cfg({"update_check": bool(body.get("on"))})
                cfg["update_check"] = bool(body.get("on"))
            elif a == "install":
                ok, msg = update_install()
                if not ok:
                    return self._send(409, {"detail": msg})
            else:
                return self._send(400, {"detail": "unknown action"})
            return self._send(200, update_view())
        if self.path == "/api/delete":
            ok, msg = delete_session(body.get("session"))
            return self._send(200 if ok else 409, {"ok": ok, "detail": msg})
        if self.path == "/api/loops":
            try:
                return self._send(200, loops_edit(str(body.get("session") or ""), body))
            except (ValueError, TypeError, OSError) as e:
                return self._send(400, {"detail": str(e)})
        if self.path == "/api/sections":
            try:
                return self._send(200, sections_edit(str(body.get("session") or ""), body))
            except (ValueError, TypeError, OSError) as e:
                return self._send(400, {"detail": str(e)})
        if self.path == "/api/keep":
            try:
                keep_set(str(body.get("session") or ""), bool(body.get("kept")))
            except Exception as e:
                return self._send(400, {"detail": str(e)})
            return self._send(200, {"ok": True})
        if self.path == "/api/calendar":
            try:
                return self._send(200, calendar_update(body))
            except (ValueError, KeyError, TypeError) as e:
                return self._send(400, {"detail": str(e)})
        if self.path == "/api/auto":
            a = dict(cfg.get("auto") or {})
            if "enabled" in body:
                a["enabled"] = bool(body["enabled"])
            if isinstance(body.get("windows"), list):
                w = [{"day": str(x.get("day"))[:3].lower(), "start": str(x.get("start")), "stop": str(x.get("stop")),
                      **{k: str(x[k]) for k in ("stop_after", "stop_on") if x.get(k)}} for x in body["windows"]]
                try:
                    bad = any(x["day"] not in DAYS or _hm(x["start"]) >= _hm(x["stop"]) or
                              (x.get("stop_after") and not _hm(x["stop_after"])[0] >= 0) for x in w)
                except ValueError:
                    bad = True
                if bad:
                    return self._send(400, {"detail": "each window needs a day, and a start before its stop"})
                a["windows"] = w
            cfg["auto"] = a
            save_cfg({"auto": a})
            log("auto_set", **a)
            return self._send(200, {"ok": True, **state()})
        if self.path == "/api/settings":
            ok, msg = settings_update(body)
            return self._send(200 if ok else 400, {"ok": ok, "detail": msg, **settings_view()})
        if self.path == "/api/pick_folder":
            if not same_computer(self.client_address[0], self.connection.getsockname()[0]):
                return self._send(409, {"detail": "The folder chooser opens on the Mac that runs VSC. Open this page on that Mac, or type the folder's path."})
            try:
                p = pick_folder()
            except Exception as e:
                return self._send(409, {"detail": str(e)})
            return self._send(200, {"path": p})
        if self.path == "/api/dlive/read":
            return self._send(*dlive_read(apply=bool(body.get("apply"))))
        if self.path == "/api/dlive/clear":
            dlive.clear_latch()
            log("dlive_hold_cleared")
            return self._send(200, {"ok": True, **settings_view()})
        if self.path == "/api/test":
            ok, msg = run_test(str(body.get("what") or ""), body)
            return self._send(200, {"ok": ok, "detail": msg})
        if self.path == "/api/pco/token":
            if body.get("clear"):
                keychain.delete(PCO_SERVICE, "app_id")
                keychain.delete(PCO_SERVICE, "secret")
                cache_put("plans.json", {"received": None, "plans": []})
                log("pco_token", set=False)
                return self._send(200, {"ok": True, **settings_view()})
            app_id, secret = str(body.get("app_id") or "").strip(), str(body.get("secret") or "").strip()
            if not app_id or not secret:
                return self._send(400, {"detail": "both the Application ID and the secret are needed"})
            ok, msg = pco.check(app_id, secret)
            if not ok:
                return self._send(400, {"detail": msg})
            keychain.put(PCO_SERVICE, "app_id", app_id)
            keychain.put(PCO_SERVICE, "secret", secret)
            log("pco_token", set=True)
            pco_wake.set()
            return self._send(200, {"ok": True, "detail": msg, **settings_view()})
        if self.path == "/api/catalog":
            try:
                catalog_put(str(body.get("session") or ""), body["catalog"])
            except Exception as e:
                return self._send(400, {"detail": str(e)})
            return self._send(200, {"ok": True})
        if self.path == "/api/play":
            a = body.get("action")
            try:
                live = pl["state"] in ("playing", "paused")
                if a == "start":
                    ok, msg = play_start(str(body.get("session") or ""), float(body.get("position") or 0), body.get("loop"),
                                         body.get("regions"), body.get("cycle", True) is not False)
                elif a == "stop":
                    ok, msg = play_stop()
                elif a in ("pause", "resume"):
                    ok, msg = play_pause(a == "pause")
                elif a == "seek" and live:
                    pb["seek"] = max(0.0, min(float(body.get("position") or 0), pl["duration"]))
                    ok, msg = True, "seek"
                elif a == "loop" and live:
                    lp = body.get("loop")
                    set_regions([lp] if lp and float(lp[1]) - float(lp[0]) >= 0.5 else None)
                    ok, msg = True, "loop"
                elif a == "regions" and live:
                    set_regions(body.get("regions") or None, body.get("cycle", True) is not False)
                    ok, msg = True, "regions"
                else:
                    return self._send(400, {"detail": "nothing is playing" if a in ("seek", "loop", "regions") else "unknown action"})
            except (TypeError, ValueError, IndexError):
                return self._send(400, {"detail": "bad position or loop"})
            return self._send(200 if ok else 409, {"ok": ok, "detail": msg, **state()})
        self._send(404, {"detail": "not found"})


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        # The stock version looks up this Mac's network name between bind and listen. Inside the
        # Mac app that lookup can hang, which leaves the page unreachable; nothing needs the name.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def main():
    os.makedirs(ROOT, exist_ok=True)
    load_cfg()
    if threading.current_thread() is threading.main_thread():   # the Mac app runs this in a thread
        signal.signal(signal.SIGTERM, lambda *a: stop.set())
        signal.signal(signal.SIGINT, lambda *a: stop.set())
    log("run_start", pid=os.getpid(), device=cfg["device"])
    try:
        srv = Server((cfg["bind"], int(cfg["port"])), H)
    except OSError as e:
        raise OSError("%s. Port %s may be in use by another program: set \"port\" in %s to another number." % (e, cfg["port"], CONF))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    threading.Thread(target=archive_watch, daemon=True).start()
    threading.Thread(target=offload_thread, daemon=True).start()
    threading.Thread(target=pp_thread, daemon=True).start()
    threading.Thread(target=pco_thread, daemon=True).start()
    threading.Thread(target=update_thread, daemon=True).start()
    control_apply()
    n = 0
    while not stop.is_set():
        time.sleep(0.25)
        n += 1
        if n % 4 == 0:
            mon_tick()
        if n % 20 == 0:                  # every 5 s
            try:
                auto_tick()
            except Exception as e:
                log("error", where="auto", msg=str(e))
    if st["state"] == "recording":
        stop_recording()                 # a restart or log-out closes the files properly
    if pl["state"] in ("playing", "paused"):
        play_stop()
    mon_close()
    srv.shutdown()
    log("run_stop")


if __name__ == "__main__":
    main()
