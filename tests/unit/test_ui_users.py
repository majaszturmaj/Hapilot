"""Accounts of the chat UI (src/ui_users.py): the panel's "👥 Użytkownicy" tab, own password change, admin rights,
the guards (self, fixed administrators, the last administrator), the session check and ``hapilotctl add-user``."""

import json
import stat
import time

import pytest

from src import admin, ui_users
from src.config import reset_settings
from src.ui_auth import check_password, hash_password


@pytest.fixture(autouse=True)
def users(tmp_path, monkeypatch):
    """Two accounts as on an install before this tab: ``admin`` (fixed administrator) and ``uzytkownik``."""
    monkeypatch.setenv("HAPILOT_DATA_DIR", str(tmp_path / "var"))
    monkeypatch.delenv("HAPILOT_UI_ADMINS", raising=False)  # default: "admin"
    path = tmp_path / "ui_users.txt"
    path.write_text("# konta Hapilota\n"
                    f"admin:{hash_password('haslo-admina-1')}\nuzytkownik:{hash_password('haslo-uzytkownika')}\n")
    monkeypatch.setenv("HAPILOT_UI_USERS_FILE", str(path))
    reset_settings()
    ui_users._cache.clear()
    yield path
    ui_users._cache.clear()


def _names(data):
    return [u["name"] for u in data["users"]]


def test_list_is_for_administrators_and_shows_roles(users):
    data = ui_users.list_users("admin")
    assert _names(data) == ["admin", "uzytkownik"] and data["min_password"] == 10
    by = {u["name"]: u for u in data["users"]}
    assert by["admin"]["admin"] and by["admin"]["admin_fixed"] and by["admin"]["you"]
    assert not by["uzytkownik"]["admin"] and by["uzytkownik"]["created"] is None  # made before the tab: no dates
    with pytest.raises(ui_users.UserError) as err:
        ui_users.list_users("uzytkownik")
    assert err.value.status == 403


def test_add_user_with_a_generated_password_works_at_once(users):
    res = ui_users.add_user("admin", {"name": "  Jan.Kowalski ", "admin": False})
    assert res["name"] == "jan.kowalski" and "jan.kowalski" in _names(res)
    password = res["password"]
    assert len(password) == 14 and password.count("-") == 2
    assert check_password("jan.kowalski", password) and check_password("Jan.Kowalski ", password)
    assert users.read_text().startswith("# konta Hapilota\n")  # other lines stay
    assert stat.S_IMODE(users.stat().st_mode) == 0o600
    meta = json.loads(ui_users.meta_path(users).read_text())["users"]["jan.kowalski"]
    assert meta["created_by"] == "admin" and not meta["admin"] and "password" not in json.dumps(meta).replace("password_changed", "")
    entry = admin.audit_log("admin")[0]
    assert (entry["action"], entry["target"], entry["detail"]) == ("user_added", "jan.kowalski", "użytkownik")
    assert password not in admin.audit_path().read_text()


def test_add_user_with_a_typed_password_and_admin_rights(users):
    res = ui_users.add_user("admin", {"name": "anna", "admin": True, "password": "moje-dlugie-haslo"})
    assert res["password"] is None and check_password("anna", "moje-dlugie-haslo")
    assert admin.is_admin("anna") and "anna" in admin.admins()
    assert ui_users.list_users("anna")["you"] == "anna"  # the new administrator manages accounts too


@pytest.mark.parametrize("body, message", [
    ({"name": "Łukasz"}, "Login"), ({"name": "a"}, "Login"), ({"name": "1abc"}, "Login"), ({"name": "jan kowalski"}, "Login"),
    ({"name": "uzytkownik"}, "już istnieje"), ({"name": "jan", "password": "krotkie"}, "co najmniej 10"),
    ({"name": "jan", "password": " ze-spacja-na-poczatku"}, "spacją"),
])
def test_add_user_refusals(users, body, message):
    with pytest.raises(ui_users.UserError, match=message):
        ui_users.add_user("admin", body)


def test_only_administrators_change_accounts(users):
    for call in (lambda: ui_users.add_user("uzytkownik", {"name": "jan"}),
                 lambda: ui_users.reset_password("uzytkownik", "admin", {}),
                 lambda: ui_users.set_admin("uzytkownik", "uzytkownik", True),
                 lambda: ui_users.delete_user("uzytkownik", "admin")):
        with pytest.raises(ui_users.UserError) as err:
            call()
        assert err.value.status == 403


def test_reset_password_ends_older_logins_of_that_account_only(users):
    before = int(time.time()) - 5
    assert ui_users.session_valid("uzytkownik", before) and ui_users.session_valid("admin", before)
    res = ui_users.reset_password("admin", "Uzytkownik", {})
    assert res["name"] == "uzytkownik" and check_password("uzytkownik", res["password"])
    assert not check_password("uzytkownik", "haslo-uzytkownika")
    assert not ui_users.session_valid("uzytkownik", before)
    assert ui_users.session_valid("uzytkownik", int(time.time()))  # a new login after the change is fine
    assert ui_users.session_valid("admin", before)
    assert admin.audit_log("admin")[0]["action"] == "user_password_reset"
    with pytest.raises(ui_users.UserError, match="Moje hasło"):
        ui_users.reset_password("admin", "admin", {})
    ui_users.set_admin("admin", "uzytkownik", True)  # an administrator granted in the panel …
    with pytest.raises(ui_users.UserError, match="konfiguracji serwera"):
        ui_users.reset_password("uzytkownik", "admin", {})  # … cannot take over the configured one
    with pytest.raises(ui_users.UserError) as err:
        ui_users.reset_password("admin", "nikt", {})
    assert err.value.status == 404


def test_change_own_password(users):
    with pytest.raises(ui_users.UserError) as err:
        ui_users.change_own_password("uzytkownik", {"current": "zle-haslo", "password": "nowe-haslo-123"})
    assert err.value.status == 403
    with pytest.raises(ui_users.UserError, match="inne niż obecne"):
        ui_users.change_own_password("uzytkownik", {"current": "haslo-uzytkownika", "password": "haslo-uzytkownika"})
    with pytest.raises(ui_users.UserError, match="co najmniej"):
        ui_users.change_own_password("uzytkownik", {"current": "haslo-uzytkownika", "password": "krotkie"})
    before = int(time.time()) - 5
    assert ui_users.change_own_password("uzytkownik", {"current": "haslo-uzytkownika", "password": "nowe-haslo-123"})
    assert check_password("uzytkownik", "nowe-haslo-123") and not ui_users.session_valid("uzytkownik", before)
    entry = admin.audit_log("admin")[0]
    assert (entry["user"], entry["action"]) == ("uzytkownik", "user_password_changed")


def test_admin_rights_granted_and_taken_away(users):
    ui_users.set_admin("admin", "uzytkownik", True)
    assert admin.is_admin("uzytkownik")
    ui_users.set_admin("admin", "uzytkownik", False)
    assert not admin.is_admin("uzytkownik")
    with pytest.raises(ui_users.UserError, match="HAPILOT_UI_ADMINS"):
        ui_users.set_admin("admin", "admin", False)
    ui_users.set_admin("admin", "uzytkownik", True)
    with pytest.raises(ui_users.UserError, match="własnych uprawnień"):
        ui_users.set_admin("uzytkownik", "uzytkownik", False)
    actions = [e["action"] for e in admin.audit_log("admin")[:3]]
    assert actions == ["user_admin_granted", "user_admin_revoked", "user_admin_granted"]


def test_delete_user_and_its_sessions(users):
    before = int(time.time()) - 5
    with pytest.raises(ui_users.UserError, match="własnego konta"):
        ui_users.delete_user("admin", "admin")
    ui_users.set_admin("admin", "uzytkownik", True)
    with pytest.raises(ui_users.UserError, match="konfiguracji"):
        ui_users.delete_user("uzytkownik", "admin")
    res = ui_users.delete_user("admin", "uzytkownik")
    assert _names(res) == ["admin"] and not check_password("uzytkownik", "haslo-uzytkownika")
    assert not ui_users.session_valid("uzytkownik", before) and not admin.is_admin("uzytkownik")
    assert "uzytkownik" not in json.loads(ui_users.meta_path(users).read_text())["users"]
    # a new account of the same name starts without the old admin rights
    ui_users.add_user("admin", {"name": "uzytkownik"})
    assert not admin.is_admin("uzytkownik")


def test_the_last_administrator_who_can_log_in_stays(users, monkeypatch):
    # the configured administrator has no account (cannot log in); "admin" is one only by a grant in the panel
    monkeypatch.setenv("HAPILOT_UI_ADMINS", "root")
    ui_users.meta_path(users).write_text(json.dumps({"users": {"admin": {"admin": True}}}))
    ui_users._cache.clear()
    assert admin.is_admin("admin") and not admin.is_admin("uzytkownik")
    with pytest.raises(ui_users.UserError, match="ostatni administrator"):
        ui_users.delete_user("root", "admin")  # a still-valid token of "root" must not leave nobody to log in
    ui_users.set_admin("admin", "uzytkownik", True)
    ui_users.delete_user("uzytkownik", "admin")  # another administrator remains
    assert _names(ui_users.list_users("uzytkownik")) == ["uzytkownik"]


def test_session_check_without_login_and_for_unknown_accounts(users, monkeypatch):
    assert not ui_users.session_valid("nikt", int(time.time()))
    assert ui_users.session_valid("admin", None)  # no password change recorded: tokens without iat stay valid
    ui_users.reset_password("admin", "uzytkownik", {})
    assert not ui_users.session_valid("uzytkownik", None)
    monkeypatch.setenv("HAPILOT_UI_USERS_FILE", "")
    assert ui_users.session_valid("nikt", 0)  # login off


def test_hapilotctl_add_user_creates_or_resets(users, tmp_path):
    before = int(time.time()) - 5
    assert ui_users.set_password_cli("Ewa", "haslo-ewy-1234", users) is True
    assert check_password("ewa", "haslo-ewy-1234")
    meta = json.loads(ui_users.meta_path(users).read_text())["users"]
    assert meta["ewa"]["created_by"] == "hapilotctl" and meta["ewa"]["created"] == meta["ewa"]["password_changed"]
    assert ui_users.set_password_cli("uzytkownik", "nowe-haslo-cli", users) is False
    assert not ui_users.session_valid("uzytkownik", before)
    fresh = tmp_path / "nowy" / "ui_users.txt"
    assert ui_users.set_password_cli("admin", "haslo-admina-9", fresh) is True
    assert stat.S_IMODE(fresh.stat().st_mode) == 0o600
    with pytest.raises(ui_users.UserError):
        ui_users.set_password_cli("Łukasz", "haslo-dlugie-1", users)


# --------------------------------------------------------------------------- Chainlit (the GPU host)

def test_chainlit_refuses_tokens_of_deleted_accounts_and_old_passwords(users, monkeypatch):
    pytest.importorskip("chainlit")
    import jwt as pyjwt

    monkeypatch.setenv("CHAINLIT_AUTH_SECRET", "x" * 64)
    import chainlit.auth as auth
    import chainlit.auth.jwt as auth_jwt
    import chainlit.server as server
    from chainlit.user import User

    saved = (auth_jwt.decode_jwt, auth.decode_jwt, server.decode_jwt)
    try:
        ui_users.install_session_check()
        ui_users.install_session_check()  # twice: still one wrapper
        assert auth.decode_jwt is auth_jwt.decode_jwt is server.decode_jwt
        assert auth_jwt.decode_jwt.hapilot_checked
        old = auth_jwt.create_jwt(User(identifier="uzytkownik"))
        admin_token = auth_jwt.create_jwt(User(identifier="admin"))
        assert auth.decode_jwt(old).identifier == "uzytkownik"
        time.sleep(1.1)  # token times are whole seconds
        ui_users.reset_password("admin", "uzytkownik", {})
        with pytest.raises(pyjwt.InvalidTokenError):
            server.decode_jwt(old)
        assert auth.decode_jwt(auth_jwt.create_jwt(User(identifier="uzytkownik"))).identifier == "uzytkownik"
        ui_users.delete_user("admin", "uzytkownik")
        with pytest.raises(pyjwt.InvalidTokenError):
            auth.decode_jwt(auth_jwt.create_jwt(User(identifier="uzytkownik")))
        assert auth.decode_jwt(admin_token).identifier == "admin"
    finally:
        auth_jwt.decode_jwt, auth.decode_jwt, server.decode_jwt = saved


# --------------------------------------------------------------------------- panel routes (starlette: the GPU host)

@pytest.fixture
def api(users, monkeypatch):
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from src import ui_admin

    monkeypatch.setattr(ui_admin, "_identifier", lambda request: request.headers.get("x-test-user") or None)
    closed = []

    async def disconnect(name):
        closed.append(name)
        return 1

    monkeypatch.setattr(ui_users, "disconnect", disconnect)
    app = Starlette(routes=[Route(ui_admin.PREFIX + p, e, methods=m) for p, e, m in ui_admin.ROUTES])
    client = TestClient(app, base_url="https://hapilot.example.test")
    client.headers.update({"x-test-user": "admin", "x-hapilot-admin": "1"})
    client.closed = closed
    return client


USERS = "/hapilot/admin/api/users"


def test_api_users_for_administrators_with_the_panel_header(api):
    assert api.get(USERS, headers={"x-test-user": ""}).status_code == 401
    assert api.get(USERS, headers={"x-test-user": "uzytkownik"}).status_code == 403
    assert api.post(USERS, json={"name": "jan"}, headers={"x-hapilot-admin": ""}).status_code == 403
    assert api.post(USERS, json={"name": "jan"}, headers={"origin": "https://evil.example.com"}).status_code == 403
    assert _names(api.get(USERS).json()) == ["admin", "uzytkownik"]


def test_api_add_reset_admin_delete(api):
    res = api.post(USERS, json={"name": "jan", "admin": False})
    assert res.status_code == 200 and res.json()["password"] and "jan" in _names(res.json())
    assert api.post(USERS, json={"name": "jan"}).status_code == 409
    res = api.put(USERS + "/jan/password", json={"password": "ustalone-haslo"})
    assert res.status_code == 200 and res.json()["password"] is None and check_password("jan", "ustalone-haslo")
    assert api.put(USERS + "/jan/admin", json={"admin": True}).json()["users"][1]["admin"] is True
    assert api.delete(USERS + "/admin").status_code == 400
    assert api.delete(USERS + "/nikt").status_code == 404
    assert api.delete(USERS + "/jan").status_code == 200
    assert api.closed == ["jan", "jan"]  # its open tabs: after the new password and after the deletion


def test_api_own_password(api):
    me = {"x-test-user": "uzytkownik"}
    bad = api.put("/hapilot/admin/api/me/password", json={"current": "zle", "password": "nowe-haslo-123"}, headers=me)
    assert bad.status_code == 403 and api.closed == []
    ok = api.put("/hapilot/admin/api/me/password", json={"current": "haslo-uzytkownika", "password": "nowe-haslo-123"},
                 headers=me)
    assert ok.status_code == 200 and api.closed == ["uzytkownik"] and check_password("uzytkownik", "nowe-haslo-123")
