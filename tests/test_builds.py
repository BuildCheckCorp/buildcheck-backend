from __future__ import annotations

import pytest


@pytest.fixture
def parts(make_component):
    return {
        "cpu": make_component("cpu", prices={"dns": 20000}),
        "board": make_component("motherboard", prices={"dns": 15000}),
        "ram": make_component("ram", prices={"dns": 8000}),
    }


def create(client, headers, parts, name="Игровая") -> dict:
    response = client.post(
        "/api/builds",
        json={
            "name": name,
            "items": [
                {"component_id": parts["cpu"].id},
                {"component_id": parts["board"].id},
                {"component_id": parts["ram"].id, "qty": 2},
            ],
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_create_and_get_build(client, register, parts) -> None:
    headers = register()["headers"]
    build = create(client, headers, parts)
    assert build["name"] == "Игровая" and build["share_token"]
    assert {i["component"]["id"]: i["qty"] for i in build["items"]} == {
        parts["cpu"].id: 1,
        parts["board"].id: 1,
        parts["ram"].id: 2,
    }
    assert build["pricing"]["min_total"] == 20000 + 15000 + 16000
    assert build["compat"]["compatible"] is True

    fetched = client.get(f"/api/builds/{build['id']}", headers=headers)
    assert fetched.status_code == 200 and fetched.json()["id"] == build["id"]


def test_list_builds(client, register, parts) -> None:
    headers = register()["headers"]
    first = create(client, headers, parts, "Первая")
    second = create(client, headers, parts, "Вторая")
    listed = client.get("/api/builds", headers=headers).json()
    assert [b["id"] for b in listed] == [second["id"], first["id"]]
    assert listed[0]["items_count"] == 4 and listed[0]["min_total"] == 51000
    assert listed[0]["compatible"] is True and listed[0]["errors_count"] == 0


def test_update_name_and_items(client, register, parts, make_component) -> None:
    headers = register()["headers"]
    build = create(client, headers, parts)
    gpu = make_component("gpu", prices={"dns": 50000})

    renamed = client.put(f"/api/builds/{build['id']}", json={"name": "Новое имя"}, headers=headers).json()
    assert renamed["name"] == "Новое имя" and len(renamed["items"]) == 3

    replaced = client.put(
        f"/api/builds/{build['id']}",
        json={"items": [{"component_id": parts["cpu"].id}, {"component_id": gpu.id}]},
        headers=headers,
    ).json()
    assert {i["component"]["id"] for i in replaced["items"]} == {parts["cpu"].id, gpu.id}
    assert replaced["name"] == "Новое имя"
    assert replaced["updated_at"] >= build["updated_at"]


def test_add_change_remove_item(client, register, parts, make_component) -> None:
    headers = register()["headers"]
    build = create(client, headers, parts)
    ssd = make_component("storage")
    url = f"/api/builds/{build['id']}/items"

    added = client.put(f"{url}/{ssd.id}", json={"qty": 1}, headers=headers).json()
    assert len(added["items"]) == 4
    changed = client.put(f"{url}/{ssd.id}", json={"qty": 3}, headers=headers).json()
    assert next(i for i in changed["items"] if i["component"]["id"] == ssd.id)["qty"] == 3
    removed = client.delete(f"{url}/{ssd.id}", headers=headers).json()
    assert len(removed["items"]) == 3
    assert client.delete(f"{url}/{ssd.id}", headers=headers).status_code == 404
    assert client.put(f"{url}/999999", json={"qty": 1}, headers=headers).status_code == 404
    assert client.put(f"{url}/{ssd.id}", json={"qty": 99}, headers=headers).status_code == 422


def test_replace_item_fixes_conflict(client, register, parts, make_component) -> None:
    headers = register()["headers"]
    wrong_board = make_component("motherboard", socket="AM4", mem_type="DDR4")
    response = client.post(
        "/api/builds",
        json={
            "name": "С ошибкой",
            "items": [{"component_id": parts["cpu"].id}, {"component_id": wrong_board.id}],
        },
        headers=headers,
    )
    build = response.json()
    assert build["compat"]["compatible"] is False

    fixed = client.post(
        f"/api/builds/{build['id']}/items/{wrong_board.id}/replace",
        json={"new_component_id": parts["board"].id},
        headers=headers,
    )
    assert fixed.status_code == 200
    body = fixed.json()
    assert {i["component"]["id"] for i in body["items"]} == {parts["cpu"].id, parts["board"].id}
    assert body["compat"]["compatible"] is True
    missing = client.post(
        f"/api/builds/{build['id']}/items/{wrong_board.id}/replace",
        json={"new_component_id": parts["board"].id},
        headers=headers,
    )
    assert missing.status_code == 404


def test_replace_keeps_quantity(client, register, parts, make_component) -> None:
    headers = register()["headers"]
    build = create(client, headers, parts)
    other_ram = make_component("ram")
    body = client.post(
        f"/api/builds/{build['id']}/items/{parts['ram'].id}/replace",
        json={"new_component_id": other_ram.id},
        headers=headers,
    ).json()
    assert next(i for i in body["items"] if i["component"]["id"] == other_ram.id)["qty"] == 2


def test_delete_build(client, register, parts) -> None:
    headers = register()["headers"]
    build = create(client, headers, parts)
    assert client.delete(f"/api/builds/{build['id']}", headers=headers).status_code == 204
    assert client.get(f"/api/builds/{build['id']}", headers=headers).status_code == 404
    assert client.get("/api/builds", headers=headers).json() == []


def test_builds_are_private_to_owner(client, register, parts) -> None:
    owner = register("owner@example.com")["headers"]
    stranger = register("stranger@example.com")["headers"]
    build = create(client, owner, parts)
    base = f"/api/builds/{build['id']}"
    assert client.get(base, headers=stranger).status_code == 404
    assert client.put(base, json={"name": "Взлом"}, headers=stranger).status_code == 404
    assert client.delete(base, headers=stranger).status_code == 404
    assert client.post(f"{base}/share", headers=stranger).status_code == 404
    assert client.put(f"{base}/items/{parts['cpu'].id}", json={"qty": 2}, headers=stranger).status_code == 404
    assert client.get("/api/builds", headers=stranger).json() == []
    assert client.get(base, headers=owner).json()["name"] == "Игровая"


def test_share_link_public_view(client, register, parts) -> None:
    headers = register()["headers"]
    build = create(client, headers, parts)
    token = build["share_token"]

    shared = client.get(f"/api/shared/{token}")  # no Authorization header
    assert shared.status_code == 200
    body = shared.json()
    assert body["name"] == "Игровая" and len(body["items"]) == 3
    assert body["pricing"]["min_total"] == 51000 and body["compat"]["compatible"] is True
    assert "id" not in body and "user_id" not in body and "share_token" not in body

    assert client.get("/api/shared/no-such-token").status_code == 404


def test_share_disable_and_regenerate(client, register, parts) -> None:
    headers = register()["headers"]
    build = create(client, headers, parts)
    old = build["share_token"]
    base = f"/api/builds/{build['id']}/share"

    same = client.post(base, headers=headers).json()
    assert same == {"share_token": old, "path": f"/b/{old}"}

    new = client.post(base, params={"regenerate": True}, headers=headers).json()["share_token"]
    assert new != old
    assert client.get(f"/api/shared/{old}").status_code == 404
    assert client.get(f"/api/shared/{new}").status_code == 200

    assert client.delete(base, headers=headers).status_code == 204
    assert client.get(f"/api/shared/{new}").status_code == 404
    assert client.get(f"/api/builds/{build['id']}", headers=headers).json()["share_token"] is None
    again = client.post(base, headers=headers).json()["share_token"]
    assert again and again != new


def test_build_validation(client, register, parts) -> None:
    headers = register()["headers"]
    assert client.post("/api/builds", json={"name": "", "items": []}, headers=headers).status_code == 422
    assert (
        client.post(
            "/api/builds", json={"name": "x", "items": [{"component_id": 999999}]}, headers=headers
        ).status_code
        == 422
    )
    empty = client.post("/api/builds", json={"name": "Пустая", "items": []}, headers=headers)
    assert empty.status_code == 201 and empty.json()["items"] == []
