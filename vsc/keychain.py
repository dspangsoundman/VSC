"""Secrets in the macOS login keychain, through /usr/bin/security.

The value never goes on a command line (where `ps` could see it): it is written to
`security -i` on stdin. Away from macOS (development, tests) a 0600 file in VSC_HOME stands in.
"""
import json
import os
import re
import subprocess

SECURITY = "/usr/bin/security"
SAFE = re.compile(r"^[A-Za-z0-9_.\-]{1,200}$")      # Planning Center ids and secrets are hex


def _file():
    return os.path.join(os.path.expanduser(os.environ.get("VSC_HOME", "~/VSC")), ".secrets.json")


def _file_read():
    try:
        with open(_file()) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def _file_write(d):
    os.makedirs(os.path.dirname(_file()), exist_ok=True)
    tmp = _file() + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
    os.replace(tmp, _file())


def _mac():
    return os.path.exists(SECURITY) and not os.environ.get("VSC_KEYCHAIN_FILE")


def put(service, account, value):
    if not SAFE.match(value or ""):
        raise ValueError("unexpected characters in the value")
    if not _mac():
        d = _file_read()
        d["%s/%s" % (service, account)] = value
        return _file_write(d)
    cmd = 'add-generic-password -U -s "%s" -a "%s" -w "%s"\n' % (service, account, value)
    r = subprocess.run([SECURITY, "-i"], input=cmd, text=True, capture_output=True, timeout=10)
    if r.returncode != 0:
        raise RuntimeError("could not save to the keychain: %s" % (r.stderr or r.stdout).strip()[:200])


def get(service, account):
    if not _mac():
        return _file_read().get("%s/%s" % (service, account))
    r = subprocess.run([SECURITY, "find-generic-password", "-s", service, "-a", account, "-w"],
                       text=True, capture_output=True, timeout=10)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def delete(service, account):
    if not _mac():
        d = _file_read()
        d.pop("%s/%s" % (service, account), None)
        return _file_write(d)
    subprocess.run([SECURITY, "delete-generic-password", "-s", service, "-a", account],
                   capture_output=True, timeout=10)
