"""Read the virtual soundcheck patch straight from an Allen & Heath dLive MixRack.

READ ONLY. This opens one short session with the MixRack (TCP 51321), asks two questions
(what are you, which inputs are stereo, and what is your input patching and naming), says goodbye and closes. It never changes
anything on the console. The session is a short part of what the console maker's own editor
sends when it connects, in the same order, byte for byte apart from our reply addresses;
nothing here is guessed.

A MixRack protects itself from clients that send it nonsense, and recovering can need a power
cycle. So this module is deliberately strict:

- one attempt per call, never an automatic retry;
- it stops at the first answer it does not expect, and sends nothing further;
- an attempt that fails after talking to the console sets a latch (dlive-latch.json in VSC_HOME):
  no further attempt is made until a person has looked and cleared it;
- the patch is only read from firmware this was checked against (KNOWN_FIRMWARE);
- every byte sent and received is written to dlive-sessions/ for later reading.

Wire format (big-endian):
    E0 len16 data E7                                  session frame
    F0 dev16 obj16 from16 param16 len16 data F7       message, 16-bit fields (first lookup only)
    F1 dev16 obj32 from32 param32 len32 data F8       message, 32-bit fields
"""
import json
import os
import socket
import time

PORT = 51321
KNOWN_FIRMWARE = ("V2.12",)
H_BOX, H_FIND, H_MAP, H_NAMES = 0x64, 0x65, 0x53, 0x18   # our handles: the rack addresses its answers to them
P_LOOKUP, P_FOUND, P_DUMP, P_DUMP_PART, P_STATE = 4, 2, 0x17, 0x18, 0x1b
P_READ = 6                                # "send me this value": answered under the number the client picks
P_IDENT = 0x100
P_STEREO, P_STEREO_AS = 0x1003, 0x1001    # DR Box Identification: which input pairs are stereo; the number we ask for it under
P_VSC = 0x1005                            # Channel Mapper: the virtual soundcheck table
# "Send me your whole state", as the console maker's editor asks the Channel Mapper on V2.12:
# seven parameter ranges (start, start, count), then one short message per range.
NAME_RANGES = ((0x1000, 0x100),)          # Input Channel Name Colour Manager: 128 names, then 128 colours
MAP_RANGES = ((0x1000, 0xa7), (0x10e7, 0x0e), (0x10f7, 0x40), (0x1167, 0x01), (0x1169, 0x0f), (0x1179, 0x18), (0x1197, 0x09))
NONE_SOURCE = 0x14
MIN_GAP_S = 30


class Failed(Exception):
    """The attempt stopped. .sent says whether anything was sent to the console."""

    def __init__(self, msg, sent=False):
        super().__init__(msg)
        self.sent = sent


def e_frame(data):
    return b"\xe0" + len(data).to_bytes(2, "big") + data + b"\xe7"


def f0(dev, obj, frm, param, data=b""):
    return b"\xf0" + b"".join(x.to_bytes(2, "big") for x in (dev, obj, frm, param, len(data))) + data + b"\xf7"


def f1(dev, obj, frm, param, data=b""):
    return (b"\xf1" + dev.to_bytes(2, "big") + b"".join(x.to_bytes(4, "big") for x in (obj, frm, param, len(data)))
            + data + b"\xf8")


def dump_request(handle=H_MAP, ranges=None):
    """The frames that ask an object for its state: [(from, param, data)]."""
    ranges = ranges or MAP_RANGES
    body = b"\x00\x00\x00\x00" + handle.to_bytes(2, "big") + b"\x01"
    for start, count in ranges:
        body += start.to_bytes(4, "big") + start.to_bytes(4, "big") + count.to_bytes(4, "big") + b"\x00\xff"
    return [(0xFFFFFFFF, P_DUMP, body)] + [(handle, P_DUMP_PART, count.to_bytes(4, "big")) for _, count in ranges]


def read_request(handle, as_param, param):
    """The data of a "send me this value" message: answer to `handle`, under the number `as_param`."""
    return b"\x00\x00\x00\x00" + handle.to_bytes(2, "big") + as_param.to_bytes(4, "big") + param.to_bytes(4, "big") + b"\x00\xff"


def decode_stereo(flags):
    """The MixRack's 65 flag bytes -> the set of input numbers that are the first of a stereo pair.
    Byte i (0-63) is 1 when inputs 2i+1 and 2i+2 are one stereo channel. The last byte is not understood.
    None if the answer is not laid out like that."""
    if len(flags) != 65 or set(flags) - {0, 1}:
        return None
    return {2 * i + 1 for i in range(64) if flags[i]}


def label(inp, names, stereo):
    """The name for input `inp`: a stereo pair takes the first input's name, with L and R
    (the console keeps an old name of its own on the second input)."""
    first = inp if inp in stereo else inp - 1 if inp - 1 in stereo else None
    if first is None:
        return names.get(inp, "")
    return names[first] + (" L" if first == inp else " R") if names.get(first) else ""


def decode_names(state):
    """{input number: name} from the name manager's state (the name ends at its first NUL)."""
    out = {}
    for n in range(128):
        v = state.get(0x1000 + n, b"")
        name = v.split(b"\0")[0].decode("latin1").strip()
        if name:
            out[n + 1] = name
    return out


def decode_dump(d):
    """A state answer -> {param: bytes}. Layout: [length][values][entries][param, count]...[runs][size, count]...
    (all 32-bit); the length covers the values and the entry count."""
    u = lambda b: int.from_bytes(b, "big")
    n = u(d[:4])
    data, tail = d[4:n], d[4 + n:]
    ne = u(d[n:4 + n])
    ents = [(u(tail[8 * i:4 + 8 * i]), u(tail[4 + 8 * i:8 + 8 * i])) for i in range(ne)]
    t = tail[8 * ne:]
    runs = [(u(t[4 + 8 * i:8 + 8 * i]), u(t[8 + 8 * i:12 + 8 * i])) for i in range(u(t[:4]))]
    sizes = [size for size, count in runs for _ in range(count)]
    params = [p + k for p, c in ents for k in range(c)]
    if len(sizes) != len(params) or sum(sizes) != len(data):
        raise ValueError("the console's state answer is not laid out as expected")
    out, pos = {}, 0
    for p, sz in zip(params, sizes):
        out[p] = data[pos:pos + sz]
        pos += sz
    return out


def parse(buf):
    """(frames, rest). A frame is (kind, obj, frm, param, data); kind 'E' has only data.
    Raises ValueError on bytes that are not a frame."""
    out, i = [], 0
    while i < len(buf):
        b = buf[i]
        if b == 0xE0:
            if len(buf) < i + 3:
                break
            end = i + 3 + int.from_bytes(buf[i + 1:i + 3], "big")
            if len(buf) <= end:
                break
            if buf[end] != 0xE7:
                raise ValueError("bad session frame")
            out.append(("E", None, None, None, bytes(buf[i + 3:end])))
        elif b == 0xF1:
            if len(buf) < i + 19:
                break
            obj, frm, param, n = (int.from_bytes(buf[i + 3 + 4 * k:i + 7 + 4 * k], "big") for k in range(4))
            end = i + 19 + n
            if len(buf) <= end:
                break
            if buf[end] != 0xF8:
                raise ValueError("bad message frame")
            out.append(("F1", obj, frm, param, bytes(buf[i + 19:end])))
        elif b == 0xF0:
            if len(buf) < i + 11:
                break
            obj, frm, param, n = (int.from_bytes(buf[i + 3 + 2 * k:i + 5 + 2 * k], "big") for k in range(4))
            end = i + 11 + n
            if len(buf) <= end:
                break
            if buf[end] != 0xF7:
                raise ValueError("bad message frame")
            out.append(("F0", obj, frm, param, bytes(buf[i + 11:end])))
        else:
            raise ValueError("unexpected byte 0x%02x" % b)
        i = end + 1
    return out, bytes(buf[i:])


def decode_vsc(table):
    """The 768-byte table -> [{"port", "input"}] sorted by port, plus notes.
    First half: per input, the port it uses. Second half: per port, the input on it."""
    if len(table) != 768:
        raise ValueError("the patch table is %d bytes, expected 768" % len(table))
    rows, notes = [], []
    for n in range(128):
        fam, idx = table[3 * n], int.from_bytes(table[3 * n + 1:3 * n + 3], "big")
        if fam != NONE_SOURCE:
            rows.append({"port": idx + 1, "input": n + 1})
    back = {}
    for p in range(128):
        o = 3 * (128 + p)
        if table[o] != NONE_SOURCE:
            back[p + 1] = int.from_bytes(table[o + 1:o + 3], "big") + 1
    if back and back != {r["port"]: r["input"] for r in rows}:
        notes.append("the console's two copies of the patch disagree; using the per-input copy")
    return sorted(rows, key=lambda r: r["port"]), notes


# ---- the latch and the session log ---------------------------------------------------------
def _home():
    return os.path.expanduser(os.environ.get("VSC_HOME", "~/VSC"))


def latch_path():
    return os.path.join(_home(), "dlive-latch.json")


def latch():
    try:
        with open(latch_path()) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def set_latch(reason):
    os.makedirs(_home(), exist_ok=True)
    with open(latch_path(), "w") as f:
        json.dump({"t": round(time.time(), 1), "reason": reason}, f)


def clear_latch():
    try:
        os.remove(latch_path())
    except FileNotFoundError:
        pass


_last = {"t": 0.0}


class _Log:
    def __init__(self):
        d = os.path.join(_home(), "dlive-sessions")
        os.makedirs(d, exist_ok=True)
        self.path = os.path.join(d, time.strftime("%Y%m%d-%H%M%S") + ".log")
        self.f = open(self.path, "w")
        self.t0 = time.time()

    def __call__(self, tag, data=b""):
        text = data.hex(" ") if isinstance(data, (bytes, bytearray)) else str(data)
        self.f.write("%8.3f %s %s\n" % (time.time() - self.t0, tag, text))
        self.f.flush()


# ---- the session ----------------------------------------------------------------------------
def plan(udp_port=0xC000):
    """The exact bytes a successful read sends, in order, for showing before a first run.
    Object ids are the rack's answers; 7 and 0x55 are what a dLive on V2.12 has given."""
    box, cm, nm = 7, 0x55, 0x1a
    return [("hello", e_frame(b"\x01\x03" + udp_port.to_bytes(2, "big")) + e_frame(b"\x04\x03")),
            ("find 'DR Box Identification'", f0(1, 0, H_BOX, P_LOOKUP, b"DR Box Identification\0")),
            ("ask its name and firmware", f1(1, box, H_BOX, P_IDENT)),
            ("ask which inputs are stereo", f1(1, box, H_FIND, P_READ, read_request(H_BOX, P_STEREO_AS, P_STEREO))),
            ("find 'Channel Mapper'", f1(1, 0, H_FIND, P_LOOKUP, b"Channel Mapper\0")),
            ("ask for its state (the patching)", b"".join(f1(1, cm, frm, param, data) for frm, param, data in dump_request())),
            ("find 'Input Channel Name Colour Manager'", f1(1, 0, H_FIND, P_LOOKUP, b"Input Channel Name Colour Manager\0")),
            ("ask for its state (the names)", b"".join(f1(1, nm, frm, param, data) for frm, param, data in dump_request(H_NAMES, NAME_RANGES))),
            ("goodbye", e_frame(b"BYE"))]


def read_vsc_patch(host, timeout=3.0, port=PORT):
    """One read-only session. Returns {"model", "firmware", "map": [{"port","input","name"}], "notes", "log"}.
    Raises Failed. Sets the latch when it fails after sending anything."""
    held = latch()
    if held:
        raise Failed("the last attempt failed (%s). Check the console, then clear the hold before trying again."
                     % held.get("reason"))
    if time.time() - _last["t"] < MIN_GAP_S:
        raise Failed("wait %d seconds between attempts" % MIN_GAP_S)
    _last["t"] = time.time()
    log = _Log()
    log("host", "%s:%d" % (host, port))
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)      # the hello names a UDP port for meters:
    udp.bind(("", 0))                                            # ours is open, and whatever arrives is dropped
    uport = udp.getsockname()[1]
    try:
        tcp = socket.create_connection((host, port), timeout=timeout)
    except OSError as e:
        udp.close()
        log("connect-failed", str(e))
        raise Failed("could not reach the MixRack at %s (%s). Nothing was sent." % (host, e))
    tcp.settimeout(0.25)
    buf, frames = bytearray(), []
    sent = {"any": False}

    def send(b, tag):
        log("> " + tag, b)
        tcp.sendall(b)
        sent["any"] = True

    def expect(what, test, wait=timeout):
        """The first frame matching test(frame), within wait seconds. Other frames are kept in the log."""
        nonlocal buf
        end = time.time() + wait
        while True:
            for i, fr in enumerate(frames):
                if test(fr):
                    del frames[:i + 1]
                    return fr
            if time.time() > end:
                raise Failed("no answer to: %s" % what, sent=True)
            try:
                d = tcp.recv(65536)
            except socket.timeout:
                continue
            except OSError as e:
                raise Failed("the connection dropped while waiting for: %s (%s)" % (what, e), sent=True)
            if not d:
                raise Failed("the MixRack closed the connection while waiting for: %s" % what, sent=True)
            log("<", d)
            buf += d
            try:
                got, rest = parse(buf)
            except ValueError as e:
                raise Failed("the MixRack sent something this does not understand (%s)" % e, sent=True)
            buf = bytearray(rest)
            frames.extend(got)

    try:
        send(e_frame(b"\x01\x03" + uport.to_bytes(2, "big")) + e_frame(b"\x04\x03"), "hello")
        r = expect("hello", lambda f: f[0] == "E" and f[4][:2] == b"\x02\x03" and len(f[4]) == 4)
        expect("hello (second part)", lambda f: f[0] == "E" and f[4] == b"\x05\x03")

        send(f0(1, 0, H_BOX, P_LOOKUP, b"DR Box Identification\0"), "find box")
        r = expect("find the MixRack's identification", lambda f: f[0] == "F1" and f[1] == H_BOX and f[3] == P_FOUND and len(f[4]) == 4)
        box = int.from_bytes(r[4], "big")
        send(f1(1, box, H_BOX, P_IDENT), "ident")
        r = expect("identification", lambda f: f[0] == "F1" and f[1] == H_BOX and f[2] == box and f[3] == P_FOUND)
        ident = r[4].rstrip(b"\0").decode("latin1")
        log("ident", ident)
        if not any(v in ident for v in KNOWN_FIRMWARE):
            send(e_frame(b"BYE"), "bye")
            raise Failed("this MixRack says '%s'. The patch read is only checked on firmware %s, so it was not tried."
                         % (ident, ", ".join(KNOWN_FIRMWARE)), sent=False)

        send(f1(1, box, H_FIND, P_READ, read_request(H_BOX, P_STEREO_AS, P_STEREO)), "ask stereo")
        r = expect("which inputs are stereo", lambda f: f[0] == "F1" and f[1] == H_BOX and f[2] == box and f[3] == P_STEREO_AS)
        stereo = decode_stereo(r[4])

        send(f1(1, 0, H_FIND, P_LOOKUP, b"Channel Mapper\0"), "find mapper")
        r = expect("find the Channel Mapper", lambda f: f[0] == "F1" and f[1] == H_FIND and f[3] == P_FOUND and len(f[4]) == 4)
        cm = int.from_bytes(r[4], "big")
        send(b"".join(f1(1, cm, frm, param, data) for frm, param, data in dump_request()), "ask state")
        r = expect("the Channel Mapper's state", lambda f: f[0] == "F1" and f[1] == H_MAP and f[2] == cm and f[3] == P_STATE,
                   wait=max(timeout, 5.0))
        state = decode_dump(r[4])
        send(f1(1, 0, H_FIND, P_LOOKUP, b"Input Channel Name Colour Manager\0"), "find names")
        r = expect("find the channel names", lambda f: f[0] == "F1" and f[1] == H_FIND and f[3] == P_FOUND and len(f[4]) == 4)
        nm = int.from_bytes(r[4], "big")
        send(b"".join(f1(1, nm, frm, param, data) for frm, param, data in dump_request(H_NAMES, NAME_RANGES)), "ask names")
        r = expect("the channel names", lambda f: f[0] == "F1" and f[1] == H_NAMES and f[2] == nm and f[3] == P_STATE,
                   wait=max(timeout, 5.0))
        send(e_frame(b"BYE"), "bye")
        names = decode_names(decode_dump(r[4]))
        if P_VSC not in state:
            raise ValueError("the console's answer has no virtual soundcheck table")
        rows, notes = decode_vsc(state[P_VSC])
        if stereo is None:
            notes.append("could not tell which inputs are stereo: check the names of stereo channels")
        for row in rows:
            row["name"] = label(row["input"], names, stereo or set())
        log("ok", "%d ports patched" % len(rows))
        return {"ident": ident, "map": rows, "notes": notes, "log": log.path}
    except Failed as e:
        log("FAILED", str(e))
        if e.sent:
            set_latch(str(e))
        raise
    except ValueError as e:
        log("FAILED", str(e))
        set_latch(str(e))
        raise Failed(str(e), sent=True)
    finally:
        try:
            tcp.close()
        finally:
            udp.close()


if __name__ == "__main__":
    for name, b in plan():
        print("%-36s %s" % (name, b.hex(" ")))
