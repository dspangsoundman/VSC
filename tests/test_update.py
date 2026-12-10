import hashlib
import io
import os
import plistlib
import zipfile

import pytest

from vsc import update as U

REL = [
    {"tag_name": "v0.9.0", "draft": True, "prerelease": False, "assets": []},
    {"tag_name": "v0.8.0", "draft": False, "prerelease": True, "assets": []},
    {"tag_name": "v0.5.0", "draft": False, "prerelease": False, "body": "Heatmap.\n", "html_url": "https://example.invalid/r",
     "published_at": "2026-12-10T00:00:00Z",
     "assets": [{"name": "notes.txt", "browser_download_url": "x", "size": 1},
                {"name": "VSC-0.5.0-mac-apple-silicon.zip", "browser_download_url": "https://example.invalid/z", "size": 10,
                 "digest": "sha256:" + "a" * 64}]},
    {"tag_name": "v0.4.0", "draft": False, "prerelease": False, "assets": []},
    {"tag_name": "nightly", "draft": False, "prerelease": False, "assets": []},
]


def test_versions_and_pick():
    assert U.vtuple("v0.4.0") == (0, 4, 0) and U.vtuple("0.10.1-beta") == (0, 10, 1) and U.vtuple("nightly") == ()
    assert U.vtuple("0.10.0") > U.vtuple("0.9.9")
    r = U.pick(REL, "0.4.0")
    assert r["version"] == "0.5.0" and r["newer"] and r["notes"] == "Heatmap."
    assert r["asset"] == {"name": "VSC-0.5.0-mac-apple-silicon.zip", "url": "https://example.invalid/z", "size": 10, "sha256": "a" * 64}
    assert not U.pick(REL, "0.5.0")["newer"] and not U.pick(REL, "0.6.0")["newer"]
    assert U.pick([], "0.4.0") is None
    assert U.pick(REL[3:], "0.3.0")["asset"] is None                 # a release with no Mac download
    assert U.check("0.4.0", fetch=lambda: REL)["version"] == "0.5.0"


def make_zip(path, version="0.5.0", ident=U.BUNDLE_ID):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("VSC.app/Contents/Info.plist", plistlib.dumps({"CFBundleIdentifier": ident, "CFBundleShortVersionString": version}))
        z.writestr("VSC.app/Contents/MacOS/VSC", "new")
    return open(path, "rb").read()


def unzip(z, d):
    zipfile.ZipFile(z).extractall(d)


def test_download_is_checked(tmp_path):
    data = make_zip(str(tmp_path / "src.zip"))
    good = {"name": "a.zip", "url": "u", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    seen = []
    U.download(good, str(tmp_path / "a.zip"), lambda n, t: seen.append((n, t)), opener=lambda url: io.BytesIO(data))
    assert open(tmp_path / "a.zip", "rb").read() == data and seen[-1] == (len(data), len(data))
    for bad, why in ((dict(good, sha256="0" * 64), "checksum"), (dict(good, sha256=None), "no checksum"), (dict(good, size=5), "incomplete")):
        with pytest.raises(ValueError, match=why):
            U.download(bad, str(tmp_path / "b.zip"), opener=lambda url: io.BytesIO(data))


def test_unpack_and_swap(tmp_path):
    make_zip(str(tmp_path / "ok.zip"))
    app = U.unpack(str(tmp_path / "ok.zip"), str(tmp_path / "new"), "0.5.0", unzip=unzip)
    assert app.endswith("new/VSC.app")
    with pytest.raises(ValueError, match="version"):
        U.unpack(str(tmp_path / "ok.zip"), str(tmp_path / "new2"), "0.6.0", unzip=unzip)
    make_zip(str(tmp_path / "other.zip"), ident="com.example.other")
    with pytest.raises(ValueError, match="not VSC"):
        U.unpack(str(tmp_path / "other.zip"), str(tmp_path / "new3"), "0.5.0", unzip=unzip)
    with zipfile.ZipFile(tmp_path / "empty.zip", "w") as z:
        z.writestr("readme.txt", "x")
    with pytest.raises(ValueError, match="does not contain"):
        U.unpack(str(tmp_path / "empty.zip"), str(tmp_path / "new4"), "0.5.0", unzip=unzip)

    # the running app is swapped for the new one and kept aside
    cur = tmp_path / "Applications" / "VSC.app"
    os.makedirs(cur / "Contents" / "MacOS")
    (cur / "Contents" / "MacOS" / "VSC").write_text("old")
    (cur / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": U.BUNDLE_ID}))
    assert U.app_bundle(str(cur / "Contents" / "MacOS" / "VSC")) == str(cur)
    assert U.app_bundle("/usr/bin/python3") is None and U.app_bundle() is None      # run from source: no app
    keep = tmp_path / "home" / "update" / "VSC-previous.app"
    os.makedirs(keep.parent)
    U.swap(app, str(cur), str(keep))
    assert (cur / "Contents" / "MacOS" / "VSC").read_text() == "new" and (keep / "Contents" / "MacOS" / "VSC").read_text() == "old"
    # the new one cannot be put in place: the old one goes back
    with pytest.raises(Exception):
        U.swap(str(tmp_path / "missing.app"), str(cur), str(keep))
    assert (cur / "Contents" / "MacOS" / "VSC").read_text() == "new"


def test_service_update_flow(tmp_path, monkeypatch):
    from vsc import service as R
    monkeypatch.setattr(R, "HOME", str(tmp_path))
    monkeypatch.setattr(R, "CONF", str(tmp_path / "config.json"))
    R.upd.update(state="idle", latest=None, error=None, checked=None, quit=False)
    monkeypatch.setattr(R.update, "check", lambda cur: U.pick(REL, "0.4.0"))
    R.update_check()
    v = R.update_view()
    assert v["available"] and v["latest"]["version"] == "0.5.0" and not v["can_install"] and "Mac app" in v["why_not"]
    assert R.update_install() == (False, v["why_not"])                    # run from source: nothing to replace
    monkeypatch.setattr(R.update, "can_install", lambda: (True, ""))
    R.st["state"] = "recording"
    try:
        ok, msg = R.update_install()
        assert not ok and "recording" in msg and R.upd["state"] == "idle"
    finally:
        R.st["state"] = "idle"
    monkeypatch.setattr(R.update, "check", lambda cur: (_ for _ in ()).throw(OSError("offline")))
    R.update_check()
    assert "offline" in R.upd["error"] and R.upd["latest"]["version"] == "0.5.0" and R.upd["state"] == "idle"
    R.upd.update(latest=None, error=None)
