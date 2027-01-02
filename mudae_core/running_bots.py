"""Which presets are running, whoever started them: the app, Windows startup, a .bat or a terminal.

Every bot process keeps one file in ``running/`` and holds a lock on it. The system drops the lock
when the process ends, even after a crash, so a file that can be locked belongs to no living bot."""

import json
import os
import signal
import subprocess
import threading
import time
from collections import namedtuple

FOLDER = "running"
_LOCK_AT = 1 << 30  # far behind the text, so that others can still read the file on Windows
_STALE_SECONDS = 10  # a younger file may belong to a bot that is about to lock it

RunningBot = namedtuple("RunningBot", "pid presets")

if os.name == "nt":
    import msvcrt

    def _lock(handle):
        handle.seek(_LOCK_AT)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(handle):
        handle.seek(_LOCK_AT)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(handle):
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle):
        fcntl.flock(handle, fcntl.LOCK_UN)


class Presence:
    """The file of this process. It stays open, and locked, until the process ends."""

    def __init__(self, base_path):
        self.path = os.path.join(base_path, FOLDER, "{}.json".format(os.getpid()))
        self.presets = []
        self._handle = None
        self._guard = threading.Lock()

    def add(self, preset_name):
        """Show a preset as running. A folder that cannot be written to never stops a bot."""
        with self._guard:
            if preset_name in self.presets:
                return
            self.presets.append(preset_name)
            try:
                if self._handle is None:
                    self._handle = self._open()
                self._handle.seek(0)
                self._handle.truncate()
                self._handle.write(json.dumps({"pid": os.getpid(), "presets": self.presets}).encode("utf-8"))
                self._handle.flush()
            except OSError:
                pass

    def _open(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        for attempt in range(20):
            handle = open(self.path, "wb")
            try:
                _lock(handle)
                return handle
            except OSError:  # the app is looking at the file right now
                handle.close()
                if attempt == 19:
                    raise
                time.sleep(0.05)

    def close(self):
        with self._guard:
            if self._handle is not None:
                self._handle.close()
                self._handle = None
                self.presets = []
                try:
                    os.remove(self.path)
                except OSError:
                    pass


def _is_locked(path):
    with open(path, "rb+") as handle:
        try:
            _lock(handle)
        except OSError:
            return True
        _unlock(handle)
        return False


def running_bots(base_path):
    """Every living bot process of this installation."""
    folder = os.path.join(base_path, FOLDER)
    try:
        entries = sorted(os.listdir(folder))
    except OSError:
        return []
    bots = []
    for entry in entries:
        path = os.path.join(folder, entry)
        if not entry.endswith(".json"):
            continue
        try:
            if _is_locked(path):
                with open(path, encoding="utf-8") as handle:
                    data = json.load(handle)
                bots.append(RunningBot(int(data["pid"]), [str(name) for name in data["presets"]]))
            elif time.time() - os.path.getmtime(path) > _STALE_SECONDS:
                os.remove(path)
        except (OSError, ValueError, KeyError, TypeError):
            continue  # it ended, or it is being written; the next look tells
    return bots


def stop(bot):
    """End a bot process that ``running_bots`` just reported."""
    try:
        os.kill(bot.pid, signal.SIGTERM)
    except OSError as error:
        # Windows says "invalid parameter" (87) for a process that is already gone.
        if not isinstance(error, ProcessLookupError) and getattr(error, "winerror", None) != 87:
            raise


def end_process_tree(process):
    """End a process with everything it started. On Windows its children would outlive it."""
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], timeout=10,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass
    if process.poll() is None:
        process.terminate()
