"""Check for a newer VSC and install it in place.

Releases are read from the project's GitHub page. Installing downloads the Mac app's zip from
there, checks it against the checksum GitHub publishes for it, swaps the running app for the new
one and opens it again. Recordings, settings and the Planning Center token live outside the app
(see DESIGN.md "Files"), so an update never touches them.
"""
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import urllib.request

REPO = "dspangsoundman/VSC"
API = "https://api.github.com/repos/%s/releases?per_page=20" % REPO
PAGE = "https://github.com/%s/releases" % REPO
BUNDLE_ID = "com.dspangsoundman.vsc"
ASSET = "mac-apple-silicon.zip"


def vtuple(v):
    """'v0.4.0' or '0.4.0-beta' -> (0, 4, 0); () when it is not a version."""
    m = re.match(r"v?(\d+(?:\.\d+)*)", str(v or "").strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def pick(releases, current):
    """The newest published release from GitHub's list, as the page needs it, or None.
    `newer` says whether it is ahead of `current`."""
    best = None
    for r in releases or []:
        if r.get("draft") or r.get("prerelease") or not vtuple(r.get("tag_name")):
            continue
        if best is None or vtuple(r["tag_name"]) > vtuple(best["tag_name"]):
            best = r
    if best is None:
        return None
    a = next((x for x in best.get("assets") or [] if str(x.get("name") or "").endswith(ASSET)), None)
    dg = str((a or {}).get("digest") or "")
    return {"version": ".".join(str(x) for x in vtuple(best["tag_name"])), "tag": best["tag_name"],
            "notes": str(best.get("body") or "").strip(), "page": best.get("html_url") or PAGE,
            "published": best.get("published_at"), "newer": vtuple(best["tag_name"]) > vtuple(current),
            "asset": {"name": a["name"], "url": a["browser_download_url"], "size": int(a.get("size") or 0),
                      "sha256": dg[7:] if dg.startswith("sha256:") else None} if a else None}


def check(current, fetch=None):
    """Ask GitHub. Raises OSError/ValueError when it cannot be reached or read."""
    if fetch is None:
        def fetch():
            rq = urllib.request.Request(API, headers={"User-Agent": "VSC/%s" % current, "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(rq, timeout=15) as r:
                return json.loads(r.read().decode())
    return pick(fetch(), current)


def app_bundle(exe=None):
    """The VSC.app this program is running from, or None (run from source, or not a Mac app)."""
    if exe is None:
        if not getattr(sys, "frozen", False):
            return None
        exe = sys.executable
    p = os.path.abspath(exe)
    while p and p != os.path.dirname(p):
        if p.endswith(".app") and os.path.isfile(os.path.join(p, "Contents", "Info.plist")):
            return p
        p = os.path.dirname(p)
    return None


def can_install(arch=None):
    """(yes, why not). Installing in place needs the Mac app on an Apple chip, in a folder VSC may change."""
    b = app_bundle()
    if b is None:
        return False, "This copy of VSC was not started as the Mac app, so it cannot replace itself."
    if (arch or os.uname().machine) != "arm64":
        return False, "The download is for Macs with an Apple chip. On this Mac, build the new version yourself."
    if "/AppTranslocation/" in b:
        return False, "Move VSC to the Applications folder first, then open it from there."
    if not os.access(os.path.dirname(b), os.W_OK):
        return False, "VSC may not change the folder it is in (%s)." % os.path.dirname(b)
    return True, ""


def download(asset, dest, progress=None, opener=None):
    """Fetch the zip to dest and check its size and checksum. Raises ValueError when it is not
    the file GitHub described."""
    opener = opener or (lambda url: urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "VSC"}), timeout=30))
    h, n = hashlib.sha256(), 0
    with opener(asset["url"]) as r, open(dest, "wb") as f:
        while True:
            b = r.read(1 << 18)
            if not b:
                break
            f.write(b)
            h.update(b)
            n += len(b)
            if progress:
                progress(n, asset.get("size") or 0)
    if asset.get("size") and n != asset["size"]:
        raise ValueError("the download is incomplete (%d of %d bytes)" % (n, asset["size"]))
    if not asset.get("sha256"):
        raise ValueError("GitHub gave no checksum for this download, so it was not installed")
    if h.hexdigest() != asset["sha256"]:
        raise ValueError("the download does not match its checksum, so it was not installed")
    return dest


def unpack(zip_path, into, version, unzip=None):
    """Unzip and make sure it really is that version of VSC. Returns the new app's path."""
    shutil.rmtree(into, ignore_errors=True)
    os.makedirs(into)
    (unzip or (lambda z, d: subprocess.run(["/usr/bin/ditto", "-x", "-k", z, d], check=True, timeout=300)))(zip_path, into)
    app = os.path.join(into, "VSC.app")
    try:
        with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
            info = plistlib.load(f)
    except (OSError, ValueError):
        raise ValueError("the download does not contain VSC.app")
    if info.get("CFBundleIdentifier") != BUNDLE_ID:
        raise ValueError("the download is not VSC")
    if vtuple(info.get("CFBundleShortVersionString")) != vtuple(version):
        raise ValueError("the download says it is version %s, not %s" % (info.get("CFBundleShortVersionString"), version))
    return app


def swap(new_app, bundle, keep):
    """Put new_app where bundle is; the old one is kept at `keep` until the next update.
    If the new one cannot be put in place, the old one goes back."""
    shutil.rmtree(keep, ignore_errors=True)
    os.rename(bundle, keep) if _same_disk(bundle, keep) else shutil.move(bundle, keep)
    try:
        shutil.move(new_app, bundle)
    except Exception:
        if not os.path.exists(bundle):
            shutil.move(keep, bundle)
        raise


def _same_disk(a, b):
    try:
        return os.stat(os.path.dirname(a)).st_dev == os.stat(os.path.dirname(b)).st_dev
    except OSError:
        return False


def reopen_later(bundle, pid, env=None):
    """Open the app again once this process has gone. VSC_HOME is carried over when it was set."""
    args = "".join(" --env %s=%s" % (k, _q(v)) for k, v in (env or {}).items())
    sh = "while kill -0 %d 2>/dev/null; do sleep 0.3; done; sleep 0.5; /usr/bin/open %s%s" % (pid, _q(bundle), args)
    subprocess.Popen(["/bin/sh", "-c", sh], start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _q(s):
    return "'" + str(s).replace("'", "'\\''") + "'"
