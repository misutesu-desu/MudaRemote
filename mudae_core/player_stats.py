"""Local, per-preset counters. A slow disk must never delay a Discord callback."""
import base64
import os
import queue
import re
import sqlite3
import threading
import time
from contextlib import closing
from urllib.parse import urlsplit


LOG_NAME = re.compile(r"(.+)-\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d_log\.txt")


def connect(path):
    db = sqlite3.connect(path, timeout=2)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS rolls(profile TEXT, account TEXT, pid INTEGER, remaining INTEGER,
            seen REAL, PRIMARY KEY(profile,account));
        CREATE TABLE IF NOT EXISTS events(profile TEXT, account TEXT, kind TEXT, event TEXT,
            amount INTEGER, seen REAL, PRIMARY KEY(profile,account,kind,event));
        CREATE TABLE IF NOT EXISTS pictures(profile TEXT, character TEXT, src TEXT, custom INTEGER,
            PRIMARY KEY(profile, character));
        CREATE TABLE IF NOT EXISTS folders(name TEXT PRIMARY KEY, closed INTEGER);
        CREATE TABLE IF NOT EXISTS placed(profile TEXT PRIMARY KEY, folder TEXT);
        CREATE TABLE IF NOT EXISTS archived(profile TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS edited(profile TEXT PRIMARY KEY, seen REAL);
        CREATE TABLE IF NOT EXISTS names(id TEXT PRIMARY KEY, name TEXT);
        CREATE TABLE IF NOT EXISTS view(name TEXT PRIMARY KEY, value TEXT);
        CREATE INDEX IF NOT EXISTS timeline ON events(profile,seen);
    """)
    return db


def log_stem(profile):
    """The start of a preset's log file names, as BotLogger in mudae_bot.py writes them."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(profile or "")).strip().rstrip(". ")[:80]


def account_id(token):
    """The Discord user ID a token starts with, or "" when it does not start with one."""
    part = str(token or "").split(".", 1)[0]
    try:
        text = base64.b64decode(part + "=" * (-len(part) % 4), validate=True).decode("ascii")
    except ValueError:
        return ""
    return text if re.fullmatch(r"\d{15,20}", text, re.ASCII) else ""


def last_used(directory):
    """``{log stem: time}`` of the last line each bot wrote, whoever started it."""
    used = {}
    try:
        with os.scandir(os.path.join(directory, "logs")) as entries:
            for entry in entries:
                match = LOG_NAME.fullmatch(entry.name)
                if match:
                    used[match.group(1)] = max(used.get(match.group(1), 0), entry.stat().st_mtime)
    except OSError:
        pass
    return used


def picture(db, profile, name, src, custom):
    key = name.strip().casefold()
    if custom and not src:
        db.execute("DELETE FROM pictures WHERE profile=? AND character=?", (profile, key))
        return
    if custom:
        if len(src) > 340000 or not src.startswith("data:image/jpeg;base64,") or not base64.b64decode(
                src.split(",", 1)[1], validate=True).startswith(b"\xff\xd8\xff"):
            raise ValueError("Select a smaller image.")
    else:
        parsed = urlsplit(src)
        if parsed.scheme != "https" or parsed.netloc not in (
            "cdn.discordapp.com", "media.discordapp.net", "mudae.net", "www.mudae.net", "img.mudae.net"
        ) or len(src) > 2048:
            return
    db.execute("""INSERT INTO pictures VALUES(?,?,?,?) ON CONFLICT(profile,character)
        DO UPDATE SET src=excluded.src, custom=excluded.custom WHERE excluded.custom OR NOT pictures.custom""",
               (profile, key, src, custom))


def summary(db, profile, pid):
    now = time.time()
    live = dict(db.execute("SELECT account,remaining FROM rolls WHERE profile=? AND pid=? AND seen>?",
                           (profile, pid, now - 12))) if pid else {}
    totals = dict(db.execute("SELECT kind,sum(amount) FROM events WHERE profile=? GROUP BY kind", (profile,)))
    today = dict(db.execute("""SELECT kind,sum(amount) FROM events WHERE profile=?
        AND date(seen,'unixepoch','localtime')=date('now','localtime') GROUP BY kind""", (profile,)))
    return dict(live=live, today=today, totals=totals)


def write(db, profile, account, kind, key, value, seen):
    if kind == "picture":
        picture(db, profile, key, value, False)
    elif kind == "name":
        db.execute("INSERT OR REPLACE INTO names VALUES(?,?)", (str(key), str(value)))
    elif kind == "remaining":
        db.execute("INSERT OR REPLACE INTO rolls VALUES(?,?,?,?,?)", (profile, account, os.getpid(), value, seen))
    else:
        db.execute("INSERT OR IGNORE INTO events VALUES(?,?,?,?,?,?)",
                   (profile, account, kind, str(key), value, seen))


class Recorder:
    def __init__(self, profile, account):
        self.path = os.environ.get("MUDAREMOTE_PLAYER_DB")
        self.profile, self.account = profile, account
        self.pending = queue.Queue(1024)
        if self.path:
            self.worker = threading.Thread(target=self._drain, daemon=True)
            self.worker.start()

    def close(self):
        if self.path:
            try:
                self.pending.put(None, timeout=0.2)
                self.worker.join(timeout=1)
            except queue.Full:
                pass

    def send(self, kind, key, value):
        if self.path:
            try:
                self.pending.put_nowait((kind, key, value, time.time()))
            except queue.Full:
                pass

    def _drain(self):
        try:
            with closing(connect(self.path)) as db:
                while True:
                    item = self.pending.get()
                    if item is None:
                        break
                    try:
                        with db:
                            write(db, self.profile, self.account, *item)
                    except (sqlite3.Error, ValueError, TypeError, OverflowError):
                        continue
        except sqlite3.Error:
            return
