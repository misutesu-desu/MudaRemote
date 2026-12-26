"""One JSON file per preset, in a folder of their own.

    presets/Main.json            the settings of the preset "Main"
    presets/secrets/Main.json    its tokens, encrypted for this Windows user

Older versions kept everything in ``presets.json`` and ``.mudae-secrets.json``. What those files hold
is copied into the folders once; the old files themselves are never changed or removed."""

import json
import os
import re
from urllib.parse import unquote

from . import config
from .config import atomic_write_json, load_json, read_json_file

FOLDER = "presets"
SECRETS_FOLDER = "secrets"
KNOWN_FILE = ".known.json"  # every name seen here so far, in the order of the list

_UNSAFE = re.compile(r'[\x00-\x1f<>:"/\\|?*%]')
_RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.IGNORECASE)


def _escape(character):
    return "".join("%{:02X}".format(byte) for byte in character.encode("utf-8"))


def file_stem(name):
    """The file name of a preset: its own name, with what Windows refuses written as %XX."""
    if not name:
        raise ValueError("A preset needs a name.")
    stem = _UNSAFE.sub(lambda match: _escape(match.group()), name)
    if stem[-1:] in (".", " "):
        stem = stem[:-1] + _escape(stem[-1])
    if stem[:1] in (".", " ") or _RESERVED.fullmatch(stem):
        stem = _escape(stem[0]) + stem[1:]
    return stem


class JsonFolder:
    """A folder with one JSON object per name, filled once from an older file that held them all."""

    def __init__(self, folder, legacy_path, from_legacy=None):
        self.folder = folder
        self.legacy_path = legacy_path
        self._from_legacy = from_legacy or (lambda value: value)

    def files(self):
        """``{name: path}`` of every file, in alphabetical order."""
        try:
            entries = os.listdir(self.folder)
        except FileNotFoundError:
            return {}
        found = {}
        for entry in sorted(entries, key=lambda item: (item.casefold(), item)):
            stem, extension = os.path.splitext(entry)
            if extension.lower() == ".json" and not entry.startswith("."):
                found.setdefault(unquote(stem), os.path.join(self.folder, entry))
        return found

    def _known(self):
        """Names already here once. A deleted one stays, so the old file does not bring it back."""
        try:
            names = load_json(os.path.join(self.folder, KNOWN_FILE), [])
        except ValueError:
            return []  # damaged: the presets matter more than their order
        return names if isinstance(names, list) else []

    def _remember(self, names):
        if names != self._known():
            atomic_write_json(os.path.join(self.folder, KNOWN_FILE), names)

    def _new_path(self, name, files):
        stem = file_stem(name)
        taken = {os.path.basename(path).casefold() for path in files.values()}
        # "priv" beside "Priv" is one file name for Windows, so its first letters are written as %XX.
        for count in range(1, len(name) + 1):
            if (stem + ".json").casefold() not in taken:
                break
            stem = "".join(map(_escape, name[:count])) + (file_stem(name[count:]) if name[count:] else "")
        return os.path.join(self.folder, stem + ".json")

    def _not_imported(self, files):
        """What the old file holds and this folder has never taken over."""
        try:
            old = load_json(self.legacy_path, {})
            if not isinstance(old, dict):
                raise ValueError("{} is not a JSON object.".format(os.path.basename(self.legacy_path)))
        except ValueError:
            if files:
                return {}, []  # a damaged old file does not stand in the way of the new ones
            raise
        known = self._known()
        new = [name for name in old if name and name not in known]
        values = {name: self._from_legacy(old[name]) for name in new if name not in files}
        return {name: value for name, value in values.items() if isinstance(value, dict)}, known + new

    def import_legacy(self):
        """Copy the names of the old file that are new here. A file that exists always wins."""
        files = self.files()
        values, known = self._not_imported(files)
        for name, value in values.items():
            path = self._new_path(name, files)
            atomic_write_json(path, value)
            files[name] = path
        if known:
            self._remember(known)

    def read(self, name):
        """The object saved under a name, or ``None``. Never writes."""
        files = self.files()
        if name in files:
            return read_json_file(files[name])
        return self._not_imported(files)[0].get(name)

    def write(self, name, value):
        files = self.files()
        atomic_write_json(files.get(name) or self._new_path(name, files), value)

    def remove(self, name):
        path = self.files().get(name)
        if path is None:
            return
        for attempt in range(config._REPLACE_ATTEMPTS):
            try:
                os.remove(path)
                return
            except FileNotFoundError:
                return
            except PermissionError:  # another program is reading it right now
                if attempt == config._REPLACE_ATTEMPTS - 1:
                    raise
                config._pause(config._REPLACE_RETRY_SECONDS)


class PresetFiles(JsonFolder):
    """Every preset of an installation. ``save`` writes only the presets that changed."""

    def __init__(self, base_path):
        super().__init__(os.path.join(base_path, FOLDER), os.path.join(base_path, "presets.json"))
        self.problems = []  # one line per file that could not be read
        self._saved = {}

    def load(self):
        self.problems = []
        presets = {}
        try:
            self.import_legacy()
        except OSError:
            # A folder that cannot be written to still runs its old presets.
            presets.update(self._not_imported(self.files())[0])
        for name, path in self.files().items():
            try:
                value = read_json_file(path)
                if not isinstance(value, dict):
                    raise ValueError("it is not a JSON object")
                presets[name] = value
            except (OSError, ValueError) as error:
                self.problems.append("{}: {}".format(os.path.basename(path), error))
        # The order they were made in, as before; files added by hand come last.
        place = {name: index for index, name in enumerate(self._known())}
        presets = {name: presets[name] for name in sorted(presets, key=lambda name: place.get(name, len(place)))}
        self._saved = {name: self._text(value) for name, value in presets.items()}
        return presets

    @staticmethod
    def _text(value):
        return json.dumps(value, ensure_ascii=False)

    def save(self, presets):
        """Bring the folder to ``presets``; when a write fails, what was already written goes back."""
        self.import_legacy()
        texts = {name: self._text(value) for name, value in presets.items()}
        changed = [name for name in texts if self._saved.get(name) != texts[name]]
        removed = [name for name in self._saved if name not in texts]
        files = self.files()
        for name in changed:
            if name not in self._saved and name in files:
                raise FileExistsError("{} already exists and was not loaded. Restart MudaRemote to see it.".format(
                    os.path.basename(files[name])))
        done = []
        try:
            for name in changed:
                self.write(name, presets[name])
                done.append(name)
            for name in removed:
                self.remove(name)
                done.append(name)
            known = self._known()
            if [name for name in known if name in texts] != list(texts):
                self._remember([name for name in known if name not in texts] + list(texts))
        except OSError:
            for name in done:
                try:
                    if name in self._saved:
                        self.write(name, json.loads(self._saved[name]))
                    else:
                        self.remove(name)
                except OSError:
                    pass
            raise
        self._saved = texts


def secret_files(base_path):
    """The encrypted tokens of every preset, beside the presets themselves."""
    return JsonFolder(
        os.path.join(base_path, FOLDER, SECRETS_FOLDER),
        os.path.join(base_path, ".mudae-secrets.json"),
        from_legacy=lambda value: {"token": value} if value else None,
    )
