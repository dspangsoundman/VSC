"""VSC with made-up data, for screenshots and for looking at the pages without audio gear.

    VSC_HOME=/tmp/vsc-demo python tools/demo_server.py

It serves http://127.0.0.1:8799 with a pretend 64-channel device, moving meters, a channel map
and a few Planning Center style plans. Nothing is recorded and nothing on the network is asked.
The sessions and recording screens have their own demo: open /?demo=1 or /?demo=auto.
"""
import datetime
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
home = os.environ.setdefault("VSC_HOME", "/tmp/vsc-demo")
os.makedirs(os.path.join(home, "sessions"), exist_ok=True)

NAMES = ["Kick In", "Kick Out", "Snare Top", "Snare Btm", "Hat", "Tom 1", "Tom 2", "Floor", "OH L", "OH R", "Bass DI",
         "Electric 1", "Electric 2", "Acoustic", "Keys L", "Keys R", "Tracks L", "Tracks R", "Click", "Vocal 1",
         "Vocal 2", "Vocal 3", "Leader", "Pastor", "Host", "Room L", "Room R", "Video L", "Video R"]
today = datetime.date.today()


def day(n):
    return (today + datetime.timedelta(days=n)).isoformat()


sunday = (6 - today.weekday()) % 7 or 7
plans = []
for w, title in enumerate(["Hebrews · week 9", "Hebrews · week 10", "Hebrews · week 11", "Christmas Sunday"]):
    s = sunday + 7 * w
    plans.append({"id": str(w + 1), "title": title, "day": day(s), "dates": "", "service_type": "Sunday", "service_type_id": "1",
                  "items": [], "people": [], "times": [
                      {"id": "r%d" % w, "name": "", "type": "rehearsal", "day": day(s - 3), "start": "19:00", "stop": "21:00"},
                      {"id": "a%d" % w, "name": "First service", "type": "service", "day": day(s), "start": "09:00", "stop": "10:15"},
                      {"id": "b%d" % w, "name": "Second service", "type": "service", "day": day(s), "start": "10:45", "stop": "12:00"}]})
with open(os.path.join(home, "sessions", "plans.json"), "w") as f:
    json.dump({"received": time.time(), "plans": plans, "error": None}, f)
with open(os.path.join(home, "config.json"), "w") as f:
    json.dump({"device": "Waves SoundGrid", "channels": 32, "bind": "127.0.0.1", "port": 8799,
               "channel_map": [{"ch": i, "console": str(23 + i), "name": n} for i, n in enumerate(NAMES, 1)],
               "dlive": {"host": "", "first_port": 0}, "propresenter": "192.168.1.50:50001", "song_path_contains": "/Songs/",
               "archive_path": "/Volumes/Recordings/VSC", "archive_cap_gb": 4000,
               "pco": {"service_types": [{"id": "1", "name": "Sunday"}]},
               "auto": {"enabled": True, "label": "Service", "windows": [{"day": "sun", "start": "08:30", "stop": "12:15"}]},
               "calendar": {"items": [{"id": "h1", "day": day(2), "start": "18:30", "stop": "20:00", "label": "Youth band",
                                       "tags": [], "plan": None, "split": False, "on": True}],
                            "pco": {"1:a0": {"on": True}, "1:b0": {"on": True}, "2:a1": {"on": True}, "2:b1": {"on": True}},
                            "pco_default": False, "lead_min": 10, "tail_min": 10}}, f)

from vsc import service as R  # noqa: E402

R.list_devices = lambda: [{"name": "Waves SoundGrid", "inputs": 64, "outputs": 64, "rate": 48000.0},
                          {"name": "MacBook Pro Microphone", "inputs": 1, "outputs": 0, "rate": 48000.0}]
R.pco_ready = lambda: True
R.pco_refresh = lambda: None
R.archive_ready = lambda *a, **k: (False, "demo")
real = R.meters


def meters():
    out = real()
    t = time.time()
    lv = []
    for i in range(32):
        if i >= len(NAMES):
            lv.append(-120.0)
            continue
        base = [-14, -16, -12, -20, -24, -18, -19, -17, -22, -22, -15, -18, -19, -21, -20, -20, -16, -16, -10, -13,
                -17, -19, -11, -60, -60, -30, -30, -90, -90][i]
        lv.append(round(base + 7 * math.sin(t * (2.1 + i * 0.37) + i) + 3 * math.sin(t * 9 + i * 2), 1))
    out.update(on=True, error=None, rate=48000, channels=32, peaks_db=lv)
    return out


R.meters = meters
R.free_gb = lambda: 412.0
if __name__ == "__main__":
    R.main()
