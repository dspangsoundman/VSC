"""Planning Center Services, read only, with the church's own Personal Access Token.

A Personal Access Token (api.planningcenteronline.com › Personal Access Tokens) is an
Application ID and a secret, sent as HTTP basic auth. VSC only ever GETs.

Plans come back in the shape the rest of VSC uses:
    {"id", "title", "dates", "day": "YYYY-MM-DD" (this Mac's local date of the plan's first time),
     "service_type", "service_type_id", "people": [{"name", "position", "status"}],
     "items": [{"title", "song", "kind", "length"}],
     "times": [{"id", "name", "type": service|rehearsal|other, "day", "start": "HH:MM", "stop": "HH:MM" or None}]}
"""
import base64
import datetime
import json
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.planningcenteronline.com/services/v2"
STATUS = {"C": "confirmed", "U": "unconfirmed", "D": "declined"}


class Client:
    def __init__(self, app_id, secret, timeout=15):
        tok = base64.b64encode(("%s:%s" % (app_id, secret)).encode()).decode()
        self.headers = {"Authorization": "Basic " + tok, "User-Agent": "VSC recorder", "Accept": "application/json"}
        self.timeout = timeout

    def get(self, path, **params):
        url = path if path.startswith("http") else API + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise RuntimeError("Planning Center refused the token (check the Application ID and secret)")
            if e.code == 403:
                raise RuntimeError("the token has no access to Planning Center Services")
            if e.code == 429:
                raise RuntimeError("Planning Center asked us to slow down; trying again later")
            raise RuntimeError("Planning Center answered %d" % e.code)

    def get_all(self, path, limit=500, **params):
        out, d = [], self.get(path, per_page=100, **params)
        while True:
            out += d.get("data") or []
            nxt = (d.get("links") or {}).get("next")
            if not nxt or len(out) >= limit:
                return out[:limit]
            d = self.get(nxt)

    def service_types(self):
        return [{"id": x["id"], "name": (x.get("attributes") or {}).get("name") or ""}
                for x in self.get_all("/service_types")]

    def plans_around(self, type_ids, back_days=7, ahead_days=14, today=None):
        today = today or datetime.date.today()
        start, end = today - datetime.timedelta(days=back_days), today + datetime.timedelta(days=ahead_days)
        names = {t["id"]: t["name"] for t in self.service_types()}
        plans = []
        for tid in type_ids:
            rows = self.get_all("/service_types/%s/plans" % tid, limit=60, filter="after", after=start.isoformat(),
                                order="sort_date")
            for x in rows:
                a = x.get("attributes") or {}
                day = local_day(a.get("sort_date"))
                if not day or not start.isoformat() <= day <= end.isoformat():
                    continue
                plans.append(self.plan(tid, x["id"], a, day, names.get(tid, "")))
        return sorted(plans, key=lambda p: (p["day"], p["service_type"]))

    def plan(self, tid, pid, attrs, day, type_name):
        base = "/service_types/%s/plans/%s" % (tid, pid)
        items = [i.get("attributes") or {} for i in self.get_all(base + "/items")]
        team = [m.get("attributes") or {} for m in self.get_all(base + "/team_members")]
        times = []
        for t in self.get_all(base + "/plan_times"):
            ta = t.get("attributes") or {}
            a, b = local_time(ta.get("starts_at")), local_time(ta.get("ends_at"))
            if a:
                times.append({"id": str(t.get("id")), "name": ta.get("name") or "", "type": ta.get("time_type") or "service",
                              "day": a[0], "start": a[1], "stop": b[1] if b and b[0] == a[0] else None})
        return {"id": str(pid), "title": attrs.get("title") or attrs.get("series_title") or type_name,
                "dates": attrs.get("dates") or "", "day": day, "service_type": type_name, "service_type_id": str(tid),
                "times": sorted(times, key=lambda x: (x["day"], x["start"])),
                "items": [{"title": i.get("title") or "", "song": i.get("item_type") == "song",
                           "kind": i.get("item_type") or "item", "length": i.get("length")}
                          for i in items if i.get("item_type") != "header"],
                "people": [{"name": m.get("name") or "", "position": m.get("team_position_name") or "",
                            "status": STATUS.get(m.get("status"), m.get("status") or "")} for m in team]}


def local_day(iso):
    """The local calendar date of a Planning Center time ('2026-12-06T14:00:00Z')."""
    if not iso:
        return None
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t.astimezone() if t.tzinfo else t).date().isoformat()


def local_time(iso):
    """(local date, 'HH:MM') of a Planning Center time, or None."""
    if not iso:
        return None
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    t = t.astimezone() if t.tzinfo else t
    return t.date().isoformat(), t.strftime("%H:%M")


def check(app_id, secret):
    """(ok, message) for a token, before it is saved."""
    try:
        n = len(Client(app_id, secret).service_types())
    except Exception as e:
        return False, str(e)
    return True, "connected: %d service types" % n
