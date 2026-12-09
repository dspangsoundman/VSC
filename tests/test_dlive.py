"""The dLive reader against a pretend MixRack. Nothing here touches a network beyond 127.0.0.1."""
import os
import socket
import threading
import time

import pytest

from vsc import dlive as D

IDENT = b"TLDDMC64Stagebox V2.12 - Rev. 94091\0"


def table(pairs):
    t = bytearray(b"\x14\x00\x00" * 256)
    for port, inp in pairs:
        t[3 * (inp - 1):3 * inp] = b"\x26" + (port - 1).to_bytes(2, "big")
        o = 3 * (128 + port - 1)
        t[o:o + 3] = b"\x28" + (inp - 1).to_bytes(2, "big")
    return bytes(t)


def dump(params):
    u = lambda n: n.to_bytes(4, "big")
    vals = b"".join(params[k] for k in sorted(params))
    ents = b"".join(u(k) + u(1) for k in sorted(params))
    runs = b"".join(u(len(params[k])) + u(1) for k in sorted(params))
    return u(len(vals) + 4) + vals + u(len(params)) + ents + u(len(params)) + runs


class Rack:
    """Answers like a MixRack. mode: ok | silent | junk | old."""

    def __init__(self, mode="ok", tbl=None, stereo=(53,), flags=None):
        self.mode, self.tbl, self.got = mode, tbl or table([(75, 1), (76, 2), (121, 53), (122, 54)]), bytearray()
        self.flags = flags or bytes(1 if 2 * i + 1 in stereo else 0 for i in range(64)) + b"\x01"
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        c, _ = self.srv.accept()
        c.settimeout(3)
        buf = b""
        try:
            while True:
                d = c.recv(65536)
                if not d:
                    return
                self.got += d
                buf += d
                frames, buf = D.parse(buf)
                for kind, obj, frm, param, data in frames:
                    if self.mode == "silent":
                        continue
                    if self.mode == "junk":
                        c.sendall(b"\x00\x01\x02")
                        continue
                    if kind == "E" and data[:2] == b"\x01\x03":
                        c.sendall(D.e_frame(b"\x02\x03\xc8\x82") + D.e_frame(b"\x05\x03"))
                    elif kind in ("F0", "F1") and obj == 0 and param == 4:
                        oid = {b"DR Box Identification\0": 7, b"Channel Mapper\0": 0x55,
                               b"Input Channel Name Colour Manager\0": 0x1a}[data]
                        c.sendall(D.f1(6, frm, 0, 2, oid.to_bytes(4, "big")))
                    elif obj == 7 and param == 0x100:
                        c.sendall(D.f1(6, frm, 7, 2, IDENT.replace(b"V2.12", b"V1.97") if self.mode == "old" else IDENT))
                    elif obj == 7 and param == 6:
                        # answered to the handle in the request, under the number the client asked for it as
                        h, as_param = int.from_bytes(data[4:6], "big"), int.from_bytes(data[6:10], "big")
                        c.sendall(D.f1(6, h, 7, 8) + D.f1(6, h, 7, as_param, self.flags))
                    elif obj == 0x55 and param == 0x17:
                        c.sendall(D.f1(6, 0x53, 0x55, 0x1b, dump({0x1004: b"\0" * 128, 0x1005: self.tbl})))
                    elif obj == 0x1a and param == 0x17:
                        names = {0x1000 + i: b"\0" * 9 for i in range(128)}
                        names[0x1000] = b"KI\x00\x0010\x00\x00\x00"          # a stale tail after the NUL, as the desk sends
                        names[0x1001] = b"Kick Out\x00"
                        names[0x1000 + 52] = b"Tracks\x00\x00\x00"
                        names[0x1000 + 53] = b"Old Name\x00"                 # the second input of a stereo pair keeps one
                        names.update({0x1080 + i: b"\x04" for i in range(128)})
                        c.sendall(D.f1(6, 0x18, 0x1a, 0x18, b"\x00\x00\x01\x00") + D.f1(6, 0x18, 0x1a, 0x1b, dump(names)))
        except OSError:
            pass
        finally:
            c.close()


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("VSC_HOME", str(tmp_path))
    D._last["t"] = 0.0
    return tmp_path


def test_frames_match_the_consoles_own_app():
    # byte for byte what the console maker's editor sent a dLive on V2.12 (its reply addresses, its UDP port)
    assert (D.e_frame(b"\x01\x03\xc8\x2a") + D.e_frame(b"\x04\x03")).hex() == "e000040103c82ae7e000020403e7"
    assert D.f0(1, 0, 0xa5d5, 4, b"DR Box Identification\0").hex() == \
        "f00001" "0000" "a5d5" "0004" "0016" "445220426f78204964656e74696669636174696f6e00" "f7"
    assert D.f1(1, 7, 0xa5d5, 0x100).hex() == "f10001" "00000007" "0000a5d5" "00000100" "00000000" "f8"
    assert D.f1(1, 0, 3, 4, b"Channel Mapper\0").hex() == \
        "f10001" "00000000" "00000003" "00000004" "0000000f" "4368616e6e656c204d617070657200" "f8"
    # which inputs are stereo: its 36 bytes
    assert D.f1(1, 7, 3, 6, D.read_request(0xa5d5, D.P_STEREO_AS, D.P_STEREO)).hex() == \
        "f10001" "00000007" "00000003" "00000006" "00000010" "00000000a5d5000010010000100300ff" "f8"
    # "send me your state", as the console maker's editor asked the Channel Mapper (its 125 bytes, then 7 short ones)
    frm, param, data = D.dump_request()[0]
    assert D.f1(1, 0x55, frm, param, data).hex() == (
        "f1000100000055ffffffff0000001700000069"
        "000000000053010000100000001000000000a700ff000010e7000010e70000000e00ff000010f7000010f70000004000ff"
        "00001167000011670000000100ff00001169000011690000000f00ff00001179000011790000001800ff"
        "00001197000011970000000900ff" "f8")
    # and the names: 21 bytes of request, one short message
    assert [(f, p, d.hex()) for f, p, d in D.dump_request(D.H_NAMES, D.NAME_RANGES)] == [
        (0xFFFFFFFF, 0x17, "0000000000180100001000000010000000010000ff"), (0x18, 0x18, "00000100")]
    assert [(f, p, d.hex()) for f, p, d in D.dump_request()[1:]] == [
        (0x53, 0x18, "000000" + x) for x in ("a7", "0e", "40", "01", "0f", "18", "09")]


def test_reads_the_patch_and_sends_only_the_plan(home):
    r = Rack()
    out = D.read_vsc_patch("127.0.0.1", port=r.port)
    assert out["map"] == [{"port": 75, "input": 1, "name": "KI"}, {"port": 76, "input": 2, "name": "Kick Out"},
                          {"port": 121, "input": 53, "name": "Tracks L"}, {"port": 122, "input": 54, "name": "Tracks R"}]
    assert "V2.12" in out["ident"] and out["notes"] == []
    time.sleep(0.3)
    sent, _ = D.parse(bytes(r.got))
    want = [f for _, b in D.plan() for f in D.parse(b)[0]]
    assert [(f[0], f[1], f[2], f[3]) for f in sent] == [(f[0], f[1], f[2], f[3]) for f in want]
    assert [f[4] for f in sent[2:]] == [f[4] for f in want[2:]]       # all but the hello's UDP port
    assert D.latch() is None and os.path.isfile(out["log"])


def test_stereo_flags_not_understood_keeps_the_names_and_says_so(home):
    r = Rack(flags=b"\x00" * 12)
    out = D.read_vsc_patch("127.0.0.1", port=r.port)
    assert [x["name"] for x in out["map"]] == ["KI", "Kick Out", "Tracks", "Old Name"]
    assert "stereo" in out["notes"][0] and D.latch() is None


def test_silence_stops_and_latches(home):
    r = Rack("silent")
    with pytest.raises(D.Failed) as e:
        D.read_vsc_patch("127.0.0.1", port=r.port, timeout=0.5)
    assert e.value.sent and D.latch()
    assert len(D.parse(bytes(r.got))[0]) == 2                         # the hello and nothing after it
    D._last["t"] = 0.0
    with pytest.raises(D.Failed, match="last attempt failed"):
        D.read_vsc_patch("127.0.0.1", port=r.port)
    D.clear_latch()
    assert D.latch() is None


def test_nonsense_from_the_rack_stops_and_latches(home):
    r = Rack("junk")
    with pytest.raises(D.Failed, match="does not understand"):
        D.read_vsc_patch("127.0.0.1", port=r.port, timeout=0.5)
    assert D.latch() and len(D.parse(bytes(r.got))[0]) == 2


def test_other_firmware_is_not_read(home):
    r = Rack("old")
    with pytest.raises(D.Failed, match="only checked on firmware"):
        D.read_vsc_patch("127.0.0.1", port=r.port)
    time.sleep(0.3)
    names = [f[4] for f in D.parse(bytes(r.got))[0]]
    assert b"Channel Mapper\0" not in names and names[-1] == b"BYE"
    assert D.latch() is None                                          # a clean stop, not a failure


def test_unreachable_sends_nothing_and_does_not_latch(home):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    with pytest.raises(D.Failed, match="Nothing was sent"):
        D.read_vsc_patch("127.0.0.1", port=port, timeout=0.5)
    assert D.latch() is None


def test_attempts_are_spaced(home):
    r = Rack()
    D.read_vsc_patch("127.0.0.1", port=r.port)
    with pytest.raises(D.Failed, match="wait"):
        D.read_vsc_patch("127.0.0.1", port=r.port)


def test_decode_stereo():
    flags = bytes([0, 0, 1] + [0] * 60 + [1, 1])
    assert D.decode_stereo(flags) == {5, 127}
    assert D.decode_stereo(flags[:64]) is None and D.decode_stereo(b"\x02" * 65) is None
    names = {5: "Keys", 6: "Stale", 7: "Vox", 127: ""}
    assert [D.label(n, names, {5, 127}) for n in (5, 6, 7, 127, 128)] == ["Keys L", "Keys R", "Vox", "", ""]


def test_decode():
    rows, notes = D.decode_vsc(table([(1, 5), (2, 6)]))
    assert rows == [{"port": 1, "input": 5}, {"port": 2, "input": 6}] and not notes
    bad = bytearray(table([(1, 5)]))
    bad[3 * 128:3 * 129] = b"\x28\x00\x09"
    assert D.decode_vsc(bytes(bad))[1]
    with pytest.raises(ValueError):
        D.decode_vsc(b"\x00" * 10)
