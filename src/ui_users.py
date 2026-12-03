"""Accounts of the chat UI: the agent panel's "👥 Użytkownicy" tab (src/ui_admin.py) and ``hapilotctl add-user``.

No Chainlit here except ``install_session_check`` and ``disconnect``. Storage:

- the users file (``HAPILOT_UI_USERS_FILE``): lines ``name:scrypt$…`` (src/ui_auth.py); other lines are kept;
- next to it ``<stem>.meta.json``: per account whether an administrator granted it admin rights in the panel,
  when it was created and when its password last changed (unix seconds), and by whom. Never a password.

Administrators are the logins in ``HAPILOT_UI_ADMINS`` (default ``admin``; fixed: the panel shows them locked)
plus those granted in the panel. Login names are lowercase ``[a-z][a-z0-9._-]{1,31}``; passwords have at least
10 characters (a generated one is three groups of four characters, shown once). Nobody can delete their own
account or take away their own rights; an administrator fixed in the configuration cannot be deleted, demoted or
get a new password in the panel (only its owner or ``hapilotctl`` changes it); the last administrator always stays. Every change goes to the audit log (src/admin.py), without the password.

Sessions: a Chainlit login is a signed token valid for days. ``install_session_check`` makes Chainlit refuse a
token whose account no longer exists or whose password changed after the token was issued, and ``disconnect``
closes the account's open chat tabs at once.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from src.ui_auth import hash_password, users_file, verify_password

NAME = re.compile(r"^[a-z][a-z0-9._-]{1,31}$")
MIN_PASSWORD = 10
MAX_PASSWORD = 200
_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"  # no l, o, 0, 1: easy to read aloud and to type
_lock = threading.RLock()
_cache: dict = {}


class UserError(ValueError):
    """A request the panel must refuse; the message is shown to the user (Polish)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def normalize(name) -> str:
    """The login as stored: no surrounding spaces, lowercase (phones capitalise the first letter)."""
    return str(name or "").strip().lower()


def generate_password() -> str:
    return "-".join("".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(3))


def _iso(seconds) -> Optional[str]:
    if not seconds:
        return None
    return datetime.fromtimestamp(int(seconds), timezone.utc).isoformat().replace("+00:00", "Z")


# --------------------------------------------------------------------------- files

def _path() -> Path:
    path = users_file()
    if path is None:
        raise UserError("Logowanie jest wyłączone (brak pliku kont HAPILOT_UI_USERS_FILE).", 409)
    return path


def meta_path(path: Path) -> Path:
    return path.with_name(path.stem + ".meta.json")


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """One writer at a time: this process (threads) and others (``hapilotctl add-user``)."""
    with _lock:
        lock = path.with_name(path.name + ".lock")
        with lock.open("a") as fh:
            os.chmod(lock, 0o600)
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    _cache.clear()


def _read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.is_file() else []


def _accounts(lines: list[str]) -> dict[str, str]:
    accounts = {}
    for line in lines:
        name, sep, encoded = line.strip().partition(":")
        if sep and name and not name.startswith("#"):
            accounts[name] = encoded
    return accounts


def _read_meta(path: Path) -> dict:
    try:
        data = json.loads(meta_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    users = data.get("users") if isinstance(data, dict) else None
    return {k: v for k, v in users.items() if isinstance(v, dict)} if isinstance(users, dict) else {}


def _write_meta(path: Path, meta: dict) -> None:
    _write(meta_path(path), json.dumps({"users": meta}, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


def _snapshot(path: Path) -> tuple[dict, dict]:
    """(accounts, meta), re-read only when one of the two files changed (logins check this on every request)."""
    stamp = []
    for p in (path, meta_path(path)):
        try:
            st = p.stat()
            stamp.append((st.st_mtime_ns, st.st_size))
        except OSError:
            stamp.append(None)
    key = (str(path), tuple(stamp))
    if _cache.get("key") != key:
        _cache.update(key=key, accounts=_accounts(_read_lines(path)), meta=_read_meta(path))
    return _cache["accounts"], _cache["meta"]


def _save_account(path: Path, name: str, encoded: Optional[str]) -> None:
    """Replace (or with ``encoded=None`` remove) one account's line; every other line stays as it is."""
    lines = [ln for ln in _read_lines(path) if ln.strip().partition(":")[0] != name]
    if encoded is not None:
        lines.append(f"{name}:{encoded}")
    _write(path, "\n".join(lines) + "\n")


# --------------------------------------------------------------------------- roles

def fixed_admins() -> set[str]:
    """Administrators set in the configuration (``HAPILOT_UI_ADMINS``, default ``admin``)."""
    value = os.environ.get("HAPILOT_UI_ADMINS")
    names = value if value is not None else "admin"
    return {normalize(n) for n in names.split(",") if n.strip()}


def granted_admins() -> set[str]:
    """Administrators granted in the panel (accounts that still exist)."""
    path = users_file()
    if path is None:
        return set()
    accounts, meta = _snapshot(path)
    return {name for name, info in meta.items() if info.get("admin") and name in accounts}


def _is_admin(name: str) -> bool:
    return name in fixed_admins() or name in granted_admins()


def _require_admin(actor: str) -> None:
    from src import admin

    if not admin.is_admin(actor):
        raise UserError("Tylko administrator może zarządzać kontami.", 403)


def _existing(accounts: dict, name: str) -> str:
    name = normalize(name)
    if name not in accounts:
        raise UserError(f"Nie ma konta „{name}”.", 404)
    return name


def _check_new_password(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        raise UserError(f"Hasło musi mieć co najmniej {MIN_PASSWORD} znaków.")
    if len(password) > MAX_PASSWORD:
        raise UserError(f"Hasło może mieć najwyżej {MAX_PASSWORD} znaków.")
    if password != password.strip():
        raise UserError("Hasło nie może zaczynać się ani kończyć spacją.")
    return password


def _audit(actor: str, action: str, target: str, detail: str = "") -> None:
    from src import admin

    admin.audit(actor, action, target, detail)


# --------------------------------------------------------------------------- panel

def list_users(actor: str) -> dict:
    _require_admin(actor)
    accounts, meta = _snapshot(_path())
    fixed = fixed_admins()
    rows = []
    for name in sorted(accounts):
        info = meta.get(name, {})
        rows.append({"name": name, "admin": name in fixed or bool(info.get("admin")), "admin_fixed": name in fixed,
                     "created": _iso(info.get("created")), "created_by": info.get("created_by"),
                     "password_changed": _iso(info.get("password_changed")),
                     "password_changed_by": info.get("password_changed_by"), "you": name == actor})
    return {"users": rows, "you": actor, "min_password": MIN_PASSWORD}


def add_user(actor: str, body: dict) -> dict:
    _require_admin(actor)
    name = normalize(body.get("name"))
    if not NAME.match(name):
        raise UserError("Login: 2–32 znaki, małe litery bez polskich znaków, cyfry oraz . _ - (na początku litera).")
    typed = str(body.get("password") or "")
    password = _check_new_password(typed) if typed else generate_password()
    make_admin = bool(body.get("admin"))
    path = _path()
    with _locked(path):
        accounts = _accounts(_read_lines(path))
        if name in accounts:
            raise UserError(f"Konto „{name}” już istnieje.", 409)
        _save_account(path, name, hash_password(password))
        meta = _read_meta(path)
        stamp = int(time.time())
        meta[name] = {"admin": make_admin, "created": stamp, "created_by": actor,
                      "password_changed": stamp, "password_changed_by": actor}
        _write_meta(path, meta)
    _audit(actor, "user_added", name, "administrator" if make_admin or name in fixed_admins() else "użytkownik")
    return {**list_users(actor), "name": name, "password": None if typed else password}


def reset_password(actor: str, name: str, body: dict) -> dict:
    """An administrator sets a new password of another account (typed or generated); its sessions end."""
    _require_admin(actor)
    path = _path()
    typed = str(body.get("password") or "")
    password = _check_new_password(typed) if typed else generate_password()
    with _locked(path):
        name = _existing(_accounts(_read_lines(path)), name)
        if name == actor:
            raise UserError("Własne hasło zmień przyciskiem „🔑 Moje hasło” (podasz obecne hasło).")
        if name in fixed_admins():  # else an administrator granted in the panel could take over that account
            raise UserError(f"Konto „{name}” jest administratorem ustawionym w konfiguracji serwera — jego hasło "
                            "zmienia właściciel („🔑 Moje hasło”) albo serwer (hapilotctl add-user).")
        _set_password(path, name, password, actor)
    _audit(actor, "user_password_reset", name)
    return {**list_users(actor), "name": name, "password": None if typed else password}


def change_own_password(actor: str, body: dict) -> dict:
    """Any user: the current password, then the new one. The user's other sessions end (this one too)."""
    path = _path()
    current, new = str(body.get("current") or ""), str(body.get("password") or "")
    with _locked(path):
        accounts = _accounts(_read_lines(path))
        if actor not in accounts or not verify_password(current, accounts[actor]):
            raise UserError("Obecne hasło jest nieprawidłowe.", 403)
        _check_new_password(new)
        if new == current:
            raise UserError("Nowe hasło musi być inne niż obecne.")
        _set_password(path, actor, new, actor)
    _audit(actor, "user_password_changed", actor)
    return {"changed": True}


def set_admin(actor: str, name: str, on: bool) -> dict:
    _require_admin(actor)
    path = _path()
    with _locked(path):
        accounts = _accounts(_read_lines(path))
        name = _existing(accounts, name)
        if name in fixed_admins():
            raise UserError(f"Uprawnienia konta „{name}” są ustawione w konfiguracji serwera (HAPILOT_UI_ADMINS).")
        if name == actor:
            raise UserError("Nie możesz zmienić własnych uprawnień.")
        meta = _read_meta(path)
        meta.setdefault(name, {})["admin"] = bool(on)
        _write_meta(path, meta)
    _audit(actor, "user_admin_granted" if on else "user_admin_revoked", name)
    return list_users(actor)


def delete_user(actor: str, name: str) -> dict:
    """The account goes (its sessions end); its chats, files, templates and signature stay on the server."""
    _require_admin(actor)
    path = _path()
    with _locked(path):
        accounts = _accounts(_read_lines(path))
        name = _existing(accounts, name)
        if name == actor:
            raise UserError("Nie możesz usunąć własnego konta.")
        if name in fixed_admins():
            raise UserError(f"Konto „{name}” jest administratorem ustawionym w konfiguracji serwera "
                            "(HAPILOT_UI_ADMINS) — nie można go usunąć w panelu.")
        meta = _read_meta(path)
        if _is_admin(name) and not [n for n in accounts if n != name and _is_admin(n)]:
            raise UserError("To ostatni administrator — najpierw nadaj uprawnienia innemu kontu.")
        _save_account(path, name, None)
        meta.pop(name, None)
        _write_meta(path, meta)
    _audit(actor, "user_deleted", name)
    return list_users(actor)


def _set_password(path: Path, name: str, password: str, by: str) -> None:
    """Under the lock: the new hash and the time from which older logins of this account are refused."""
    _save_account(path, name, hash_password(password))
    meta = _read_meta(path)
    meta.setdefault(name, {}).update(password_changed=int(time.time()), password_changed_by=by)
    _write_meta(path, meta)


def set_password_cli(name: str, password: str, path: Path) -> bool:
    """``hapilotctl add-user``: create the account or set its password (older logins end); True if new."""
    name = normalize(name)
    if not NAME.match(name):
        raise UserError("login: 2–32 characters, lowercase a-z, digits and . _ - (starting with a letter)")
    _check_new_password(password)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _locked(path):
        new = name not in _accounts(_read_lines(path))
        _set_password(path, name, password, "hapilotctl")
        if new:
            meta = _read_meta(path)
            meta[name].update(created=meta[name]["password_changed"], created_by="hapilotctl")
            _write_meta(path, meta)
    return new


# --------------------------------------------------------------------------- sessions

def session_valid(identifier: str, issued_at) -> bool:
    """A login token of ``identifier`` issued at ``issued_at`` (unix seconds) is still good: the account exists and
    its password has not changed since. Without a users file (login off) every token is good."""
    path = users_file()
    if path is None:
        return True
    accounts, meta = _snapshot(path)
    if identifier not in accounts:
        return False
    changed = meta.get(identifier, {}).get("password_changed")
    if not changed:
        return True
    try:
        return int(issued_at) >= int(changed)
    except (TypeError, ValueError):
        return False


def install_session_check() -> None:
    """Wrap Chainlit's token decoder (2.9.x: ``chainlit.auth.jwt`` and the names imported from it in
    ``chainlit.auth`` and ``chainlit.server``: page API, socket connect, token refresh) with ``session_valid``."""
    import jwt as pyjwt

    import chainlit.auth as auth
    import chainlit.auth.jwt as auth_jwt
    import chainlit.server as server

    original = auth_jwt.decode_jwt
    if getattr(original, "hapilot_checked", False):
        return

    class SessionEnded(pyjwt.InvalidTokenError):
        pass

    def decode_jwt(token: str):
        user = original(token)
        claims = pyjwt.decode(token, options={"verify_signature": False})  # the signature was checked above
        if not session_valid(user.identifier, claims.get("iat")):
            raise SessionEnded("the account was removed or its password changed")
        return user

    decode_jwt.hapilot_checked = True
    for module in (auth_jwt, auth, server):
        if getattr(module, "decode_jwt", None) is original:
            module.decode_jwt = decode_jwt


async def disconnect(name: str) -> int:
    """Close the open chat tabs of an account (after deleting it or changing its password); the browser's
    reconnect is then refused by the session check. Returns how many were closed."""
    try:
        from chainlit.server import sio
        from chainlit.session import ws_sessions_sid
    except Exception:
        return 0
    closed = 0
    for sid, session in list(ws_sessions_sid.items()):
        user = getattr(session, "user", None)
        if user is not None and getattr(user, "identifier", None) == name:
            try:
                await sio.disconnect(sid)
                closed += 1
            except Exception:
                pass
    return closed
