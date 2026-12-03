# -*- coding: utf-8 -*-
r"""home_listener.py -- Shema's PC side (server).

  * receives speech chunks from the phone app on the home network (or over Tailscale):
        POST /home/api/chunk?device=ID&start=ISO8601   body = audio (Ogg Opus from the app; m4a / wav too)
        header X-Home-Token: <token from config.json>
  * stores them (%LOCALAPPDATA%\Shema\data\audio\<day>\), queues them, analyses each one (home_analyze.Brain),
    and groups utterances into conversations (gap < CONV_GAP s)
  * summaries (local model in Ollama, text + numbers only): a provisional one while a conversation is
    still going (every SUMMARY_EVERY new utterances), the final one when it ends, and a day summary
  * teaching: the user says on the PC who spoke (POST /home/api/label, this PC only). The
    utterance's voice vector goes to the voice bank; every unnamed utterance of the last
    RESCORE_DAYS days is re-scored at once, and new recordings use the bank from then on
  * keeps raw audio by config.json "audio_policy" (default "archive"), text + numbers forever
  * records on the PC itself too (pc_record.py: microphone / system audio / both, POST /home/api/pc_rec, this PC
    only): its chunks join the same queue as device "pc". "הקלט פגישה" there (meeting: true) makes it a meeting:
    shorter chunks, the call's two sides told apart (utterances.side), summary + decisions + tasks with their lines
  * serves the screen: GET /home (ui/home.html), /home/api/..., /home/app.apk

    python -X utf8 home_listener.py                 # serve on :8770
    python -X utf8 home_listener.py --ingest FILE --start 2026-10-06T18:00:00
"""
import argparse, hashlib, json, os, re, secrets, shutil, sqlite3, subprocess, sys, threading, time

# Started windowless (pythonw, logon task): without this every ffmpeg child opens its own console
# window that never closes.
_popen_init = subprocess.Popen.__init__


def _popen_no_window(self, *a, **kw):
    if os.name == "nt":
        kw["creationflags"] = (kw.get("creationflags") or 0) | 0x08000000   # CREATE_NO_WINDOW
    _popen_init(self, *a, **kw)


subprocess.Popen.__init__ = _popen_no_window
import urllib.parse
from contextlib import contextmanager
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

PROJ = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJ))
import paths  # noqa: E402
import updater  # noqa: E402
import discovery  # noqa: E402

HOME = paths.DATA                     # %LOCALAPPDATA%\Shema\data (SHEMA_DATA / HOME_DATA: tests use a scratch folder)
AUDIO = HOME / "audio"
DB = HOME / "home.sqlite"
CONFIG = paths.CONFIG
PAGE = PROJ / "ui" / "home.html"
VOICE = paths.VOICE
def _cfg_port():
    """the port the installer chose (config.json "port"): the logon task starts the server without HOME_PORT"""
    try:
        return int(json.load(open(CONFIG, encoding="utf-8-sig")).get("port") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


PORT = int(os.getenv("HOME_PORT") or os.getenv("SHEMA_PORT") or _cfg_port() or 8770)
CONV_GAP = 90             # s of silence that ends a conversation
AUDIO_DAYS = 14          # policy "days" only
# Audio policy (config.json "audio_policy"; the installer sets "archive"):
#   "teach"           -- delete a recording right after analysis, unless it holds an unnamed voice or an
#                        unidentified sound: those stay TEACH_DAYS days so the user can listen and teach,
#                        and go as soon as everything in them is named
#   "none"            -- delete every recording right after analysis
#   "days"            -- keep everything audio_days days (the first version)
#   "archive"         -- keep a small archive: processed speech / imports are converted to
#                        Opus 12 kbps mono (~5.4 MB per hour) and kept; sounds go as soon as nothing in them needs
#                        teaching (or after teach_days); enrolment recordings go after processing; keep=1 never goes.
#                        Text, speakers, tone, sound tags and voice vectors are kept in every policy.
#   "keep"            -- never delete automatically (the screen shows the space used, deleting is manual)
# Text, voice/sound vectors (not reversible to sound), tone and emotion numbers are always kept.
TEACH_DAYS = 3
MAX_BODY = 40 * 1024 * 1024
SUMMARY_MODEL = os.getenv("HOME_SUMMARY_MODEL", "")      # empty: config.json "summary_model" (installer), else gemma3:4b
SUMMARY_EVERY = 6         # new utterances before the provisional summary of a running conversation is redone
RESCORE_DAYS = 30
OWNER = "owner"           # the person id of the PC's owner (the main voice); named at install time
SIGNALS = ["חום", "הומור", "משחק", "ויכוח", "תסכול", "כעס", "תיקון", "הקשבה", "תכנון", "למידה", "עייפות", "התרגשות"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (id INTEGER PRIMARY KEY, device TEXT, start TEXT, seconds REAL,
    file TEXT, status TEXT, error TEXT, keep INTEGER DEFAULT 0, received TEXT, analysed TEXT, took REAL);
CREATE TABLE IF NOT EXISTS conversations (id INTEGER PRIMARY KEY, start TEXT, end TEXT, seconds REAL,
    people TEXT, talk_seconds TEXT, turns INTEGER, overlaps INTEGER, interruptions TEXT,
    mood_valence REAL, mood_arousal REAL, sounds TEXT, topic TEXT, summary TEXT, moments TEXT,
    status TEXT);
CREATE TABLE IF NOT EXISTS utterances (id INTEGER PRIMARY KEY, chunk_id INTEGER, conv_id INTEGER,
    t0 TEXT, t1 TEXT, seconds REAL, speaker TEXT, name TEXT, text TEXT,
    f0_hz REAL, f0_range_st REAL, intensity_db REAL, syll_per_s REAL, voiced_share REAL,
    emotion TEXT, emotion_p REAL, emotion_scores TEXT, arousal REAL, dominance REAL, valence REAL);
CREATE TABLE IF NOT EXISTS sounds (id INTEGER PRIMARY KEY, chunk_id INTEGER, conv_id INTEGER,
    t0 TEXT, t1 TEXT, tag TEXT, score REAL);
CREATE TABLE IF NOT EXISTS voice_bank (id INTEGER PRIMARY KEY, speaker TEXT, utt_id INTEGER, vec BLOB, created TEXT);
CREATE TABLE IF NOT EXISTS home_people (id TEXT PRIMARY KEY, name TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS call_contacts (contact TEXT PRIMARY KEY, speaker TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS sound_bank (id INTEGER PRIMARY KEY, tag TEXT, sound_id INTEGER, vec BLOB, created TEXT);
CREATE TABLE IF NOT EXISTS daily (day TEXT PRIMARY KEY, summary TEXT, highlights TEXT, mood TEXT,
    conversations INTEGER, updated TEXT, model TEXT);
CREATE TABLE IF NOT EXISTS marks (id INTEGER PRIMARY KEY, t TEXT, device TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS places (id INTEGER PRIMARY KEY, name TEXT, lat REAL, lon REAL, r_m REAL DEFAULT 150,
    mute INTEGER DEFAULT 0, created TEXT);
CREATE TABLE IF NOT EXISTS dropped (id INTEGER PRIMARY KEY, day TEXT, ctx TEXT, reason TEXT, seconds REAL, utterances INTEGER,
    at TEXT);
CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY, conv_id INTEGER, who TEXT, what TEXT, due TEXT, quote TEXT,
    state TEXT DEFAULT 'open', created TEXT);
CREATE TABLE IF NOT EXISTS phone_timeline (device TEXT, s TEXT, e TEXT, reason TEXT, detail TEXT, received TEXT,
    PRIMARY KEY (device, s));
CREATE TABLE IF NOT EXISTS teach_skips (utt_id INTEGER PRIMARY KEY, reason TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS utt_edits (id INTEGER PRIMARY KEY, utt_id INTEGER, kind TEXT, original TEXT, emb BLOB,
    parts TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS imports (path TEXT PRIMARY KEY, mtime REAL, chunk_id INTEGER);
CREATE TABLE IF NOT EXISTS meetings (id TEXT PRIMARY KEY, device TEXT, title TEXT, started TEXT, ended TEXT,
    conv_id INTEGER, status TEXT, result TEXT, updated TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS conv_fts USING fts5(conv_id UNINDEXED, topic, people, body,
    tokenize='porter unicode61 remove_diacritics 2');
CREATE INDEX IF NOT EXISTS u_conv ON utterances(conv_id);
CREATE INDEX IF NOT EXISTS u_t0 ON utterances(t0);
CREATE INDEX IF NOT EXISTS s_t0 ON sounds(t0);
CREATE INDEX IF NOT EXISTS c_status ON chunks(status);
-- 2026-10-17: needs_teaching() (archive_pass every ~2 min, ~180 sound files) did 2 full scans per file = ~19 CPU-s a pass
CREATE INDEX IF NOT EXISTS u_chunk ON utterances(chunk_id);
CREATE INDEX IF NOT EXISTS s_chunk ON sounds(chunk_id);
-- _dup_of(): "t0<=?" on u_t0 walked all history (~41 ms an utterance); "t1>=?" on u_t1 reads only the last seconds
CREATE INDEX IF NOT EXISTS u_t1 ON utterances(t1);
"""
MIGRATIONS = [   # columns added after the first version (2026-10-06 afternoon)
    ("utterances", "emb", "BLOB"), ("utterances", "how", "TEXT"), ("utterances", "score", "REAL"),
    ("conversations", "summary_n", "INTEGER"), ("conversations", "mood_text", "TEXT"),
    ("conversations", "per_person", "TEXT"), ("conversations", "signals", "TEXT"),
    ("conversations", "summary_model", "TEXT"),
    ("sounds", "grp", "TEXT"), ("sounds", "source", "TEXT"), ("sounds", "vec", "BLOB"),
    ("chunks", "kind", "TEXT"),
    ("utterances", "media", "TEXT"), ("utterances", "media_text", "TEXT"), ("conversations", "media_note", "TEXT"),
    # 2026-10-06 night: second phone that goes out (wearer), context, privacy gate, two-phone dedupe
    ("chunks", "role", "TEXT"), ("chunks", "lat", "REAL"), ("chunks", "lon", "REAL"), ("chunks", "away", "INTEGER"),
    ("chunks", "cal", "TEXT"), ("chunks", "ctx", "TEXT"), ("chunks", "skew", "INTEGER"), ("chunks", "bat", "INTEGER"),
    ("conversations", "ctx", "TEXT"), ("conversations", "away", "INTEGER"), ("conversations", "lat", "REAL"),
    ("conversations", "lon", "REAL"), ("conversations", "place", "TEXT"), ("conversations", "cal", "TEXT"),
    ("conversations", "marked", "INTEGER"), ("conversations", "device", "TEXT"),
    ("utterances", "device", "TEXT"), ("utterances", "alt_db", "REAL"), ("utterances", "alt_device", "TEXT"),
    ("voice_bank", "device", "TEXT"),
    ("utterances", "lang", "TEXT"), ("marks", "minutes", "INTEGER"),
    ("chunks", "tries", "INTEGER DEFAULT 0"),
    ("chunks", "meet", "TEXT"),                 # 2026-10-14: the phone's meeting id (meeting mode)   # 2026-10-09: requeue_failed() retries environment failures
    # ASR 2.0: the transcript before glossary corrections (only when one changed it) and which model read it,
    # with its suspicion flags (JSON). Old rows stay NULL; nothing historical is rewritten.
    ("utterances", "text_raw", "TEXT"), ("utterances", "asr", "TEXT"),
    # 2026-10-17: word times [[s0, s1, word], ...] (seconds from the line's start; new lines only), and lines made by
    # "split between speakers": split_of = the original line's id, overlap = 1 when they spoke at the same time
    ("utterances", "words", "TEXT"), ("utterances", "split_of", "INTEGER"), ("utterances", "overlap", "INTEGER"),
    # 2026-10-17 (home v2): the day summary's parts, each tied to a conversation: decisions, open questions, topics,
    # highlights (JSON). Old days keep only summary/highlights and are drawn as before.
    ("daily", "detail", "TEXT"),
    # 2026-10-17 (phase 5): what kind of item (promise / agreed / request / decision; NULL = an older task), the line it
    # was said in, how sure that line's name is, and which model proposed it
    ("tasks", "kind", "TEXT"), ("tasks", "utt_id", "INTEGER"), ("tasks", "who_how", "TEXT"), ("tasks", "model", "TEXT"),
    # 2026-10-18 (UX phase 5, meetings on the PC): which side of a call a line came from ("mic" = the user's side,
    # "system" = what the PC played, NULL = not a two-channel recording / not decided); a meeting item's owner, only when
    # it was said (tasks.who stays the line's speaker, as for every other item); what a PC meeting recorded from
    ("utterances", "side", "TEXT"), ("tasks", "owner", "TEXT"), ("meetings", "source", "TEXT"),
    # 2026-10-20: a reminder the user asked for on this item ("YYYY-MM-DDTHH:MM", local time). NULL = never reminded:
    # nothing is reminded on its own, not even a confirmed item; the paired phone delivers it
    ("tasks", "remind_at", "TEXT"),
    # 2026-11-01: a meeting's one line ("what it was about", from its summary) and title_auto = 1 when Shema named it
    # (me_period.fill); a title the user typed has title_auto NULL and is never changed
    ("meetings", "oneline", "TEXT"), ("meetings", "title_auto", "INTEGER"),
]


@contextmanager
def db():
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA journal_mode=WAL")
        with c:
            yield c
    finally:
        c.close()


def migrate():
    with db() as c:
        c.executescript(SCHEMA)
        import memory_index
        c.executescript(memory_index.SCHEMA)
        for table, col, typ in MIGRATIONS:
            have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
            if col not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        cfg = config()
        if cfg.get("owner_name") and not c.execute("SELECT 1 FROM home_people WHERE id=?", (owner_id(),)).fetchone():
            c.execute("INSERT INTO home_people (id, name, created) VALUES (?,?,?)",
                      (owner_id(), str(cfg["owner_name"])[:60], iso(datetime.now())))
        c.execute("UPDATE chunks SET ctx='home', away=0, role='home' WHERE ctx IS NULL")
        c.execute("UPDATE conversations SET ctx='home', away=0 WHERE ctx IS NULL")
        c.execute("UPDATE conversations SET place='בית' WHERE ctx='home' AND place IS NULL")
        c.execute("UPDATE utterances SET device=(SELECT device FROM chunks WHERE chunks.id=utterances.chunk_id) "
                  "WHERE device IS NULL")
        c.execute("UPDATE voice_bank SET device=(SELECT device FROM utterances WHERE utterances.id=voice_bank.utt_id) "
                  "WHERE device IS NULL AND utt_id IS NOT NULL")


def config():
    HOME.mkdir(parents=True, exist_ok=True)
    if CONFIG.exists():
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    cfg = {"token": secrets.token_urlsafe(24), "audio_days": AUDIO_DAYS, "paused_until": None, "audio_policy": "archive",
           "owner": OWNER}
    CONFIG.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    return cfg


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]


_plan_ready = False


def plan_init():
    """Shema Pro (server/plan.py) for this data folder; a scratch folder (SHEMA_DATA / HOME_DATA) keeps its own trial"""
    global _plan_ready
    import plan
    plan.init(HOME, registry=not (os.environ.get("SHEMA_DATA") or os.environ.get("HOME_DATA")))
    _plan_ready = True


def plan_allowed():
    import plan
    if not _plan_ready:
        plan_init()
    return plan.allowed()


def plan_info():
    import plan
    if not _plan_ready:
        plan_init()
    return plan.info()


def log(msg):
    line = time.strftime("[%H:%M:%S] ") + msg
    try:
        print(line, flush=True)
    except Exception:     # pythonw: no stdout
        pass
    try:                  # the windowless service has no console: keep a log file
        lp = HOME / "listener.log"
        if lp.exists() and lp.stat().st_size > 5_000_000:
            lp.replace(HOME / "listener.log.1")
        with open(lp, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d ") + line + "\n")
    except Exception:
        pass


# Failures that are the machine's fault, not the recording's: retry them (<= 3 tries per chunk).
ENV_ERRORS = ("Application Control policy", "filename or extension is too long", "DLL load failed",
              "CUDA out of memory", "CUDA error", "Errno 22", "WinError 206")
_last_requeue = 0.0


def requeue_failed(force=False):
    """status='failed' with an environment error, file still there, tries<3 -> back to 'new' (tries+1).
    Runs at start-up and at most hourly from idle()."""
    global _last_requeue
    if not force and time.time() - _last_requeue < 3600:
        return 0
    _last_requeue = time.time()
    n = 0
    with db() as c:
        rows = c.execute("SELECT id, file, error, COALESCE(tries,0) t FROM chunks WHERE status='failed' "
                         "AND COALESCE(tries,0)<3 AND file IS NOT NULL").fetchall()
        for r in rows:
            if any(k in (r["error"] or "") for k in ENV_ERRORS) and os.path.exists(r["file"]):
                c.execute("UPDATE chunks SET status='new', error=NULL, tries=? WHERE id=?", (r["t"] + 1, r["id"]))
                n += 1
    if n:
        log(f"requeue_failed: {n} chunks back to 'new'")
    return n


# ------------------------------------------------------------------ people + voice bank
_names_cache = None


def known_names():
    """Optional: person_id -> {"name": ...} from voice/names.json in the data folder ({} when missing)."""
    global _names_cache
    if _names_cache is None:
        try:
            _names_cache = json.load(open(VOICE / "names.json", encoding="utf-8"))
        except (OSError, ValueError):
            _names_cache = {}
    return _names_cache


def name_of(c, pid):
    if not pid:
        return None
    if pid == "__tv__":
        return "טלוויזיה"
    r = c.execute("SELECT name FROM home_people WHERE id=?", (pid,)).fetchone()
    return r["name"] if r else (known_names().get(pid) or {}).get("name") or pid


def bank(c, device=None):
    """speaker -> [centroid of the user-labelled phone utterances] (+ a second centroid made only of
    this phone's samples: a phone in a pocket does not sound like a phone on the shelf).
    Lines taught from phone calls (device CALL_DEVICE) only make the second centroid when device=CALL_DEVICE:
    a voice through the phone network does not sound like the same voice in the room."""
    out, per_dev = {}, {}
    for r in c.execute("SELECT speaker, vec, device FROM voice_bank"):
        v = np.frombuffer(r["vec"], dtype=np.float32)
        if r["device"] != CALL_DEVICE:
            out.setdefault(r["speaker"], []).append(v)
        if device and r["device"] == device:
            per_dev.setdefault(r["speaker"], []).append(v)
    res = {}
    for s in list(out) + [k for k in per_dev if k not in out]:
        res[s] = []
        for vs in (out.get(s), per_dev.get(s)):
            if vs:
                m = np.mean(vs, axis=0)
                res[s].append(m / (np.linalg.norm(m) + 1e-9))
    return res


# ------------------------------------------------------------------ phone calls (the dialer's own recordings)
CALL_PREFIX = "📞 שיחה עם "     # the phone app titles every imported call recording this way (cal)
CALL_DEVICE = "call"            # voice_bank rows taught from call lines


def call_contact(cal):
    """The contact name of a call conversation (from the recording's file name), else None."""
    if cal and cal.startswith(CALL_PREFIX):
        return cal[len(CALL_PREFIX):].strip() or None
    return None


def owner_id():
    return config().get("owner") or OWNER


def household():
    """The owner + config.json "household" (person ids that are always voice candidates)."""
    return list(dict.fromkeys([owner_id()] + list(config().get("household") or [])))


def owner_enrolled(c, device):
    """How many voice samples of the owner exist for this phone (the wearer phone only records away
    from home once this is >= OWNER_MIN_SAMPLES)."""
    return c.execute("SELECT count(*) FROM voice_bank WHERE speaker=? AND device=?", (owner_id(), device)).fetchone()[0]


def extra_names(c):
    return {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM home_people")}


def people_list(c):
    """For the "who is speaking?" menu: the owner / household first, then everyone heard or added."""
    try:
        prints = json.load(open(VOICE / "voiceprints.json", encoding="utf-8"))["prints"]
    except (OSError, ValueError):
        prints = []
    seen, out = set(), []

    def add(pid, group):
        if pid and pid not in seen:
            seen.add(pid)
            out.append({"id": pid, "name": name_of(c, pid), "group": group})
    for pid in household():
        add(pid, "בית")
    for r in c.execute("SELECT speaker, count(*) AS n FROM utterances WHERE speaker IS NOT NULL "
                       "GROUP BY speaker ORDER BY n DESC"):
        add(r["speaker"], "נשמעו")
    for r in c.execute("SELECT id FROM home_people ORDER BY created"):
        add(r["id"], "נוספו")
    for p in prints:
        add(p["person_id"], "מוכנים מראש")
    return out


TV = "__tv__"


# 2026-10-12: short lines. Against the voice bank alone a 0.6-1 s line is named 7-8% of the time; scored also
# against the lines of the SAME conversation already named (same phone, room and day) 23-25% are named at the
# same ~97% precision (1,437 clips cut from lines of known speakers). Shown as "כנראה" (how='conv'), never taught
# into the voice bank, never used as an anchor, and re-checked whenever the conversation or the bank changes.
CONV_W, CONV_MIN, CONV_MARGIN, CONV_BANK_MIN, CONV_ANCHOR_S = 0.7, 0.45, 0.12, 0.35, 1.5


def conv_context_names(c, cid, cands):
    """Name the unnamed lines of conversation cid from its own named lines + the bank. -> lines changed."""
    rows = c.execute("SELECT id, speaker, seconds, emb, how FROM utterances WHERE conv_id=? AND emb IS NOT NULL "
                     "AND media IS NULL", (cid,)).fetchall()
    anchors = {}
    for r in rows:
        if r["speaker"] and r["speaker"] != TV and r["how"] in ("user", "voice") and (r["seconds"] or 0) >= CONV_ANCHOR_S:
            anchors.setdefault(r["speaker"], []).append(np.frombuffer(r["emb"], dtype=np.float32))
    changed, names = 0, {}
    for r in rows:
        if r["how"] not in (None, "conv") or (r["how"] is None and r["speaker"]):
            continue
        new, s1 = None, None
        if anchors and cands:
            x = np.frombuffer(r["emb"], dtype=np.float32)
            bank = {p: max(float(x @ v) for v in vs) for p, vs in cands.items()}
            top = max(bank, key=bank.get)
            if top != TV:
                sc = {}
                for p, b in bank.items():
                    if p == TV:
                        continue
                    a = sorted((float(x @ v) for v in anchors.get(p, ())), reverse=True)[:3]
                    sc[p] = (1 - CONV_W) * b + CONV_W * (sum(a) / len(a) if a else b - 0.15)
                o = sorted(sc.items(), key=lambda kv: -kv[1])
                s1, s2 = o[0][1], (o[1][1] if len(o) > 1 else -1.0)
                if o[0][0] == top and bank[top] >= CONV_BANK_MIN and s1 >= CONV_MIN and s1 - s2 >= CONV_MARGIN:
                    new = top
        if new == r["speaker"]:
            continue
        if new:
            if new not in names:
                names[new] = name_of(c, new)
            changed += c.execute("UPDATE utterances SET speaker=?, name=?, how='conv', score=? WHERE id=? "
                                 "AND (how IS NULL OR how='conv')", (new, names[new], round(s1, 3), r["id"])).rowcount
        else:
            changed += c.execute("UPDATE utterances SET speaker=NULL, name=NULL, how=NULL, score=NULL WHERE id=? "
                                 "AND how='conv'", (r["id"],)).rowcount
    return changed


# 2026-10-12: a phone call has two sides: the owner and the contact named in the recording's file name.
# Measured on 60 home conversations pushed through a call codec (AMR-WB/NB + the dialer's mp3, 589 lines):
# the bank rule names 4% of call lines. Contact's voice known (after the user marks them once): owner vs contact,
# 64% named at ~98%. Contact's voice unknown: "clearly the owner" / "clearly not the owner = the contact", 17-34%
# named at 98-100% (grows as the owner's call voice is taught). how='call', shown "לפי השיחה".
CALL_SEED, CALL_HI, CALL_LO = 0.55, 0.50, 0.15          # contact's voice unknown
CALL_PSEED, CALL_MARGIN, CALL_MIN = 0.45, 0.15, 0.25    # contact's voice known


def call_names(c, cid, contact, cands=None):
    """Name the lines of call conversation cid: the owner or the contact. -> lines changed."""
    O = owner_id()
    cands = cands if cands is not None else current_cands(c, CALL_DEVICE)
    m = c.execute("SELECT speaker FROM call_contacts WHERE contact=?", (contact,)).fetchone()
    P = m["speaker"] if m else None
    if O not in cands:
        return 0
    rows = [dict(r) for r in c.execute("SELECT id, speaker, name, seconds, emb, how FROM utterances WHERE conv_id=? "
                                       "AND emb IS NOT NULL AND media IS NULL", (cid,))]
    known = P in cands
    for r in rows:
        r["x"] = np.frombuffer(r["emb"], dtype=np.float32)
        r["bo"] = max(float(r["x"] @ v) for v in cands[O])
        r["bp"] = max(float(r["x"] @ v) for v in cands[P]) if known else None
        r["fixed"] = r["how"] in ("user", "voice")

    def long_(r):
        return (r["seconds"] or 0) >= 1.5
    seeds = [r for r in rows if (r["fixed"] and r["speaker"] == O) or
             (not r["fixed"] and long_(r) and r["bo"] >= (CALL_PSEED if known else CALL_SEED)
              and (not known or r["bo"] - r["bp"] >= CALL_MARGIN))]
    pseeds = [r for r in rows if (r["fixed"] and P and r["speaker"] == P) or
              (known and not r["fixed"] and long_(r) and r["bp"] >= CALL_PSEED and r["bp"] - r["bo"] >= CALL_MARGIN)]

    def score(r, b, ss):
        a = sorted((float(r["x"] @ s["x"]) for s in ss if s["id"] != r["id"]), reverse=True)[:2]
        return 0.3 * b + 0.7 * (sum(a) / len(a)) if a else b
    pname = name_of(c, P) if P else contact
    changed = 0
    for r in rows:
        if r["fixed"] or r["how"] not in (None, "call", "conv"):
            continue
        so = score(r, r["bo"], seeds)
        new, sc = "?", None
        if known:
            sp = score(r, r["bp"], pseeds)
            if so - sp >= CALL_MARGIN and so >= CALL_MIN:
                new, sc = O, so
            elif sp - so >= CALL_MARGIN and sp >= CALL_MIN:
                new, sc = P, sp
        elif so >= CALL_HI:
            new, sc = O, so
        elif so <= CALL_LO:
            new, sc = P, so                              # P None: the contact is not a known person yet
        if new == "?":
            if r["how"] in ("call", "conv"):
                changed += c.execute("UPDATE utterances SET speaker=NULL, name=NULL, how=NULL, score=NULL WHERE id=?",
                                     (r["id"],)).rowcount
            continue
        nm = name_of(c, O) if new == O else pname
        if (r["speaker"], r["name"], r["how"]) == (new, nm, "call"):
            continue
        changed += c.execute("UPDATE utterances SET speaker=?, name=?, how='call', score=? WHERE id=? "
                             "AND (how IS NULL OR how IN ('call','conv'))", (new, nm, round(sc, 3), r["id"])).rowcount
    return changed


def names_by_context(c, cid, cands=None, call_cands=None):
    """Context naming for one conversation: a call (two sides) or a conversation in the room."""
    cv = c.execute("SELECT cal FROM conversations WHERE id=?", (cid,)).fetchone()
    contact = call_contact(cv["cal"]) if cv else None
    if contact:
        return call_names(c, cid, contact, call_cands)
    return conv_context_names(c, cid, cands if cands is not None else current_cands(c))


def person_id(c, new_name):
    """A typed name -> that person's id (a known name is reused, else a new person is added)."""
    new_name = new_name.strip()[:60]
    hit = next((pid for pid, d in known_names().items() if (d or {}).get("name") == new_name), None)
    hit = hit or (c.execute("SELECT id FROM home_people WHERE name=?", (new_name,)).fetchone() or [None])[0]
    if not hit:
        hit = "home_" + secrets.token_hex(4)
        c.execute("INSERT INTO home_people (id, name, created) VALUES (?,?,?)", (hit, new_name, iso(datetime.now())))
    return hit


def words_json(u):
    """The line's word times, relative to its own start: [[s0, s1, word], ...] (None for TV / music lines)."""
    ws = u.get("words") or []
    if u.get("media") or not ws:
        return None
    return json.dumps([[round(w[0] - u["t0"], 2), round(w[1] - u["t0"], 2), str(w[2]).strip()] for w in ws if str(w[2]).strip()],
                      ensure_ascii=False)


# ------------------------------------------------------------------ split one line between speakers (2026-10-17)
SPLIT_COLS = ("t0", "t1", "seconds", "speaker", "name", "text", "how", "score", "split_of", "overlap", "words")


def split_times(u, n_tokens, cuts):
    """Token cut positions -> [(start s, end s, exact)] relative to the line's start. With word times whose count
    matches the line's words the cuts follow the audio; otherwise the time is shared by the length of the text
    (marked not exact). A glossary correction can change the words, so the counts are checked."""
    dur = max(0.01, (datetime.fromisoformat(u["t1"]) - datetime.fromisoformat(u["t0"])).total_seconds())
    bounds = [0] + list(cuts) + [n_tokens]
    ws = None
    try:
        ws = json.loads(u["words"]) if u["words"] else None
    except ValueError:
        ws = None
    if ws and len(ws) == n_tokens:
        return [(ws[a][0] if a else 0.0, ws[b - 1][1] if b < n_tokens else dur, True) for a, b in zip(bounds, bounds[1:])]
    toks = (u["text"] or "").split()
    lens = [len(t) + 1 for t in toks]
    tot = sum(lens) or 1
    at = lambda k: round(dur * sum(lens[:k]) / tot, 2)   # noqa: E731
    return [(at(a), at(b), False) for a, b in zip(bounds, bounds[1:])]


def split_utterance(utt_id, cuts, who, overlap=False):
    """One line -> consecutive parts, each with its own person (or unknown). cuts = word positions where a new part
    starts; who = one entry per part: {"speaker": id} / {"new_name": name} / {} (unknown).
    overlap = they spoke at the same time: every part keeps the whole time span (a split of the words alone does not
    tell when each one spoke). Nothing is lost: the original line (with its voice vector) is kept in utt_edits and
    "unsplit" brings it back. The parts carry no voice vector (the audio is mixed), so they do not teach voices."""
    with db() as c:
        u = c.execute("SELECT * FROM utterances WHERE id=?", (utt_id,)).fetchone()
        if not u:
            return {"ok": False, "msg": "no such utterance"}
        if u["split_of"]:
            return {"ok": False, "msg": "השורה הזו כבר פוצלה. בטל את הפיצול ופצל מחדש."}
        toks = (u["text"] or "").split()
        cuts = sorted({int(k) for k in cuts if 0 < int(k) < len(toks)})
        if not cuts or len(who) != len(cuts) + 1:
            return {"ok": False, "msg": "צריך לפחות שני חלקים, ואדם (או לא ידוע) לכל חלק"}
        times = split_times(u, len(toks), cuts)
        bounds = [0] + cuts + [len(toks)]
        start = datetime.fromisoformat(u["t0"])
        dur = (datetime.fromisoformat(u["t1"]) - start).total_seconds()
        try:
            ws = json.loads(u["words"]) if u["words"] else None
        except ValueError:
            ws = None
        orig = {k: u[k] for k in u.keys() if k != "emb"}
        orig["_bank"] = [[r["speaker"], r["device"]] for r in c.execute("SELECT speaker, device FROM voice_bank WHERE utt_id=?", (utt_id,))]
        ids, parts = [], []
        for i, ((a, b), (s0, s1, exact), w) in enumerate(zip(zip(bounds, bounds[1:]), times, who)):
            spk = w.get("speaker") or (person_id(c, w["new_name"]) if (w.get("new_name") or "").strip() else None)
            if spk in (TV, "__person__"):
                spk = None
            if overlap:
                s0, s1 = 0.0, dur
            pw = None
            if ws and len(ws) == len(toks):
                pw = json.dumps([[round(x[0] - s0, 2), round(x[1] - s0, 2), x[2]] for x in ws[a:b]], ensure_ascii=False)
            row = {"t0": iso(start + timedelta(seconds=s0)), "t1": iso(start + timedelta(seconds=max(s1, s0 + 0.05))),
                   "seconds": round(max(s1 - s0, 0.05), 2), "speaker": spk, "name": name_of(c, spk) if spk else None,
                   "text": " ".join(toks[a:b]), "how": "user" if spk else None, "score": None,
                   "split_of": utt_id, "overlap": 1 if overlap else 0, "words": pw}
            if i == 0:
                c.execute(f"UPDATE utterances SET {', '.join(k + '=?' for k in SPLIT_COLS)}, emb=NULL WHERE id=?",
                          [row[k] for k in SPLIT_COLS] + [utt_id])
                ids.append(utt_id)
            else:
                keep = ("chunk_id", "conv_id", "device", "lang", "alt_db", "alt_device", "asr")
                cols = list(SPLIT_COLS) + list(keep)
                ids.append(c.execute(f"INSERT INTO utterances ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                                     [row[k] for k in SPLIT_COLS] + [u[k] for k in keep]).lastrowid)
            parts.append(dict(row, id=ids[-1], exact=exact))
        c.execute("DELETE FROM voice_bank WHERE utt_id=?", (utt_id,))          # a mixed voice teaches nobody
        c.execute("INSERT INTO utt_edits (utt_id, kind, original, emb, parts, at) VALUES (?,?,?,?,?,?)",
                  (utt_id, "split", json.dumps(orig, ensure_ascii=False), u["emb"], json.dumps(ids), iso(datetime.now())))
        cid = u["conv_id"]
    if cid:
        refresh_people(cid)
    log(f"split: utterance {utt_id} -> {ids}{' (overlap)' if overlap else ''}")
    return {"ok": True, "ids": ids, "parts": parts, "exact": all(p["exact"] for p in parts)}


def unsplit_utterance(utt_id):
    """Undo a split: any part's id (or the original's) -> the original line comes back as it was."""
    with db() as c:
        u = c.execute("SELECT id, split_of FROM utterances WHERE id=?", (utt_id,)).fetchone()
        oid = (u["split_of"] or u["id"]) if u else utt_id
        e = c.execute("SELECT * FROM utt_edits WHERE utt_id=? AND kind='split' ORDER BY id DESC LIMIT 1", (oid,)).fetchone()
        if not e:
            return {"ok": False, "msg": "no split to undo"}
        orig = json.loads(e["original"])
        for pid in json.loads(e["parts"]):
            if pid != oid:
                c.execute("DELETE FROM utterances WHERE id=? AND split_of=?", (pid, oid))
        bank_rows = orig.pop("_bank", [])
        cols = [k for k in orig if k != "id"]
        c.execute(f"UPDATE utterances SET {', '.join(k + '=?' for k in cols)}, emb=? WHERE id=?",
                  [orig[k] for k in cols] + [e["emb"], oid])
        if e["emb"] is not None:                                 # what this line taught before the split, as it was
            for spk, dev in bank_rows:
                c.execute("INSERT INTO voice_bank (speaker, utt_id, vec, created, device) VALUES (?,?,?,?,?)",
                          (spk, oid, e["emb"], iso(datetime.now()), dev))
        c.execute("DELETE FROM utt_edits WHERE id=?", (e["id"],))
        cid = orig.get("conv_id")
    if cid:
        refresh_people(cid)
    log(f"unsplit: utterance {oid} restored")
    return {"ok": True, "id": oid}


def label(utt_id, speaker=None, new_name=None):
    """The user says who spoke one utterance -> voice bank -> re-score unnamed utterances.
    speaker "__tv__" = "this is the TV": the words leave the transcript, the voice teaches the TV filter.
    speaker "__person__" = "not TV": the utterance goes back to the transcript as an unnamed person."""
    from home_analyze import SIM_MIN, MARGIN, best_two
    with db() as c:
        u = c.execute("SELECT * FROM utterances WHERE id=?", (utt_id,)).fetchone()
        if not u:
            return {"ok": False, "msg": "no such utterance"}
        if new_name:
            speaker = person_id(c, new_name)
        if not speaker:
            return {"ok": False, "msg": "no speaker"}
        if speaker == "__person__":
            c.execute("UPDATE utterances SET media=NULL, text=coalesce(nullif(text,''), media_text, ''), how=NULL "
                      "WHERE id=?", (utt_id,))
            c.execute("DELETE FROM voice_bank WHERE utt_id=? AND speaker=?", (utt_id, TV))
            return {"ok": True, "speaker": None, "name": "לא טלוויזיה", "renamed": 0}
        if speaker == TV:
            c.execute("UPDATE utterances SET speaker=NULL, name=NULL, how='user', media='טלוויזיה', "
                      "media_text=coalesce(media_text, text), text='' WHERE id=?", (utt_id,))
            c.execute("DELETE FROM voice_bank WHERE utt_id=?", (utt_id,))
            if u["emb"] is not None:
                c.execute("INSERT INTO voice_bank (speaker, utt_id, vec, created, device) VALUES (?,?,?,?,?)",
                          (TV, utt_id, u["emb"], iso(datetime.now()), u["device"]))
            name = "טלוויזיה"
        else:
            name = name_of(c, speaker)
        if speaker != TV:
            c.execute("UPDATE utterances SET speaker=?, name=?, how='user', score=NULL, media=NULL, "
                      "text=coalesce(nullif(text,''), media_text, '') WHERE id=?", (speaker, name, utt_id))
            c.execute("DELETE FROM voice_bank WHERE utt_id=?", (utt_id,))
            cv = c.execute("SELECT cal FROM conversations WHERE id=?", (u["conv_id"],)).fetchone() if u["conv_id"] else None
            contact = call_contact(cv["cal"]) if cv else None
            if u["emb"] is not None:
                c.execute("INSERT INTO voice_bank (speaker, utt_id, vec, created, device) VALUES (?,?,?,?,?)",
                          (speaker, utt_id, u["emb"], iso(datetime.now()), CALL_DEVICE if contact else u["device"]))
            if contact and speaker != owner_id():          # "אבא" in the phone's contacts is this person
                c.execute("INSERT OR REPLACE INTO call_contacts (contact, speaker, created) VALUES (?,?,?)",
                          (contact, speaker, iso(datetime.now())))
        # re-score: everything unnamed (and machine-named) from the last RESCORE_DAYS days
        cands = current_cands(c)
        since = iso(datetime.now() - timedelta(days=RESCORE_DAYS))
        changed = 0
        if len(cands) >= 1:
            rows = c.execute("SELECT id, speaker, emb, side FROM utterances WHERE t0>=? AND emb IS NOT NULL "
                             "AND coalesce(how,'') != 'user' AND media IS NULL", (since,)).fetchall()
            for r in rows:
                x = np.frombuffer(r["emb"], dtype=np.float32)
                best, s1, s2 = best_two(x, cands)
                new = best if (s1 >= SIM_MIN and s1 - s2 >= MARGIN) else None
                if new == owner_id() and r["side"] == "system":
                    new = None                             # the user's own voice never comes from the other side of a call
                if new == TV:
                    c.execute("UPDATE utterances SET speaker=NULL, name=NULL, how='voice', media='טלוויזיה', "
                              "media_text=text, text='' WHERE id=?", (r["id"],))
                    changed += 1
                    continue
                if new != r["speaker"] and (new or r["speaker"] is None):
                    if new:
                        c.execute("UPDATE utterances SET speaker=?, name=?, how='voice', score=? WHERE id=?",
                                  (new, name_of(c, new), round(s1, 3), r["id"]))
                        changed += 1
        convs = [r[0] for r in c.execute("SELECT DISTINCT conv_id FROM utterances WHERE t0>=? AND conv_id IS NOT NULL", (since,))]
        call_cands = current_cands(c, CALL_DEVICE)
        for cid in convs:                                  # short lines / calls: the conversation's own named lines
            changed += names_by_context(c, cid, cands, call_cands)
        taught = {name_of(c, r["speaker"]): r["n"] for r in
                  c.execute("SELECT speaker, count(*) AS n FROM voice_bank GROUP BY speaker")}
    for cid in convs:                                      # names in the conversation cards follow
        refresh_people(cid)
    retention(force=True)
    log(f"label: utterance {utt_id} = {name}; {changed} more utterances re-named")
    return {"ok": True, "speaker": speaker, "name": name, "renamed": changed, "taught": taught}


SOUND_SIM = 0.80        # CLAP cosine to a taught sound (home_sounds.BANK_MIN_SIM)


def sound_bank(c):
    return [(r["tag"], np.frombuffer(r["vec"], dtype=np.float32)) for r in c.execute("SELECT tag, vec FROM sound_bank")]


def label_sound(sound_id, tag):
    """The user names a sound ("הפעמון שלנו", "מקרר"). Its CLAP vector joins the sound bank and every
    sound of the last RESCORE_DAYS days that is close enough gets the same name."""
    tag = (tag or "").strip()[:40]
    if not tag:
        return {"ok": False, "msg": "no name"}
    with db() as c:
        r = c.execute("SELECT * FROM sounds WHERE id=?", (sound_id,)).fetchone()
        if not r:
            return {"ok": False, "msg": "no such sound"}
        c.execute("UPDATE sounds SET tag=?, grp='לימדת', source='user' WHERE id=?", (tag, sound_id))
        c.execute("DELETE FROM sound_bank WHERE sound_id=?", (sound_id,))
        renamed = 0
        if r["vec"] is not None:
            c.execute("INSERT INTO sound_bank (tag, sound_id, vec, created) VALUES (?,?,?,?)",
                      (tag, sound_id, r["vec"], iso(datetime.now())))
            v = np.frombuffer(r["vec"], dtype=np.float32)
            since = iso(datetime.now() - timedelta(days=RESCORE_DAYS))
            for o in c.execute("SELECT id, vec FROM sounds WHERE t0>=? AND vec IS NOT NULL AND id!=? "
                               "AND coalesce(source,'') != 'user'", (since, sound_id)).fetchall():
                if float(np.frombuffer(o["vec"], dtype=np.float32) @ v) >= SOUND_SIM:
                    c.execute("UPDATE sounds SET tag=?, grp='לימדת', source='taught' WHERE id=?", (tag, o["id"]))
                    renamed += 1
    log(f"sound {sound_id} = {tag}; {renamed} similar sounds renamed")
    retention(force=True)
    return {"ok": True, "tag": tag, "renamed": renamed}


def sounds_day(c, day):
    rows = [dict(r) for r in c.execute("SELECT id, conv_id, t0, t1, tag, grp, score, source, vec IS NOT NULL AS teachable "
                                       "FROM sounds WHERE substr(t0,1,10)=? ORDER BY t0", (day,))]
    counts = {}
    for r in rows:
        k = (r["tag"], r["grp"] or "")
        counts[k] = counts.get(k, 0) + 1
    tags = sorted(({"tag": t, "group": g, "n": n} for (t, g), n in counts.items()), key=lambda x: -x["n"])
    known = sorted({r["tag"] for r in c.execute("SELECT DISTINCT tag FROM sounds WHERE tag != 'צליל לא מזוהה'")})
    return {"day": day, "events": rows, "tags": tags, "known_tags": known}


def current_cands(c, device=None):
    """Optional prepared voiceprints for this year + everything the user taught (phone voice bank);
    device=CALL_DEVICE adds the voices taught from phone calls."""
    import voice_speakers as VS
    try:
        meta = json.load(open(VOICE / "voiceprints.json", encoding="utf-8"))["prints"]
        vecs = np.load(VOICE / "voiceprints.npz")["vecs"]
    except (OSError, ValueError):
        meta, vecs = [], []
    by = {}
    for p, v in zip(meta, vecs):
        by.setdefault(p["person_id"], []).append((p, v))
    cands = {}
    for pid in household():
        if pid in by:
            v = VS.print_for(by[pid], datetime.now().year)
            if v is not None:
                cands[pid] = [v]
    for pid, vs in bank(c, device).items():
        cands.setdefault(pid, []).extend(vs)
    return cands


TEACH_GOAL = 10          # smart teaching: sentences per day worth the user's time
TEACH_SCAN = 20000       # unnamed lines looked at, newest first (the whole archive in practice; cached)
_TEACH_CACHE = {}


def teach_candidates(c):
    """Every line smart teaching would ask about, best first: [(score, row, guess, s1, s2, unit vector)], and how many
    were left out as "two voices equally close". The home screen's "voices to teach" count is the length of this list,
    so it never promises lines the teaching screen will not show. Left out: shorter than 1.5 s or 3 words, TV, marked
    "several speakers / unclear", or two known voices equally close (a mix). A line no known voice is close to is a
    new person: asked without a guess. Before any voice is known every
    clear line counts, chosen by length (otherwise a new user could never start). Cached until something changes."""
    from home_analyze import best_two
    key = tuple(c.execute("SELECT (SELECT max(id) FROM utterances), (SELECT count(*) FROM utterances WHERE speaker IS NULL), "
                          "(SELECT count(*) FROM voice_bank), (SELECT count(*) FROM teach_skips)").fetchone())
    if _TEACH_CACHE.get("key") == key and time.time() - _TEACH_CACHE.get("at", 0) < 600:
        return _TEACH_CACHE["val"]
    cands = current_cands(c)
    taught = {r["speaker"]: r["n"] for r in c.execute("SELECT speaker, count(*) AS n FROM voice_bank GROUP BY speaker")}
    rows = c.execute("SELECT id, t0, seconds, text, conv_id, emb FROM utterances WHERE speaker IS NULL AND media IS NULL "
                     "AND emb IS NOT NULL AND seconds >= 1.5 AND id NOT IN (SELECT utt_id FROM teach_skips) "
                     "ORDER BY t0 DESC LIMIT ?", (TEACH_SCAN,)).fetchall()
    scored, ambiguous = [], 0
    for r in rows:
        words = len((r["text"] or "").split())
        if words < 3:
            continue
        x = np.frombuffer(r["emb"], dtype=np.float32)
        size = min(1.0, r["seconds"] / 4.0) * min(1.0, words / 6.0)
        if not cands:                                       # nobody known yet: the clearest long lines first
            scored.append((size, r, None, 0.0, 0.0, x / (np.linalg.norm(x) + 1e-9)))
            continue
        b, s1, s2 = best_two(x, cands)
        if b == "__tv__" and s1 >= 0.25:
            continue
        if s1 < 0.25:                                       # nobody known sounds like it: a new person, worth asking
            scored.append((0.55 + 0.2 * size, r, None, 0.0, 0.0, x / (np.linalg.norm(x) + 1e-9)))
            continue
        margin = s1 - s2
        if margin < 0.04:                                   # two known voices equally close: likely a mix, not worth learning
            ambiguous += 1
            continue
        need = 1.0 / (1.0 + taught.get(b, 0)) ** 0.5
        score = 0.5 * need + 0.3 * min(1.0, margin / 0.12) + 0.2 * size
        scored.append((score, r, b, s1, s2, x / (np.linalg.norm(x) + 1e-9)))
    scored.sort(key=lambda t: -t[0])
    _TEACH_CACHE.update(key=key, at=time.time(), val=(scored, ambiguous))
    return scored, ambiguous


def teach_count(c, day=None):
    """The number shown on the home screens (PC tab, phone "מי זה?", the day's brief)."""
    scored = teach_candidates(c)[0]
    return len(scored) if day is None else sum(1 for t in scored if (t[1]["t0"] or "").startswith(day))


def teach_queue(c, limit=40, mode="smart"):
    """What to ask the user. mode "smart" (default): TEACH_GOAL sentences that teach the most, chosen by
      * need      -- the guessed person has few taught examples (3-5 per person already help a lot),
      * clarity   -- one person clearly closest (margin over the runner-up); sentences where two household voices
                     score the same (probably two people talking together) are left out, so no mixed voice is learnt,
      * length    -- long enough, several words,
      * variety   -- not near-duplicates, at most 4 per guessed person and 2 per conversation.
    mode "all": every unnamed sentence, newest first (the old list). Sentences marked "several speakers / unclear"
    never come back in smart mode."""
    from home_analyze import best_two
    taught = {r["speaker"]: r["n"] for r in c.execute("SELECT speaker, count(*) AS n FROM voice_bank GROUP BY speaker")}
    taught_names = {name_of(c, k): v for k, v in taught.items()}
    today = datetime.now().strftime("%Y-%m-%d")
    done_today = c.execute("SELECT count(*) FROM voice_bank WHERE substr(created,1,10)=?", (today,)).fetchone()[0]
    left = c.execute("SELECT count(*) FROM utterances WHERE speaker IS NULL AND media IS NULL AND emb IS NOT NULL "
                     "AND seconds >= 1.2").fetchone()[0]

    def card(r, best=None, s1=0.0, s2=0.0):
        d = {k: r[k] for k in ("id", "t0", "seconds", "text", "conv_id")}
        if best is not None:
            d.update(guess=best, guess_name=("📺 טלוויזיה" if best == "__tv__" else name_of(c, best)),
                     guess_sim=round(s1, 3), guess_margin=round(s1 - s2, 3))
        return d

    if mode == "all":
        rows = c.execute("SELECT id, t0, seconds, text, conv_id, emb FROM utterances WHERE speaker IS NULL AND media IS NULL "
                         "AND emb IS NOT NULL AND seconds >= 1.2 ORDER BY t0 DESC LIMIT ?", (limit,)).fetchall()
        out, cands = [], current_cands(c)
        for r in rows:
            if cands:
                b, s1, s2 = best_two(np.frombuffer(r["emb"], dtype=np.float32), cands)
                out.append(card(r, b, s1, s2))
            else:
                out.append(card(r))
        return {"items": out, "left": left, "taught": taught_names, "mode": "all", "goal": TEACH_GOAL, "done_today": done_today}

    scored, ambiguous = teach_candidates(c)
    picks, per_guess, per_conv = [], {}, {}
    new_cap = 4 if any(t[2] is not None for t in scored) else TEACH_GOAL     # new voices: 4 a batch beside the guessed ones
    for score, r, b, s1, s2, xn in scored:
        if len(picks) >= max(limit, TEACH_GOAL) or len(picks) >= TEACH_GOAL:
            break
        if per_guess.get(b or "__new__", 0) >= (4 if b else new_cap) or per_conv.get(r["conv_id"], 0) >= 2:
            continue
        if any(float(np.dot(xn, p[5])) >= 0.93 for p in picks):          # near-duplicate of one already chosen
            continue
        picks.append((score, r, b, s1, s2, xn))
        per_guess[b or "__new__"] = per_guess.get(b or "__new__", 0) + 1
        per_conv[r["conv_id"]] = per_conv.get(r["conv_id"], 0) + 1
    out = [card(r, b, s1, s2) if b is not None else card(r) for _, r, b, s1, s2, _ in picks]
    # left = what smart teaching can still ask about (the same number the home screen shows), not every unnamed line:
    # the screen keeps asking batch after batch while it is above zero, and says "finished" at zero
    return {"items": out, "left": len(scored), "more": len(scored) > len(out), "unnamed": left,
            "taught": taught_names, "mode": "smart", "goal": TEACH_GOAL, "done_today": done_today,
            "skipped_ambiguous": ambiguous,
            "need": {name_of(c, k): v for k, v in taught.items() if not k.startswith("__")}}


WHO_VOICE_MIN, WHO_VOICE_NEAR, WHO_CONV_MIN, WHO_MAX = 0.30, 0.07, 0.20, 3   # near: measured 2026-10-17 on 180 taught lines (left out): right person shown 86%, 1.45 names on average


def J0(s):
    try:
        return json.loads(s) if s else None
    except ValueError:
        return None


def who_cands(c, utt_id):
    """2026-10-17 "מי אמר את זה?": at most WHO_MAX people worth one tap, each with why ("voice" = the voice is close to
    what was taught; "conv" = already named in this conversation AND the voice does not contradict it). A name heard in
    the text or a line next to it is never a reason by itself. No candidate when nothing is close: the screen then
    offers only the name field. The similarity is not a calibrated probability, so the screen shows no number."""
    from home_analyze import SIM_MIN, MARGIN
    u = c.execute("SELECT id, conv_id, t0, t1, speaker, how, emb, split_of, overlap, words FROM utterances WHERE id=?",
                  (utt_id,)).fetchone()
    if not u:
        return {"ok": False, "msg": "no such utterance"}
    cv = c.execute("SELECT cal FROM conversations WHERE id=?", (u["conv_id"],)).fetchone() if u["conv_id"] else None
    call = bool(cv and call_contact(cv["cal"]))
    sims = {}
    if u["emb"] is not None:
        x = np.frombuffer(u["emb"], dtype=np.float32)
        for pid, vs in current_cands(c, CALL_DEVICE if call else None).items():
            if pid != TV and vs:
                sims[pid] = max(float(x @ v) for v in vs)
    in_conv = {}
    if u["conv_id"]:
        for r in c.execute("SELECT speaker, count(*) AS n FROM utterances WHERE conv_id=? AND id!=? AND speaker IS NOT NULL "
                           "AND how IN ('user','voice') GROUP BY speaker", (u["conv_id"], utt_id)):
            in_conv[r["speaker"]] = r["n"]
    top = max(sims.values(), default=0.0)
    out = []
    for pid, s in sims.items():
        if s >= WHO_VOICE_MIN and s >= top - WHO_VOICE_NEAR:
            out.append({"id": pid, "why": "voice", "strong": s >= SIM_MIN and s - max([v for k, v in sims.items() if k != pid] or [0]) >= MARGIN,
                        "rank": s + (0.05 if pid in in_conv else 0)})
    for pid, n in in_conv.items():
        if pid in {o["id"] for o in out}:
            continue
        s = sims.get(pid)
        if s is None:                                    # no voice to compare (very short line / untaught voice):
            continue                                     # being in the conversation alone is not a reason
        if s >= WHO_CONV_MIN:
            out.append({"id": pid, "why": "conv", "strong": False, "rank": (s or 0) - 0.05 + min(n, 10) * 0.002})
    out.sort(key=lambda o: -o["rank"])
    out = out[:WHO_MAX]
    for o in out:
        o["name"] = name_of(c, o["id"])
        o["in_conv"] = o["id"] in in_conv
        o.pop("rank")
    near = []                                            # "see the context": the lines just before and after
    if u["conv_id"]:
        for r in c.execute("SELECT id, t0, name, text, media FROM utterances WHERE conv_id=? AND t0<? ORDER BY t0 DESC LIMIT 2",
                           (u["conv_id"], u["t0"])).fetchall()[::-1] + \
                 c.execute("SELECT id, t0, name, text, media FROM utterances WHERE conv_id=? AND t0>? ORDER BY t0 LIMIT 2",
                           (u["conv_id"], u["t0"])).fetchall():
            near.append({"id": r["id"], "t0": r["t0"], "name": r["name"], "text": "" if r["media"] else r["text"], "media": r["media"],
                         "before": r["t0"] < u["t0"]})
    return {"ok": True, "utt_id": utt_id, "cands": out, "context": near, "owner": owner_id(),
            "current": {"speaker": u["speaker"], "how": u["how"]},
            "split_of": u["split_of"], "overlap": u["overlap"], "words": J0(u["words"]),
            "dur": round((datetime.fromisoformat(u["t1"]) - datetime.fromisoformat(u["t0"])).total_seconds(), 2)}


def forget_phone(device):
    """Removes a phone from the list on this screen (an old or replaced phone). It does not revoke its access code:
    a phone that is still paired and sends a heartbeat shows up again."""
    with _phones_lock:
        try:
            ph = json.load(open(PHONES_FILE, encoding="utf-8"))
        except (OSError, ValueError):
            return {"ok": False, "msg": "no phones"}
        if device not in ph:
            return {"ok": False, "msg": "no such phone"}
        ph.pop(device)
        tmp = PHONES_FILE.with_suffix(".tmp")
        json.dump(ph, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        tmp.replace(PHONES_FILE)
    return {"ok": True}


def people_stats(c):
    """Per person: minutes per day (last 14 days), mood, last line, how many voice samples taught."""
    since = (datetime.now() - timedelta(days=13)).strftime("%Y-%m-%d")
    out = {}
    for r in c.execute("SELECT speaker, name, substr(t0,1,10) AS day, sum(seconds) AS s, count(*) AS n, avg(valence) AS v, "
                       "avg(arousal) AS a FROM utterances WHERE speaker IS NOT NULL AND t0>=? GROUP BY speaker, day", (since,)):
        p = out.setdefault(r["speaker"], {"id": r["speaker"], "name": r["name"], "days": {}, "lines": 0, "seconds": 0, "v": [], "a": []})
        p["days"][r["day"]] = round(r["s"] / 60, 1)
        p["lines"] += r["n"]; p["seconds"] += r["s"]
        if r["v"] is not None:
            p["v"].append(r["v"]); p["a"].append(r["a"])
    taught = {r["speaker"]: r["n"] for r in c.execute("SELECT speaker, count(*) AS n FROM voice_bank GROUP BY speaker")}
    res = []
    for pid, p in out.items():
        last = c.execute("SELECT text, t0 FROM utterances WHERE speaker=? AND length(text)>12 ORDER BY t0 DESC LIMIT 1", (pid,)).fetchone()
        with_ = c.execute("""SELECT u2.name, count(DISTINCT u2.conv_id) AS n FROM utterances u1 JOIN utterances u2
                             ON u1.conv_id=u2.conv_id AND u2.speaker IS NOT NULL AND u2.speaker!=u1.speaker
                             WHERE u1.speaker=? AND u1.t0>=? GROUP BY u2.name ORDER BY n DESC LIMIT 3""", (pid, since)).fetchall()
        res.append({"id": pid, "name": p["name"], "days": p["days"], "lines": p["lines"],
                    "minutes": round(p["seconds"] / 60, 1),
                    "valence": round(sum(p["v"]) / len(p["v"]), 2) if p["v"] else None,
                    "arousal": round(sum(p["a"]) / len(p["a"]), 2) if p["a"] else None,
                    "last": dict(last) if last else None, "taught": taught.get(pid, 0),
                    "with": [{"name": w["name"], "n": w["n"]} for w in with_]})
    res.sort(key=lambda x: -x["minutes"])
    return {"people": res, "since": since}


def refresh_people(cid):
    import home_analyze
    with db() as c:
        U = [dict(x) for x in c.execute("SELECT t0, seconds, speaker, name FROM utterances WHERE conv_id=? AND media IS NULL "
                                         "ORDER BY t0", (cid,))]
        if not U:
            return
        t0 = datetime.fromisoformat(U[0]["t0"])
        dyn = home_analyze.dynamics([{"t0": (datetime.fromisoformat(u["t0"]) - t0).total_seconds(),
                                      "t1": (datetime.fromisoformat(u["t0"]) - t0).total_seconds() + u["seconds"],
                                      "speaker": u["speaker"], "name": u["name"]} for u in U])
        c.execute("UPDATE conversations SET people=?, talk_seconds=?, interruptions=? WHERE id=?",
                  (json.dumps(sorted({u["name"] for u in U if u["name"]}), ensure_ascii=False),
                   json.dumps(dyn["talk_seconds"], ensure_ascii=False),
                   json.dumps(dyn["interruptions"], ensure_ascii=False), cid))
        done = c.execute("SELECT status FROM conversations WHERE id=?", (cid,)).fetchone()
    if done and done["status"] == "done":
        index_conversation(cid)
        index_meaning(cid)


# ------------------------------------------------------------------ phones (heartbeat every 30 s)
PHONES_FILE = HOME / "phones.json"
_phones_lock = threading.Lock()


def phone_seen(device, ip, **info):
    device = re.sub(r"[^A-Za-z0-9_-]", "", device or "phone")[:30] or "phone"
    with _phones_lock:
        try:
            ph = json.load(open(PHONES_FILE, encoding="utf-8"))
        except (OSError, ValueError):
            ph = {}
        d = ph.setdefault(device, {})
        d.update({k: v for k, v in info.items() if v is not None}, last_seen=iso(datetime.now()), ip=ip)
        tmp = PHONES_FILE.with_suffix(".tmp")
        json.dump(ph, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        tmp.replace(PHONES_FILE)


def store_timeline(device, tl, skew):
    """The phone's own log of what its microphone did: [{s,e (ms, phone clock), r (reason, '' = recording), d}].
    The running entry arrives again with a later end: upsert by (device, start)."""
    device = clean_device(device)
    try:
        arr = json.loads(tl) if tl else []
    except ValueError:
        return 0
    off = skew if abs(skew) > 2000 else 0
    n = 0
    with db() as c:
        for x in arr[:60]:
            try:
                s0 = iso(datetime.fromtimestamp((int(x["s"]) + off) / 1000))
                e0 = iso(datetime.fromtimestamp((int(x["e"]) + off) / 1000))
            except (KeyError, ValueError, TypeError, OSError):
                continue
            c.execute("INSERT INTO phone_timeline (device, s, e, reason, detail, received) VALUES (?,?,?,?,?,?) "
                      "ON CONFLICT(device, s) DO UPDATE SET e=excluded.e, reason=excluded.reason, detail=excluded.detail, "
                      "received=excluded.received", (device, s0, e0, str(x.get("r") or "")[:20], str(x.get("d") or "")[:80],
                                                   iso(datetime.now())))
            n += 1
    return n


_SLOW = {}                      # name -> [computed_at, value, refreshing]
_SLOW_LOCK = threading.Lock()


def slow_cached(name, fn, ttl):
    """The phone's heartbeat (/home/api/status) must answer fast: the app waits only 2 s on the home address (1.0.28
    and older), and a busy PC took longer (digest + walking the whole audio folder) -> the PC listed the phone as
    connected while the phone said "not connected" and sent nothing. Slow parts are computed at most every ttl
    seconds, in the background; the reply uses the last value. Only the very first call waits."""
    now = time.time()
    with _SLOW_LOCK:
        hit = _SLOW.get(name)
        if hit and (now - hit[0] < ttl or hit[2]):
            return hit[1]
        if hit:
            hit[2] = True

    def refresh():
        try:
            v = fn()
            with _SLOW_LOCK:
                _SLOW[name] = [time.time(), v, False]
            return v
        except Exception:  # noqa: BLE001
            with _SLOW_LOCK:
                if name in _SLOW:
                    _SLOW[name][2] = False
            raise
    if hit:
        threading.Thread(target=refresh, daemon=True, name=f"slow-{name}").start()
        return hit[1]
    return refresh()


def phones():
    try:
        ph = json.load(open(PHONES_FILE, encoding="utf-8"))
    except (OSError, ValueError):
        return []
    now = datetime.now()
    out = []
    for dev, d in ph.items():
        age = (now - datetime.fromisoformat(d["last_seen"])).total_seconds()
        name = (config().get("phone_names") or {}).get(dev, dev)     # device code -> readable name
        out.append(dict(d, device=name, code=dev, seconds_ago=round(age), online=age < 120))
    return sorted(out, key=lambda d: d["seconds_ago"])


# ------------------------------------------------------------------ ingest
KINDS = ("speech", "sound", "enroll", "import")
OWNER_MIN_SAMPLES = 3         # wearer phone: owner voice samples needed before it records away from home (only with owner_gate)
OWNER_MIN_SECONDS = 1.5       # away conversations without this much of the owner's own speech are dropped


def clean_device(device):
    return re.sub(r"[^A-Za-z0-9_-]", "", device or "phone")[:30] or "phone"


def store_chunk(raw, device, start, ext, kind="speech", meta=None):
    """meta (from the phone): ms (epoch ms), skew (server-phone clock, ms), lat, lon, home (1/0), role, cal, bat."""
    meta = meta or {}
    device = clean_device(device)
    st = None
    if meta.get("ms"):                                    # the phone's epoch -> this PC's clock (phone abroad / wrong clock)
        skew = int(meta.get("skew") or 0)
        st = datetime.fromtimestamp((int(meta["ms"]) + (skew if abs(skew) > 2000 else 0)) / 1000)
    if st is None:
        try:
            st = datetime.fromisoformat(start.replace("Z", ""))
        except ValueError:
            st = datetime.now()
    role = meta.get("role") or "home"
    home = 1 if str(meta.get("home", "1")) in ("1", "true") else 0
    away = 0 if (role == "home" or home) else 1
    meet = meet_id(meta.get("meet")) if kind == "speech" else None
    if kind == "import":
        ctx = f"import:{device}:{st.strftime('%Y%m%dT%H%M%S')}"
    elif meet:
        ctx = MEET_PREFIX + meet                          # a meeting the user started on the phone
    else:
        ctx = "home" if not away else f"away:{device}"
    with db() as c:
        dup = c.execute("SELECT id FROM chunks WHERE device=? AND start=? AND coalesce(kind,'speech')=?",
                        (device, iso(st), kind)).fetchone()
        if dup:                                           # the phone re-sent a file whose "ok" got lost
            return dup["id"]
    day = AUDIO / st.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    fn = day / f"{st.strftime('%H%M%S_%f')[:-3]}_{device[:20]}{'_' + kind if kind != 'speech' else ''}.{ext}"
    fn.write_bytes(raw)
    with db() as c:
        cur = c.execute("INSERT INTO chunks (device,start,file,status,received,kind,role,lat,lon,away,cal,ctx,skew,bat,meet) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (device, iso(st), str(fn), "new", iso(datetime.now()), kind, role, meta.get("lat"), meta.get("lon"),
                         away, (meta.get("cal") or "")[:120] or None, ctx, meta.get("skew"), meta.get("bat"), meet))
        if meet:
            meeting_seen(c, meet, device, st, meta.get("cal"))
        if marked_now(c, iso(st)):                       # a star was pressed around this time: never delete it
            c.execute("UPDATE chunks SET keep=1 WHERE id=?", (cur.lastrowid,))
        return cur.lastrowid


# ------------------------------------------------------------------ places, marks, privacy helpers
def km(lat1, lon1, lat2, lon2):
    import math
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2 +
         math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def place_of(c, lat, lon):
    """-> (name, mute) of the nearest known place the coordinates fall in, else (None, 0)."""
    if lat is None or lon is None:
        return None, 0
    best = None
    for r in c.execute("SELECT name, lat, lon, r_m, mute FROM places"):
        d = km(lat, lon, r["lat"], r["lon"]) * 1000
        if d <= r["r_m"] and (best is None or d < best[0]):
            best = (d, r["name"], r["mute"])
    return (best[1], best[2]) if best else (None, 0)


DIGITS = re.compile(r"(?<![\d])(?:\d[ \-]?){8,}(?!\d)")


def redact(text):
    """Card / ID / phone-like digit runs never reach the database."""
    return DIGITS.sub(lambda m: "[מספר]" + (" " if m.group(0).endswith(" ") else ""), text) if text else text


def optout_set():
    return set(config().get("optout") or [])


def set_optout(pid, on=True):
    """Someone who asked not to be recorded: their voice stays known (so they can be recognised and dropped)
    but every utterance of theirs is deleted now and never stored again."""
    cfg = config()
    lst = set(cfg.get("optout") or [])
    (lst.add if on else lst.discard)(pid)
    cfg["optout"] = sorted(lst)
    json.dump(cfg, open(CONFIG, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    n = 0
    if on:
        with db() as c:
            n = c.execute("DELETE FROM utterances WHERE speaker=?", (pid,)).rowcount
    return {"ok": True, "optout": sorted(lst), "deleted": n}


# ------------------------------------------------------------------ recording on the PC itself (pc_record.py)
PC_DEVICE = "pc"
PCREC = None
_PC_DEV = {"t": 0, "v": None}
PC_MEET_CHUNK_S = 15          # a meeting on the PC: shorter chunks, so its transcript appears sooner (still ~15-60 s behind)
_PC_MEET_LOCK = threading.Lock()


def pcrec():
    """The one recorder of this server. Its chunks go into the same queue as a phone's (device "pc", at home)."""
    global PCREC
    if PCREC is None:
        import pc_record
        PCREC = pc_record.Recorder(
            store=lambda raw, st, meet=None: store_chunk(raw, PC_DEVICE, iso(st), "wav", "speech",
                                                         {"role": "home", "home": "1", "meet": meet}),
            folder=HOME / "pc_rec", max_s=float(config().get("pc_rec_max_hours") or pc_record.MAX_HOURS) * 3600, log=log)
        PCREC.normal_chunk_s = PCREC.chunk_s
    return PCREC


def pc_rec_status():
    if PCREC and PCREC.meet and PCREC.state == "idle":    # stopped by itself (device unplugged, the 4 h limit): the meeting ends too
        pc_meeting_end()
    return PCREC.status() if PCREC else {"state": "idle"}


def pc_meeting_start(r, src, title=None):
    """"הקלט פגישה" on the PC: a meetings row (device "pc") and a recording whose every chunk carries its id, so the
    phone's meeting flow does the rest (one conversation, analysed first, summarised when it ends). It records what the
    PC plays and / or the microphone; it does not join or read Zoom / Teams / Meet."""
    if r.state != "idle":
        return r.status(error="כבר מקליט")
    now = datetime.now()
    mid = "pc-" + now.strftime("%Y%m%d-%H%M%S")
    title = str(title or "").strip()[:80] or None
    with db() as c:
        c.execute("INSERT OR REPLACE INTO meetings (id, device, title, started, status, updated, source) "
                  "VALUES (?,?,?,?,'recording',?,?)", (mid, PC_DEVICE, title, iso(now), iso(now), src))
    r.chunk_s = int(config().get("pc_meet_chunk_s") or PC_MEET_CHUNK_S)
    out = r.start(src, meet=mid)
    if out.get("error"):
        r.chunk_s = getattr(r, "normal_chunk_s", r.chunk_s)
        with db() as c:
            c.execute("DELETE FROM meetings WHERE id=? AND status='recording'", (mid,))
        return out
    log(f"meeting {mid} started on the PC ({src})")
    return out


def pc_meeting_end():
    """The PC meeting's recording stopped -> the meeting ended (summarised once its last chunks are analysed).
    Once per meeting, whichever thread sees it first. -> the meeting id or None."""
    r = PCREC
    with _PC_MEET_LOCK:
        mid = r.meet if r else None
        if not mid:
            return None
        r.meet = None
        r.chunk_s = getattr(r, "normal_chunk_s", r.chunk_s)
    meeting_end(PC_DEVICE, mid, t1=datetime.now())
    return mid


def pc_meetings_orphaned():
    """At server start: a PC meeting still "recording" lost its recorder with the old process -> ended."""
    with db() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM meetings WHERE device=? AND status='recording'", (PC_DEVICE,))]
    for mid in ids:
        meeting_end(PC_DEVICE, mid)
    return ids


def pc_devices(fresh=False):
    """Microphone / speakers of this PC, cached 30 s (the status call is polled every few seconds)."""
    if fresh or _PC_DEV["v"] is None or time.time() - _PC_DEV["t"] > 30:
        import pc_record
        _PC_DEV["v"], _PC_DEV["t"] = pc_record.devices(), time.time()
    return _PC_DEV["v"]


def pc_rec_action(b):
    """POST /home/api/pc_rec {action: start|pause|resume|stop|probe, source: mic|system|both, consent: true}."""
    a, src = str(b.get("action") or ""), str(b.get("source") or "")
    r = pcrec()
    if a == "start":
        if not b.get("consent"):
            return {"state": r.state, "error": "צריך לאשר שכל הנוכחים יודעים שמקליטים"}
        return pc_meeting_start(r, src, b.get("title")) if b.get("meeting") else r.start(src)
    if a == "probe":
        return r.probe(src)
    if a == "stop":
        out = r.stop()
        return dict(out, meet_ended=pc_meeting_end())
    if a == "mark":                                       # "סמן רגע חשוב": a star now (its recording is kept)
        if r.state == "idle":
            return {"ok": False, "error": "אין הקלטה עכשיו"}
        t = datetime.now()
        add_mark(PC_DEVICE, t, str(b.get("note") or "").strip()[:200] or None, minutes=2)
        return {"ok": True, "t": iso(t), "meet": r.meet}
    if a in ("pause", "resume"):
        return getattr(r, a)()
    return {"state": r.state, "error": "פעולה לא מוכרת"}


MARK_MINUTES = 10


def add_mark(device, t, note=None, minutes=None):
    """The star on the phone. Every recording within [minutes] before and after the mark is never deleted (also the ones that
    arrive later: store_chunk checks the marks), and the conversations in that window are kept even away from home."""
    minutes = max(1, min(int(minutes or config().get("mark_minutes", MARK_MINUTES)), 180))
    with db() as c:
        c.execute("INSERT INTO marks (t, device, note, minutes) VALUES (?,?,?,?)", (iso(t), clean_device(device), note, minutes))
        c.execute("UPDATE chunks SET keep=1 WHERE start>=? AND start<=?",
                  (iso(t - timedelta(minutes=minutes)), iso(t + timedelta(minutes=minutes))))
        c.execute("UPDATE conversations SET marked=1 WHERE start<=? AND end>=?",
                  (iso(t + timedelta(minutes=minutes)), iso(t - timedelta(minutes=minutes))))
    return minutes


def marked_now(c, start_iso):
    """Is this recording inside the window of some star?"""
    t = datetime.fromisoformat(start_iso)
    for r in c.execute("SELECT t, coalesce(minutes, 2) m FROM marks WHERE t >= ? AND t <= ?",
                       (iso(t - timedelta(minutes=181)), iso(t + timedelta(minutes=181)))):
        if abs((datetime.fromisoformat(r["t"]) - t).total_seconds()) <= r["m"] * 60:
            return True
    return False


# ------------------------------------------------------------------ analysis worker
class Worker(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.B = None
        self.last_used = 0
        self.busy = False

    def run(self):
        last_close = 0.0
        while True:
            try:
                if time.time() - last_close > 60:          # idle() never runs while chunks keep coming: close conversations anyway
                    last_close = time.time()
                    close_conversations()
                finish_meetings()                         # cheap when no meeting waits
                name_meetings()                           # title + one line once a summary is ready (and older ones)
                did = self.step()
                if did:
                    discovery.touch()                     # transcribing: don't let Windows sleep in the middle
            except Exception as exc:  # noqa: BLE001
                log(f"worker error {exc!r}")
                did = False
            if not did:
                try:
                    self.idle()
                except Exception as exc:  # noqa: BLE001
                    log(f"idle error {exc!r}")
                time.sleep(3)

    def idle(self):
        if self.B is not None and time.time() - self.last_used > 600:     # free the memory after 10 min idle
            self.B = None
            import gc
            gc.collect()
            try:
                import torch
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass
            log("models released (idle)")
        requeue_failed()
        try:
            import plan
            plan.check_key()                  # the website licence: online once a day
        except Exception as exc:  # noqa: BLE001
            log(f"licence check failed {exc!r}")
        try:
            import asr_update
            asr_update.maybe_run()            # every 90 days, when no chunk is waiting
        except Exception as exc:  # noqa: BLE001
            log(f"asr_update failed {exc!r}")
        scan_imports()
        close_conversations()
        provisional_summaries()
        daily_summaries()
        try:
            import memory_index as MI
            MI.backfill(db, budget_s=20)          # older conversations into the meaning index, a little at a time
        except Exception as exc:  # noqa: BLE001
            log(f"meaning backfill failed {exc!r}")
        retention()

    def step(self):
        # 2026-11-30 Shema Pro: without it new recordings wait (kept, not lost); voice samples still go through
        locked = not plan_allowed()
        with db() as c:
            row = c.execute("SELECT * FROM chunks WHERE status='new' " + ("AND kind='enroll' " if locked else "") +
                            "ORDER BY (kind='enroll') DESC, (coalesce(ctx,'') LIKE 'meet:%') DESC, start LIMIT 1").fetchone()
        if not row:
            return False
        self.busy = True
        try:
            import home_analyze
            if getattr(self, "reload", False):        # ASR settings / model changed on the screen
                self.B, self.reload = None, False
            if self.B is None:
                log("loading models")
                self.B = home_analyze.Brain()
            self.last_used = time.time()
            st = datetime.fromisoformat(row["start"])
            t = time.time()
            with db() as c:
                bk, names, sb = bank(c, CALL_DEVICE if call_contact(row["cal"]) else row["device"]), extra_names(c), sound_bank(c)
            kind = row["kind"] or "speech"
            res = home_analyze.analyse(self.B, row["file"], year=st.year, bank=bk, names=names, sound_bank=sb,
                                       kind=kind, when=st.timestamp(),
                                       songs=config().get("song_lookup", False) and not row["away"] and not is_meet(row["ctx"]),
                                       away=bool(row["away"]) or is_meet(row["ctx"]),      # a meeting: English is people, not TV
                                       people_only=row["device"] == PC_DEVICE and is_meet(row["ctx"]))  # a PC meeting: no TV at all
            if kind == "enroll":
                enrol_owner(row, res)
            else:
                save_analysis(row, st, res)
            with db() as c:
                c.execute("UPDATE chunks SET status='done', seconds=?, analysed=?, took=? WHERE id=?",
                          (res["seconds"], iso(datetime.now()), round(time.time() - t, 1), row["id"]))
            log(f"chunk {row['id']} {res['seconds']}s -> {len(res['utterances'])} utterances in {time.time() - t:.1f}s")
            retention(force=True)
        except Exception as exc:  # noqa: BLE001
            with db() as c:
                c.execute("UPDATE chunks SET status='failed', error=? WHERE id=?", (repr(exc)[:500], row["id"]))
            log(f"chunk {row['id']} failed {exc!r}")
            import traceback       # 2026-10-18: 35 chunks failed overnight with only "NameError: sys" in the log
            log("".join(traceback.format_exc().splitlines(True)[-12:]))
        finally:
            self.busy = False
        return True


def enrol_owner(row, res):
    """The owner read a passage into this phone: every utterance's voice vector becomes an owner sample
    for this phone. The recording itself is not kept."""
    n = 0
    with db() as c:
        for u in res["utterances"]:
            if u.get("emb") is not None and not u.get("media") and u["t1"] - u["t0"] >= 1.0:
                c.execute("INSERT INTO voice_bank (speaker, utt_id, vec, created, device) VALUES (?,NULL,?,?,?)",
                          (owner_id(), u["emb"].astype(np.float32).tobytes(), iso(datetime.now()), row["device"]))
                n += 1
        if row["file"]:
            drop_audio(c, row["id"], row["file"])
    log(f"enrol: {n} owner voice samples for {row['device']}")


def _norm_words(t):
    return [w for w in re.sub(r"[^\w\s]", " ", (t or "").lower()).split() if w]


def _dup_of(c, device, t0, t1, text):
    """An utterance the OTHER phone already heard (same time, same words)?"""
    import difflib
    words = _norm_words(text)
    if len(words) < 2:
        return None
    for e in c.execute("""SELECT * FROM utterances WHERE device!=? AND t0<=? AND t1>=? AND text!='' AND media IS NULL""",
                       (device, iso(datetime.fromisoformat(t1) + timedelta(seconds=1.5)),
                        iso(datetime.fromisoformat(t0) - timedelta(seconds=1.5)))):
        other = _norm_words(e["text"])
        sm = difflib.SequenceMatcher(None, words, other)
        shared = sum(b.size for b in sm.get_matching_blocks())
        if shared >= 2 and shared / max(1, min(len(words), len(other))) >= 0.6:   # one contains (most of) the other
            return e
    return None


def _open_conv(c, ctx, t0, lat, lon):
    """The open conversation of this context that the utterance continues, or None (a new one starts)."""
    if is_meet(ctx):                                          # a meeting is one conversation, however long the pauses
        r = c.execute("SELECT id FROM conversations WHERE ctx=? ORDER BY id LIMIT 1", (ctx,)).fetchone()
        return r["id"] if r else None
    prev = c.execute("SELECT * FROM conversations WHERE status='open' AND coalesce(ctx,'home')=? "
                     "ORDER BY end DESC LIMIT 1", (ctx,)).fetchone()
    # the utterance must fall inside [start - gap, end + gap] of the conversation, so chunks replayed out of order
    # (a backlog analysed hours later) do not all join whatever conversation is open.
    t = datetime.fromisoformat(t0)
    if prev and (datetime.fromisoformat(prev["start"]) - timedelta(seconds=CONV_GAP) <= t
                 <= datetime.fromisoformat(prev["end"]) + timedelta(seconds=CONV_GAP)):
        moved = (lat is not None and prev["lat"] is not None and km(lat, lon, prev["lat"], prev["lon"]) > 0.3)
        if not moved:                                         # moved > 300 m = a new place = a new conversation
            return prev["id"]
    if prev:
        c.execute("UPDATE conversations SET status='ended' WHERE id=?", (prev["id"],))
    return None


def save_analysis(row, st, res):
    chunk_id, device = row["id"], row["device"]
    ctx, away = row["ctx"] or "home", int(row["away"] or 0)
    at = lambda s: iso(st + timedelta(seconds=float(s)))  # noqa: E731
    out_opt = optout_set()
    skipped = 0
    if device == PC_DEVICE and row["file"] and res["utterances"]:
        try:                                              # "both" on the PC: left = microphone, right = system audio
            import pc_record
            for u, sd in zip(res["utterances"], pc_record.channel_sides(row["file"], [(u["t0"], u["t1"]) for u in res["utterances"]])):
                u["side"] = sd
        except Exception as exc:  # noqa: BLE001
            log(f"chunk {chunk_id} sides failed {exc!r}")
    oid = owner_id()
    with db() as c:
        place, _ = place_of(c, row["lat"], row["lon"])
        place = place or ("בית" if not away else None)
        oname = name_of(c, oid)
        for u in res["utterances"]:
            if not u["text"].strip() and not (u.get("media") and (u.get("media_text") or "").strip()):
                continue
            side = u.get("side")
            if side == "system" and u.get("speaker") == oid:      # the user's own voice never comes from the other side
                u["speaker"], u["name"], u["how"] = None, None, None
            elif side == "mic" and not u.get("speaker") and not u.get("media"):
                u["speaker"], u["name"], u["how"] = oid, oname, "mic"   # the user's side of the call: probably the user
            if u.get("speaker") in out_opt:                   # asked not to be recorded
                skipped += 1
                continue
            u["text"], u["media_text"] = redact(u["text"]), redact(u.get("media_text"))
            if u.get("text_raw"):
                u["text_raw"] = redact(u["text_raw"])
            t0, t1 = at(u["t0"]), at(u["t1"])
            p, e, d = u.get("prosody") or {}, u.get("emotion") or {}, u.get("dims") or {}
            dup = None if (u.get("media") or ctx.startswith(("import:", MEET_PREFIX))) else _dup_of(c, device, t0, t1, u["text"])
            if dup is not None and dup["conv_id"] and conv_meeting(c, dup["conv_id"]):
                continue                                      # the meeting phone's copy stays in the meeting
            alt_db, alt_dev = None, None
            if dup is not None:                               # two phones heard it: keep the louder (closer) one
                n_new, n_old = len(_norm_words(u["text"])), len(_norm_words(dup["text"]))
                new_better = n_new > n_old * 1.15 or (n_new >= n_old * 0.87 and
                                                     (p.get("intensity_db") or -99) > (dup["intensity_db"] or -99))
                if not new_better:                            # the other phone's version has more words / is closer
                    c.execute("UPDATE utterances SET alt_db=?, alt_device=? WHERE id=?",
                              (p.get("intensity_db"), device, dup["id"]))
                    continue
                alt_db, alt_dev = dup["intensity_db"], dup["device"]
                c.execute("DELETE FROM utterances WHERE id=?", (dup["id"],))
            conv = _open_conv(c, ctx, t0, row["lat"], row["lon"])
            if conv:
                c.execute("UPDATE conversations SET end=? WHERE id=? AND end<?", (t1, conv, t1))
                if is_meet(ctx):
                    c.execute("UPDATE conversations SET start=? WHERE id=? AND start>?", (t0, conv, t0))
            else:
                conv = c.execute("INSERT INTO conversations (start,end,status,ctx,away,lat,lon,place,cal,device) "
                                 "VALUES (?,?,'open',?,?,?,?,?,?,?)",
                                 (t0, t1, ctx, away, row["lat"], row["lon"], place, row["cal"], device)).lastrowid
            if row["cal"]:
                c.execute("UPDATE conversations SET cal=coalesce(cal,?) WHERE id=?", (row["cal"], conv))
            emb = u.get("emb")
            c.execute("""INSERT INTO utterances (chunk_id,conv_id,t0,t1,seconds,speaker,name,text,f0_hz,f0_range_st,
                         intensity_db,syll_per_s,voiced_share,emotion,emotion_p,emotion_scores,arousal,dominance,valence,
                         emb,how,media,media_text,device,alt_db,alt_device,lang,text_raw,asr,words,side)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (chunk_id, conv, t0, t1, round(u["t1"] - u["t0"], 2), u["speaker"], u["name"],
                       u["text"].strip(), p.get("f0_hz"), p.get("f0_range_st"), p.get("intensity_db"),
                       p.get("syll_per_s"), p.get("voiced_share"), e.get("label"), e.get("p"),
                       json.dumps(e.get("scores")) if e else None, d.get("arousal"), d.get("dominance"), d.get("valence"),
                       emb.astype(np.float32).tobytes() if emb is not None else None, u.get("how"),
                       u.get("media"), u.get("media_text"), device, alt_db, alt_dev, u.get("lang"),
                       u.get("text_raw"), json.dumps(u["asr"], ensure_ascii=False) if u.get("asr") else None,
                       words_json(u), u.get("side")))
        for s in res["sounds"]:
            if away:
                break                                         # away from home: only the speech of the owner's conversations
            conv = c.execute("SELECT id FROM conversations WHERE start<=? AND end>=? AND coalesce(ctx,'home')=? LIMIT 1",
                             (at(s["t0"]), at(s["t0"]), ctx)).fetchone()
            v = s.get("vec")
            c.execute("INSERT INTO sounds (chunk_id,conv_id,t0,t1,tag,score,grp,source,vec) VALUES (?,?,?,?,?,?,?,?,?)",
                      (chunk_id, conv["id"] if conv else None, at(s["t0"]), at(s["t1"]), s["tag"], s["score"],
                       s.get("group"), s.get("source"), v.astype(np.float32).tobytes() if v is not None else None))
    if skipped:
        with db() as c:
            c.execute("INSERT INTO dropped (day, ctx, reason, seconds, utterances, at) VALUES (?,?,?,?,?,?)",
                      (st.strftime("%Y-%m-%d"), ctx, "optout", 0, skipped, iso(datetime.now())))


def delete_items(convs=(), meetings=()):
    """The user's "מחק" (one or many, phone or PC): conversations and meetings go completely -- summary, transcript
    (and its edit history), tasks and decisions, sounds, search entries, and the recordings that held only them.
    The day summary of every touched day is removed at once and written again without them. Kept: the voices the
    user taught (voice vectors, no words, not reversible to sound). A conversation still being recorded is refused."""
    import memory_index as MI
    convs = {int(x) for x in convs or [] if str(x).lstrip("-").isdigit()}
    mids = [m for m in (meet_id(x) for x in meetings or []) if m]
    gone, refused, days, of_meeting = 0, 0, set(), set()
    with db() as c:
        for mid in mids:
            m = c.execute("SELECT id, status, conv_id FROM meetings WHERE id=?", (mid,)).fetchone()
            if not m:
                continue
            if m["status"] == "recording":
                refused += 1
                continue
            of_meeting.update(r[0] for r in c.execute("SELECT id FROM conversations WHERE ctx=?", (MEET_PREFIX + mid,)))
            if m["conv_id"]:
                of_meeting.add(m["conv_id"])
            convs |= of_meeting
            for ch in c.execute("SELECT id, file FROM chunks WHERE ctx=? AND file IS NOT NULL", (MEET_PREFIX + mid,)).fetchall():
                drop_audio(c, ch["id"], ch["file"])
            c.execute("DELETE FROM meetings WHERE id=?", (mid,))
            gone += 1
        for cid in sorted(convs):
            k = c.execute("SELECT id, start, status, ctx FROM conversations WHERE id=?", (cid,)).fetchone()
            if not k:
                continue
            if k["status"] == "open":
                refused += 1
                continue
            days.add((k["start"] or "")[:10])
            chunks = [r[0] for r in c.execute("SELECT DISTINCT chunk_id FROM utterances WHERE conv_id=? AND chunk_id IS NOT NULL", (cid,))]
            n = c.execute("SELECT count(*), coalesce(sum(seconds),0) FROM utterances WHERE conv_id=?", (cid,)).fetchone()
            c.execute("DELETE FROM utt_edits WHERE utt_id IN (SELECT id FROM utterances WHERE conv_id=?)", (cid,))
            c.execute("DELETE FROM teach_skips WHERE utt_id IN (SELECT id FROM utterances WHERE conv_id=?)", (cid,))
            c.execute("UPDATE voice_bank SET utt_id=NULL WHERE utt_id IN (SELECT id FROM utterances WHERE conv_id=?)", (cid,))
            for t in ("utterances", "sounds", "tasks", "conv_fts", "seg_vecs"):
                c.execute(f"DELETE FROM {t} WHERE conv_id=?", (cid,))
            c.execute("DELETE FROM conversations WHERE id=?", (cid,))
            if is_meet(k["ctx"]):
                c.execute("DELETE FROM meetings WHERE id=?", (k["ctx"][len(MEET_PREFIX):],))
            c.execute("INSERT INTO dropped (day, ctx, reason, seconds, utterances, at) VALUES (?,?,?,?,?,?)",
                      ((k["start"] or "")[:10], k["ctx"], "user", round(n[1], 1), n[0], iso(datetime.now())))
            for ch in chunks:                                  # a recording shared with another conversation stays
                f = c.execute("SELECT file FROM chunks WHERE id=?", (ch,)).fetchone()
                if f and f["file"] and not c.execute("SELECT 1 FROM utterances WHERE chunk_id=? LIMIT 1", (ch,)).fetchone():
                    drop_audio(c, ch, f["file"])
            gone += cid not in of_meeting                      # a meeting and its conversation are one item
        for d in days:
            c.execute("DELETE FROM daily WHERE day=?", (d,))
    MI._CACHE.dirty = True                                # the meaning search forgets them now
    _TEACH_CACHE.clear()
    if days:                                              # the day summary again, without what was deleted
        threading.Thread(target=lambda: [summarize_day(d) for d in sorted(days)], daemon=True).start()
    log(f"user deleted {gone} conversations/meetings ({refused} refused: still recording)")
    return {"ok": True, "deleted": gone, "refused": refused}


# ------------------------------------------------------------------ privacy gate for conversations away from home
def drop_conversation(cid, reason):
    """Delete an away conversation completely: words, voices, sounds, the recordings that held only it."""
    with db() as c:
        conv = c.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        if not conv:
            return
        chunks = [r[0] for r in c.execute("SELECT DISTINCT chunk_id FROM utterances WHERE conv_id=?", (cid,))]
        n = c.execute("SELECT count(*) FROM utterances WHERE conv_id=?", (cid,)).fetchone()[0]
        secs = c.execute("SELECT coalesce(sum(seconds),0) FROM utterances WHERE conv_id=?", (cid,)).fetchone()[0]
        c.execute("DELETE FROM utterances WHERE conv_id=?", (cid,))
        c.execute("DELETE FROM sounds WHERE conv_id=?", (cid,))
        c.execute("DELETE FROM conversations WHERE id=?", (cid,))
        c.execute("DELETE FROM conv_fts WHERE conv_id=?", (cid,))
        c.execute("INSERT INTO dropped (day, ctx, reason, seconds, utterances, at) VALUES (?,?,?,?,?,?)",
                  (conv["start"][:10], conv["ctx"], reason, round(secs, 1), n, iso(datetime.now())))
        for ch in chunks:
            left = c.execute("SELECT count(*) FROM utterances WHERE chunk_id=?", (ch,)).fetchone()[0]
            f = c.execute("SELECT file FROM chunks WHERE id=?", (ch,)).fetchone()
            if not left and f and f["file"]:
                drop_audio(c, ch, f["file"])
    log(f"away conversation {cid} dropped ({reason}): {n} utterances, {secs:.0f}s")


def gate_conversation(cid):
    """Away from home only conversations the owner takes part in are kept (a participant may usually record
    a conversation they are in; see README). -> True when kept."""
    with db() as c:
        conv = c.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        if not conv or not conv["away"] or is_meet(conv["ctx"]):
            return True
        cs, ce = datetime.fromisoformat(conv["start"]), datetime.fromisoformat(conv["end"])
        marked = sum(1 for m in c.execute("SELECT t, coalesce(minutes, 2) m FROM marks WHERE t >= ? AND t <= ?",
                                          (iso(cs - timedelta(minutes=181)), iso(ce + timedelta(minutes=181))))
                     if datetime.fromisoformat(m["t"]) - timedelta(minutes=m["m"]) <= ce + timedelta(seconds=CONV_GAP)
                     and datetime.fromisoformat(m["t"]) + timedelta(minutes=m["m"]) >= cs - timedelta(seconds=CONV_GAP))
        mute = place_of(c, conv["lat"], conv["lon"])[1]
        owner = c.execute("SELECT coalesce(sum(seconds),0) AS s, avg(intensity_db) AS db FROM utterances "
                          "WHERE conv_id=? AND speaker=? AND media IS NULL", (cid, owner_id())).fetchone()
    cfg = config()
    if mute:
        drop_conversation(cid, "mute-place")
        return False
    # off by default (no voice reading needed to start): the user turns it on in "פרטיות"
    if cfg.get("owner_gate", False) and not marked and (owner["s"] or 0) < cfg.get("owner_min_seconds", OWNER_MIN_SECONDS):
        drop_conversation(cid, "owner-not-in-conversation")
        return False
    # bystanders: unnamed voices much quieter than the owner are people talking elsewhere, not to the owner
    if owner["db"] is not None:
        gap = cfg.get("bystander_db", 12)
        with db() as c:
            q = c.execute("DELETE FROM utterances WHERE conv_id=? AND speaker IS NULL AND media IS NULL "
                          "AND intensity_db IS NOT NULL AND intensity_db < ?", (cid, owner["db"] - gap)).rowcount
            if q:
                c.execute("INSERT INTO dropped (day, ctx, reason, seconds, utterances, at) VALUES (?,?,?,?,?,?)",
                          (conv["start"][:10], conv["ctx"], "bystander", 0, q, iso(datetime.now())))
    if marked:
        with db() as c:
            c.execute("UPDATE conversations SET marked=1 WHERE id=?", (cid,))
    return True


def resplit_conversation(cid):
    """Repair: cut one conversation into real conversations at gaps > CONV_GAP of the utterances' own times
    (e.g. after a backlog replay merged many hours into one). The new ones are 'ended',
    so close_conversations() gates, summarises and indexes each of them."""
    with db() as c:
        old = c.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        if not old:
            return 0
        U = c.execute("SELECT id, t0, t1 FROM utterances WHERE conv_id=? ORDER BY t0", (cid,)).fetchall()
        groups = []
        for u in U:
            if groups and (datetime.fromisoformat(u["t0"]) - datetime.fromisoformat(groups[-1][-1]["t1"])).total_seconds() < CONV_GAP:
                groups[-1].append(u)
            else:
                groups.append([u])
        ids = []
        for g in groups:
            a, b = g[0]["t0"], max(x["t1"] for x in g)
            nid = c.execute("INSERT INTO conversations (start,end,status,ctx,away,lat,lon,place,cal,device) "
                            "VALUES (?,?,'ended',?,?,?,?,?,?,?)",
                            (a, b, old["ctx"], old["away"], old["lat"], old["lon"], old["place"], old["cal"], old["device"])).lastrowid
            c.executemany("UPDATE utterances SET conv_id=? WHERE id=?", [(nid, x["id"]) for x in g])
            c.execute("UPDATE sounds SET conv_id=? WHERE conv_id=? AND t0>=? AND t0<=?", (nid, cid, a, b))
            ids.append(nid)
        c.execute("UPDATE sounds SET conv_id=NULL WHERE conv_id=?", (cid,))
        c.execute("DELETE FROM conv_fts WHERE conv_id=?", (cid,))
        c.execute("DELETE FROM conversations WHERE id=?", (cid,))
    log(f"resplit conversation {cid} into {len(ids)} conversations")
    return len(ids)


def close_conversations():
    """Open conversations quiet for > CONV_GAP s (and no queued chunk before that) -> final summary."""
    now = datetime.now()
    with db() as c:
        # only a queued chunk that could still belong to the conversation holds it back (with two phones sending all day
        # and a backlog the queue may never be empty).
        oldest_new = c.execute("SELECT min(start) FROM chunks WHERE status='new'").fetchone()[0]
        rows = c.execute("SELECT id, end FROM conversations WHERE status IN ('open','ended') AND coalesce(ctx,'') NOT LIKE 'meet:%' ORDER BY start").fetchall()
    for r in rows:
        end = datetime.fromisoformat(r["end"])
        quiet = (now - end).total_seconds()
        if quiet < CONV_GAP or (oldest_new and datetime.fromisoformat(oldest_new) <= end + timedelta(seconds=CONV_GAP + 60)):
            continue
        if not gate_conversation(r["id"]):
            continue
        finish_conversation(r["id"])


def provisional_summaries():
    """A running conversation gets a summary every SUMMARY_EVERY new utterances (marked provisional)."""
    with db() as c:
        rows = c.execute("""SELECT k.id, k.summary_n, count(u.id) AS n FROM conversations k JOIN utterances u ON u.conv_id=k.id
                            WHERE k.status='open' AND coalesce(k.ctx,'') NOT LIKE 'meet:%' GROUP BY k.id""").fetchall()
    for r in rows:
        if r["n"] - (r["summary_n"] or 0) >= SUMMARY_EVERY:
            finish_conversation(r["id"], final=False)


def conv_stats(c, cid):
    import home_analyze
    U = [dict(x) for x in c.execute("SELECT * FROM utterances WHERE conv_id=? AND media IS NULL ORDER BY t0", (cid,))]
    S = [dict(x) for x in c.execute("SELECT tag, max(score) AS score, count(*) AS n FROM sounds WHERE conv_id=? "
                                    "GROUP BY tag ORDER BY n DESC", (cid,))]
    if not U:
        return U, S, None
    t0 = datetime.fromisoformat(U[0]["t0"])
    for u in U:
        u["t0s"] = (datetime.fromisoformat(u["t0"]) - t0).total_seconds()
        u["t1s"] = u["t0s"] + u["seconds"]
    dyn = home_analyze.dynamics([{"t0": u["t0s"], "t1": u["t1s"], "speaker": u["speaker"], "name": u["name"]} for u in U])
    return U, S, dyn


MEDIA_TASK = """לפניך מילים שזוהו בהקלטה בבית כשידור טלוויזיה, שיר או מוזיקה ברקע (תמלול אוטומטי, עם שגיאות).
כתוב שורה אחת קצרה בעברית: מה כנראה שודר או התנגן (סוג תוכנית, נושא, שפה, שם שיר אם הוא ברור מהמילים).
אל תצטט ואל תמציא. אם אי אפשר לדעת, כתוב רק את הסוג (למשל "מוזיקה ברקע").
החזר JSON: {"note": "..."}"""


def describe_media(c, cid, final):
    """One line about what was on (TV / song / music); the words themselves are dropped when final."""
    rows = c.execute("SELECT media, media_text, seconds FROM utterances WHERE conv_id=? AND media IS NOT NULL "
                     "ORDER BY t0", (cid,)).fetchall()
    if not rows:
        only = [r["tag"][4:] for r in c.execute("SELECT DISTINCT tag FROM sounds WHERE conv_id=? AND source='shazam'", (cid,))]
        return ("🎵 " + ", ".join(only[:4])) if only else None
    kinds = {}
    for r in rows:
        kinds[r["media"]] = kinds.get(r["media"], 0) + (r["seconds"] or 0)
    head = ", ".join(f"{k} {round(v / 60, 1)} דק׳" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1]))
    songs = [r["tag"][4:] for r in c.execute("SELECT DISTINCT tag FROM sounds WHERE conv_id=? AND source='shazam'", (cid,))]
    if songs:
        head += " · 🎵 " + ", ".join(songs[:4])
    words = " ".join(r["media_text"] or "" for r in rows).strip()[:4000]
    note = None
    if len(words) >= 30:
        out = _ollama_json(MEDIA_TASK, words)
        note = out.get("note") if isinstance(out.get("note"), str) else None
    if final:
        c.execute("UPDATE utterances SET media_text=NULL WHERE conv_id=? AND media IS NOT NULL", (cid,))
    return f"{head}" + (f" · {note}" if note else "")


def finish_conversation(cid, final=True):
    with db() as c:
        try:
            names_by_context(c, cid)
        except Exception as exc:  # noqa: BLE001
            log(f"conv names {cid} failed {exc!r}")
        U, S, dyn = conv_stats(c, cid)
        media_note = describe_media(c, cid, final)
        if media_note:
            c.execute("UPDATE conversations SET media_note=? WHERE id=?", (media_note, cid))
    if not U and media_note:                       # only TV / music, nobody talking
        with db() as c:
            r = c.execute("SELECT min(t0) a, max(t1) b FROM utterances WHERE conv_id=?", (cid,)).fetchone()
            c.execute("UPDATE conversations SET seconds=?, topic=?, status=? WHERE id=?",
                      ((datetime.fromisoformat(r["b"]) - datetime.fromisoformat(r["a"])).total_seconds(),
                       "ברקע: " + media_note.split(" ")[0], "done" if final else "open", cid))
        return
    if not U:
        with db() as c:
            c.execute("UPDATE conversations SET status='empty' WHERE id=?", (cid,))
        return
    people = sorted({u["name"] for u in U if u["name"]})
    val = [u["valence"] for u in U if u["valence"] is not None]
    aro = [u["arousal"] for u in U if u["arousal"] is not None]
    with db() as c:
        meet = conv_meeting(c, cid)
    summ = summarise_meeting(U, dyn) if meet else summarise(U, S, dyn, media_note)
    with db() as c:
        c.execute("""UPDATE conversations SET seconds=?, people=?, talk_seconds=?, turns=?, overlaps=?, interruptions=?,
                     mood_valence=?, mood_arousal=?, sounds=?, topic=?, summary=?, moments=?, mood_text=?, per_person=?,
                     signals=?, summary_model=?, summary_n=?, status=? WHERE id=?""",
                  ((datetime.fromisoformat(U[-1]["t1"]) - datetime.fromisoformat(U[0]["t0"])).total_seconds(),
                   json.dumps(people, ensure_ascii=False), json.dumps(dyn["talk_seconds"], ensure_ascii=False),
                   dyn["turns"], dyn["overlaps"], json.dumps(dyn["interruptions"], ensure_ascii=False),
                   round(sum(val) / len(val), 3) if val else None, round(sum(aro) / len(aro), 3) if aro else None,
                   json.dumps(S, ensure_ascii=False), summ.get("topic"), summ.get("summary"),
                   json.dumps(summ.get("moments") or [], ensure_ascii=False), summ.get("mood"),
                   json.dumps(summ.get("per_person") or {}, ensure_ascii=False),
                   json.dumps(summ.get("signals") or [], ensure_ascii=False), summ.get("model"), len(U),
                   "done" if final else "open", cid))
    if final:
        try:
            if meet:
                save_meeting(meet, cid, summ)
            else:
                extract_items(cid)
            index_conversation(cid)
            index_meaning(cid)
        except Exception as exc:  # noqa: BLE001
            log(f"tasks/index for conversation {cid} failed {exc!r}")
    log(f"conversation {cid} {'done' if final else 'provisional summary'}: {len(U)} utterances, {people}")


SUMMARY_TASK = f"""אתה מסכם שיחה שהוקלטה בבית. כתוב בעברית, קצר, חם ועובדתי, רק לפי התמלול והנתונים.
אל תמציא שמות, מקומות, מספרים או אירועים שלא נאמרו. "?" הוא דובר שלא זוהה. התמלול אוטומטי ויש בו שגיאות.
"טון" ליד משפט הוא מדידה אקוסטית (עוררות 0-1, חיוביות 0-1); השתמש בו רק כדי לתאר אווירה כללית, לא לקבוע מה מישהו הרגיש.
החזר JSON בלבד:
{{"topic": "2-5 מילים",
 "summary": "2-3 משפטים: על מה דיברו ומה קרה",
 "mood": "חצי משפט על האווירה",
 "per_person": {{"שם": "משפט אחד: מה האדם הזה אמר או רצה בשיחה"}},
 "signals": ["0-3 מתוך: {', '.join(SIGNALS)}"],
 "moments": ["עד 3 משפטים בולטים, מצוטטים מילה במילה מהתמלול"]}}"""


LANG_EN_NOTE = ("\n\nIMPORTANT: this household speaks English and reads Shema in English. Write every free-text value "
                "in the JSON in English (topics, summaries, moods, descriptions, tasks, answers). Keep the JSON keys "
                "exactly as given, keep values that must come from a fixed list exactly as listed, and quote spoken "
                "words exactly as they were said.")


def _ollama_json(system, user, num_ctx=8192, models=None):
    import ollama
    import asr_models
    if asr_models.lang_of(config()) == "en":         # 2026-11-29: the household's language decides the output's
        system = system + LANG_EN_NOTE
    cl = ollama.Client(host=os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434"), timeout=300)
    last = None
    first = SUMMARY_MODEL or config().get("summary_model") or "gemma3:4b"
    # models: only these, no small-model fallback (used where a weak answer is worse than none)
    for model in (models or dict.fromkeys((first, "gemma3:4b"))):      # a big model may not load while the card is full
        try:
            kw = {"think": False} if model.startswith(("gemma4", "qwen3")) else {}
            r = cl.chat(model=model, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                        format="json", options={"temperature": 0.2, "num_ctx": num_ctx}, keep_alive="2m", **kw)
            out = json.loads(r["message"]["content"])
            if isinstance(out, dict):
                out["model"] = model
                return out
        except Exception as exc:  # noqa: BLE001
            last = exc
            log(f"summary with {model} failed {exc!r}"[:300])
    return {"error": repr(last)}


def summarise(U, S, dyn, media_note=None):
    def tone(u):
        return f" [טון: עוררות {u['arousal']:.1f}, חיוביות {u['valence']:.1f}]" if u.get("arousal") is not None else ""
    lines = "\n".join(f"{u['name'] or '?'}: {u['text']}{tone(u)}" for u in U)[:7000]
    if len(" ".join(u["text"] for u in U)) < 40:
        return {"topic": None, "summary": None, "moments": []}
    extra = []
    if S:
        extra.append("צלילים ברקע: " + ", ".join(s["tag"] for s in S[:6]))
    if media_note:
        extra.append("ברקע היה: " + media_note + " (זה לא חלק מהשיחה)")
    if dyn:
        extra.append("זמן דיבור (שניות): " + ", ".join(f"{k}={v}" for k, v in dyn["talk_seconds"].items()))
        if dyn["interruptions"]:
            extra.append(f"קטיעות: {len(dyn['interruptions'])}")
    out = _ollama_json(SUMMARY_TASK, lines + "\n\n" + "\n".join(extra))
    if "error" in out:
        return {"topic": None, "summary": None, "moments": []}
    text = " ".join(u["text"] for u in U)
    names = {u["name"] for u in U if u["name"]}
    out["moments"] = [m for m in (out.get("moments") or []) if isinstance(m, str) and m.strip("״\"' ")[:12] in text][:3]
    out["signals"] = [s for s in (out.get("signals") or []) if s in SIGNALS][:3]
    pp = out.get("per_person") if isinstance(out.get("per_person"), dict) else {}
    out["per_person"] = {k: v for k, v in pp.items() if k in names and isinstance(v, str)}   # no invented people
    return out


# ------------------------------------------------------------------ meetings ("record a meeting" on the phone)
# 2026-10-14: the user starts a meeting on the phone and ends it there. Every recording in between carries meet=<id>
# (ctx "meet:<id>"): one conversation however long the pauses, kept away from home too (the user chose to record it),
# analysed before other recordings, and summarised as a meeting (summary, decisions, tasks, next steps) once the
# phone's "end" arrived and every recording of it is analysed. The phone reads it at GET /home/api/meeting?id=.
MEET_PREFIX = "meet:"
MEETING_CHARS = 9000          # transcript characters per summary call; longer meetings are summarised in parts
MEETING_STALE_H = 3           # a meeting whose phone never sent "end": ended 3 h after its last recording


def is_meet(ctx):
    return bool(ctx) and str(ctx).startswith(MEET_PREFIX)


def meet_id(v):
    return re.sub(r"[^A-Za-z0-9_-]", "", str(v or ""))[:40] or None


def meeting_seen(c, mid, device, st, cal=None):
    """A recording of meeting mid arrived (store_chunk): create the meeting, or bring a finished one back for a
    new summary (a late recording)."""
    title = (cal or "").replace("📋", "").replace("פגישה:", "").strip()[:80] or None
    if title == "פגישה":                                  # the calendar marker of an untitled meeting is not its title
        title = None
    now = iso(datetime.now())
    c.execute("INSERT OR IGNORE INTO meetings (id, device, title, started, status, updated) VALUES (?,?,?,?,'recording',?)",
              (mid, device, title, iso(st), now))
    c.execute("UPDATE meetings SET started=min(started, ?), updated=?, title=coalesce(title, ?), "
              "status=CASE WHEN status IN ('done','empty','summarising') THEN 'ended' ELSE status END WHERE id=?",
              (iso(st), now, title, mid))


def meeting_end(device, mid, t0=None, t1=None, title=None):
    """The phone's "end meeting" (sent after the meeting's recordings). Sent again = summarise again."""
    mid = meet_id(mid)
    if not mid:
        return {"ok": False, "msg": "no meeting id"}
    now = datetime.now()
    title = (title or "").strip()[:80] or None
    with db() as c:
        c.execute("INSERT OR IGNORE INTO meetings (id, device, title, started, status, updated) VALUES (?,?,?,?,'ended',?)",
                  (mid, clean_device(device), title, iso(t0 or now), iso(now)))
        c.execute("UPDATE meetings SET ended=coalesce(?, ended, ?), title=coalesce(?, title), status='ended', updated=? "
                  "WHERE id=?", (iso(t1) if t1 else None, iso(now), title, iso(now), mid))
    log(f"meeting {mid} ended ({device})")
    return {"ok": True, "id": mid}


def name_meetings():
    """Summarised meetings without a title get a short one, and every one gets a line about what it was about
    (me_period.fill: a few per pass, older meetings too; a title the user typed is kept)."""
    import me_period
    try:
        me_period.fill(db, lambda system, user: _ollama_json(system, user), limit=3, log=log)
    except Exception as exc:  # noqa: BLE001
        log(f"meeting names failed {exc!r}")


def conv_meeting(c, cid):
    r = c.execute("SELECT ctx FROM conversations WHERE id=?", (cid,)).fetchone()
    return r["ctx"][len(MEET_PREFIX):] if r and is_meet(r["ctx"]) else None


def finish_meetings():
    """Ended meetings whose recordings are all analysed -> the final meeting summary. Called from the worker loop."""
    now = datetime.now()
    with db() as c:
        c.execute("UPDATE meetings SET status='ended', ended=coalesce(ended, updated) WHERE status='recording' AND updated<?",
                  (iso(now - timedelta(hours=MEETING_STALE_H)),))
        rows = c.execute("SELECT id FROM meetings WHERE status='ended' ORDER BY updated").fetchall()
    for m in rows:
        ctx = MEET_PREFIX + m["id"]
        with db() as c:
            if c.execute("SELECT 1 FROM chunks WHERE ctx=? AND status='new' LIMIT 1", (ctx,)).fetchone():
                continue                                          # still transcribing
            conv = c.execute("SELECT id FROM conversations WHERE ctx=? ORDER BY id LIMIT 1", (ctx,)).fetchone()
            if not conv:
                c.execute("UPDATE meetings SET status='empty', updated=? WHERE id=?", (iso(now), m["id"]))
                continue
            c.execute("UPDATE meetings SET status='summarising', conv_id=?, updated=? WHERE id=?", (conv["id"], iso(now), m["id"]))
            try:
                n = rescore_conv(c, conv["id"])
                if n:
                    log(f"meeting {m['id']}: {n} lines re-named before the summary")
            except Exception as exc:  # noqa: BLE001
                log(f"meeting {m['id']} rescore failed {exc!r}")
        try:
            finish_conversation(conv["id"])
        except Exception as exc:  # noqa: BLE001
            log(f"meeting {m['id']} summary failed {exc!r}")
        with db() as c:
            st = (c.execute("SELECT status FROM conversations WHERE id=?", (conv["id"],)).fetchone() or {"status": None})["status"]
            c.execute("UPDATE meetings SET status=CASE WHEN status='summarising' THEN ? ELSE status END, updated=? WHERE id=?",
                      ("empty" if st == "empty" else "done", iso(datetime.now()), m["id"]))


MEETING_TASK = """אתה מסכם פגישה שהוקלטה. התמלול אוטומטי, בעברית (לפעמים מילים באנגלית), ויש בו שגיאות.
כל שורה מתחילה במספר: [12] שם: טקסט. "?" = דובר לא מזוהה.
כתוב בעברית, ענייני ותמציתי, רק לפי מה שנאמר. אל תמציא שמות, מספרים, תאריכים, החלטות או משימות.
החזר JSON בלבד:
{"topic": "2-6 מילים",
 "purpose": "משפט אחד: לשם מה נפגשו, רק אם זה עולה מהשיחה, אחרת null",
 "summary": "3-6 משפטים: על מה דיברו ולמה הגיעו",
 "topics": ["נושא עיקרי, 2-5 מילים, עד 6"],
 "conclusions": ["מסקנה או הבנה שעלתה, עד 4"],
 "open_questions": ["שאלה שנשארה פתוחה, עד 4"],
 "next_steps": ["הצעד הבא, עד 4"],
 "items": [{"type": "decision|promise|agreed|request", "line": 12, "quote": "ציטוט מילה במילה מהשורה, 5-15 מילים",
            "what": "תיאור קצר", "owner": "מי יבצע: רק אם נאמר בשמו או שהדובר התחייב בעצמו, אחרת null",
            "when": "המועד במילים שנאמרו, בשפה שבה נאמרו (למשל \"עד יום חמישי\" או \"by Friday\"), רק אם נאמר, אחרת null"}],
 "per_person": {"שם": "משפט אחד: מה האדם הזה אמר או רצה בפגישה"}}
decision = החלטה שהתקבלה ונאמרה כהחלטה. promise = מישהו מתחייב לעשות משהו בעצמו. agreed = משימה שסוכם שתתבצע.
request = מישהו מבקש מאדם אחר לעשות משהו. רעיון, אפשרות ("אולי", "אפשר"), רצון, תנאי או שאלה אינם פריט.
אם אין, החזר רשימה ריקה. עדיף לא להחזיר פריט מאשר לנחש."""

MEETING_PART_TASK = """אתה מסכם חלק אחד מתוך פגישה ארוכה שהוקלטה. התמלול אוטומטי, בעברית, ויש בו שגיאות.
כל שורה מתחילה במספר: [12] שם: טקסט. "?" = דובר לא מזוהה. כתוב בעברית, רק לפי מה שנאמר בחלק הזה. אל תמציא.
החזר JSON בלבד:
{"summary": "2-4 משפטים על החלק הזה", "topics": ["נושא"], "conclusions": ["מסקנה"], "open_questions": ["שאלה פתוחה"],
 "next_steps": ["מה נשאר פתוח"],
 "items": [{"type": "decision|promise|agreed|request", "line": 12, "quote": "ציטוט מילה במילה, 5-15 מילים", "what": "תיאור קצר",
            "owner": "מי יבצע רק אם נאמר, אחרת null", "when": "המועד במילים ובשפה שבהן נאמר, רק אם נאמר, אחרת null"}]}
decision = החלטה שהתקבלה. promise = התחייבות של הדובר. agreed = משימה שסוכמה. request = בקשה מאדם אחר. אם אין: רשימה ריקה."""

MEETING_JOIN_TASK = """לפניך סיכומים של חלקי פגישה אחת, לפי הסדר. אחד אותם לסיכום אחד של כל הפגישה, בעברית.
אל תוסיף דבר שלא מופיע בחלקים. החזר JSON בלבד:
{"topic": "2-6 מילים", "purpose": "לשם מה נפגשו, או null", "summary": "3-6 משפטים על כל הפגישה",
 "topics": ["עד 6, בלי כפילויות"], "conclusions": ["עד 4"], "open_questions": ["עד 4"], "next_steps": ["מה נשאר פתוח, עד 4"]}"""
MEETING_LISTS = {"topics": 6, "conclusions": 4, "open_questions": 4, "next_steps": 4}


def _meeting_lines(L):
    """[n] name: text, numbered over the whole meeting (the items point at these numbers)."""
    return [f"[{i + 1}] {u['name'] or '?'}: {u['text']}" for i, u in enumerate(L)]


def _str_list(v, n):
    return [s.strip() for s in (v if isinstance(v, list) else []) if isinstance(s, str) and s.strip()][:n]


OWNER_SELF = {"אני", "אנוכי", "i", "me"}


def meeting_owner(owner, kind, L, i):
    """Who does a meeting item: only when it was said. A promise is its speaker's; an agreement / request names someone
    only when that name is in the line or the next one ("דנה, תשלחי את זה"), or the model's owner is the speaker of a
    promise / agreement. A decision has no owner. Anything else -> None ("לא נקבע")."""
    from he_text import he_variants
    if kind == "decision":
        return None
    sp = L[i]["name"]
    o = " ".join(str(owner).split()) if isinstance(owner, str) else ""
    if o.lower() in ("", "?", "null", "none", "לא ידוע", "לא נקבע"):
        return sp if kind == "promise" and sp else None
    if o.lower() in OWNER_SELF:
        return sp if kind in ("promise", "agreed") and sp else None
    if sp and kind in ("promise", "agreed") and _qwords(o)[:1] == _qwords(sp)[:1]:
        return sp
    w = _qwords(o)[:1]
    if not w:
        return None
    near = set()
    for x in _qwords(" ".join(u["text"] for u in L[i:i + 2])):
        near |= set(he_variants(x)) | {x}
    return o[:40] if (set(he_variants(w[0])) | {w[0]}) & near else None


def meeting_items(L, raw, model=None):
    """The model's meeting items -> checked rows: the quote must really be in a line (check_items, the same path as every
    conversation's items), the due time must be said, the owner only as meeting_owner() allows."""
    out, seen = [], set()
    for t in raw if isinstance(raw, list) else []:
        rows = check_items(L, [t], model)
        if not rows or (rows[0]["utt_id"], rows[0]["kind"]) in seen:
            continue
        r = rows[0]
        seen.add((r["utt_id"], r["kind"]))
        i = next(k for k, u in enumerate(L) if u["id"] == r["utt_id"])
        r["owner"] = meeting_owner(t.get("owner"), r["kind"], L, i)
        out.append(r)
    return out[:30]


def summarise_meeting(U, dyn):
    """Meeting summary: topic, purpose, summary, topics, conclusions, open questions, next steps (model text, shown as a
    summary) + decisions and action items, each tied to the line it was said in (kept only when its quote was said)."""
    empty = {"topic": None, "summary": None, "moments": [], "decisions": [], "tasks": [], "next_steps": [], "items": []}
    L = [{"id": u["id"], "name": u["name"], "how": u["how"], "text": u["text"]} for u in U if (u["text"] or "").strip()]
    text = " ".join(u["text"] for u in L)
    if len(text) < 40:
        return empty
    names = {u["name"] for u in U if u["name"]}
    talk = ("\n\nזמן דיבור (שניות): " + ", ".join(f"{k}={v}" for k, v in dyn["talk_seconds"].items())) if dyn else ""
    parts, cur, size = [], [], 0
    for ln in _meeting_lines(L):
        if cur and size + len(ln) > MEETING_CHARS:
            parts.append(cur)
            cur, size = [], 0
        cur.append(ln)
        size += len(ln) + 1
    parts.append(cur)
    items = []
    if len(parts) == 1:
        out = _ollama_json(MEETING_TASK, "\n".join(parts[0]) + talk, num_ctx=12288)
        if "error" in out:
            return empty
        items = meeting_items(L, out.get("items"), out.get("model"))
    else:
        notes = []
        for i, p in enumerate(parts):
            o = _ollama_json(MEETING_PART_TASK, f"חלק {i + 1} מתוך {len(parts)}:\n" + "\n".join(p), num_ctx=12288)
            if "error" in o:
                continue
            items += [r for r in meeting_items(L, o.get("items"), o.get("model"))
                      if (r["utt_id"], r["kind"]) not in {(x["utt_id"], x["kind"]) for x in items}]
            notes.append(f"חלק {i + 1}: " + json.dumps({k: o.get(k) for k in ("summary",) + tuple(MEETING_LISTS)},
                                                       ensure_ascii=False))
        if not notes:
            return empty
        out = _ollama_json(MEETING_JOIN_TASK, "\n".join(notes)[:14000] + talk, num_ctx=12288)
        if "error" in out:                                    # the parts are still worth showing
            out = {"topic": None, "summary": " ".join(json.loads(n.split(": ", 1)[1]).get("summary") or "" for n in notes)[:1500]}
        out["per_person"] = {}
    pp = out.get("per_person") if isinstance(out.get("per_person"), dict) else {}
    out.update({k: _str_list(out.get(k), n) for k, n in MEETING_LISTS.items()})
    out.update(items=items[:30], decisions=[r["what"] for r in items if r["kind"] == "decision"],
               tasks=[r for r in items if r["kind"] != "decision"], moments=[], signals=[], mood=None,
               per_person={k: v for k, v in pp.items() if k in names and isinstance(v, str)})
    for k in ("topic", "summary", "purpose"):
        if not isinstance(out.get(k), str) or out[k].strip().lower() in ("", "null"):
            out[k] = None
    return out


def save_meeting(mid, cid, summ):
    """The meeting's own parts -> meetings.result; its decisions and tasks go to the item list with their line (open
    ones are replaced; ones the user already marked done / dismissed / confirmed are kept and not added again)."""
    res = {k: summ.get(k) or [] for k in ("decisions",) + tuple(MEETING_LISTS)}
    res["purpose"], res["model"] = summ.get("purpose"), summ.get("model")
    now = iso(datetime.now())
    with db() as c:
        handled = {(r["utt_id"], r["kind"]) for r in c.execute("SELECT utt_id, kind FROM tasks WHERE conv_id=? AND state!='open' "
                                                              "AND utt_id IS NOT NULL", (cid,))}
        c.execute("DELETE FROM tasks WHERE conv_id=? AND state='open'", (cid,))
        for r in summ.get("items") or []:
            if (r["utt_id"], r["kind"]) in handled:
                continue
            c.execute("INSERT INTO tasks (conv_id, who, what, due, quote, created, kind, utt_id, who_how, model, owner) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (cid, r["who"] or "?", r["what"], r["due"], r["quote"], now,
                                                         r["kind"], r["utt_id"], r["who_how"], r["model"], r.get("owner")))
        c.execute("UPDATE meetings SET result=?, conv_id=?, updated=? WHERE id=?",
                  (json.dumps(res, ensure_ascii=False), cid, now, mid))


def rescore_conv(c, cid):
    """Before a meeting's summary: its machine-named / unnamed lines against the voices as taught now (names fixed
    during the meeting). The same rule as label(); the user's own voice is never put on the call's other side."""
    from home_analyze import SIM_MIN, MARGIN, best_two
    cands = current_cands(c)
    if not cands:
        return 0
    n = 0
    for r in c.execute("SELECT id, speaker, emb, side FROM utterances WHERE conv_id=? AND emb IS NOT NULL "
                       "AND coalesce(how,'') != 'user' AND media IS NULL", (cid,)).fetchall():
        best, s1, s2 = best_two(np.frombuffer(r["emb"], dtype=np.float32), cands)
        new = best if (s1 >= SIM_MIN and s1 - s2 >= MARGIN) else None
        if not new or new == TV or new == r["speaker"] or (new == owner_id() and r["side"] == "system"):
            continue
        c.execute("UPDATE utterances SET speaker=?, name=?, how='voice', score=? WHERE id=?",
                  (new, name_of(c, new), round(s1, 3), r["id"]))
        n += 1
    return n


def _meeting_task(t, lines_by_id):
    """A task row as the meeting screens show it: who = the owner ("?" = not said), said_by = the line's speaker."""
    t = dict(t)
    said = t.get("who")
    t["owner"] = t.get("owner") if t.get("kind") else (said if said and said != "?" else None)   # older rows: who was the owner
    t["said_by"] = said if t.get("kind") and said != "?" else None
    t["who"] = t["owner"] or "?"
    u = lines_by_id.get(t.get("utt_id"))
    t["t0"] = u["t0"] if u else None
    return t


def meeting_view(c, mid):
    """Everything the phone shows after a meeting: progress while it is processed, then summary, decisions, tasks,
    next steps, the transcript and ready-to-send text."""
    m = c.execute("SELECT * FROM meetings WHERE id=?", (meet_id(mid),)).fetchone()
    if not m:
        return {"meeting": None}
    ctx = MEET_PREFIX + m["id"]
    n = {r["status"]: r["n"] for r in c.execute("SELECT status, count(*) AS n FROM chunks WHERE ctx=? GROUP BY status", (ctx,))}
    conv = c.execute("SELECT * FROM conversations WHERE ctx=? ORDER BY id LIMIT 1", (ctx,)).fetchone()
    U = c.execute("SELECT id, t0, t1, seconds, speaker, name, text, how, side FROM utterances WHERE conv_id=? AND media IS NULL "
                  "AND text!='' ORDER BY t0", (conv["id"],)).fetchall() if conv else []
    res = json.loads(m["result"]) if m["result"] else {}
    by_id = {u["id"]: u for u in U}
    rows = [_meeting_task(r, by_id) for r in c.execute(
        "SELECT id, who, owner, what, due, quote, state, kind, utt_id, who_how FROM tasks WHERE conv_id=? "
        "AND state!='dismissed' ORDER BY id", (conv["id"],))] if conv else []
    tasks = [t for t in rows if t["kind"] != "decision"]
    secs = None
    if m["started"] and m["ended"]:
        secs = max(0, (datetime.fromisoformat(m["ended"]) - datetime.fromisoformat(m["started"])).total_seconds())
    elif conv:
        secs = conv["seconds"]
    v = {"meeting": {k: m[k] for k in ("id", "device", "title", "started", "ended", "status", "conv_id")},
         "progress": {"chunks": sum(n.values()), "done": n.get("done", 0), "waiting": n.get("new", 0), "failed": n.get("failed", 0)},
         "seconds": secs, "topic": conv["topic"] if conv else None, "summary": conv["summary"] if conv else None,
         "people": json.loads(conv["people"] or "[]") if conv else [],
         "per_person": json.loads(conv["per_person"] or "{}") if conv and conv["per_person"] else {},
         "decisions": res.get("decisions") or [], "next_steps": res.get("next_steps") or [], "tasks": tasks,
         "lines": [{"id": u["id"], "t0": u["t0"], "t1": u["t1"], "seconds": u["seconds"], "speaker": u["speaker"],
                    "name": u["name"], "text": u["text"], "how": u["how"], "side": u["side"]} for u in U]}
    # 2026-10-18 (UX phase 5): the workspace's parts. decision_items: decisions tied to their line (the checked-quote
    # path); purpose / topics / conclusions / open questions are the model's summary text; marks = "סמן רגע חשוב"
    v.update(decision_items=[t for t in rows if t["kind"] == "decision"], purpose=res.get("purpose"),
             topics=res.get("topics") or [], conclusions=res.get("conclusions") or [],
             open_questions=res.get("open_questions") or [], source=m["source"] if "source" in m.keys() else None,
             owner_name=name_of(c, owner_id()))
    until = m["ended"] or iso(datetime.now())
    v["marks"] = [dict(r) for r in c.execute("SELECT id, t, note FROM marks WHERE device=? AND t>=? AND t<=? ORDER BY t",
                                             (m["device"], m["started"] or until, until))] if m["device"] == PC_DEVICE else []
    v["live"] = PCREC.status() if PCREC and PCREC.meet == m["id"] else None
    v["share_text"], v["transcript_text"] = meeting_texts(v)
    # the "download recording" button: only when some of its recordings are still kept (audio policy)
    v["has_audio"] = bool(c.execute("SELECT 1 FROM chunks WHERE ctx=? AND file IS NOT NULL LIMIT 1", (ctx,)).fetchone())
    return v


def meeting_texts(v):
    """(summary to send, full transcript) as plain text that reads well in WhatsApp / mail."""
    m = v["meeting"]
    title = m.get("title") or v.get("topic") or "פגישה"
    mins = round((v.get("seconds") or 0) / 60)
    info = [(m.get("started") or "")[:16].replace("T", " "), f"{mins} דק׳" if mins else "",
            ("משתתפים: " + ", ".join(v["people"])) if v["people"] else ""]
    out = [f"📋 *{title}*", " · ".join(x for x in info if x)]
    if v.get("summary"):
        out += ["", "*סיכום*", v["summary"]]
    if v["decisions"]:
        out += ["", "*החלטות*"] + [f"• {d}" for d in v["decisions"]]
    if v["tasks"]:
        out += ["", "*משימות*"] + [f"• {'✓ ' if t.get('state') == 'done' else ''}"
                                   f"{(t['who'] + ': ') if t['who'] and t['who'] != '?' else ''}{t['what']}"
                                   f"{(' (' + t['due'] + ')') if t['due'] else ''}" for t in v["tasks"]]
    if v.get("open_questions"):
        out += ["", "*שאלות פתוחות*"] + [f"• {q}" for q in v["open_questions"]]
    if v["next_steps"]:
        out += ["", "*הצעדים הבאים*"] + [f"• {s}" for s in v["next_steps"]]
    out += ["", "— סוכם בשמע · התמלול נעשה במחשב בבית, בלי ענן"]
    tr = "\n".join(f"{u['t0'][11:16]} {u['name'] or 'לא מזוהה'}: {u['text']}" for u in v["lines"])
    return "\n".join(out), tr


def meetings_list(c, device=None, limit=30):
    import me_period
    me_period.ensure(c)
    q = "SELECT m.id, m.device, m.title, m.started, m.ended, m.status, k.topic, k.seconds, k.people, m.oneline, " \
        "m.title_auto, " \
        "(SELECT count(*) FROM tasks t WHERE t.conv_id=m.conv_id AND t.state IN ('open','confirmed') " \
        "AND coalesce(t.kind,'')!='decision') AS open_tasks FROM meetings m " \
        "LEFT JOIN conversations k ON k.id=m.conv_id" + (" WHERE m.device=?" if device else "") + " ORDER BY m.started DESC LIMIT ?"
    out = []
    for r in c.execute(q, ((clean_device(device), limit) if device else (limit,))):
        m = dict(r)
        m["title"] = me_period.shown_title(m["title"], m["topic"])     # never the "פגישה" placeholder
        if m["started"] and m["ended"]:
            m["seconds"] = max(0, (datetime.fromisoformat(m["ended"]) - datetime.fromisoformat(m["started"])).total_seconds())
        out.append(m)
    return out


def meetings_done(c, device):
    """Meetings of this phone summarised in the last 2 days (the phone notifies once per meeting)."""
    return [r["id"] for r in c.execute("SELECT id FROM meetings WHERE device=? AND status IN ('done','empty') AND updated>=?",
                                       (device, iso(datetime.now() - timedelta(days=2))))]


def meeting_of_conv(c, cid):
    mid = conv_meeting(c, cid)
    if not mid:
        return None
    m = c.execute("SELECT title, status, result FROM meetings WHERE id=?", (mid,)).fetchone()
    res = json.loads(m["result"]) if m and m["result"] else {}
    return {"id": mid, "title": m["title"] if m else None, "status": m["status"] if m else None,
            "decisions": res.get("decisions") or [], "next_steps": res.get("next_steps") or [],
            "tasks": [_meeting_task(r, {}) for r in c.execute("SELECT id, who, owner, what, due, state, kind, utt_id FROM tasks "
                                                              "WHERE conv_id=? AND state!='dismissed' AND coalesce(kind,'')!='decision' "
                                                              "ORDER BY id", (cid,))]}


DAY_TASK = """אתה כותב סיכום יום של מה שנשמע, לפי סיכומי השיחות של היום בלבד. כל שיחה מתחילה במספר בסוגריים, למשל [3].
עברית, עובדתי, בלי להמציא. התמלול אוטומטי ויש בו שגיאות: אל תהפוך משפט עמום, בדיחה או אפשרות לעובדה או להחלטה.
החזר JSON:
{"summary": "משפט אחד או שניים, קצרים: על מה דיברו היום",
 "mood": "חצי משפט על האווירה, או null",
 "topics": [{"text": "נושא, 2-5 מילים", "conv": מספר השיחה}],
 "highlights": [{"text": "רגע או אירוע בולט, שורה קצרה, בלשון של הסיכום", "conv": מספר השיחה}]}
עד 4 פריטים בכל רשימה. אל תכתוב החלטות או מסקנות שלא כתובות במפורש בסיכום."""
# Decisions and open questions are NOT taken from here: measured 2026-10-17 on a real day, the 4B model turned
# "there is an intention to..." in a conversation summary into a decision 4 times out of 4. They come only from
# sources with evidence (meeting summaries, quote-checked tasks) until a quote-checked extractor exists.
DAY_LISTS = ("topics", "highlights")


def day_detail(out, conv_ids):
    """The model's lists -> [{text, conv_id}], kept only when they name one of the day's conversations ([n] -> id)."""
    det = {}
    for k in DAY_LISTS:
        items = []
        for x in (out.get(k) if isinstance(out.get(k), list) else [])[:4]:
            if not isinstance(x, dict) or not isinstance(x.get("text"), str) or not x["text"].strip():
                continue
            try:
                n = int(str(x.get("conv")).strip("[] "))
            except ValueError:
                continue
            if 1 <= n <= len(conv_ids):                   # a claim with no conversation behind it is dropped
                items.append({"text": x["text"].strip()[:160], "conv_id": conv_ids[n - 1]})
        det[k] = items
    return det


def summarize_day(day):
    with db() as c:
        convs = c.execute("SELECT id, start, end, topic, summary, mood_text, people, moments FROM conversations "
                          "WHERE substr(start,1,10)=? AND status='done' AND summary IS NOT NULL ORDER BY start", (day,)).fetchall()
    if not convs:
        return {"ok": False, "msg": "אין עדיין שיחות מסוכמות ביום הזה"}
    txt = "\n".join(f"[{i + 1}] {r['start'][11:16]}-{r['end'][11:16]} [{', '.join(json.loads(r['people'] or '[]')) or 'לא מזוהים'}] "
                    f"{r['topic'] or ''}: {r['summary']} ({r['mood_text'] or ''})" for i, r in enumerate(convs))[:9000]
    out = _ollama_json(DAY_TASK, txt, num_ctx=12288)
    if "error" in out:
        return {"ok": False, "msg": out["error"]}
    det = day_detail(out, [r["id"] for r in convs])
    with db() as c:
        c.execute("INSERT OR REPLACE INTO daily (day, summary, highlights, mood, conversations, updated, model, detail) "
                  "VALUES (?,?,?,?,?,?,?,?)", (day, out.get("summary") if isinstance(out.get("summary"), str) else None,
                                               json.dumps([h["text"] for h in det["highlights"]], ensure_ascii=False),
                                               out.get("mood") if isinstance(out.get("mood"), str) else None, len(convs),
                                               iso(datetime.now()), out.get("model"), json.dumps(det, ensure_ascii=False)))
    return {"ok": True}


def _quote_line(c, cid, quote):
    """The line in conversation cid that a task's quote came from (same normalised start), or None."""
    q = " ".join(str(quote or "").split())[:14]
    if len(q) < 8:
        return None
    for u in c.execute("SELECT id, t0, text FROM utterances WHERE conv_id=? AND media IS NULL ORDER BY t0", (cid,)):
        if q in " ".join((u["text"] or "").split()):
            return {"utt_id": u["id"], "t0": u["t0"]}
    return None


BRIEF_MAX = 5

# --- opt-in reminders (2026-10-20). Owner's rule: an item is reminded only after the user asked for it on that item
# (phone or PC); extraction can be wrong, so nothing - not even a confirmed item - gets a reminder by itself.
REMIND_HOUR = 9
_HE_WEEKDAYS = {"ראשון": 6, "שני": 0, "שלישי": 1, "רביעי": 2, "חמישי": 3, "שישי": 4, "שבת": 5}
_HE_NUM = {"יומיים": 2, "שלושה": 3, "שלוש": 3, "ארבעה": 4, "ארבע": 4, "חמישה": 5, "חמש": 5, "שישה": 6, "שש": 6}


def due_to_time(due, said_at):
    """A said due time ("מחר בבוקר", "ביום שלישי", "בעוד שלושה ימים בשעה 17:00", "25/10") -> "YYYY-MM-DDTHH:MM"
    counted from when it was said, or None when it can't be read. Only a suggestion for the picker."""
    if not isinstance(due, str) or not due.strip() or not said_at:
        return None
    try:
        base = datetime.fromisoformat(str(said_at)[:19])
    except ValueError:
        return None
    s = due.replace("״", '"').replace("-", " ")
    words = re.findall(r"[֐-׿\"']+|\d{1,2}[:/.]\d{1,2}(?:[/.]\d{2,4})?|\d+", s)
    bare = [re.sub(r"^(?:וב|וה|ב|ה|ו|ל)(?=[֐-׿]{3,})", "", w) for w in words]
    day, hour, minute = None, None, 0
    m = re.search(r"(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2,4}))?", s)
    if m and ":" not in m.group(0):
        y = int(m.group(3)) if m.group(3) else base.year
        y = y + 2000 if y < 100 else y
        try:
            day = datetime(y, int(m.group(2)), int(m.group(1)))
            if not m.group(3) and day.date() < base.date():
                day = day.replace(year=y + 1)
        except ValueError:
            day = None
    if day is None:
        if "מחרתיים" in bare:
            day = base + timedelta(days=2)
        elif "מחר" in bare:
            day = base + timedelta(days=1)
        elif any(w in bare for w in ("היום", "ערב")) or "הערב" in words:
            day = base
        elif "שבוע" in bare and ("הבא" in bare or "עוד" in bare):
            day = base + timedelta(days=7)
        else:
            for i, w in enumerate(bare):
                if w in ("ימים", "יום") and i and (bare[i - 1] in _HE_NUM or bare[i - 1].isdigit()):
                    day = base + timedelta(days=_HE_NUM.get(bare[i - 1]) or int(bare[i - 1]))
                    break
                if w == "יומיים":
                    day = base + timedelta(days=2)
                    break
            if day is None:
                for i, w in enumerate(words):
                    wd = _HE_WEEKDAYS.get(re.sub(r"^ו?(?:ב|ביום)(?=[֐-׿]{3,})", "", w))
                    # "שני" alone is also "second": only after "יום" / "ב" ("ביום שני", "בשני")
                    if wd is not None and (w != "שני" or (i and bare[i - 1] == "יום")):
                        day = base + timedelta(days=(wd - base.weekday() - 1) % 7 + 1)
                        break
    if day is None:
        return None
    m = re.search(r"(\d{1,2}):(\d{2})", s) or re.search(r"(?:שעה|ב)\s*(\d{1,2})(?!\d|[/.])", s)
    if m and int(m.group(1)) < 24:
        hour, minute = int(m.group(1)), int(m.group(2)) if m.lastindex and m.lastindex > 1 else 0
        if hour < 8 and any(w in bare for w in ("ערב", "צהריים", "אחה\"צ")):
            hour += 12
    elif "צהריים" in bare:
        hour = 16 if "אחר" in bare or "אחרי" in bare else 13
    elif "ערב" in bare or "הערב" in words:
        hour = 19
    elif "בוקר" in bare:
        hour = 9
    out = day.replace(hour=REMIND_HOUR if hour is None else hour, minute=minute, second=0, microsecond=0)
    return out.strftime("%Y-%m-%dT%H:%M") if out > base else None


def _remind_time(at):
    """The user's chosen time -> "YYYY-MM-DDTHH:MM", or None when it is not a time."""
    try:
        return datetime.fromisoformat(str(at).strip()[:19]).strftime("%Y-%m-%dT%H:%M")
    except (TypeError, ValueError):
        return None


def set_reminder(tid, at):
    """POST /home/api/task_remind: the user asked for a reminder on this item at `at`, or cancelled it (at=None)."""
    when = None
    if at not in (None, ""):
        when = _remind_time(at)
        if not when:
            return {"ok": False, "msg": "זמן לא מובן"}
        dt = datetime.fromisoformat(when)
        if dt < datetime.now() - timedelta(minutes=1):
            return {"ok": False, "msg": "הזמן הזה כבר עבר"}
        if dt > datetime.now() + timedelta(days=400):
            return {"ok": False, "msg": "רחוק מדי"}
    with db() as c:
        t = c.execute("SELECT state FROM tasks WHERE id=?", (int(tid),)).fetchone()
        if not t:
            return {"ok": False, "msg": "הפריט לא נמצא"}
        if when and t["state"] not in ("open", "confirmed"):
            return {"ok": False, "msg": "הפריט כבר סגור"}
        c.execute("UPDATE tasks SET remind_at=? WHERE id=?", (when, int(tid)))
    return {"ok": True, "id": int(tid), "remind_at": when,
            "at_ms": int(datetime.fromisoformat(when).timestamp() * 1000) if when else None}   # this PC's time zone


def reminders(c):
    """Every reminder the user set on a still-open item, for the phone to schedule (with epoch ms in this PC's time
    zone). Done / deleted items drop out, so the phone cancels them on its next sync."""
    out = []
    for t in c.execute("SELECT id, conv_id, who, what, quote, remind_at FROM tasks WHERE remind_at IS NOT NULL "
                       "AND state IN ('open','confirmed') ORDER BY remind_at LIMIT 100"):
        try:
            ms = int(datetime.fromisoformat(t["remind_at"]).timestamp() * 1000)
        except ValueError:
            continue
        out.append({"id": t["id"], "conv_id": t["conv_id"], "text": t["what"], "quote": t["quote"],
                    "who": t["who"] if t["who"] and t["who"] != "?" else None, "at": t["remind_at"], "at_ms": ms})
    return out


def brief(c, day):
    """'What matters today' for the home page: at most 5 items, every one with evidence behind it. Kinds with
    nothing in them are simply absent. Tasks point at the exact line (their quote was checked when they were made);
    decisions come only from recorded meetings; conversations the user marked; voices worth naming. Day-summary
    highlights stay in the summary card: they are a model's reading of summaries, not evidence."""
    convs = {r["id"]: r for r in c.execute("SELECT id, start, topic, marked FROM conversations WHERE substr(start,1,10)=? "
                                           "AND status!='empty'", (day,))}
    items = []
    if convs:
        ph = ",".join("?" * len(convs))
        for r in c.execute(f"SELECT m.conv_id, m.title, m.result FROM meetings m WHERE m.conv_id IN ({ph}) AND m.result IS NOT NULL",
                           list(convs)):
            res = json.loads(r["result"])
            for d in [d for d in (res.get("decisions") or []) if d not in (res.get("done") or [])][:3]:    # "בוצע" hides it
                items.append({"kind": "decision", "text": d, "conv_id": r["conv_id"], "src": "meeting", "sure": True,
                              "t0": convs[r["conv_id"]]["start"]})
        # extracted items: a candidate (state open) until the user confirms it; both point at the line it was said in
        for t in c.execute(f"SELECT id, conv_id, who, who_how, what, due, quote, kind, utt_id, state, remind_at FROM tasks "
                           f"WHERE state IN ('open','confirmed') AND conv_id IN ({ph}) ORDER BY id", list(convs)):
            it = {"kind": "decision" if t["kind"] == "decision" else "task", "item_kind": t["kind"] or "promise", "id": t["id"],
                  "text": t["what"], "who": t["who"] if t["who"] and t["who"] != "?" else None, "who_sure": t["who_how"] in ("user", "voice", None),
                  "due": t["due"], "quote": t["quote"], "conv_id": t["conv_id"], "src": "quote", "sure": t["state"] == "confirmed",
                  "t0": convs[t["conv_id"]]["start"], "remind_at": t["remind_at"]}
            due_at = due_to_time(t["due"], convs[t["conv_id"]]["start"])
            if due_at:
                it["due_at"] = due_at                      # only offered in the picker; never set by itself
            if t["utt_id"]:
                it["utt_id"] = t["utt_id"]
            else:
                it.update(_quote_line(c, t["conv_id"], t["quote"]) or {})
            items.append(it)
    for cid, k in convs.items():
        if k["marked"]:
            items.append({"kind": "marked", "text": k["topic"] or "שיחה שסימנת", "conv_id": cid, "src": "mark", "t0": k["start"]})
    order = {"decision": 0, "task": 1, "marked": 2}
    items.sort(key=lambda i: (order[i["kind"]], not i.get("sure", True), i["t0"]))     # confirmed before candidates
    # last place: unnamed voices worth naming (only when there are enough to matter)
    unk = teach_count(c, day)                 # only lines the teaching screen will really show
    if unk >= 5:
        items = items[:BRIEF_MAX - 1] + [{"kind": "teach", "n": unk, "text": f"{unk} משפטים ללמד", "src": "teach"}]
    return {"day": day, "items": items[:BRIEF_MAX]}


def decision_state(cid, text, state):
    """A meeting decision from "what matters today": "done" keeps it in the meeting summary but off the list,
    "deleted" takes it out of the summary (kept aside for undo), "open" undoes either."""
    with db() as c:
        m = c.execute("SELECT id, result FROM meetings WHERE conv_id=? AND result IS NOT NULL", (cid,)).fetchone()
        if not m:
            return {"ok": False, "msg": "הפגישה לא נמצאה"}
        res = json.loads(m["result"])
        dec, done, gone = res.get("decisions") or [], res.get("done") or [], res.get("deleted") or []
        if state == "done" and text in dec:
            if text not in done:
                done.append(text)
        elif state == "deleted" and text in dec:
            dec.remove(text); gone.append(text)
            done = [d for d in done if d != text]
        elif state == "open":
            done = [d for d in done if d != text]
            if text in gone:
                gone.remove(text); dec.append(text)
        else:
            return {"ok": False, "msg": "ההחלטה לא נמצאה"}
        res.update(decisions=dec, done=done, deleted=gone)
        c.execute("UPDATE meetings SET result=?, updated=? WHERE id=?", (json.dumps(res, ensure_ascii=False), iso(datetime.now()), m["id"]))
    return {"ok": True}


def daily_summaries():
    """Refresh today's day summary when it has new finished conversations (at most every 30 min)."""
    day = datetime.now().strftime("%Y-%m-%d")
    with db() as c:
        n = c.execute("SELECT count(*) FROM conversations WHERE substr(start,1,10)=? AND status='done' "
                      "AND summary IS NOT NULL", (day,)).fetchone()[0]
        d = c.execute("SELECT conversations, updated FROM daily WHERE day=?", (day,)).fetchone()
    if not n or (d and (d["conversations"] == n or
                        (datetime.now() - datetime.fromisoformat(d["updated"])).total_seconds() < 1800)):
        return
    summarize_day(day)


_last_retention = 0


def drop_audio(c, chunk_id, path):
    try:
        os.remove(path)
    except OSError:
        pass
    c.execute("UPDATE chunks SET file=NULL WHERE id=?", (chunk_id,))


def year_estimate(c, db_bytes=0):
    """GB per year if speech is kept as Opus 12 kbps (1500 B/s): from the speech seconds of the last 14 recorded days."""
    row = c.execute("SELECT coalesce(sum(seconds),0), count(DISTINCT substr(start,1,10)) FROM chunks "
                    "WHERE COALESCE(kind,'speech') IN ('speech','import') AND status='done' AND start >= ?",
                    (iso(datetime.now() - timedelta(days=14)),)).fetchone()
    days = max(1, row[1])
    per_day = row[0] / days * 1500
    return {"speech_min_per_day": round(row[0] / days / 60, 1), "est_gb_year": round(per_day * 365 / 1e9, 2),
            "est_gb_year_target": "4-10"}


def storage(c):
    """Space used by Shema + free space on the disk, per month, for the screen."""
    import shutil
    audio = sum(f.stat().st_size for f in AUDIO.rglob("*") if f.is_file()) if AUDIO.exists() else 0
    dbs = sum(f.stat().st_size for f in HOME.glob("home.sqlite*"))
    by_month = {}
    for d in AUDIO.glob("*") if AUDIO.exists() else []:
        if d.is_dir():
            by_month[d.name[:7]] = by_month.get(d.name[:7], 0) + sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
    hours = c.execute("SELECT coalesce(sum(seconds),0)/3600.0 FROM chunks WHERE file IS NOT NULL").fetchone()[0]
    du = shutil.disk_usage(HOME)
    days = c.execute("SELECT count(DISTINCT substr(start,1,10)) FROM chunks WHERE file IS NOT NULL").fetchone()[0] or 1
    per_day = audio / days
    return {"audio_mb": round(audio / 1e6, 1), "db_mb": round(dbs / 1e6, 1), "audio_hours": round(hours, 2),
            "files": c.execute("SELECT count(*) FROM chunks WHERE file IS NOT NULL").fetchone()[0],
            "by_month_mb": {k: round(v / 1e6, 1) for k, v in sorted(by_month.items())},
            "disk_free_gb": round(du.free / 1e9, 1), "disk_total_gb": round(du.total / 1e9, 1),
            "per_day_mb": round(per_day / 1e6, 1),
            "days_left_on_disk": int(du.free * 0.5 / per_day) if per_day else None,   # until half the free space
            "policy": config().get("audio_policy", "archive"),
            **year_estimate(c, dbs)}


def delete_audio_before(day):
    """Manual cleanup from the screen: delete recordings from before `day` (text and numbers stay)."""
    n = 0
    with db() as c:
        for r in c.execute("SELECT id, file FROM chunks WHERE file IS NOT NULL AND substr(start,1,10) < ? AND keep=0",
                           (day,)).fetchall():
            drop_audio(c, r["id"], r["file"])
            n += 1
    log(f"manual cleanup: audio of {n} recordings before {day} deleted")
    return {"ok": True, "deleted": n}


def needs_teaching(c, chunk_id):
    """Does this recording still hold something the user may want to hear before naming it?"""
    u = c.execute("SELECT count(*) FROM utterances WHERE chunk_id=? AND speaker IS NULL AND emb IS NOT NULL "
                  "AND seconds >= 1.2", (chunk_id,)).fetchone()[0]
    s_ = c.execute("SELECT count(*) FROM sounds WHERE chunk_id=? AND tag='צליל לא מזוהה'", (chunk_id,)).fetchone()[0]
    return bool(u or s_)


_opus_ok = None
_last_archive = 0.0


def opus_available():
    """Does this ffmpeg have the libopus encoder? (cached)"""
    global _opus_ok
    if _opus_ok is None:
        import voice_embed as VE
        try:
            out = subprocess.run([VE.FF, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=30).stdout
            _opus_ok = "libopus" in out
        except Exception:  # noqa: BLE001
            _opus_ok = False
    return _opus_ok


def to_opus(src, dst):
    """Mono 16 kHz Opus 12 kbps (voip). True when dst exists and has sound."""
    import voice_embed as VE
    r = subprocess.run([VE.FF, "-v", "error", "-y", "-i", src, "-ac", "1", "-ar", "16000", "-c:a", "libopus",
                        "-b:a", "12k", "-application", "voip", dst], capture_output=True, timeout=300)
    return r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 200


def archive_candidates(c, limit=None):
    q = ("SELECT id, file, seconds FROM chunks WHERE status='done' AND file IS NOT NULL AND keep=0 "
         "AND COALESCE(kind,'speech') IN ('speech','import') AND lower(file) NOT LIKE '%.ogg' AND lower(file) NOT LIKE '%.opus' "
         "ORDER BY start" + (f" LIMIT {int(limit)}" if limit else ""))
    return c.execute(q).fetchall()


def archive_pass(cfg=None, limit=200):
    """audio_policy 'archive': convert up to [limit] processed speech/import recordings to Opus 12k (the original is
    deleted only after the new file is verified), drop what policy says goes."""
    cfg = cfg or config()
    conv = freed = dropped = 0
    with db() as c:
        # sounds: as soon as nothing in them needs teaching (or after teach_days); enrolment: right after processing
        for r in c.execute("SELECT id, file, start, COALESCE(kind,'speech') k FROM chunks WHERE status='done' AND file IS NOT NULL "
                           "AND keep=0 AND COALESCE(kind,'speech') IN ('sound','enroll')").fetchall():
            age = (datetime.now() - datetime.fromisoformat(r["start"])).total_seconds() / 86400
            if r["k"] == "enroll" or age > cfg.get("teach_days", TEACH_DAYS) or not needs_teaching(c, r["id"]):
                drop_audio(c, r["id"], r["file"]); dropped += 1
        rows = archive_candidates(c, limit)
        if rows and not opus_available():
            log("archive: this ffmpeg has no libopus, speech recordings stay as they are")
            rows = []
        for r in rows:
            if not os.path.exists(r["file"]):
                c.execute("UPDATE chunks SET file=NULL WHERE id=?", (r["id"],)); continue
            dst = str(Path(r["file"]).with_suffix(".ogg"))
            if not to_opus(r["file"], dst):
                try:
                    os.remove(dst)
                except OSError:
                    pass
                continue
            freed += os.path.getsize(r["file"]) - os.path.getsize(dst)
            c.execute("UPDATE chunks SET file=? WHERE id=?", (dst, r["id"]))
            c.commit()
            try:
                os.remove(r["file"])
            except OSError:
                pass
            conv += 1
    if conv or dropped:
        log(f"archive: {conv} recordings -> Opus 12k (freed {freed / 1e6:.1f} MB), {dropped} sound/enrol recordings deleted")
    return {"converted": conv, "freed_mb": round(freed / 1e6, 1), "dropped": dropped}


def archive_dry_run():
    """What --archive-now would do: how many recordings, how much space now, and the estimate afterwards."""
    with db() as c:
        rows = archive_candidates(c)
        now = est = 0
        for r in rows:
            if r["file"] and os.path.exists(r["file"]):
                now += os.path.getsize(r["file"])
                est += int((r["seconds"] or 0) * 1500 * 1.03)         # 12 kbps + container
        snd = c.execute("SELECT id, file FROM chunks WHERE status='done' AND file IS NOT NULL AND keep=0 "
                        "AND COALESCE(kind,'speech') IN ('sound','enroll')").fetchall()
        snd_mb = sum(os.path.getsize(r["file"]) for r in snd if r["file"] and os.path.exists(r["file"])) / 1e6
    return {"to_convert": len(rows), "now_mb": round(now / 1e6, 1), "after_mb": round(est / 1e6, 1),
            "freed_mb": round((now - est) / 1e6, 1), "sound_enroll_files": len(snd), "sound_enroll_mb": round(snd_mb, 1),
            "opus_in_ffmpeg": opus_available()}


def retention(force=False):
    """Apply the audio policy. Runs every 10 minutes from the idle worker (and once per analysed chunk)."""
    global _last_retention, _last_archive
    if not force and time.time() - _last_retention < 600:
        return
    _last_retention = time.time()
    cfg = config()
    policy = cfg.get("audio_policy", "archive")
    n = 0
    if policy == "archive":
        if time.time() - _last_archive < 120:              # called after every analysed chunk: do the work at most every 2 min
            return
        _last_archive = time.time()
        try:
            archive_pass(cfg)
        except Exception as exc:  # noqa: BLE001
            log(f"archive pass failed {exc!r}")
        return
    with db() as c:
        rows = c.execute("SELECT id, file, start, keep FROM chunks WHERE status IN ('done','failed') "
                         "AND file IS NOT NULL").fetchall()
        for r in rows:
            if r["keep"]:
                continue
            age_days = (datetime.now() - datetime.fromisoformat(r["start"])).total_seconds() / 86400
            if policy == "keep":
                continue
            if policy == "none":
                drop = True
            elif policy == "days":
                drop = age_days > cfg.get("audio_days", AUDIO_DAYS)
            else:                                   # "teach"
                drop = age_days > cfg.get("teach_days", TEACH_DAYS) or not needs_teaching(c, r["id"])
            if drop:
                drop_audio(c, r["id"], r["file"])
                n += 1
    if n:
        log(f"audio policy '{policy}': {n} recordings deleted (text, voice vectors, tone and sounds kept)")


# ------------------------------------------------------------------ search over conversations, questions, tasks
def index_conversation(cid):
    """Keep the full-text index of finished conversations current (Hebrew prefix forms are indexed too)."""
    from he_text import expand_he
    with db() as c:
        conv = c.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        U = c.execute("SELECT name, text FROM utterances WHERE conv_id=? AND media IS NULL AND text!='' ORDER BY t0", (cid,)).fetchall()
        c.execute("DELETE FROM conv_fts WHERE conv_id=?", (cid,))
        if not conv or not U:
            return
        body = "\n".join(f"{u['name'] or '?'}: {u['text']}" for u in U)
        head = " . ".join(x for x in (conv["topic"], conv["summary"], conv["place"], conv["cal"]) if x)
        people = ", ".join(json.loads(conv["people"] or "[]"))
        c.execute("INSERT INTO conv_fts (conv_id, topic, people, body) VALUES (?,?,?,?)",
                  (cid, expand_he(head), people, expand_he(body)))


def index_meaning(cid):
    """The conversation's meaning windows (memory_index); quietly nothing when the embedding model is missing."""
    try:
        import memory_index as MI
        with db() as c:
            MI.index_conv(c, cid)
    except Exception as exc:  # noqa: BLE001
        log(f"meaning index {cid} failed {exc!r}")


def reindex_all():
    with db() as c:
        have = c.execute("SELECT count(*) FROM conv_fts").fetchone()[0]
        ids = [r[0] for r in c.execute("SELECT id FROM conversations WHERE status='done'")]
    if have < len(ids):
        for i in ids:
            index_conversation(i)


def _fts_expr(q, mode="AND"):
    from he_text import he_variants
    parts = []
    for t in re.findall(r"\w+", q or ""):
        vs = list(dict.fromkeys(he_variants(t)))[:6] or [t]
        parts.append("(" + " OR ".join('"%s"' % v.replace('"', "") for v in vs) + ")")
    return f" {mode} ".join(parts)


def range_bounds(r):
    """today / yesterday / week (7 days) / month (30 days) / all  ->  (from, until) as ISO strings or None."""
    now = datetime.now()
    d0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if r == "today":
        return iso(d0), None
    if r == "yesterday":
        return iso(d0 - timedelta(days=1)), iso(d0)
    if r == "week":
        return iso(d0 - timedelta(days=6)), None
    if r == "month":
        return iso(d0 - timedelta(days=29)), None
    return None, None


def list_convs(r, limit=60):
    lo, hi = range_bounds(r)
    with db() as c:
        rows = c.execute("SELECT id, start, end, topic, summary, people, place, away, marked FROM conversations "
                         "WHERE status='done' AND (? IS NULL OR start>=?) AND (? IS NULL OR start<?) "
                         "ORDER BY start DESC LIMIT ?", (lo, lo, hi, hi, limit)).fetchall()
    return [dict(x, snippet=None) for x in rows]


def search_convs(q, limit=12, r="all"):
    """Full text + meaning (memory_index), fused. A hit may carry `win`: its best transcript window by meaning."""
    lo, hi = range_bounds(r)
    fts = _fts_convs(q, limit * 2, r)
    try:
        import memory_index as MI
        with db() as c:
            sem = MI.semantic(c, q, lo, hi)
    except Exception as exc:  # noqa: BLE001
        log(f"meaning search failed {exc!r}")
        sem = []
    if not sem:
        return fts[:limit]
    by = {h["id"]: h for h in fts}
    out = []
    with db() as c:
        for cid, _, win in MI.fuse([h["id"] for h in fts], sem, limit):
            h = by.get(cid)
            if not h:
                k = c.execute("SELECT id, start, end, topic, summary, people, place, away, marked FROM conversations WHERE id=?",
                              (cid,)).fetchone()
                if not k:
                    continue
                h = dict(k, snippet=None)
            # match: how it was found -- "words" (full text), "meaning" (only by meaning: similar, not the same words)
            out.append(dict(h, win=win, match="both" if cid in by and win else "words" if cid in by else "meaning"))
    return out


def _fts_convs(q, limit=12, r="all"):
    out = []
    lo, hi = range_bounds(r)
    for mode in ("AND", "OR"):
        expr = _fts_expr(q, mode)
        if not expr:
            return []
        with db() as c:
            rows = c.execute("SELECT conv_id, snippet(conv_fts, 3, '«', '»', ' … ', 20) AS snip FROM conv_fts "
                             "WHERE conv_fts MATCH ? ORDER BY rank LIMIT ?", (expr, limit * 4)).fetchall()
            for x in rows:
                k = c.execute("SELECT id, start, end, topic, summary, people, place, away, marked FROM conversations WHERE id=?",
                              (x["conv_id"],)).fetchone()
                if k and (lo is None or k["start"] >= lo) and (hi is None or k["start"] < hi):
                    out.append(dict(k, snippet=x["snip"]))
        if out:
            break
    return out[:limit]


RANGE_TASK = """אתה כותב סיכום של מה שנשמע בשיחות בתקופה מסוימת, לפי סיכומי השיחות בלבד. עברית, חם ועובדתי, בלי להמציא.
החזר JSON: {"summary": "4-7 משפטים: מה היה בתקופה, נושאים חוזרים, אנשים", "highlights": ["עד 6 רגעים או נושאים שכדאי לזכור, כל אחד בשורה קצרה, עם היום"],
"by_person": {"שם": "משפט אחד על מה שהאדם הזה עסק בו"}}"""


EMO_HE = {"angry": "כעס", "disgusted": "גועל", "fearful": "פחד", "happy": "שמחה", "neutral": "ניטרלי", "other": "אחר",
          "sad": "עצב", "surprised": "הפתעה", "<unk>": "לא ידוע"}
EMO_SURE = 0.8            # the emotion model is shown only when it is this sure (it calls calm Hebrew "sad" a lot)


def _prev_bounds(r):
    """The period of the same length right before the range (for "more / less than before")."""
    lo, hi = range_bounds(r)
    if not lo:
        return None, None
    a = datetime.fromisoformat(lo)
    b = datetime.fromisoformat(hi) if hi else datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return iso(a - (b - a)), lo


def stats(r="today"):
    """Who talked how much, in what mood, in a period: minutes, share, lines, words, pace, voice mood vs the
    person's usual, confident emotions, per-day minutes, background (TV / music), and the same period before."""
    lo, hi = range_bounds(r)
    plo, phi = _prev_bounds(r)
    where = "media IS NULL AND text!='' AND (? IS NULL OR t0>=?) AND (? IS NULL OR t0<?)"
    with db() as c:
        rows = c.execute(f"SELECT speaker, coalesce(name,'') AS name, seconds, text, valence, arousal, emotion, emotion_p, syll_per_s, "
                         f"substr(t0,1,10) AS day FROM utterances WHERE {where}", (lo, lo, hi, hi)).fetchall()
        prev = c.execute(f"SELECT coalesce(name,'') AS name, sum(seconds) AS s FROM utterances WHERE {where} GROUP BY name",
                         (plo, plo, phi, phi)).fetchall() if plo else []
        media = [dict(x) for x in c.execute("SELECT media, round(sum(seconds)/60.0,1) AS minutes FROM utterances WHERE media IS NOT NULL "
                                            "AND (? IS NULL OR t0>=?) AND (? IS NULL OR t0<?) GROUP BY media", (lo, lo, hi, hi))]
        sounds = [dict(x) for x in c.execute("SELECT tag, count(*) AS n FROM sounds WHERE tag NOT IN ('צליל לא מזוהה') "
                                             "AND (? IS NULL OR t0>=?) AND (? IS NULL OR t0<?) GROUP BY tag ORDER BY n DESC LIMIT 8",
                                             (lo, lo, hi, hi))]
        convs = c.execute("SELECT count(*) FROM conversations WHERE status='done' AND (? IS NULL OR start>=?) AND (? IS NULL OR start<?)",
                          (lo, lo, hi, hi)).fetchone()[0]
        until = (hi or iso(datetime.now()))
        by = {}
        for u in rows:
            k = u["speaker"] or "?"
            d = by.setdefault(k, {"id": k, "name": u["name"] or "קול לא מזוהה", "seconds": 0.0, "lines": 0, "words": 0, "v": [], "a": [],
                                  "emo": {}, "sps": [], "days": {}})
            d["seconds"] += u["seconds"] or 0
            d["lines"] += 1
            d["words"] += len((u["text"] or "").split())
            if u["valence"] is not None:
                d["v"].append(u["valence"]); d["a"].append(u["arousal"])
            if u["emotion"] and (u["emotion_p"] or 0) >= EMO_SURE:
                d["emo"][u["emotion"]] = d["emo"].get(u["emotion"], 0) + 1
            if u["syll_per_s"]:
                d["sps"].append(u["syll_per_s"])
            d["days"][u["day"]] = d["days"].get(u["day"], 0) + (u["seconds"] or 0)
        total = sum(d["seconds"] for d in by.values()) or 1
        base = baselines(c, {k for k in by if k != "?"}, until)
    prev_by = {x["name"] or "קול לא מזוהה": x["s"] or 0 for x in prev}
    people = []
    for d in by.values():
        b = base.get(d["id"]) or {}
        v = sum(d["v"]) / len(d["v"]) if d["v"] else None
        a = sum(d["a"]) / len(d["a"]) if d["a"] else None
        emo_n = sum(d["emo"].values())
        people.append({
            "id": d["id"], "name": d["name"], "minutes": round(d["seconds"] / 60, 1), "share": round(d["seconds"] / total, 3),
            "lines": d["lines"], "words": d["words"],
            "pace": round(sum(d["sps"]) / len(d["sps"]), 2) if d["sps"] else None,
            "valence": round(v, 2) if v is not None else None, "arousal": round(a, 2) if a is not None else None,
            "valence_vs_usual": round(v - b["valence"], 2) if v is not None and b.get("valence") is not None else None,
            "arousal_vs_usual": round(a - b["arousal"], 2) if a is not None and b.get("arousal") is not None else None,
            "emotions": [{"emotion": EMO_HE.get(k, k), "share": round(n / emo_n, 2)} for k, n in
                         sorted(d["emo"].items(), key=lambda x: -x[1])[:4]] if emo_n >= 5 else [],
            "minutes_before": round(prev_by.get(d["name"], 0) / 60, 1) if plo else None})
    people.sort(key=lambda x: -x["minutes"])
    days = {}
    for d in by.values():
        for k, v in d["days"].items():
            days[k] = days.get(k, 0) + v
    return {"range": r, "from": lo, "conversations": convs, "minutes": round(total / 60, 1) if by else 0,
            "unnamed_share": round(by["?"]["seconds"] / total, 2) if "?" in by else 0, "people": people,
            "per_day": [{"day": k, "minutes": round(v / 60, 1)} for k, v in sorted(days.items())],
            "background": media, "sounds": sounds,
            "minutes_before": round(sum(prev_by.values()) / 60, 1) if plo else None}


def range_summary(r):
    """A summary of a whole period built from the summaries of its conversations (and a count per day)."""
    lo, hi = range_bounds(r)
    with db() as c:
        convs = c.execute("SELECT start, topic, summary, mood_text, people, place FROM conversations WHERE status='done' "
                          "AND summary IS NOT NULL AND (? IS NULL OR start>=?) AND (? IS NULL OR start<?) ORDER BY start",
                          (lo, lo, hi, hi)).fetchall()
        per_day = [dict(x) for x in c.execute("SELECT substr(start,1,10) AS day, count(*) AS n, round(sum(seconds)/60.0) AS minutes "
                                              "FROM conversations WHERE status='done' AND (? IS NULL OR start>=?) AND (? IS NULL OR start<?) "
                                              "GROUP BY day ORDER BY day", (lo, lo, hi, hi))]
    if not convs:
        return {"ok": False, "msg": "אין שיחות מסוכמות בתקופה הזאת", "per_day": per_day}
    txt = "\n".join(f"{x['start'][5:10]} {x['start'][11:16]} [{', '.join(json.loads(x['people'] or '[]')) or 'לא מזוהים'}"
                     f"{' · ' + x['place'] if x['place'] and x['place'] != 'בית' else ''}] {x['topic'] or ''}: {x['summary']}"
                     for x in convs)[:14000]
    out = _ollama_json(RANGE_TASK, txt, num_ctx=16384)
    if "error" in out:
        return {"ok": False, "msg": out["error"], "per_day": per_day}
    return {"ok": True, "range": r, "conversations": len(convs), "per_day": per_day, "summary": out.get("summary"),
            "highlights": [h for h in (out.get("highlights") or []) if isinstance(h, str)][:6],
            "by_person": {k: v for k, v in (out.get("by_person") or {}).items() if isinstance(v, str)}}


ASK_TASK = """אתה עונה על שאלה על שיחות שהוקלטו, רק לפי קטעי השיחות שלפניך (תמלול אוטומטי, עם שגיאות). אל תמציא.
ציין תאריך ושם דובר כשהם ברורים. אל תכתוב מספרי שיחה בתוך התשובה ואל תמנה מילים בודדות: כתוב מה נאמר, במשפט או שניים.
לכל תשובה צרף ציטוט אחד או שניים, מילה במילה (4-15 מילים) מתוך הקטעים, שמראים שהתשובה נאמרה שם.
החזר JSON: {"answer": "תשובה קצרה בעברית", "conv_ids": [מספרי השיחות שהתשובה מבוססת עליהן],
"quotes": [{"conv": מספר השיחה, "quote": "..."}]}
אם התשובה לא כתובה בקטעים: {"answer": "לא נמצא", "conv_ids": [], "quotes": []}"""
# 2026-10-17: an answer is shown only with a quote that is really in one of the conversations it names. Before
# this, gemma3:4b answered "we talked about a flight to Japan on 06/10" from lines about the fridge.


def _ask_dates(answer, hits):
    """'בשיחה 777' -> 'בשיחה מ-17/10' for a real source; a number that is not one of the sources is dropped."""
    when = {h["id"]: f"{h['start'][8:10]}/{h['start'][5:7]}" for h in hits}
    return re.sub(r"(ב?שיחה)\s*(?:מספר\s*)?(\d+)",
                  lambda m: f"{m.group(1)} מ-{when[int(m.group(2))]}" if int(m.group(2)) in when else m.group(1), answer)


def ask(q, r="all"):
    hits = search_convs(q, 6, r)
    if not hits:
        return {"answer": "לא מצאתי שיחה שקשורה לזה.", "conversations": []}
    with db() as c:
        blocks = []
        for h in hits:
            h["lines"] = evidence_lines(c, h, q)
            blocks.append(f"[שיחה {h['id']} · {h['start'][:10]} {h['start'][11:16]} · {h['topic'] or ''}]\n" + passage(c, h))
    first = SUMMARY_MODEL or config().get("summary_model") or "gemma3:4b"
    out = _ollama_json(ASK_TASK, "שאלה: " + q + "\n\n" + "\n\n".join(blocks), num_ctx=12288,
                       models=tuple(dict.fromkeys((config().get("extract_model") or EXTRACT_MODEL, first))))
    by = {h["id"]: h for h in hits}
    ans = out.get("answer") if "error" not in out and isinstance(out.get("answer"), str) else None
    # support = quotes found word for word in the conversation they name; each becomes the first line to listen to
    support = set()
    with db() as c:
        for x in out.get("quotes") or [] if ans else []:
            if not isinstance(x, dict) or x.get("conv") not in by:
                continue
            h = by[x["conv"]]
            L = [dict(r) for r in c.execute("SELECT id, t0, name, how, text FROM utterances WHERE conv_id=? AND media IS NULL "
                                            "AND text!='' ORDER BY t0", (h["id"],))]
            i = find_quote(L, str(x.get("quote") or ""))
            if i is None:
                continue
            support.add(h["id"])
            if all(l["utt_id"] != L[i]["id"] for l in h["lines"]):
                h["lines"] = [{"utt_id": L[i]["id"], "t0": L[i]["t0"], "name": L[i]["name"], "how": L[i]["how"],
                               "text": L[i]["text"][:240]}] + h["lines"][:1]
    if ans and re.match(r"\s*(לא נמצא|לא מצאתי|אין (בקטעים|מידע))", ans):
        support = set()
    if not support:
        # no evidence -> no answer; the closest passages are still shown, marked as "worth checking"
        return {"answer": None, "cited": False, "conversations": hits, "model": out.get("model")}
    convs = [h for h in hits if h["id"] in support]
    return {"answer": _ask_dates(ans, hits), "cited": True, "conversations": convs, "model": out.get("model")}


def evidence_lines(c, h, q, k=2):
    """Where to listen: lines sharing the question's words first, then the closest lines by meaning."""
    out = source_lines(c, h["id"], q, k)
    if len(out) < k and h.get("win"):
        import memory_index as MI
        have = {x["utt_id"] for x in out}
        for u in MI.best_lines(c, q, h["id"], h["win"], k):
            if u["id"] not in have and len(out) < k:
                out.append({"utt_id": u["id"], "t0": u["t0"], "name": u["name"], "how": u["how"], "text": u["text"]})
    return sorted(out, key=lambda x: x["t0"])


def passage(c, h, around=2, cap=1800):
    """What the answer is written from: each evidence line and the meaning window, with `around` lines on both sides
    (merged, gaps marked …); the conversation's opening only when nothing matched."""
    U = c.execute("SELECT id, name, text FROM utterances WHERE conv_id=? AND media IS NULL AND text!='' ORDER BY t0",
                  (h["id"],)).fetchall()
    pos = {u["id"]: i for i, u in enumerate(U)}
    keep = set()
    for x in h.get("lines") or []:
        i = pos.get(x["utt_id"])
        if i is not None:
            keep |= set(range(max(0, i - around), min(len(U), i + around + 1)))
    w = h.get("win")
    if w and w["u0"] in pos:
        keep |= set(range(pos[w["u0"]], pos.get(w["u1"], pos[w["u0"]]) + 1))
    out, prev = [], None
    for i in sorted(keep) or range(len(U)):
        if prev is not None and i != prev + 1:
            out.append("…")
        out.append(f"{U[i]['name'] or '?'}: {U[i]['text']}")
        prev = i
    return "\n".join(out)[:cap]


ASK_STOP = {"מה", "מי", "מתי", "איפה", "איך", "למה", "על", "את", "של", "עם", "זה", "זאת", "היה", "הייתה", "כבר", "אם",
            "האם", "דיברנו", "אמרנו", "אמר", "אמרה", "אני", "אנחנו", "הוא", "היא", "לי", "לו", "לה", "יש", "אין", "גם"}


def source_lines(c, cid, q, k=2):
    """The (at most k) lines of a conversation that share the most question words: where to listen. Hebrew prefixes
    (ו/ה/ב/ל/ש...) are matched through he_variants, so "לתמר" finds "תמר"."""
    from he_text import he_variants
    want = [set(he_variants(w)) | {w} for w in _norm_words(q) if len(w) > 2 and w not in ASK_STOP]
    if not want:
        return []
    scored = []
    for u in c.execute("SELECT id, t0, name, how, text FROM utterances WHERE conv_id=? AND media IS NULL AND text!='' ORDER BY t0",
                       (cid,)):
        have = set()
        for w in _norm_words(u["text"]):
            have |= set(he_variants(w)) | {w}
        n = sum(1 for v in want if v & have)
        if n:
            scored.append((n, u))
    scored.sort(key=lambda x: -x[0])
    return [{"utt_id": u["id"], "t0": u["t0"], "name": u["name"], "how": u["how"], "text": (u["text"] or "")[:240]}
            for _, u in sorted(scored[:k], key=lambda x: x[1]["t0"])]


# 2026-10-17 (Shema 2.0 phase 5): decisions and commitments, every one tied to the line it was said in.
# The model proposes; the code keeps an item only when its quote is really in one line (or across two neighbouring
# lines) of this conversation. "Who" is the name on that line (never the model's guess), a due time only when its
# words are in that line or the next, and ideas / maybes / everyday orders are not kept at all.
ITEMS_TASK = """אתה קורא תמלול אוטומטי (עם שגיאות) של שיחה בעברית. כל שורה מתחילה במספר: [12] שם: טקסט. "?" = דובר לא מזוהה.
מצא רק את מה שנאמר במפורש, מהסוגים האלה:
- "promise": מישהו מתחייב לעשות משהו בעצמו ("אני אשלח לך מחר", "אני אבדוק ואחזור אליך", "אני אדבר איתו").
- "agreed": משימה שהמשתתפים סיכמו שתתבצע ("אז סגרנו שאתה מזמין", "נקבע ליום שלישי").
- "request": מישהו מבקש מאדם אחר לעשות משהו שאינו יומיומי ("תשלח לי את החוזה", "תקבע לנו תור").
- "decision": החלטה שהתקבלה ונאמרה כהחלטה ("החלטנו לא לקנות", "סגרנו, הולכים על הדירה בחולון").
  רצון ("אני רוצה ש..."), איום, ויכוח, תנאי ("אם..., אז...") או רגש אינם החלטה.
אל תכלול: רעיונות ואפשרויות ("אולי כדאי", "אפשר ל..."), הוראות יומיומיות (תביא, תסגור, תאכל, תתקלח, שיעורי בית), שאלות,
בדיחות, משחקים, ציטוט מטלוויזיה או מסרט, ודברים שנאמרו על אנשים אחרים בלי התחייבות.
לכל פריט: ציטוט מדויק, מילה במילה, 5-15 מילים, מהשורה שבה זה נאמר, ומספר השורה.
החזר JSON: {"items": [{"type": "promise|agreed|request|decision", "line": 12, "quote": "...", "what": "תיאור קצר",
"when": "המועד רק אם נאמר במפורש, אחרת null"}]}. אם אין: {"items": []}. עדיף לא להחזיר כלום מאשר לנחש."""
ITEM_KINDS = ("promise", "agreed", "request", "decision")
WHEN_STOP = {"עד", "ב", "ל", "של", "את", "ה", "ו", "לפני", "אחרי",
             "by", "before", "until", "till", "on", "at", "in", "the"}   # 2026-10-18: English meetings


def _qwords(t):
    return [w for w in _norm_words(t) if w]


def find_quote(L, quote, line=None):
    """Index of the line (in L: rows with text) where `quote` was said: its first up-to-8 words, as a contiguous run,
    inside that line or that line + the next. The model's line number is tried first. None = not said."""
    q = _qwords(quote)
    if len(q) < 4:
        return None
    q = q[:8]
    words = [_qwords(u["text"]) for u in L]
    order = list(range(len(L)))
    if isinstance(line, int) and 0 <= line < len(L):
        order.remove(line)
        order.insert(0, line)
    for i in order:
        w = words[i] + (words[i + 1] if i + 1 < len(L) else [])
        for j in range(0, len(w) - len(q) + 1):
            if w[j:j + len(q)] == q:
                return i if j < len(words[i]) else i + 1
    return None


def when_said(when, text):
    """`when` only if its words (Hebrew prefixes allowed) are in `text`: a due time that was really said, or None."""
    from he_text import he_variants
    if not isinstance(when, str) or not when.strip():
        return None
    have = set()
    for w in _qwords(text):
        have |= set(he_variants(w)) | {w}
    need = [w for w in _qwords(when) if w not in WHEN_STOP]
    if need and all((set(he_variants(w)) | {w}) & have for w in need):
        return when.strip()[:40]
    return None


def check_items(L, items, model=None):
    """The model's items -> rows to store; everything that can't be tied to a line is dropped."""
    out, seen = [], set()
    for t in (items if isinstance(items, list) else [])[:8]:
        if not isinstance(t, dict) or t.get("type") not in ITEM_KINDS or not isinstance(t.get("what"), str):
            continue
        try:
            line = int(t.get("line")) - 1
        except (TypeError, ValueError):
            line = None
        i = find_quote(L, str(t.get("quote") or ""), line)
        if i is None or (L[i]["id"], t["type"]) in seen:
            continue
        seen.add((L[i]["id"], t["type"]))
        u = L[i]
        near = " ".join(x["text"] for x in L[i:i + 2])
        out.append({"kind": t["type"], "utt_id": u["id"], "who": u["name"], "who_how": u["how"] if u["name"] else None,
                    "what": t["what"].strip()[:200], "due": when_said(t.get("when"), near),
                    "quote": " ".join(str(t["quote"]).split())[:200], "model": model})
    return out


JUDGE_TASK = """לפניך פריטים שחולצו אוטומטית מתמלול אוטומטי (עם שגיאות) של שיחות. לכל פריט: הסוג, הציטוט, והשורות שמסביב.
השאר רק פריט שעומד בכל התנאים:
1. הציטוט מובן: עברית תקינה שאפשר להבין ממנה מה בדיוק צריך לקרות (לא מילים משובשות או חסרות משמעות).
2. זו פעולה או החלטה אמיתית בחיים: לא משחק, לא ניקוד, לא שיר, לא בדיחה, לא טלוויזיה, לא דמיון של ילדים.
3. מישהו התכוון לזה ברצינות, וזה לא הוראה יומיומית רגעית (תביא, תסגור, בוא נלך עכשיו, תאכל).
   החלטה: רק אם נאמרה כהחלטה שהתקבלה. רצון, איום, משפט בוויכוח או בכעס, תנאי ("אם...") או אפשרות אינם החלטה.
4. יש לזה ערך לזכור מחר: משהו שמישהו עלול לשכוח או שיש לו המשך.
החזר JSON: {"keep": [מספרי הפריטים שעומדים בכל התנאים]}. אם אין: {"keep": []}."""
# Measured 2026-10-17 on 40 real home conversations: gemma3:4b looped on 11/40, proposed 182 items and 55% of its
# quotes were never said; gemma4:12b proposed 20, 16 with real quotes, of which ~3 were useful (games, garbled
# transcription, everyday orders). The 12B judge above kept 2 of those 3 and nothing else. So: 12B only, two passes,
# and the result is a list of candidates for the user to confirm -- never shown as facts.
EXTRACT_MODEL = "gemma4:12b"


def _propose_once(L, model):
    """One pass: extract -> quote check -> judge. None = the model could not be asked."""
    body = "\n".join(f"[{i + 1}] {u['name'] or '?'}: {u['text']}" for i, u in enumerate(L))
    out = _ollama_json(ITEMS_TASK, body[:9000], num_ctx=12288, models=(model,))
    if "error" in out:
        return None
    rows = check_items(L, out.get("items"), out.get("model"))
    if not rows:
        return []
    pos = {u["id"]: i for i, u in enumerate(L)}
    txt = "\n\n".join(f"#{k} סוג: {r['kind']} | ציטוט: {r['quote']}\n" +
                      "\n".join(f"{u['name'] or '?'}: {u['text']}" for u in L[max(0, pos[r['utt_id']] - 2):pos[r['utt_id']] + 3])
                      for k, r in enumerate(rows))
    j = _ollama_json(JUDGE_TASK, txt[:9000], num_ctx=12288, models=(model,))
    if "error" in j:
        return None
    keep = {k for k in (j.get("keep") or []) if isinstance(k, int)}
    return [r for k, r in enumerate(rows) if k in keep]


def propose_items(cid):
    """Candidates for one conversation (nothing is written). Two independent passes must name the same line and
    kind: measured 2026-10-17 over 141 conversations x 3 runs, one pass was right ~45% of the time, items found
    twice ~67% (a game score and "we won't divorce" were one-pass items). The second pass only runs when the
    first found something, which is rare. None = the model could not be asked (nothing stored is touched)."""
    with db() as c:
        L = [dict(r) for r in c.execute("SELECT id, name, how, text FROM utterances WHERE conv_id=? AND media IS NULL "
                                        "AND text!='' ORDER BY t0", (cid,))]
    if len(" ".join(u["text"] for u in L).split()) < 25:
        return []
    model = config().get("extract_model") or EXTRACT_MODEL
    a = _propose_once(L, model)
    if not a:
        return a
    b = _propose_once(L, model)
    if b is None:
        return None
    again = {(r["utt_id"], r["kind"]) for r in b}
    return [r for r in a if (r["utt_id"], r["kind"]) in again]


def extract_items(cid, force=False):
    """Decisions and commitments of one finished conversation (all of them since 2026-10-17, not only away from
    home; config "extract_items": false turns it off). Open items are replaced; items the user already marked
    done / dismissed / confirmed are kept and not proposed again."""
    if not force and config().get("extract_items") is False:
        return []
    rows = propose_items(cid)
    if rows is None:
        return []
    with db() as c:
        handled = {r["utt_id"] for r in c.execute("SELECT utt_id FROM tasks WHERE conv_id=? AND state!='open' "
                                                  "AND utt_id IS NOT NULL", (cid,))}
        c.execute("DELETE FROM tasks WHERE conv_id=? AND state='open'", (cid,))
        now = iso(datetime.now())
        for r in rows:
            if r["utt_id"] in handled:
                continue
            c.execute("INSERT INTO tasks (conv_id, who, what, due, quote, created, kind, utt_id, who_how, model) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?)", (cid, r["who"] or "?", r["what"], r["due"], r["quote"], now,
                                                       r["kind"], r["utt_id"], r["who_how"], r["model"]))
    return rows


FILLERS = {"אה", "אמ", "אממ", "אמממ", "כאילו", "יעני", "נו", "אהה", "אההה"}


def me_stats(c, day):
    """The owner's own speech that day: time, share of the talk, pace vs. usual, fillers, interruptions."""
    oid = owner_id()
    mine = c.execute("SELECT seconds, text, syll_per_s, conv_id, name FROM utterances WHERE speaker=? AND substr(t0,1,10)=? "
                     "AND media IS NULL", (oid, day)).fetchall()
    if not mine:
        return {"day": day, "seconds": 0}
    convs = sorted({r["conv_id"] for r in mine})
    ph = ",".join("?" * len(convs))
    everyone = c.execute(f"SELECT coalesce(sum(seconds),0) FROM utterances WHERE conv_id IN ({ph}) AND media IS NULL", convs).fetchone()[0]
    words = [w for r in mine for w in _norm_words(r["text"])]
    fill = sum(1 for w in words if w in FILLERS)
    me_name = mine[0]["name"]
    cut_by, cut_me = 0, 0
    for k in c.execute(f"SELECT interruptions FROM conversations WHERE id IN ({ph})", convs):
        for i in json.loads(k["interruptions"] or "[]"):
            cut_by += i.get("who") == me_name
            cut_me += i.get("cut") == me_name
    base = baselines(c, {oid}, day + "T23:59:59").get(oid) or {}
    syl = [r["syll_per_s"] for r in mine if r["syll_per_s"]]
    pace = round(sum(syl) / len(syl), 2) if syl else None
    where = {}
    for r in c.execute(f"SELECT coalesce(k.place, 'לא ידוע') AS place, sum(u.seconds) AS s FROM utterances u JOIN conversations k "
                       f"ON k.id=u.conv_id WHERE u.speaker=? AND substr(u.t0,1,10)=? GROUP BY place", (oid, day)):
        where[r["place"]] = round(r["s"] / 60, 1)
    return {"day": day, "seconds": round(sum(r["seconds"] for r in mine)), "words": len(words),
            "share": round(sum(r["seconds"] for r in mine) / everyone, 2) if everyone else None,
            "conversations": len(convs), "fillers_per_100": round(100 * fill / len(words), 1) if words else None,
            "pace": pace, "pace_usual": round(base["syll_per_s"], 2) if base.get("syll_per_s") else None,
            "cut_others": cut_by, "was_cut": cut_me, "where_min": where}


def digest(device=None):
    day = datetime.now().strftime("%Y-%m-%d")
    with db() as c:
        d = c.execute("SELECT summary, conversations FROM daily WHERE day=?", (day,)).fetchone()
        tasks = c.execute("SELECT count(*) FROM tasks WHERE state='open'").fetchone()[0]
        teach = teach_count(c)                    # what the teaching screen will really ask about
        n = c.execute("SELECT count(*) FROM conversations WHERE substr(start,1,10)=? AND status='done'", (day,)).fetchone()[0]
    try:
        import asr_update
        notice = asr_update.status().get("note")
    except Exception:  # noqa: BLE001
        notice = None
    return {"day": day, "ready": bool(d and d["summary"]), "summary": d["summary"] if d else None, "conversations": n,
            "tasks_open": tasks, "teach": min(teach, 99), "notice": notice}


def privacy_state(c):
    names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM home_people")}
    gn = known_names()
    dev = {r["device"]: r["n"] for r in c.execute("SELECT device, count(*) AS n FROM voice_bank WHERE speaker=? "
                                                   "GROUP BY device", (owner_id(),))}
    dropped = [dict(r) for r in c.execute("SELECT reason, count(*) AS n, round(sum(seconds)) AS seconds, sum(utterances) AS utterances "
                                          "FROM dropped WHERE day>=? GROUP BY reason",
                                          ((datetime.now() - timedelta(days=14)).strftime("%Y-%m-%d"),))]
    cfg = config()
    return {"owner": owner_id(), "owner_name": name_of(c, owner_id()), "owner_samples": dev,
            "optout": [{"id": p, "name": names.get(p) or (gn.get(p) or {}).get("name") or p} for p in cfg.get("optout") or []],
            "places": [dict(r) for r in c.execute("SELECT id, name, lat, lon, r_m, mute FROM places ORDER BY name")],
            "dropped_14d": dropped, "owner_min_seconds": cfg.get("owner_min_seconds", OWNER_MIN_SECONDS),
            "bystander_db": cfg.get("bystander_db", 12), "import_dirs": cfg.get("import_dirs") or [],
            "min_samples": OWNER_MIN_SAMPLES, "owner_gate": bool(cfg.get("owner_gate", False))}


def conv_context(c, cid):
    """Where / when the conversation was and which calendar event."""
    k = c.execute("SELECT start, end, place, cal, lat, lon, marked FROM conversations WHERE id=?", (cid,)).fetchone()
    if not k:
        return None
    return dict(k, photos=[])


# ------------------------------------------------------------------ pairing a phone (QR on this PC's screen)
def lan_ip():
    """This PC's address on the home network (no packet is sent)."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def tailscale_ip():
    """config.json "remote" (written by the installer), else `tailscale ip -4` when Tailscale is installed."""
    cfg = config()
    if cfg.get("remote"):
        return cfg["remote"]
    import shutil
    exe = shutil.which("tailscale") or next((p for p in (r"C:\Program Files\Tailscale\tailscale.exe",) if os.path.exists(p)), None)
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=5).stdout.strip().splitlines()
        return out[0].strip() if out and re.fullmatch(r"100\.\d+\.\d+\.\d+", out[0].strip()) else None
    except Exception:  # noqa: BLE001
        return None


def pair_info():
    """What the "connect a phone" card shows (this PC only: it holds the access code)."""
    cfg = config()
    server = f"http://{lan_ip()}:{PORT}"
    ts = tailscale_ip()
    remote = f"http://{ts}:{PORT}" if ts else None
    q = {"server": server, "token": cfg["token"]}
    if remote:
        q["remote"] = remote
    return {"server": server, "remote": remote, "token": cfg["token"],
            "uri": "shema://pair?" + urllib.parse.urlencode(q), "apk": apk_path() is not None,
            "owner_name": cfg.get("owner_name")}


# ------------------------------------------------------------------ "is this PC ready for a phone?" (2026-12-03)
# Everything here runs on this PC only: no packet leaves the machine (the probes go to this PC's own LAN address),
# and the firewall is only read. Changing it is pair_fix_firewall(), started only by the user's click (one UAC prompt).
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0     # CREATE_NO_WINDOW: the server runs under pythonw
_FW = {"at": 0.0, "res": None, "busy": False}
FW_TTL_S = 30


def _base_pythons():
    """The interpreters Windows sees for this server: the running one, and the base install's pythonw / python
    (a venv's pythonw starts the base interpreter; install.ps1 gives that one to firewall.ps1 as -Pyw)."""
    base = Path(getattr(sys, "_base_executable", "") or sys.executable)
    return list(dict.fromkeys(str(p) for p in (Path(sys.executable), base.with_name("pythonw.exe"), base.with_name("python.exe"))))


def _fw_query():
    """Read-only: Shema's Allow rules for PORT (TCP + UDP) and any inbound Block rule on this server's Python.
    Works without admin rights (~2 s, so pair_check() serves it from a cache)."""
    if os.name != "nt":
        return {"status": "unknown", "reason": "not Windows"}
    exes = ",".join("'" + e.replace("'", "''") + "'" for e in _base_pythons())
    ps = ("$r = Get-NetFirewallRule -Group 'Shema' -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -eq 'True' };"
          "$a = foreach ($x in $r) { $pf = $x | Get-NetFirewallPortFilter; [pscustomobject]@{a=[string]$x.Action; d=[string]$x.Direction;"
          " p=[string]$pf.Protocol; l=[string]$pf.LocalPort} };"
          f"$b = foreach ($e in @({exes})) {{ Get-NetFirewallApplicationFilter -Program $e -ErrorAction SilentlyContinue |"
          " Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object { $_.Action -eq 'Block' -and $_.Direction -eq 'Inbound'"
          " -and $_.Enabled -eq 'True' } | ForEach-Object { [string]$_.DisplayName } };"
          "@{allow=@($a); block=@($b)} | ConvertTo-Json -Compress -Depth 3")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True,
                             timeout=20, creationflags=_NO_WINDOW).stdout.strip()
        j = json.loads(out)
    except Exception as exc:  # noqa: BLE001
        return {"status": "unknown", "reason": f"could not read the firewall ({type(exc).__name__})"}

    def has(proto):
        return any(r.get("a") == "Allow" and r.get("d") == "Inbound" and r.get("p") == proto
                   and (str(PORT) in re.split(r"[\s,]+", r.get("l") or "") or r.get("l") == "Any") for r in j.get("allow") or [])
    tcp, udp, block = has("TCP"), has("UDP"), [b for b in (j.get("block") or []) if b]
    if block:
        return {"status": "blocked", "tcp": tcp, "udp": udp, "block_rules": block[:5],
                "reason": "Windows blocks Shema's Python (a 'block' rule, usually from a dismissed 'allow access?' window)"}
    if tcp and udp:
        return {"status": "ok", "tcp": True, "udp": True, "reason": f"phones on the home network may reach port {PORT}"}
    miss = " and ".join(n for n, ok in (("TCP", tcp), ("UDP", udp)) if not ok)
    return {"status": "missing", "tcp": tcp, "udp": udp, "reason": f"no Shema rule lets {miss} in on port {PORT}"}


def _fw_refresh():
    try:
        _FW["res"] = _fw_query()
        _FW["at"] = time.time()
    finally:
        _FW["busy"] = False


def firewall_status(wait=1.0):
    """The cached firewall check; a stale one is refreshed in the background. First call: "checking" until it is ready."""
    if _FW["res"] is not None and time.time() - _FW["at"] < FW_TTL_S:
        return _FW["res"]
    if not _FW["busy"]:
        _FW["busy"] = True
        threading.Thread(target=_fw_refresh, daemon=True, name="fw-check").start()
    end = time.time() + wait
    while _FW["busy"] and time.time() < end:
        time.sleep(0.05)
    if _FW["res"] is not None:
        return _FW["res"] if not _FW["busy"] else dict(_FW["res"], stale=True)
    return {"status": "checking", "reason": "reading the Windows firewall"}


def pair_check():
    """Fast (<1.5 s) local readiness checks for the connect-a-phone screen."""
    import socket
    ip = lan_ip()
    lan_ok = not (ip.startswith("127.") or ip.startswith("169.254."))
    port_ok = False
    if lan_ok:
        try:
            socket.create_connection((ip, PORT), timeout=0.5).close()
            port_ok = True
        except OSError:
            pass
    return {"lan_ip": ip, "lan_ok": lan_ok, "subnet_hint": ".".join(ip.split(".")[:3]) + ".x" if lan_ok else None,
            "port": PORT, "port_reachable": port_ok,
            "udp_discovery": discovery.probe(ip if lan_ok else "127.0.0.1", PORT, config()["token"]),
            "discovery_running": discovery.running(),
            "firewall": firewall_status(), "tailscale_ip": tailscale_ip()}


def pair_fix_firewall():
    """The user clicked "Fix Windows Firewall": run install\\firewall.ps1 elevated (Windows shows its UAC prompt), wait,
    and return a fresh check. A declined prompt is {"ok": false, "cancelled": true}."""
    if os.name != "nt":
        return {"ok": False, "error": "Windows only", "check": pair_check()}
    script = next((p for p in (paths.APP / "firewall.ps1", PROJ.parent / "install" / "firewall.ps1") if p.exists()), None)
    if not script:
        return {"ok": False, "error": "firewall.ps1 not found: run ShemaSetup.exe again", "check": pair_check()}
    pyw = _base_pythons()[1]                               # the base pythonw.exe, as install.ps1 passes it
    inner = f'-NoProfile -ExecutionPolicy Bypass -File "{script}" -Port {PORT} -Pyw "{pyw}"'
    outer = ("try { Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '"
             + inner.replace("'", "''") + "' -ErrorAction Stop; exit 0 } catch { exit 5 }")
    try:
        rc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", outer], timeout=600,
                            creationflags=_NO_WINDOW).returncode
    except subprocess.TimeoutExpired:
        rc = 6
    log(f"firewall fix: exit {rc}")
    _FW["res"], _FW["at"] = _fw_query(), time.time()     # read it again now, not from the cache
    check = pair_check()
    return {"ok": rc == 0 and check["firewall"].get("status") == "ok", "cancelled": rc == 5, "check": check}


HEARD_FROM = ("linkedin", "facebook", "reddit_hn", "ivrit_ai", "friend", "play_search", "other", "skipped")


def set_heard_from(v):
    """"How did you hear about Shema?" on this PC (optional; config.json only, never sent anywhere)."""
    v = str(v or "")
    if v and v not in HEARD_FROM:
        return {"ok": False, "error": "unknown answer"}
    cfg = config()
    if v:
        cfg["heard_from"] = v
    else:
        cfg.pop("heard_from", None)
    _write_config(cfg)
    return {"ok": True, "heard_from": v}


def support_info():
    """The text behind "Copy support & feedback info": versions, OS, how phones connect, the "heard from" answer.
    No address, token, name, transcript or file name. Copied by the user; nothing is sent."""
    import platform
    ph = phones()
    via = sorted({p.get("via") or "lan" for p in ph if p.get("online")})
    link = ("paired, " + " + ".join("Tailscale" if v == "tailscale" else "LAN" for v in via)) if via else \
        ("paired, no phone online now" if ph else "unpaired")
    hf = config().get("heard_from")
    lines = ["Shema support info", f"PC server: {updater.VERSION}", f"Windows: {platform.platform()}",
             f"Phones: {len(ph)} ({link})", f"Firewall: {(_FW['res'] or {}).get('status', 'not checked')}"]
    if hf and hf != "skipped":
        lines.append(f"Heard from: {hf}")
    return {"text": "\n".join(lines) + "\n", "heard_from": hf or ""}


def apk_path():
    for p in (paths.APK, PROJ.parent / "app.apk"):
        if p.exists():
            return p
    return None


AUDIO_EXT = {".m4a", ".mp3", ".ogg", ".opus", ".oga", ".amr", ".wav", ".aac", ".3gp", ".wma", ".flac"}
_last_import_scan = 0


def scan_imports():
    """Folders the user listed in config.json "import_dirs" (voice messages, call recordings that
    sync to the PC): every new audio file becomes its own conversation."""
    global _last_import_scan
    dirs = config().get("import_dirs") or []
    if not dirs or time.time() - _last_import_scan < 60:
        return
    _last_import_scan = time.time()
    for d in dirs:
        try:
            files = [f for f in Path(d).rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXT]
        except OSError:
            continue
        for f in files:
            try:
                st = f.stat()
                if time.time() - st.st_mtime < 30 or st.st_size > MAX_BODY * 4:
                    continue
                with db() as c:
                    if c.execute("SELECT 1 FROM imports WHERE path=? AND mtime=?", (str(f), st.st_mtime)).fetchone():
                        continue
                cid = store_chunk(f.read_bytes(), "import", iso(datetime.fromtimestamp(st.st_mtime)), f.suffix.lstrip(".").lower(),
                                  "import", {"role": "home", "home": 1})
                with db() as c:
                    c.execute("INSERT OR REPLACE INTO imports (path, mtime, chunk_id) VALUES (?,?,?)", (str(f), st.st_mtime, cid))
                log(f"import queued: {f.name}")
            except OSError:
                continue


# ------------------------------------------------------------------ read API for the screen
def _clean(rows):
    out = []
    for r in rows:
        d = {k: v for k, v in dict(r).items() if not isinstance(v, (bytes, bytearray))}   # embeddings (emb, sounds.vec) are not JSON
        d.pop("media_text", None)
        out.append(d)
    return out


REASON_HE = {"": "הוקלט", "rec": "הוקלט", "private": "פרטי", "cal": "פרטי (יומן)", "mute": "פרטי (השתקה)", "pause": "מושהה",
             "battery": "סוללה", "busy": "מיקרופון תפוס", "away": "מחוץ לבית (טלפון בית)", "enroll_needed": "ממתין ללימוד קול",
             "off": "כבוי ידנית", "killed": "האפליקציה/הטלפון נעצרו", "stall": "המיקרופון נתקע", "unknown": "הטלפון לא ענה",
             "nolog": "אין יומן מהטלפון (גרסה ישנה של האפליקציה)"}


def coverage(c, day=None):
    """Per phone, 96 cells of 15 minutes: what its microphone did (from its own timeline, sent with every heartbeat).
    A cell is 'rec' when it was recording for at least half of it, else the reason that covers most of it,
    else 'unknown' = the phone said nothing (off, no network and no log)."""
    day = day or datetime.now().strftime("%Y-%m-%d")
    d0 = datetime.fromisoformat(day)
    now = datetime.now()
    out = []
    devs = {r[0] for r in c.execute("SELECT DISTINCT device FROM phone_timeline WHERE substr(e,1,10)>=? AND substr(s,1,10)<=?", (day, day))}
    devs |= {r[0] for r in c.execute("SELECT DISTINCT device FROM chunks WHERE substr(start,1,10)=? AND COALESCE(kind,'speech')!='import'", (day,))}
    try:
        ph = json.load(open(PHONES_FILE, encoding="utf-8"))
    except (OSError, ValueError):
        ph = {}
    devs |= set(ph)
    for dev in sorted(devs):
        rows = c.execute("SELECT s, e, reason FROM phone_timeline WHERE device=? AND substr(e,1,10)>=? AND substr(s,1,10)<=?",
                         (dev, day, day)).fetchall()
        spans = [(datetime.fromisoformat(r["s"]), datetime.fromisoformat(r["e"]), r["reason"] or "rec") for r in rows]
        chunk_t = [datetime.fromisoformat(r[0]) for r in c.execute(
            "SELECT start FROM chunks WHERE device=? AND substr(start,1,10)=? AND COALESCE(kind,'speech') IN ('speech','sound')", (dev, day))]
        fl = c.execute("SELECT min(s) FROM phone_timeline WHERE device=?", (dev,)).fetchone()[0]
        first_log = datetime.fromisoformat(fl) if fl else None        # before this the phone ran the old app: no log
        cells, tot = [], {}
        for i in range(96):
            a = d0 + timedelta(minutes=15 * i)
            b = a + timedelta(minutes=15)
            if a > now:
                cells.append("future"); continue
            span_s = ((min(b, now) - a).total_seconds()) or 1
            acc = {}
            for s0, e0, r in spans:
                ov = (min(b, e0, now) - max(a, s0)).total_seconds()
                if ov > 0:
                    acc[r] = acc.get(r, 0) + ov
            rec = acc.pop("rec", 0)
            if rec >= span_s * 0.5 or (not acc and any(a <= t < b for t in chunk_t)):
                st = "rec"
            elif acc and max(acc.values()) >= span_s * 0.3:
                st = max(acc, key=acc.get)
            elif rec >= span_s * 0.2:
                st = "rec"
            else:
                st = "unknown" if (first_log and b > first_log) else "nolog"   # no log yet (old app) is not "silent"
            cells.append(st)
            tot[st] = tot.get(st, 0) + (span_s / 3600)
        name = (config().get("phone_names") or {}).get(dev, dev)
        out.append({"device": name, "code": dev, "cells": cells,
                    "hours": {k: round(v, 2) for k, v in tot.items() if k != "future"}})
    return {"day": day, "phones": out, "reasons": REASON_HE}


ENV_HINTS = (("Application Control", "מדיניות אבטחה של Windows חסמה קובץ"), ("too long", "שם קובץ/פקודה ארוכים מדי"),
             ("DLL load", "טעינת ספרייה נכשלה"), ("CUDA", "שגיאת כרטיס מסך"), ("empty", "קובץ ריק"), ("moov", "קובץ חתוך"))


def health(c):
    """Chunks that failed in the last 24 hours (count + reasons) and the backlog."""
    since = iso(datetime.now() - timedelta(hours=24))
    rows = c.execute("SELECT error, count(*) n FROM chunks WHERE status='failed' AND received>=? GROUP BY error", (since,)).fetchall()
    reasons, total = {}, 0
    for r in rows:
        txt = r["error"] or "?"
        key = next((h for k, h in ENV_HINTS if k.lower() in txt.lower()), txt[:80])
        reasons[key] = reasons.get(key, 0) + r["n"]
        total += r["n"]
    n = {r["status"]: r["n"] for r in c.execute("SELECT status, count(*) AS n FROM chunks GROUP BY status")}
    return {"failed_24h": total, "reasons": reasons, "alarm": total > 20, "backlog": n.get("new", 0),
            "requeued_total": c.execute("SELECT coalesce(sum(tries),0) FROM chunks").fetchone()[0]}


def add_gold(c, utt_id, text, condition=None):
    """Cut one utterance's audio into gold/<id>.ogg (data folder) with its (corrected) text: the set asr_update.py measures on.
    gold/<id>.json keeps the recording condition (home / away / meeting / call / TV around ...) so the benchmark can
    report per condition."""
    r = c.execute("SELECT u.t0, u.t1, u.text, u.text_raw, k.start, k.file, k.ctx, k.away, k.cal FROM utterances u "
                  "JOIN chunks k ON k.id=u.chunk_id WHERE u.id=?", (utt_id,)).fetchone()
    if not r or not r["file"] or not os.path.exists(r["file"]):
        return {"ok": False, "msg": "השמע של המשפט הזה כבר נמחק"}
    import voice_embed as VE
    text = (text or r["text"] or "").strip()
    if not text:
        return {"ok": False, "msg": "אין טקסט"}
    gold = HOME / "gold"
    gold.mkdir(parents=True, exist_ok=True)
    off = (datetime.fromisoformat(r["t0"]) - datetime.fromisoformat(r["start"])).total_seconds()
    dur = (datetime.fromisoformat(r["t1"]) - datetime.fromisoformat(r["t0"])).total_seconds()
    dst = gold / f"u{utt_id}.ogg"
    p = subprocess.run([VE.FF, "-v", "error", "-y", "-ss", f"{max(0, off - 0.2):.2f}", "-t", f"{dur + 0.4:.2f}", "-i", r["file"],
                        "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "24k", str(dst)], capture_output=True)
    if p.returncode != 0 or not dst.exists():
        return {"ok": False, "msg": "החיתוך נכשל"}
    dst.with_suffix(".txt").write_text(text, encoding="utf-8")
    cond = (str(condition)[:20] if condition else None) or utt_condition(r)
    dst.with_suffix(".json").write_text(json.dumps({"condition": cond, "asr_text": r["text_raw"] or r["text"],
                                                    "added": iso(datetime.now())}, ensure_ascii=False), encoding="utf-8")
    return {"ok": True, "gold_items": len(list(gold.glob("*.txt")))}


def fix_text(utt_id, text=None, gold=False, undo=False):
    """2026-10-18: correct the words of one line (from "ללמד קולות"). The line's text changes everywhere (transcript,
    full-text and meaning search); the original is kept in utt_edits (kind 'text') so undo brings it back. Word times
    no longer fit the new words, so they are dropped (a later split estimates by length). gold=True also puts the
    corrected line into the gold set the transcription is measured on."""
    with db() as c:
        u = c.execute("SELECT id, conv_id, text FROM utterances WHERE id=?", (utt_id,)).fetchone()
        if not u:
            return {"ok": False, "msg": "המשפט לא נמצא"}
        if undo:
            e = c.execute("SELECT id, original FROM utt_edits WHERE utt_id=? AND kind='text' ORDER BY id DESC LIMIT 1",
                          (utt_id,)).fetchone()
            if not e:
                return {"ok": False, "msg": "אין תיקון לבטל"}
            c.execute("UPDATE utterances SET text=? WHERE id=?", (e["original"], utt_id))
            c.execute("DELETE FROM utt_edits WHERE id=?", (e["id"],))
            out = {"ok": True, "changed": True, "text": e["original"]}
        else:
            text = " ".join(str(text if text is not None else u["text"] or "").split())[:2000]
            if not text:
                return {"ok": False, "msg": "אין טקסט"}
            changed = text != " ".join((u["text"] or "").split())
            if changed:
                c.execute("INSERT INTO utt_edits (utt_id, kind, original, at) VALUES (?, 'text', ?, ?)",
                          (utt_id, u["text"], iso(datetime.now())))
                c.execute("UPDATE utterances SET text=?, words=NULL WHERE id=?", (text, utt_id))
            out = {"ok": True, "changed": changed, "text": text}
            if gold:
                g = add_gold(c, utt_id, text)
                out.update(gold=g.get("ok", False), gold_items=g.get("gold_items"), msg=g.get("msg"))
        done = c.execute("SELECT status FROM conversations WHERE id=?", (u["conv_id"],)).fetchone()
    if out["changed"] and done and done["status"] == "done":
        def reindex(cid=u["conv_id"]):
            index_conversation(cid)
            index_meaning(cid)                  # the embedding model may take seconds to load: not on the click
        threading.Thread(target=reindex, daemon=True).start()
    return out


def utt_condition(r):
    ctx = r["ctx"] or "home"
    if is_meet(ctx):
        return "meeting"
    if ctx.startswith("import:"):
        return "import"
    if r["cal"] and call_contact(r["cal"]):
        return "call"
    return "away" if r["away"] else "home"


# ------------------------------------------------------------------ ASR 2.0: the "איכות התמלול" section
ASR_SETTING_KEYS = {"mode": ("legacy", "large_only", "dual_test", "adaptive")}


def asr_info():
    import asr_correct, asr_engine, asr_models, asr_update
    cfg = config()
    st = asr_engine.settings(cfg)
    a = cfg.get("asr") or {}
    return dict(asr_update.status(), settings={
        "mode": st["mode"], "segmentation": st["seg_name"], "secondary": st["secondary"],
        "mark_uncertain": st["mark"], "correct": bool((a.get("correct") or {}).get("enabled")),
        "llm": bool((a.get("correct") or {}).get("llm")), "modes": list(asr_engine.MODES),
        "segmentations": list(__import__("asr_segment").PRESETS)},
        models=asr_models.status(), glossary=asr_correct.glossary(cfg), bench=latest_bench(), speed=asr_speed())


def asr_speed():
    """Measured on this PC: analysis seconds per audio second over the last 24 h of chunks (all stages, not ASR alone)."""
    with db() as c:
        r = c.execute("SELECT count(*) n, sum(took) took, sum(seconds) sec FROM chunks WHERE status='done' AND analysed>=? "
                      "AND took IS NOT NULL AND seconds>0", (iso(datetime.now() - timedelta(hours=24)),)).fetchone()
    return {"chunks": r["n"], "rtf": round(r["took"] / r["sec"], 3) if r["sec"] else None,
            "audio_min": round((r["sec"] or 0) / 60, 1)}


def latest_bench():
    """The newest benchmark report in <data>/bench (asr_bench.py output): measured numbers only."""
    runs = sorted((HOME / "bench").glob("*/results.json")) if (HOME / "bench").exists() else []
    if not runs:
        return None
    try:
        r = json.loads(runs[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {"run": runs[-1].parent.name, "meta": r.get("meta"), "summary": r.get("summary"),
            "probes": [{"system": p["system"], "id": p["id"], "words": len(p["hyp"].split())} for p in r.get("probes") or []]}


def asr_quality_lists(c):
    """Uncertain and corrected lines (newest first) and a mixed queue of lines to check by ear for the gold set."""
    gold = HOME / "gold"
    in_gold = {p.stem[1:] for p in gold.glob("u*.txt")} if gold.exists() else set()
    cols = ("u.id, u.t0, u.t1, u.seconds, u.text, u.text_raw, u.asr, u.name, u.conv_id, k.file, k.ctx, k.away, k.cal")

    def rows(sql, args=()):
        out = []
        for r in c.execute(f"SELECT {cols} FROM utterances u JOIN chunks k ON k.id=u.chunk_id WHERE {sql}", args):
            d = {k: r[k] for k in ("id", "t0", "t1", "seconds", "text", "text_raw", "name", "conv_id")}
            d["asr"] = json.loads(r["asr"]) if r["asr"] else None
            d["audio"] = bool(r["file"] and os.path.exists(r["file"]))
            d["condition"] = utt_condition(r)
            d["in_gold"] = str(r["id"]) in in_gold
            out.append(d)
        return out
    uncertain = rows("u.asr IS NOT NULL AND json_extract(u.asr,'$.uncertain')=1 ORDER BY u.t0 DESC LIMIT 40")
    corrected = rows("u.text_raw IS NOT NULL ORDER BY u.t0 DESC LIMIT 30")
    # spread over the last 30 days (a stable shuffle per day, so a reload keeps the same list), <= 2 lines a conversation
    pool = rows("u.media IS NULL AND u.text!='' AND u.seconds>=1.0 AND k.file IS NOT NULL AND u.t0>=? "
                "ORDER BY (u.id * 2654435761 + ?) % 1000003 LIMIT 800",
                (iso(datetime.now() - timedelta(days=30)), int(datetime.now().strftime("%Y%m%d"))))
    pool = [p for p in pool if p["audio"] and not p["in_gold"]]
    by, per_conv = {}, {}
    for p in pool:
        per_conv[p["conv_id"]] = per_conv.get(p["conv_id"], 0) + 1
        if per_conv[p["conv_id"]] <= 2:
            by.setdefault(p["condition"], []).append(p)
    review, i = [], 0                       # round-robin over conditions, uncertain lines first inside each
    for k in by:
        by[k].sort(key=lambda p: not (p["asr"] or {}).get("uncertain"))
    while len(review) < 30 and any(len(v) > i for v in by.values()):
        review += [v[i] for v in by.values() if len(v) > i]
        i += 1
    return {"uncertain": uncertain, "corrected": corrected, "review": review[:30], "gold_items": len(in_gold)}


def asr_settings_set(b):
    cfg = config()
    a = dict(cfg.get("asr") or {})
    import asr_segment
    if b.get("mode") in ASR_SETTING_KEYS["mode"]:
        if b["mode"] in ("large_only", "dual_test", "adaptive"):
            import asr_models
            sec = a.get("secondary_model") or asr_models.SECONDARY
            if not asr_models.local_path(sec):
                return {"ok": False, "msg": f"המודל המשני {sec} לא מותקן. התקן אותו קודם."}
        a["mode"] = b["mode"]
    if "segmentation" in b:
        if not all(p in asr_segment.PRESETS for p in str(b["segmentation"]).split("+")):
            return {"ok": False, "msg": "חיתוך לא מוכר"}
        a["segmentation"] = str(b["segmentation"])
    if "mark_uncertain" in b:
        a["mark_uncertain"] = bool(b["mark_uncertain"])
    if "correct" in b or "llm" in b:
        cc = dict(a.get("correct") or {})
        if "correct" in b:
            cc["enabled"] = bool(b["correct"])
        if "llm" in b:
            cc["llm"] = bool(b["llm"])
        a["correct"] = cc
    cfg["asr"] = a
    _write_config(cfg)
    if WORKER:
        WORKER.reload = True
    return {"ok": True, "asr": a}


def asr_glossary_set(b):
    import asr_correct
    entries, warn = [], []
    for e in (b.get("glossary") or [])[:300]:
        if not isinstance(e, dict) or not str(e.get("term", "")).strip():
            continue
        e = {"term": str(e["term"]).strip()[:60],
             "variants": [str(v).strip()[:60] for v in (e.get("variants") or []) if str(v).strip()][:20],
             "kind": str(e.get("kind") or "")[:12], "prompt": e.get("prompt", True) is not False}
        warn += asr_correct.check_entry(e)
        entries.append(e)
    cfg = config()
    cfg["asr_glossary"] = entries
    if "asr_terms" in b:
        cfg["asr_terms"] = [str(t).strip()[:60] for t in (b.get("asr_terms") or []) if str(t).strip()][:60]
    _write_config(cfg)
    return {"ok": True, "count": len(entries), "warnings": warn}


def _write_config(cfg):
    tmp = CONFIG.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1, ensure_ascii=False)
    tmp.replace(CONFIG)


def api(path, qs):
    with db() as c:
        if path == "/home/api/status":
            n = {r["status"]: r["n"] for r in c.execute("SELECT status, count(*) AS n FROM chunks GROUP BY status")}
            last = c.execute("SELECT max(received) FROM chunks").fetchone()[0]
            return {"chunks": n, "last_received": last, "version": updater.VERSION, "worker_busy": WORKER.busy if WORKER else None,
                    "paused_until": config().get("paused_until"), "phones": phones(), "pc_has_mic": pc_devices()["mic"] is not None,
                    "pc_rec": pc_rec_status(),
                    "audio_policy": config().get("audio_policy", "archive"),
                    "audio_kept": c.execute("SELECT count(*) FROM chunks WHERE file IS NOT NULL").fetchone()[0],
                    "audio_mb": slow_cached("audio_mb", lambda: round(sum(f.stat().st_size for f in AUDIO.rglob("*")
                                                                          if f.is_file()) / 1e6, 1), 600),
                    "now_ms": int(time.time() * 1000), "owner_min_samples": OWNER_MIN_SAMPLES,
                    "owner_gate": bool(config().get("owner_gate", False)),
                    # apps before 1.0.14 block away-from-home recording below OWNER_MIN_SAMPLES on their own, so with
                    # the gate off they are told "enough"; the real count goes in owner_samples (1.0.14+ shows that)
                    "owner_enrolled": (owner_enrolled(c, clean_device(qs["device"][0])) if config().get("owner_gate", False)
                                       else max(OWNER_MIN_SAMPLES, owner_enrolled(c, clean_device(qs["device"][0])))) if "device" in qs else None,
                    "owner_samples": owner_enrolled(c, clean_device(qs["device"][0])) if "device" in qs else None,
                    "digest": slow_cached("digest", digest, 20) if "device" in qs else None,
                    "meetings_done": meetings_done(c, clean_device(qs["device"][0])) if "device" in qs else None,
                    "reminders": reminders(c) if "device" in qs else None,
                    "plan": plan_info()}
        if path == "/home/api/pc_rec":                    # the PC's own recording + what it can record from
            return {"rec": pc_rec_status(), "devices": pc_devices(fresh="fresh" in qs)}
        if path == "/home/api/coverage":
            return coverage(c, (qs.get("day") or [None])[0])
        if path == "/home/api/health":
            return health(c)
        if path == "/home/api/asr":
            return asr_info()
        if path == "/home/api/language":              # 2026-11-29: the household's language + whether its model is here
            import asr_models
            st = asr_models.status()
            return {"language": st["language"], "primary": st["primary"], "ready": bool(st["installed"].get(st["primary"])),
                    "install": st["install"], "gb": asr_models.KNOWN.get(st["primary"], {}).get("gb")}
        if path == "/home/api/asr_quality":
            return asr_quality_lists(c)
        if path == "/home/api/live":
            since = iso(datetime.now() - timedelta(minutes=15))
            U = _clean(c.execute("SELECT * FROM utterances WHERE t0>=? ORDER BY t0 DESC LIMIT 40", (since,)).fetchall())[::-1]
            conv = c.execute("SELECT id, topic, summary, mood_text, status, summary_n FROM conversations "
                             "WHERE end>=? ORDER BY end DESC LIMIT 1", (since,)).fetchone()
            q = c.execute("SELECT count(*) FROM chunks WHERE status='new'").fetchone()[0]
            snd = [dict(r) for r in c.execute("SELECT tag, t0, score FROM sounds WHERE t0>=? ORDER BY t0 DESC LIMIT 6", (since,))]
            return {"utterances": U, "conversation": dict(conv) if conv else None, "queue": q,
                    "worker_busy": WORKER.busy if WORKER else None, "sounds": snd, "now": iso(datetime.now())}
        if path == "/home/api/people":
            return people_list(c)
        if path == "/home/api/search":
            q, r = qs.get("q", [""])[0].strip(), qs.get("r", ["all"])[0]
            return {"q": q, "range": r, "results": search_convs(q, 20, r) if q else list_convs(r)}
        if path == "/home/api/ask":
            return ask(qs.get("q", [""])[0], qs.get("r", ["all"])[0])
        if path == "/home/api/memory":
            import memory_index as MI
            return MI.stats(c)
        if path == "/home/api/update":                     # "a new version is available" (public release list)
            on = config().get("update_check", True) is not False
            if "force" in qs:
                updater.check(on, force=True)
            return updater.status(on)
        if path == "/home/api/brief":
            return brief(c, qs.get("d", [datetime.now().strftime("%Y-%m-%d")])[0])
        if path == "/home/api/stats":
            return stats(qs.get("r", ["today"])[0])
        if path == "/home/api/range_summary":
            return range_summary(qs.get("r", ["week"])[0])
        if path == "/home/api/tasks":
            st = qs.get("state", ["active"])[0]             # active = candidates + confirmed
            states = ("open", "confirmed") if st == "active" else (st,)
            return [dict(r) for r in c.execute(
                "SELECT t.*, k.start AS conv_start, k.place AS place FROM tasks t LEFT JOIN conversations k ON k.id=t.conv_id "
                f"WHERE t.state IN ({','.join('?' * len(states))}) ORDER BY k.start DESC, t.id LIMIT 150", states)]
        if path == "/home/api/me":
            return me_stats(c, qs.get("d", [datetime.now().strftime("%Y-%m-%d")])[0])
        if path == "/home/api/me_period":                 # the phone's "אני" screen: one day / week (me_period.py)
            import me_period
            return me_period.report(c, owner_id(), qs.get("k", ["week"])[0],
                                    qs.get("d", [datetime.now().strftime("%Y-%m-%d")])[0])
        if path == "/home/api/digest":
            return digest()
        if path == "/home/api/privacy":
            return privacy_state(c)
        if path == "/home/api/conv_context":
            return conv_context(c, int(qs.get("id", ["0"])[0]))
        if path == "/home/api/storage":
            return storage(c)
        if path == "/home/api/sounds":
            return sounds_day(c, qs.get("d", [datetime.now().strftime("%Y-%m-%d")])[0])
        if path == "/home/api/teach":
            return dict(teach_queue(c, mode=(qs.get("m") or ["smart"])[0]), owner=owner_id())    # the phone's "זה אני"
        if path == "/home/api/who_cands":
            return who_cands(c, int((qs.get("utt") or ["0"])[0]))
        if path == "/home/api/people_stats":
            return people_stats(c)
        if path == "/home/api/days":
            return [dict(r) for r in c.execute(
                "SELECT substr(start,1,10) AS day, count(*) AS conversations, sum(seconds) AS seconds "
                "FROM conversations WHERE status!='empty' GROUP BY day ORDER BY day DESC LIMIT 60")]
        if path == "/home/api/day":
            day = qs.get("d", [datetime.now().strftime("%Y-%m-%d")])[0]
            convs = [dict(r) for r in c.execute("SELECT * FROM conversations WHERE substr(start,1,10)=? "
                                                "AND status!='empty' ORDER BY start", (day,))]
            sounds = [dict(r) for r in c.execute("SELECT tag, t0, t1, score FROM sounds WHERE substr(t0,1,10)=? "
                                                 "ORDER BY t0", (day,))]
            talk = [dict(r) for r in c.execute("SELECT coalesce(name,'?') AS name, round(sum(seconds)/60.0,1) AS minutes, "
                                               "avg(valence) AS valence, avg(arousal) AS arousal FROM utterances "
                                               "WHERE substr(t0,1,10)=? AND media IS NULL GROUP BY name ORDER BY minutes DESC", (day,))]
            daily = c.execute("SELECT * FROM daily WHERE day=?", (day,)).fetchone()
            media = [dict(r) for r in c.execute("SELECT media, round(sum(seconds)/60.0,1) AS minutes FROM utterances "
                                                "WHERE substr(t0,1,10)=? AND media IS NOT NULL GROUP BY media", (day,))]
            # every utterance as [start s, end s (seconds since midnight), name, media, conv_id]: the zoomable
            # day timeline draws one row per speaker from these
            sod = lambda s: round(int(s[11:13]) * 3600 + int(s[14:16]) * 60 + float(s[17:] or 0), 1)
            segs = [[sod(r["t0"]), sod(r["t1"] or r["t0"]), r["name"], r["media"], r["conv_id"]]
                    for r in c.execute("SELECT t0, t1, name, media, conv_id FROM utterances WHERE substr(t0,1,10)=? "
                                       "ORDER BY t0", (day,))]
            return {"day": day, "conversations": convs, "sounds": sounds, "talk": talk, "media": media,
                    "segs": segs, "daily": dict(daily) if daily else None}
        if path == "/home/api/segment_summary":           # "סכם את הקטע": kind=conv|meeting&id=&from=&to=&ds=&de=
            try:
                b = seg_bounds(qs)
            except SegError as exc:
                return {"ok": False, "error": str(exc)}
            if not b:
                return {"ok": False, "error": "לא נבחר קטע"}
            kind = "meeting" if (qs.get("kind") or ["conv"])[0] == "meeting" else "conv"
            return segment_summary(c, kind, (qs.get("id") or ["0"])[0], b)
        if path == "/home/api/meeting":
            return meeting_view(c, (qs.get("id") or [""])[0])
        if path == "/home/api/meetings":
            return meetings_list(c, (qs.get("device") or [None])[0])
        if path == "/home/api/conversation":
            cid = int(qs.get("id", ["0"])[0])
            conv = c.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
            U = _clean(c.execute("SELECT * FROM utterances WHERE conv_id=? ORDER BY t0", (cid,)).fetchall())
            base = baselines(c, {u["speaker"] for u in U if u["speaker"]}, conv["start"] if conv else None)
            for u in U:
                b = base.get(u["speaker"])
                if b:
                    u["rel"] = {k: (round(u[k] - b[k], 2) if u.get(k) is not None and b.get(k) is not None else None)
                                for k in ("f0_hz", "intensity_db", "syll_per_s", "arousal", "valence")}
            S = _clean(c.execute("SELECT * FROM sounds WHERE conv_id=? ORDER BY t0", (cid,)).fetchall())
            return {"conversation": dict(conv) if conv else None, "utterances": U, "sounds": S,
                    "meeting": meeting_of_conv(c, cid) if conv else None,
                    "has_audio": conv_has_audio(c, cid) if conv else False}
    return None


def baselines(c, speakers, until):
    """Each person's usual voice: medians over the 30 days before `until` (>= 20 utterances)."""
    import statistics
    out = {}
    if not until:
        return out
    since = iso(datetime.fromisoformat(until) - timedelta(days=30))
    for s in speakers:
        rows = c.execute("SELECT f0_hz, intensity_db, syll_per_s, arousal, valence FROM utterances "
                         "WHERE speaker=? AND t0>=? AND t0<=?", (s, since, until)).fetchall()
        if len(rows) < 20:
            continue
        out[s] = {k: statistics.median([r[k] for r in rows if r[k] is not None] or [0])
                  for k in ("f0_hz", "intensity_db", "syll_per_s", "arousal", "valence")}
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        if getattr(self, "_cookie", None):
            self.send_header("Set-Cookie", self._cookie)
        if getattr(self, "_dl_name", None):
            self.send_header("Content-Disposition", f'attachment; filename="{self._dl_name}"')
        for k, v in (getattr(self, "_extra", None) or {}).items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(body)

    def _local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def _authed(self):
        """this PC's screen, or a device that knows the access code (paired phone: header X-Home-Token; a browser on another
        device: the cookie set by opening /home?token=CODE once). config.json "api_auth": false turns the check off."""
        if self._local() or config().get("api_auth", True) is False:
            return True
        tok = config()["token"]
        if secrets.compare_digest(self.headers.get("X-Home-Token", ""), tok):
            return True
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "home_token" and secrets.compare_digest(urllib.parse.unquote(v), tok):
                return True
        return False

    def _body(self):
        n = int(self.headers.get("content-length", 0) or 0)
        return json.loads(self.rfile.read(n) or b"{}") if 0 < n < 100000 else {}

    def do_POST(self):
        u = urllib.parse.urlsplit(self.path)
        qs = urllib.parse.parse_qs(u.query)
        if u.path in ("/home/api/label", "/home/api/summarize_day", "/home/api/summarize_conv", "/home/api/label_sound",
                      "/home/api/delete_audio", "/home/api/task", "/home/api/optout", "/home/api/place", "/home/api/import_dirs",
                      "/home/api/privacy_set", "/home/api/gold", "/home/api/fix_text", "/home/api/asr_check", "/home/api/teach_skip",
                      "/home/api/asr_settings", "/home/api/asr_glossary", "/home/api/asr_rollback", "/home/api/asr_install",
                      "/home/api/asr_nominate", "/home/api/forget_phone", "/home/api/split", "/home/api/unsplit",
                      "/home/api/pc_rec", "/home/api/decision", "/home/api/task_remind", "/home/api/delete_items", "/home/api/update",
                      "/home/api/language", "/home/api/licence", "/home/api/heard_from", "/home/api/pair_fix_firewall"):
            phone_ok = u.path in ("/home/api/label", "/home/api/task", "/home/api/task_remind", "/home/api/delete_items", "/home/api/decision","/home/api/teach_skip", "/home/api/split", "/home/api/unsplit")       # teaching + task checking also from the paired phone
            if not (self._authed() if phone_ok else self._local()):
                return self._send(403, {"error": "only from this PC" if not phone_ok else "bad token"})
            b = self._body()
            try:
                if u.path == "/home/api/task":
                    with db() as c:
                        c.execute("UPDATE tasks SET state=? WHERE id=?", (b.get("state") if b.get("state") in ("open", "done", "dismissed", "confirmed") else "open",
                                                                          int(b.get("id", 0))))
                    return self._send(200, {"ok": True})
                if u.path == "/home/api/heard_from":       # optional answer, kept in config.json on this PC
                    return self._send(200, set_heard_from(b.get("heard_from")))
                if u.path == "/home/api/pair_fix_firewall":  # only on the user's click; Windows asks (UAC) before any change
                    return self._send(200, pair_fix_firewall())
                if u.path == "/home/api/update":           # the update button: only on this PC's own screen
                    return self._send(200, updater.apply(PORT, config().get("update_check", True) is not False))
                if u.path == "/home/api/delete_items":     # the user's "מחק" on one or many (after the undo window)
                    return self._send(200, delete_items(b.get("convs") or [], b.get("meetings") or []))
                if u.path == "/home/api/task_remind":      # a reminder only when the user asks for it on this item
                    return self._send(200, set_reminder(int(b.get("id", 0)), b.get("at")))
                if u.path == "/home/api/decision":
                    return self._send(200, decision_state(int(b.get("conv_id", 0)), str(b.get("text") or ""), b.get("state")))
                if u.path == "/home/api/teach_skip":        # "several people talk / unclear": never ask about it again
                    with db() as c:
                        c.execute("INSERT OR REPLACE INTO teach_skips (utt_id, reason, at) VALUES (?,?,?)",
                                  (int(b.get("utt_id", 0)), str(b.get("reason") or "unclear")[:20], iso(datetime.now())))
                    return self._send(200, {"ok": True})
                if u.path == "/home/api/split":
                    return self._send(200, split_utterance(int(b.get("utt_id", 0)), b.get("cuts") or [], b.get("who") or [],
                                                           bool(b.get("overlap"))))
                if u.path == "/home/api/unsplit":
                    return self._send(200, unsplit_utterance(int(b.get("utt_id", 0))))
                if u.path == "/home/api/forget_phone":
                    return self._send(200, forget_phone(clean_device(b.get("device"))))
                if u.path == "/home/api/pc_rec":            # recording on this PC: started / stopped only at this PC
                    return self._send(200, pc_rec_action(b))
                if u.path == "/home/api/fix_text":
                    return self._send(200, fix_text(int(b.get("utt_id", 0)), b.get("text"), bool(b.get("gold")), bool(b.get("undo"))))
                if u.path == "/home/api/gold":
                    with db() as c:
                        return self._send(200, add_gold(c, int(b.get("utt_id", 0)), b.get("text"), b.get("condition")))
                if u.path == "/home/api/asr_check":
                    import asr_update
                    cfg = asr_update.cfg_read()
                    st = asr_update.state(cfg)
                    if "enabled" in b:
                        st["enabled"] = bool(b.get("enabled", True))
                        if st["enabled"]:
                            st["misses"] = 0
                            st["note"] = None
                    if "auto_promote" in b:
                        st["auto_promote"] = bool(b["auto_promote"])
                    asr_update.cfg_write(cfg)
                    return self._send(200, dict(asr_update.status(), ok=True))
                if u.path == "/home/api/asr_settings":
                    return self._send(200, asr_settings_set(b))
                if u.path == "/home/api/asr_glossary":
                    return self._send(200, asr_glossary_set(b))
                if u.path == "/home/api/asr_rollback":
                    import asr_update
                    r = asr_update.rollback()
                    if r.get("ok") and WORKER:
                        WORKER.reload = True
                    return self._send(200, r)
                if u.path == "/home/api/licence":            # Shema Pro bought on the website: only on this PC's screen
                    import plan
                    plan_info()
                    key = str(b.get("key") or "").strip()[:100]
                    if b.get("remove") or not key:
                        plan.remove_key()
                        return self._send(200, {"ok": True, "plan": plan.info()})
                    r = plan.check_key(key, force=True) or {"ok": False, "status": "unknown"}
                    return self._send(200, dict(r, plan=plan.info()))
                if u.path == "/home/api/language":           # the household's language: transcription + summaries
                    import asr_models
                    lg = str(b.get("language") or "")
                    if lg not in asr_models.LANGS:
                        return self._send(400, {"ok": False, "msg": "שפה לא מוכרת"})
                    cfg = config()
                    cfg["language"] = lg
                    tmp = CONFIG.with_suffix(".tmp")
                    tmp.write_text(json.dumps(cfg, indent=1, ensure_ascii=False), encoding="utf-8")
                    tmp.replace(CONFIG)
                    if WORKER:
                        WORKER.reload = True                 # the next recording loads this language's model
                    pri, _ = asr_models.models_for(cfg)
                    started = None
                    if not asr_models.local_path(pri):       # the user asked for this language: fetch its model now
                        started = asr_models.install_async(pri)
                    log(f"household language -> {lg} (model {pri}{', downloading' if started else ''})")
                    return self._send(200, {"ok": True, "language": lg, "primary": pri, "downloading": bool(started)})
                if u.path == "/home/api/asr_install":       # an explicit download: only the models this screen offers
                    import asr_models
                    m = str(b.get("model") or "")
                    if m not in asr_models.KNOWN:
                        return self._send(400, {"ok": False, "msg": "מודל לא מוכר"})
                    return self._send(200, asr_models.install_async(m))
                if u.path == "/home/api/asr_nominate":
                    import asr_update
                    return self._send(200, asr_update.nominate(str(b.get("model") or "")))
                if u.path == "/home/api/optout":
                    return self._send(200, set_optout(str(b.get("id", "")), bool(b.get("on", True))))
                if u.path == "/home/api/place":
                    with db() as c:
                        if b.get("delete"):
                            c.execute("DELETE FROM places WHERE id=?", (int(b["delete"]),))
                        else:
                            c.execute("INSERT INTO places (name, lat, lon, r_m, mute, created) VALUES (?,?,?,?,?,?)",
                                      (str(b.get("name", ""))[:40], float(b["lat"]), float(b["lon"]), float(b.get("r_m", 150)),
                                       1 if b.get("mute") else 0, iso(datetime.now())))
                    return self._send(200, {"ok": True})
                if u.path == "/home/api/import_dirs":
                    cfg = config()
                    cfg["import_dirs"] = [str(x) for x in (b.get("dirs") or [])][:10]
                    json.dump(cfg, open(CONFIG, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
                    return self._send(200, {"ok": True})
                if u.path == "/home/api/privacy_set":
                    cfg = config()
                    for k, lo, hi in (("owner_min_seconds", 0, 30), ("bystander_db", 3, 40)):
                        if k in b:
                            cfg[k] = max(lo, min(hi, float(b[k])))
                    if "owner_gate" in b:
                        cfg["owner_gate"] = bool(b["owner_gate"])
                    json.dump(cfg, open(CONFIG, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
                    return self._send(200, {"ok": True})
                if u.path == "/home/api/label":
                    return self._send(200, label(int(b.get("utt_id", 0)), b.get("speaker"), b.get("new_name")))
                if u.path == "/home/api/delete_audio":
                    if b.get("confirm") != "yes" or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(b.get("before", ""))):
                        return self._send(400, {"ok": False, "msg": "missing date / confirmation"})
                    return self._send(200, delete_audio_before(b["before"]))
                if u.path == "/home/api/label_sound":
                    return self._send(200, label_sound(int(b.get("sound_id", 0)), b.get("tag")))
                if u.path == "/home/api/summarize_conv":
                    finish_conversation(int(b.get("id", 0)), final=b.get("final", True))
                    return self._send(200, {"ok": True})
                return self._send(200, summarize_day(str(b.get("day", datetime.now().strftime("%Y-%m-%d")))))
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "msg": repr(exc)})
        if u.path not in ("/home/api/chunk", "/home/api/mark", "/home/api/meeting_end"):
            return self._send(404, {"error": "not found"})
        if not secrets.compare_digest(self.headers.get("X-Home-Token", ""), config()["token"]):
            return self._send(403, {"error": "bad token"})
        discovery.touch()                                      # receiving from the phone: don't sleep mid-sync
        q1 = lambda k, d=None: qs.get(k, [d])[0]  # noqa: E731
        if u.path == "/home/api/meeting_end":                  # "end meeting" on the phone (after its recordings)
            skew = int(q1("skew") or 0)
            at = lambda k: (datetime.fromtimestamp((int(q1(k)) + (skew if abs(skew) > 2000 else 0)) / 1000)  # noqa: E731
                            if (q1(k) or "").isdigit() else None)
            return self._send(200, meeting_end(q1("device", "phone"), q1("id"), at("ms0"), at("ms1"), q1("title")))
        if u.path == "/home/api/mark":                         # "mark this moment" from the phone (button / quick tile)
            ms = int(q1("ms") or 0)
            skew = int(q1("skew") or 0)
            t = datetime.fromtimestamp((ms + (skew if abs(skew) > 2000 else 0)) / 1000) if ms else datetime.now()
            mins = add_mark(q1("device", "phone"), t, (q1("note") or "")[:80] or None, int(q1("min") or 0) or None)
            return self._send(200, {"ok": True, "minutes": mins})
        n = int(self.headers.get("content-length", 0) or 0)
        if not 0 < n <= MAX_BODY:
            return self._send(413, {"error": "size"})
        raw = self.rfile.read(n)
        ctype = self.headers.get("Content-Type", "")
        ext = re.sub(r"[^a-z0-9]", "", (q1("ext") or "").lower())[:5] or (
            "wav" if "wav" in ctype else "m4a" if ("mp4" in ctype or "m4a" in ctype or "aac" in ctype) else "ogg")
        kind = q1("kind", "speech")
        kind = kind if kind in KINDS else "speech"

        def num(k, cast=float):
            try:
                return cast(q1(k)) if q1(k) not in (None, "") else None
            except ValueError:
                return None
        meta = {"ms": num("ms", int), "skew": num("skew", int), "lat": num("lat"), "lon": num("lon"), "bat": num("bat", int),
                "home": q1("home", "1"), "role": q1("role", "home") if q1("role") in ("home", "wearer") else "home",
                "cal": q1("cal"), "meet": q1("meet")}
        cid = store_chunk(raw, q1("device", "phone"), q1("start", iso(datetime.now())), ext, kind, meta)
        phone_seen(q1("device", "phone"), self.client_address[0], last_chunk=iso(datetime.now()))
        return self._send(200, {"ok": True, "id": cid})

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        if u.path in ("/home", "/home/"):
            self._cookie = None
            tok = (urllib.parse.parse_qs(u.query).get("token") or [""])[0]
            if tok and secrets.compare_digest(tok, config()["token"]):      # open /home?token=CODE once on a new device
                self._cookie = f"home_token={urllib.parse.quote(tok)}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"
            return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        if u.path in ("/home/icon.svg", "/favicon.ico"):
            return self._send(200, (PROJ / "ui" / "home_icon.svg").read_bytes(), "image/svg+xml")
        if u.path == "/home/qrcode.js":
            return self._send(200, (PROJ / "ui" / "qrcode.js").read_bytes(), "text/javascript; charset=utf-8")
        if u.path == "/home/daytl.js":                     # the zoomable day timeline
            return self._send(200, (PROJ / "ui" / "daytl.js").read_bytes(), "text/javascript; charset=utf-8")
        if u.path == "/home/i18n.js":                      # the screen in English (Hebrew stays the default)
            return self._send(200, (PROJ / "ui" / "i18n.js").read_bytes(), "text/javascript; charset=utf-8")
        if u.path == "/home/app.apk":                      # install on the phone over the home Wi-Fi
            apk = apk_path()
            if not apk:
                return self._send(404, {"error": "app.apk not found: run install\\Install.bat again"})
            self._dl_name = "shema.apk"
            return self._send(200, apk.read_bytes(), "application/vnd.android.package-archive")
        if u.path == "/home/api/pair":                     # the QR: only on this PC (it holds the access code)
            if not self._local():
                return self._send(403, {"error": "only from this PC"})
            return self._send(200, pair_info())
        if u.path in ("/home/api/pair_check", "/home/api/support_info"):   # readiness checks / support text: this PC only
            if not self._local():
                return self._send(403, {"error": "only from this PC"})
            return self._send(200, pair_check() if u.path.endswith("pair_check") else support_info())
        m = re.fullmatch(r"/home/audio/utt/(\d+)", u.path)
        if m and self._authed():                           # one utterance's audio (to check by ear before labelling)
            q = urllib.parse.parse_qs(u.query)
            try:
                part = (float(q["s"][0]), float(q["e"][0])) if "s" in q and "e" in q else None
            except ValueError:
                part = None
            return self._utt_audio(int(m.group(1)), part=part)
        m = re.fullmatch(r"/home/audio/(meeting|conv)/([A-Za-z0-9_-]{1,40})\.m4a", u.path)
        if m and m.group(1) == "conv" and not m.group(2).isdigit():
            m = None
        if m and self._authed():                           # a whole meeting / conversation: speech only, chapters = the real clock time
            try:                                           # ?from=&to=&ds=&de= -> only that part (seg_bounds)
                f, info = (meeting_audio if m.group(1) == "meeting" else conv_audio)(
                    m.group(2), seg_bounds(urllib.parse.parse_qs(u.query)))
            except SegError as exc:
                return self._send(400, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                log(f"{m.group(1)} audio failed {exc!r}")
                return self._send(500, {"error": "יצירת הקובץ נכשלה"})
            if not f:
                return self._send(404, {"error": info})
            self._dl_name = info["name"]
            self._extra = {"X-Speech-Seconds": info["seconds"], "X-Missing-Chunks": info["missing_chunks"]}
            return self._send(200, f.read_bytes(), "audio/mp4")
        m = re.fullmatch(r"/home/audio/sound/(\d+)", u.path)
        if m and self._authed():                           # one sound event's audio
            return self._utt_audio(int(m.group(1)), table="sounds")
        qs = urllib.parse.parse_qs(u.query)
        authed = self._authed()
        if u.path.startswith("/home/api/") and u.path != "/home/api/status" and not authed:
            return self._send(403, {"error": "access code needed: open /home?token=CODE once on this device"})
        # the phone's heartbeat: only with the access code. Before 1.0.22 any request named a phone, so the app's own
        # code-less reachability check ("device=ping") or a phone with an old code showed on this PC as "connected"
        # while that phone could not send anything.
        if u.path == "/home/api/status" and "device" in qs and authed and qs["device"][0] != "ping":
            phone_seen(qs["device"][0], self.client_address[0], state=qs.get("state", [None])[0],
                       sent=qs.get("sent", [None])[0], queued=qs.get("queued", [None])[0],
                       role=qs.get("role", [None])[0], bat=qs.get("bat", [None])[0], silenced=qs.get("sil", [None])[0],
                       place=qs.get("place", [None])[0], qmb=qs.get("qmb", [None])[0], oldest=qs.get("oldest", [None])[0],
                       vpn=qs.get("vpn", [None])[0], charging=qs.get("chg", [None])[0],
                       speech_s=qs.get("speech", [None])[0],
                       via="tailscale" if self.client_address[0].startswith("100.") else "lan")
            if authed and (qs.get("queued", ["0"])[0] or "0") not in ("0", ""):
                discovery.touch()                          # the phone still has recordings to send: don't sleep
            if authed and "pro" in qs:                     # app 1.0.26+: this phone's own Pro (Google Play / gift)
                plan_info()
                import plan
                plan.phone_pro(clean_device(qs["device"][0]), qs["pro"][0])
            if qs.get("tl", [""])[0]:
                try:
                    store_timeline(qs["device"][0], qs["tl"][0], int(qs.get("skew", ["0"])[0] or 0))
                except Exception as exc:  # noqa: BLE001
                    log(f"timeline store failed {exc!r}")
        try:
            out = api(u.path, qs)
            if u.path == "/home/api/pc_rec" and isinstance(out, dict):
                out["local"] = self._local()                # start / stop only at this PC; elsewhere the screen only shows it
            if u.path == "/home/api/status" and authed and isinstance(out, dict):
                # 1.0.23: this PC's Tailscale address for a paired phone, so a phone paired before Tailscale was
                # installed can learn it (apps from 1.0.31 save it when they have none); cached: it runs `tailscale ip`
                ts = slow_cached("tailscale_ip", tailscale_ip, 600)
                out = dict(out, remote=f"http://{ts}:{PORT}" if ts else None)
            if u.path == "/home/api/status" and not authed and isinstance(out, dict):
                out = dict(out, digest=None, owner_enrolled=None, owner_samples=None, phones=[], meetings_done=None, pc_rec=None,
                           reminders=None, plan=None)  # no codes -> only the clock and counts
        except Exception as exc:  # noqa: BLE001
            return self._send(500, {"error": repr(exc)})
        return self._send(200, out) if out is not None else self._send(404, {"error": "not found"})

    def _utt_audio(self, uid, table="utterances", part=None):
        with db() as c:
            r = c.execute(f"SELECT u.t0, u.t1, k.start, k.file FROM {table} u JOIN chunks k ON k.id=u.chunk_id "
                          "WHERE u.id=?", (uid,)).fetchone()
        if not r or not r["file"] or not os.path.exists(r["file"]):
            return self._send(404, {"error": "audio gone"})
        import voice_embed as VE
        off = (datetime.fromisoformat(r["t0"]) - datetime.fromisoformat(r["start"])).total_seconds()
        dur = (datetime.fromisoformat(r["t1"]) - datetime.fromisoformat(r["t0"])).total_seconds()
        if part:                                           # one part of the line (split between speakers)
            s0, s1 = max(0.0, min(part)), min(dur, max(part))
            off, dur = off + s0, max(0.1, s1 - s0)
        wav = subprocess.run([VE.FF, "-v", "error", "-ss", f"{max(0, off - 0.2):.2f}", "-t", f"{dur + 0.4:.2f}",
                              "-i", r["file"], "-ac", "1", "-ar", "16000", "-f", "wav", "-"], capture_output=True).stdout
        return self._send(200, _fix_wav(wav), "audio/wav")


EXPORTS = HOME / "exports"
EXPORT_KEEP_S = 2 * 3600      # a built meeting file is a copy of recordings: gone after 2 h (audio deletion still wins)
MEET_PAD_S = 0.25             # around every line
MEET_JOIN_S = 1.0             # lines closer than this play with the pause between them
MEET_CHAPTER_GAP_S = 1.5      # a new chapter after a longer pause, or when another person speaks
SR_OUT = 16000


def _ffmeta(v):
    return re.sub(r"([=;#\\\n])", r"\\\1", str(v))


def _meeting_rows(c, mid):
    return c.execute("SELECT u.id, u.t0, u.t1, u.name, k.id AS chunk, k.start, k.seconds, k.file FROM utterances u "
                     "JOIN chunks k ON k.id=u.chunk_id WHERE k.ctx=? AND u.t0 IS NOT NULL ORDER BY u.t0, u.id",
                     (MEET_PREFIX + mid,)).fetchall()


def _conv_rows(c, cid):
    return c.execute("SELECT u.id, u.t0, u.t1, u.name, k.id AS chunk, k.start, k.seconds, k.file FROM utterances u "
                     "JOIN chunks k ON k.id=u.chunk_id WHERE u.conv_id=? AND u.t0 IS NOT NULL AND u.media IS NULL "
                     "ORDER BY u.t0, u.id", (cid,)).fetchall()


def meeting_audio_plan(c, mid, bounds=None):
    """What goes into a meeting's speech-only file: [{"file", "off", "dur", "t"}] pieces in order (t = the real clock
    time of the piece's first sample) and chapters [{"t", "at", "who"}] (at = seconds into the file). Only the stretches
    with a line in them; the chapters carry the meeting's real time, so 03:10 in the file still reads as 14:12:30.
    bounds (seg_bounds): only the part of the meeting between those two lines (raises SegError when they are not in it)."""
    rows = _meeting_rows(c, mid)
    return _speech_plan(rows, seg_window(rows, bounds) if bounds else None)


def conv_audio_plan(c, cid, bounds=None):
    """The same for one conversation: its own lines (TV / radio lines left out), wherever their recordings are."""
    rows = _conv_rows(c, cid)
    return _speech_plan(rows, seg_window(rows, bounds) if bounds else None)


# ------------------------------------------------------------------ a part of a recording ("✂ בחר קטע" on the phone)
# 2026-11-21: the user picks a first and a last line of a conversation / meeting (and moves either edge by ±5 s) and gets
# the audio of that part only and a summary of that part only. ?from=<utt id>&to=<utt id>&ds=<s>&de=<s>; ds / de move
# the start / end in seconds (negative = earlier). No parameters = the whole recording, exactly as before.
SEG_SHIFT_MAX = 120.0


class SegError(ValueError):
    """bad segment bounds: the message is shown to the user as is"""


def seg_bounds(qs):
    """query dict -> (from_id, to_id, ds, de), or None when no segment was asked for. SegError on bad values."""
    if not (qs.get("from") or qs.get("to")):
        return None
    try:
        a = int((qs.get("from") or qs.get("to"))[0])
        b = int((qs.get("to") or qs.get("from"))[0])
        ds = float((qs.get("ds") or ["0"])[0] or 0)
        de = float((qs.get("de") or ["0"])[0] or 0)
    except (TypeError, ValueError):
        raise SegError("גבולות הקטע לא תקינים") from None
    if not (abs(ds) <= SEG_SHIFT_MAX and abs(de) <= SEG_SHIFT_MAX):     # also NaN / inf
        raise SegError("אפשר להזיז גבול עד שתי דקות")
    return a, b, ds, de


def seg_window(rows, bounds):
    """rows (with id, t0, t1) + bounds -> (T0, T1): the real clock time of the part. The two lines may come in either
    order; ds always moves the earlier edge and de the later one."""
    a, b, ds, de = bounds
    by = {r["id"]: r for r in rows}
    if a not in by or b not in by:
        raise SegError("המשפט שנבחר לא שייך להקלטה הזו")
    ra, rb = by[a], by[b]
    if (ra["t0"], a) > (rb["t0"], b):
        ra, rb = rb, ra
    t0 = datetime.fromisoformat(ra["t0"]) + timedelta(seconds=ds)
    t1 = max(datetime.fromisoformat(rb["t1"] or rb["t0"]), datetime.fromisoformat(ra["t1"] or ra["t0"])) + timedelta(seconds=de)
    if (t1 - t0).total_seconds() < 0.3:
        raise SegError("הקטע ריק: הסוף לפני ההתחלה")
    return t0, t1


def _seg_name(kind, ident, win):
    return f"{kind}-{ident}-{win[0]:%H-%M}-{win[1]:%H-%M}.m4a"


def segment_summary(c, kind, ident, bounds):
    """A summary of only the lines inside the part, with the same model and prompt as the whole conversation / meeting
    summary. Nothing is saved: the conversation's own summary stays as it is."""
    if kind == "meeting":
        mid = meet_id(ident)
        cv = c.execute("SELECT id FROM conversations WHERE ctx=? ORDER BY id LIMIT 1", (MEET_PREFIX + (mid or ""),)).fetchone()
        if not cv:
            return {"ok": False, "error": "הפגישה לא נמצאה"}
        cid = cv["id"]
    else:
        cid = int(ident)
        if not c.execute("SELECT 1 FROM conversations WHERE id=?", (cid,)).fetchone():
            return {"ok": False, "error": "השיחה לא נמצאה"}
    rows = [dict(x) for x in c.execute("SELECT * FROM utterances WHERE conv_id=? AND media IS NULL AND t0 IS NOT NULL "
                                       "ORDER BY t0, id", (cid,))]
    try:
        win = seg_window(rows, bounds)
    except SegError as exc:
        return {"ok": False, "error": str(exc)}
    dt = datetime.fromisoformat
    U = [u for u in rows if dt(u["t1"] or u["t0"]) > win[0] and dt(u["t0"]) < win[1]]
    head = {"ok": True, "t0": iso(win[0]), "t1": iso(win[1]), "lines": len(U), "people": sorted({u["name"] for u in U if u["name"]})}
    if not U:
        return dict(head, summary=None, error="אין דיבור בקטע הזה")
    import home_analyze
    z = datetime.fromisoformat(U[0]["t0"])
    for u in U:
        u["t0s"] = (datetime.fromisoformat(u["t0"]) - z).total_seconds()
        u["t1s"] = u["t0s"] + (u["seconds"] or 0)
    dyn = home_analyze.dynamics([{"t0": u["t0s"], "t1": u["t1s"], "speaker": u["speaker"], "name": u["name"]} for u in U])
    s = summarise_meeting(U, dyn) if kind == "meeting" else summarise(U, [], dyn)
    out = dict(head, topic=s.get("topic"), summary=s.get("summary"), mood=s.get("mood"), model=s.get("model"),
               per_person=s.get("per_person") or {}, moments=s.get("moments") or [])
    if kind == "meeting":
        out.update(decisions=s.get("decisions") or [], next_steps=s.get("next_steps") or [],
                   tasks=[{"who": t.get("owner") or t.get("who"), "what": t.get("what"), "due": t.get("due")}
                          for t in s.get("tasks") or []])
    if not out["summary"]:
        out["error"] = "הקטע קצר מדי לסיכום"
    return out


def conv_has_audio(c, cid):
    """the "download recording" button: only when some of the conversation's recordings are still kept (audio policy)"""
    return bool(c.execute("SELECT 1 FROM utterances u JOIN chunks k ON k.id=u.chunk_id WHERE u.conv_id=? "
                          "AND k.file IS NOT NULL AND u.media IS NULL LIMIT 1", (cid,)).fetchone())


def _speech_plan(rows, win=None):
    """win = (T0, T1) real clock: only what is inside it (a line across an edge is cut at the edge)."""
    pieces, chapters, missing = [], [], set()
    for r in rows:
        t0, t1 = datetime.fromisoformat(r["t0"]), datetime.fromisoformat(r["t1"] or r["t0"])
        if win and (t1 <= win[0] or t0 >= win[1]):
            continue
        if not r["file"] or not os.path.exists(r["file"]):
            missing.add(r["chunk"])
            continue
        st = datetime.fromisoformat(r["start"])
        a = max(0.0, (t0 - st).total_seconds() - MEET_PAD_S)
        b = (t1 - st).total_seconds() + MEET_PAD_S
        if win:
            a = max(a, (win[0] - st).total_seconds())
            b = min(b, (win[1] - st).total_seconds())
        if r["seconds"]:
            b = min(b, float(r["seconds"]))
        if b <= a:
            continue
        p = pieces[-1] if pieces else None
        if p and p["chunk"] == r["chunk"] and a <= p["off"] + p["dur"] + MEET_JOIN_S:
            gap = a - (p["off"] + p["dur"])
            p["dur"] = max(p["dur"], b - p["off"])
        else:
            gap = None if not p else (st + timedelta(seconds=a) - (p["t"] + timedelta(seconds=p["dur"]))).total_seconds()
            pieces.append({"chunk": r["chunk"], "file": r["file"], "off": a, "dur": b - a, "t": st + timedelta(seconds=a),
                           "at": (pieces[-1]["at"] + pieces[-1]["dur"]) if pieces else 0.0})
            p = pieces[-1]
        who = r["name"] or "לא מזוהה"
        if not chapters or chapters[-1]["who"] != who or (gap is not None and gap >= MEET_CHAPTER_GAP_S):
            at = p["at"] + max(0.0, a - p["off"])
            chapters.append({"t": iso(st + timedelta(seconds=a + MEET_PAD_S)), "at": round(at, 3), "who": who})
    return pieces, chapters, len(missing)


def _export_dir():
    EXPORTS.mkdir(parents=True, exist_ok=True)
    for f in EXPORTS.glob("*.m4a"):                       # old copies go first
        if time.time() - f.stat().st_mtime > EXPORT_KEEP_S:
            f.unlink(missing_ok=True)
    return EXPORTS


def meeting_audio(mid, bounds=None):
    """Build (or reuse) one m4a of a meeting: speech only, chapters named by the real clock time and who spoke.
    bounds (seg_bounds): only that part, file meeting-<id>-HH-MM-HH-MM.m4a (SegError when the bounds are bad).
    -> (path, info) or (None, reason)."""
    mid = meet_id(mid)
    _export_dir()
    with db() as c:
        m = c.execute("SELECT id, title, started, ended FROM meetings WHERE id=?", (mid,)).fetchone()
        if not m:
            return None, "הפגישה לא נמצאה"
        rows = _meeting_rows(c, mid)
    win = seg_window(rows, bounds) if bounds else None
    pieces, chapters, missing = _speech_plan(rows, win)
    if not pieces:
        return None, ("ההקלטה של הפגישה לא נשמרה (לפי הגדרת שמירת ההקלטות)" if missing
                      else "אין דיבור מוקלט בקטע הזה" if win else "אין בפגישה הזו דיבור מוקלט")
    return _speech_m4a(pieces, chapters, missing, f"meeting-{mid}" + ("-seg" if win else ""), "meeting",
                       iso(win[0]) if win else m["started"], m["title"] or "פגישה", "הפגישה",
                       name=_seg_name("meeting", mid, win) if win else None)


def conv_audio(cid, bounds=None):
    """The same for a regular conversation -> (path, info) or (None, reason). File name conversation-YYYY-MM-DD-HHMM.m4a,
    or for a part (bounds) conversation-<id>-HH-MM-HH-MM.m4a by the real clock."""
    cid = int(cid)
    _export_dir()
    with db() as c:
        cv = c.execute("SELECT id, topic, start FROM conversations WHERE id=?", (cid,)).fetchone()
        if not cv:
            return None, "השיחה לא נמצאה"
        rows = _conv_rows(c, cid)
    win = seg_window(rows, bounds) if bounds else None
    pieces, chapters, missing = _speech_plan(rows, win)
    if not pieces:
        return None, ("ההקלטה של השיחה לא נשמרה (לפי הגדרת שמירת ההקלטות)" if missing
                      else "אין דיבור מוקלט בקטע הזה" if win else "אין בשיחה הזו דיבור מוקלט")
    return _speech_m4a(pieces, chapters, missing, f"conversation-{cid}" + ("-seg" if win else ""), "conversation",
                       iso(win[0]) if win else cv["start"], cv["topic"] or "שיחה", "השיחה",
                       name=_seg_name("conversation", cid, win) if win else None)


def _speech_m4a(pieces, chapters, missing, stem, kind, started, title, noun, name=None):
    """pieces + chapters (from _speech_plan) -> one AAC m4a in EXPORTS, reused while the same plan holds."""
    import numpy as np
    import voice_embed as VE
    key = hashlib.sha1(json.dumps([[p["file"], p["off"], p["dur"]] for p in pieces] + [c_["who"] for c_ in chapters],
                                  ensure_ascii=False).encode()).hexdigest()[:12]
    out = EXPORTS / f"{stem}-{key}.m4a"
    started = started or ""
    info = {"seconds": round(sum(p["dur"] for p in pieces), 1), "chapters": len(chapters), "missing_chunks": missing,
            "name": name or (f"{kind}-" + started[:16].replace("T", "-").replace(":", "") + ".m4a")}
    if out.exists():
        return out, info
    decoded, parts = {}, []
    for p in pieces:
        if p["file"] not in decoded:
            raw = subprocess.run([VE.FF, "-v", "error", "-i", p["file"], "-vn", "-ac", "1", "-ar", str(SR_OUT), "-f", "s16le", "-"],
                                 capture_output=True, creationflags=0x08000000).stdout
            decoded = {p["file"]: np.frombuffer(raw, np.int16)}                    # one file at a time in memory
        a = decoded[p["file"]]
        s0 = int(p["off"] * SR_OUT)
        parts.append(a[s0:s0 + int(round(p["dur"] * SR_OUT))])
    pcm = np.concatenate(parts) if parts else np.zeros(0, np.int16)
    total = len(pcm) / SR_OUT
    meta = [";FFMETADATA1", f"title={_ffmeta(title)}", f"date={started[:10]}",
            f"creation_time={_ffmeta(started)}",
            "comment=" + _ffmeta(f"רק דיבור. התחלה {started[11:19]}; שמות הפרקים הם שעון {noun} האמיתי.")]
    for i, ch in enumerate(chapters):
        end = chapters[i + 1]["at"] if i + 1 < len(chapters) else total
        meta += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(ch['at'] * 1000)}", f"END={int(max(end, ch['at'] + 0.001) * 1000)}",
                 "title=" + _ffmeta(f"{ch['t'][11:19]} · {ch['who']}")]
    tmp = out.with_suffix(".tmp")
    tmp.mkdir(exist_ok=True)
    try:
        (tmp / "speech.raw").write_bytes(pcm.astype(np.int16).tobytes())
        (tmp / "meta.txt").write_text("\n".join(meta) + "\n", encoding="utf-8")
        r = subprocess.run([VE.FF, "-v", "error", "-y", "-f", "s16le", "-ar", str(SR_OUT), "-ac", "1", "-i", str(tmp / "speech.raw"),
                            "-i", str(tmp / "meta.txt"), "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1",
                            "-c:a", "aac", "-b:a", "48k", "-movflags", "+faststart", str(tmp / "out.m4a")],
                           capture_output=True, creationflags=0x08000000)
        if r.returncode or not (tmp / "out.m4a").exists():
            log(f"{stem} audio: ffmpeg failed {r.stderr[-300:]!r}")
            return None, "יצירת הקובץ נכשלה"
        (tmp / "out.m4a").replace(out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out, info


def _fix_wav(b):
    """ffmpeg writing to a pipe leaves the RIFF / data sizes at 0xFFFFFFFF: browsers cope, Android's MediaPlayer
    refuses the file ("error 1, -2147483648"). Write the real sizes."""
    import struct
    i = b.find(b"data")
    if len(b) < 44 or i < 0:
        return b
    b = bytearray(b)
    struct.pack_into("<I", b, 4, len(b) - 8)
    struct.pack_into("<I", b, i + 4, len(b) - (i + 8))
    return bytes(b)


WORKER = None


def main():
    global WORKER
    ap = argparse.ArgumentParser()
    ap.add_argument("--ingest", help="queue a local audio file (testing without the phone)")
    ap.add_argument("--start", help="ISO start time of --ingest")
    ap.add_argument("--once", action="store_true", help="process the queue, close conversations, exit")
    ap.add_argument("--archive-now", action="store_true", help="one-time conversion of the existing m4a/other audio to Opus 12k: "
                    "prints a dry-run report (space freed) and does nothing else, unless --apply is added")
    ap.add_argument("--apply", action="store_true", help="with --archive-now: really convert")
    ap.add_argument("--resplit", type=int, help="cut one merged conversation into real ones at gaps in its own utterance times")
    args = ap.parse_args()
    config()
    plan_init()
    migrate()
    requeue_failed(force=True)
    if args.resplit:
        print("new conversations:", resplit_conversation(args.resplit))
        return
    if args.archive_now:
        rep = archive_dry_run()
        print(json.dumps(rep, ensure_ascii=False, indent=1))
        if args.apply:
            if not rep["opus_in_ffmpeg"]:
                print("ffmpeg has no libopus: nothing done")
                return
            while True:
                r = archive_pass(limit=200)
                print(r, flush=True)
                if not r["converted"]:
                    break
        else:
            print("dry run only. Add --apply to convert (the original is deleted after each new file is checked).")
        return
    try:
        reindex_all()
    except Exception as exc:  # noqa: BLE001
        log(f"reindex failed {exc!r}")
    if args.ingest:
        p = Path(args.ingest)
        cid = store_chunk(p.read_bytes(), "pc-test", args.start or iso(datetime.now()), p.suffix.lstrip(".") or "wav")
        print("queued chunk", cid)
        if not args.once:
            return
    if args.once:
        w = Worker()
        while w.step():
            pass
        with db() as c:
            for r in c.execute("SELECT id FROM conversations WHERE status IN ('open','ended')").fetchall():
                if gate_conversation(r["id"]):
                    finish_conversation(r["id"])
        return
    try:
        pcrec().recover()                             # a PC recording cut by a crash / power cut -> normal chunks
    except Exception as exc:  # noqa: BLE001
        log(f"pc_rec recover failed {exc!r}")
    try:
        pc_meetings_orphaned()                        # ... and a PC meeting it belonged to has ended: summarise it
    except Exception as exc:  # noqa: BLE001
        log(f"pc meetings at start failed {exc!r}")
    WORKER = Worker()
    WORKER.start()
    discovery.start(PORT, lambda: config()["token"], log)   # phones find this PC on the home network (udp, same port)
    log(f"Shema server on :{PORT}  (data in {HOME})")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
