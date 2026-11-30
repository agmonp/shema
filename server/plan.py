"""Shema Pro on the PC (2026-11-30): one subscription per home, whichever device pays.

The PC is open while any of these holds:
  1. its own 14-day trial (from the first run on this PC; kept in the home folder AND in the registry, so a reinstall
     does not start a new one; an existing install gets its 14 days from the update that brings this file)
  2. a paired phone that reports Pro of its own (Google Play subscription or a gift code), seen in the last 3 days
  3. a licence key bought on the website (Polar, merchant of record), checked online once a day and good for 7 days
     after the last good check (a PC without internet keeps working for a week)
The phone gets the other direction: when this PC holds a good licence key the status answer says home_pro, and the
phone app opens with it (one subscription for both; the phone never links to the website: Google Play payments policy).
Without access nothing is lost: recordings still arrive and are kept, and everything saved stays open to read, search
and export. Only the transcription of new recordings waits, and it catches up by itself once the home has Pro again.
This runs on the user's own PC, so it keeps honest people honest; it is not copy protection.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

TRIAL_DAYS = 14
PHONE_DAYS = 3                 # a phone with Pro unlocks the PC while it was seen this recently
OFFLINE_DAYS = 7               # a licence stays good this long after its last good check
CHECK_EVERY_S = 24 * 3600
# --- filled in once the Polar store exists (polar.sh -> Settings: organization id; the product's checkout link)
POLAR_ORG_ID = os.getenv("SHEMA_POLAR_ORG") or "5a9d1b3a-9309-4cde-b59b-09a5e2a727bd"     # polar.sh/dashboard/agmon
BUY_URL = os.getenv("SHEMA_BUY_URL") or "https://buy.polar.sh/polar_cl_uxXzW8eGWDl9Az6Sh6j3xcp30zE90IzPYTlM51Ec69a"  # Shema Pro, $29/yr
POLAR_VALIDATE = "https://api.polar.sh/v1/customer-portal/license-keys/validate"
REG_PATH = r"Software\Shema"

_home = None
_lock = threading.Lock()
_cache = (0.0, None)


def init(home, registry=True):
    """registry=False for a scratch data folder (tests): its trial is its own"""
    global _home
    _home = home
    _forget_cache()
    with _lock:
        st = _read()
        first = _reg_first() if registry else None
        mine = st.get("first_run")
        keep = min([x for x in (first, mine) if x] or [_now_iso()])
        if keep != mine:
            st["first_run"] = keep
            _write(st)
        if registry and keep != first:
            _reg_set_first(keep)


def _now_iso():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _file():
    return _home / "plan.json"


def _read():
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError, AttributeError):
        return {}


def _write(st):
    tmp = _file().with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(_file())


def _reg_first():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH) as k:
            return str(winreg.QueryValueEx(k, "FirstRun")[0]) or None
    except (OSError, ImportError):
        return None


def _reg_set_first(v):
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_PATH) as k:
            winreg.SetValueEx(k, "FirstRun", 0, winreg.REG_SZ, v)
    except (OSError, ImportError):
        pass


# ------------------------------------------------------------------ the phone's own Pro (sent with every heartbeat)
def phone_pro(device, pro):
    """pro: '1' = Google Play or a gift on that phone (its trial does not count)"""
    if pro is None:
        return
    with _lock:
        st = _read()
        ph = st.setdefault("phones", {})
        if str(pro) == "1":
            ph[device] = _now_iso()
        elif device in ph:
            ph.pop(device)
        else:
            return
        _write(st)
    _forget_cache()


# ------------------------------------------------------------------ the website licence key
def _validate(key):
    """-> (status, expires_at or None, error or None). status: 'granted' / 'revoked' / 'disabled' / 'unknown' / 'offline'"""
    if not POLAR_ORG_ID:
        return "offline", None, "not configured"
    body = json.dumps({"key": key, "organization_id": POLAR_ORG_ID}).encode()
    req = urllib.request.Request(POLAR_VALIDATE, body, method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": "Shema-PC"})
    try:
        j = json.load(urllib.request.urlopen(req, timeout=15))
        return str(j.get("status") or "unknown"), j.get("expires_at"), None
    except urllib.error.HTTPError as e:
        if e.code in (404, 422):
            return "unknown", None, "key not found"
        return "offline", None, f"HTTP {e.code}"
    except (OSError, ValueError) as e:
        return "offline", None, repr(e)[:120]


def _good(status, expires):
    if status != "granted":
        return False
    if not expires:
        return True
    try:
        return datetime.fromisoformat(str(expires).replace("Z", "+00:00")).timestamp() > time.time()
    except ValueError:
        return True


def check_key(key=None, force=False):
    """check the stored key (once a day) or a new one the user typed. A network failure never takes a good key away."""
    with _lock:
        st = _read()
    key = (key if key is not None else st.get("key") or "").strip()
    if not key:
        return
    if not force and key == st.get("key") and time.time() - float(st.get("key_checked") or 0) < CHECK_EVERY_S:
        return
    status, expires, err = _validate(key)
    with _lock:
        st = _read()
        if key != st.get("key"):                       # a new key: only kept when it is good
            if not _good(status, expires):
                return {"ok": False, "status": status, "error": err}
            st["key"] = key
        st["key_checked"] = time.time()
        if status != "offline":
            st["key_status"], st["key_expires"] = status, expires
            if _good(status, expires):
                st["key_ok_at"] = time.time()
        st["key_error"] = err
        _write(st)
    _forget_cache()
    return {"ok": _good(status, expires) or (status == "offline" and bool(st.get("key_ok_at"))), "status": status, "error": err}


def remove_key():
    with _lock:
        st = _read()
        for k in ("key", "key_status", "key_expires", "key_ok_at", "key_checked", "key_error"):
            st.pop(k, None)
        _write(st)
    _forget_cache()


def _forget_cache():
    global _cache
    _cache = (0.0, None)


# ------------------------------------------------------------------ the answer
def info():
    """{state: trial|pro|locked, days_left, source: licence|phone|trial|None, home_pro, ...} (cached 30 s)"""
    global _cache
    if _cache[1] is not None and time.time() - _cache[0] < 30:
        return _cache[1]
    with _lock:
        st = _read()
    now = datetime.now()
    try:
        first = datetime.fromisoformat(st.get("first_run") or _now_iso())
    except ValueError:
        first = now
    trial_end = first + timedelta(days=TRIAL_DAYS)
    days_left = max(0, (trial_end - now).days + (1 if (trial_end - now).seconds else 0)) if trial_end > now else 0
    lic = bool(st.get("key")) and st.get("key_status") == "granted" and \
        time.time() - float(st.get("key_ok_at") or 0) < OFFLINE_DAYS * 86400 and _good("granted", st.get("key_expires"))
    phone = None
    for dev, seen in (st.get("phones") or {}).items():
        try:
            if now - datetime.fromisoformat(seen) < timedelta(days=PHONE_DAYS):
                phone = dev
        except ValueError:
            pass
    source = "licence" if lic else "phone" if phone else "trial" if trial_end > now else None
    out = {"state": "pro" if source in ("licence", "phone") else "trial" if source == "trial" else "locked",
           "source": source, "days_left": days_left, "trial_end": trial_end.strftime("%Y-%m-%d"),
           "home_pro": lic,                              # what the phone may open with (never the phone's own Pro back)
           "key_set": bool(st.get("key")), "key_tail": (st.get("key") or "")[-4:],
           "key_status": st.get("key_status"), "key_error": st.get("key_error"),
           "store": bool(POLAR_ORG_ID), "buy_url": BUY_URL}
    _cache = (time.time(), out)
    return out


def allowed():
    return info()["state"] != "locked"
