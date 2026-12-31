"""Credential storage with Windows DPAPI and cross-platform keyring support."""

import base64
import ctypes
import json
import os
import re
from ctypes import wintypes

from .config import atomic_write_json, load_json
from .preset_files import secret_files


class SecretStoreError(RuntimeError):
    pass


class SecretStore:
    SERVICE = "MudaRemote"
    TERMUX_STORE_PARTS = (".local", "share", "mudaremote", "secrets.json")

    def __init__(self, base_path):
        self.files = secret_files(base_path)  # Windows: one encrypted file per preset
        termux_home = os.environ.get("HOME") or os.path.expanduser("~")
        self.termux_path = os.path.join(termux_home, *self.TERMUX_STORE_PARTS)

    @staticmethod
    def _is_termux():
        prefix = str(os.environ.get("PREFIX", "") or "")
        return bool(os.environ.get("TERMUX_VERSION") or "com.termux" in prefix)

    @staticmethod
    def _env_name(preset_name):
        clean = re.sub(r"[^A-Za-z0-9]+", "_", preset_name).strip("_").upper()
        return "MUDAREMOTE_TOKEN_{}".format(clean)

    def get_token(self, preset_name, legacy_token=""):
        tokens = self.get_tokens(preset_name, legacy_token)
        return tokens[0] if tokens else ""

    def get_tokens(self, preset_name, legacy_tokens=None):
        """Return every token stored for a preset, preserving legacy stores."""
        env_token = os.environ.get(self._env_name(preset_name))
        if env_token:
            return self._decode_tokens(env_token)
        try:
            stored = self._get_platform_secret(preset_name)
            if stored:
                return self._decode_tokens(stored)
        except SecretStoreError:
            pass
        return self._decode_tokens(legacy_tokens)

    @staticmethod
    def _decode_tokens(value):
        if isinstance(value, (list, tuple)):
            candidates = value
        else:
            text = str(value or "").strip()
            if not text:
                return []
            try:
                decoded = json.loads(text)
                candidates = decoded if isinstance(decoded, list) else [text]
            except (TypeError, ValueError):
                candidates = [text]
        result = []
        for candidate in candidates:
            token = str(candidate or "").strip()
            if token and token not in result:
                result.append(token)
        return result

    def set_token(self, preset_name, token):
        self.set_tokens(preset_name, [token] if token else [])

    def set_tokens(self, preset_name, tokens):
        values = self._decode_tokens(tokens)
        token = values[0] if len(values) == 1 else (json.dumps(values) if values else "")
        if token and os.environ.get(self._env_name(preset_name)) == token:
            return
        if self._is_termux():
            self._set_termux_secret(preset_name, token)
            return
        if os.name == "nt":
            self._set_dpapi_secret(preset_name, token)
            return
        try:
            import keyring
            if token:
                keyring.set_password(self.SERVICE, preset_name, token)
            else:
                try:
                    keyring.delete_password(self.SERVICE, preset_name)
                except keyring.errors.PasswordDeleteError:
                    pass
        except Exception as exc:
            raise SecretStoreError(
                "Secure token storage is unavailable. Install/configure the 'keyring' package or use {}."
                .format(self._env_name(preset_name))
            ) from exc

    def delete_token(self, preset_name):
        self.set_token(preset_name, "")

    def _get_platform_secret(self, preset_name):
        if self._is_termux():
            values = self._load_termux_values()
            return str(values.get(preset_name, "") or "")
        if os.name == "nt":
            encoded = self._read_dpapi_value(preset_name)
            return self._dpapi_unprotect(encoded) if encoded else ""
        try:
            import keyring
            return keyring.get_password(self.SERVICE, preset_name) or ""
        except Exception as exc:
            raise SecretStoreError(str(exc)) from exc

    def _set_termux_secret(self, preset_name, token):
        try:
            values = self._load_termux_values()
            if token:
                values[preset_name] = token
            else:
                values.pop(preset_name, None)

            if not values:
                try:
                    os.remove(self.termux_path)
                except FileNotFoundError:
                    pass
                return

            store_directory = os.path.dirname(self.termux_path)
            os.makedirs(store_directory, mode=0o700, exist_ok=True)
            os.chmod(store_directory, 0o700)
            atomic_write_json(self.termux_path, values)
            os.chmod(self.termux_path, 0o600)
        except Exception as exc:
            raise SecretStoreError(
                "Termux could not save the token in its private app storage."
            ) from exc

    def _load_termux_values(self):
        try:
            values = load_json(self.termux_path, {})
            if not isinstance(values, dict):
                raise ValueError("secret store root is not an object")
            return values
        except Exception as exc:
            raise SecretStoreError(
                "The Termux private token store is unreadable; restore or remove {}."
                .format(self.termux_path)
            ) from exc

    def _set_dpapi_secret(self, preset_name, token):
        self.split_old_file()
        try:
            if token:
                self.files.write(preset_name, {"token": self._dpapi_protect(token)})
            else:
                self.files.remove(preset_name)
        except OSError as exc:
            raise self._not_writable() from exc

    def split_old_file(self):
        """Give every preset of an older .mudae-secrets.json its own file. Only Windows has that file."""
        if os.name != "nt" or self._is_termux():
            return
        try:
            self.files.import_legacy()
        except OSError as exc:
            raise self._not_writable() from exc
        except Exception as exc:
            raise self._not_readable() from exc

    def _read_dpapi_value(self, preset_name):
        try:
            return (self.files.read(preset_name) or {}).get("token") or ""
        except Exception as exc:
            raise self._not_readable() from exc

    def _not_writable(self):
        return SecretStoreError(
            "The token could not be written to {}. MudaRemote needs a folder you can write to.".format(self.files.folder)
        )

    def _not_readable(self):
        return SecretStoreError("The saved token is unreadable; check {}.".format(self.files.folder))

    @staticmethod
    def _blob(data):
        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]
        buffer = ctypes.create_string_buffer(data)
        return DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte))), buffer, DATA_BLOB

    @classmethod
    def _dpapi_protect(cls, value):
        raw = value.encode("utf-8")
        in_blob, in_buffer, blob_type = cls._blob(raw)
        out_blob = blob_type()
        if not ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(in_blob), cls.SERVICE, None, None, None, 0, ctypes.byref(out_blob)
        ):
            raise SecretStoreError("Windows DPAPI could not encrypt the token.")
        try:
            encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            return base64.b64encode(encrypted).decode("ascii")
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)

    @classmethod
    def _dpapi_unprotect(cls, encoded):
        try:
            encrypted = base64.b64decode(encoded)
            in_blob, in_buffer, blob_type = cls._blob(encrypted)
            out_blob = blob_type()
            if not ctypes.windll.crypt32.CryptUnprotectData(
                ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
            ):
                raise SecretStoreError("Windows DPAPI could not decrypt the token.")
            try:
                return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
            finally:
                ctypes.windll.kernel32.LocalFree(out_blob.pbData)
        except SecretStoreError:
            raise
        except Exception as exc:
            raise SecretStoreError("Stored token is unreadable.") from exc
