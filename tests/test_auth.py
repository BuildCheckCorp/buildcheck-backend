from __future__ import annotations

from sqlalchemy import select

from app.models import Build, RefreshToken, User


def test_register_login_me(client, register) -> None:
    account = register("New.User@Example.com")
    assert account["user"]["email"] == "new.user@example.com"
    assert account["user"]["role"] == "user"

    me = client.get("/api/users/me", headers=account["headers"])
    assert me.status_code == 200 and me.json()["email"] == "new.user@example.com"

    login = client.post("/api/auth/login", json={"email": "NEW.user@example.com", "password": "password123"})
    assert login.status_code == 200
    assert login.json()["token_type"] == "bearer" and login.json()["expires_in"] > 0


def test_password_is_stored_as_argon2_hash(register, db) -> None:
    register()
    user = db.scalar(select(User))
    assert user.password_hash.startswith("$argon2")
    assert "password123" not in user.password_hash
    assert user.consent_at is not None


def test_register_requires_consent(client) -> None:
    response = client.post(
        "/api/auth/register", json={"email": "a@example.com", "password": "password123", "consent": False}
    )
    assert response.status_code == 422
    assert "согласие" in response.json()["detail"]


def test_register_validation(client, register) -> None:
    short = client.post(
        "/api/auth/register", json={"email": "a@example.com", "password": "123", "consent": True}
    )
    assert short.status_code == 422
    bad_email = client.post(
        "/api/auth/register", json={"email": "nope", "password": "password123", "consent": True}
    )
    assert bad_email.status_code == 422
    register("dup@example.com")
    duplicate = client.post(
        "/api/auth/register", json={"email": "DUP@example.com", "password": "password123", "consent": True}
    )
    assert duplicate.status_code == 409


def test_login_wrong_credentials(client, register) -> None:
    register()
    wrong = client.post("/api/auth/login", json={"email": "user@example.com", "password": "wrong-password"})
    unknown = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "password123"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["detail"] == unknown.json()["detail"]


def test_protected_endpoints_need_token(client) -> None:
    assert client.get("/api/users/me").status_code == 401
    assert client.get("/api/builds").status_code == 401
    assert client.get("/api/users/me", headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_refresh_token_cannot_be_used_as_access_token(client, register) -> None:
    account = register()
    headers = {"Authorization": f"Bearer {account['tokens']['refresh_token']}"}
    assert client.get("/api/users/me", headers=headers).status_code == 401


def test_refresh_rotates_token(client, register) -> None:
    account = register()
    old = account["tokens"]["refresh_token"]
    refreshed = client.post("/api/auth/refresh", json={"refresh_token": old})
    assert refreshed.status_code == 200
    new = refreshed.json()
    assert new["refresh_token"] != old
    assert (
        client.get("/api/users/me", headers={"Authorization": f"Bearer {new['access_token']}"}).status_code
        == 200
    )
    # the old refresh token is revoked
    assert client.post("/api/auth/refresh", json={"refresh_token": old}).status_code == 401
    assert client.post("/api/auth/refresh", json={"refresh_token": "garbage"}).status_code == 401


def test_logout_revokes_refresh_token(client, register) -> None:
    account = register()
    token = account["tokens"]["refresh_token"]
    assert client.post("/api/auth/logout", json={"refresh_token": token}).status_code == 204
    assert client.post("/api/auth/refresh", json={"refresh_token": token}).status_code == 401
    # logging out twice is not an error
    assert client.post("/api/auth/logout", json={"refresh_token": token}).status_code == 204


def test_delete_account_removes_user_and_builds(client, register, make_component, db) -> None:
    account = register()
    cpu = make_component("cpu")
    created = client.post(
        "/api/builds", json={"name": "Моя", "items": [{"component_id": cpu.id}]}, headers=account["headers"]
    )
    token = created.json()["share_token"]

    wrong = client.post("/api/users/me/delete", json={"password": "wrong"}, headers=account["headers"])
    assert wrong.status_code == 401
    assert db.scalar(select(User)) is not None

    done = client.post(
        "/api/users/me/delete", json={"password": account["password"]}, headers=account["headers"]
    )
    assert done.status_code == 204
    db.expire_all()
    assert db.scalar(select(User)) is None
    assert db.scalar(select(Build)) is None
    assert db.scalar(select(RefreshToken)) is None
    assert client.get("/api/users/me", headers=account["headers"]).status_code == 401
    assert client.get(f"/api/shared/{token}").status_code == 404
