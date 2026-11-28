from __future__ import annotations

from sqlalchemy import select

from app.compat.rules import ALL_RULES
from app.models import ParserError, ParserRun


def test_admin_endpoints_are_forbidden_for_users(client, register) -> None:
    headers = register()["headers"]
    calls = [
        ("get", "/api/admin/parsers/status", None),
        ("get", "/api/admin/parsers/runs", None),
        ("post", "/api/admin/parsers/run", {"store": None}),
        ("get", "/api/admin/rules", None),
        ("patch", "/api/admin/rules/cpu_mb_socket", {"enabled": False}),
    ]
    for method, url, body in calls:
        kwargs = {"json": body} if body is not None else {}
        assert getattr(client, method)(url, headers=headers, **kwargs).status_code == 403, url
        assert getattr(client, method)(url, **kwargs).status_code == 401, url


def test_queue_run_for_all_stores(client, admin_headers, db) -> None:
    response = client.post("/api/admin/parsers/run", json={"store": None}, headers=admin_headers)
    assert response.status_code == 202
    runs = response.json()
    assert [r["store"] for r in runs] == ["dns", "citilink", "regard"]
    assert all(r["status"] == "queued" and r["trigger"] == "manual" for r in runs)
    assert len(db.scalars(select(ParserRun)).all()) == 3
    # nothing new to queue while those are pending
    assert client.post("/api/admin/parsers/run", json={}, headers=admin_headers).status_code == 409


def test_queue_run_for_one_store(client, admin_headers) -> None:
    first = client.post("/api/admin/parsers/run", json={"store": "citilink"}, headers=admin_headers)
    assert [r["store"] for r in first.json()] == ["citilink"]
    assert (
        client.post("/api/admin/parsers/run", json={"store": "citilink"}, headers=admin_headers).status_code
        == 409
    )
    rest = client.post("/api/admin/parsers/run", json={"store": None}, headers=admin_headers)
    assert [r["store"] for r in rest.json()] == ["dns", "regard"]
    assert (
        client.post(
            "/api/admin/parsers/run", json={"store": "wildberries"}, headers=admin_headers
        ).status_code
        == 422
    )


def test_run_journal_with_errors(client, admin_headers, db) -> None:
    ok = ParserRun(store="dns", status="success", trigger="schedule", items_processed=12)
    bad = ParserRun(store="regard", status="failed", trigger="manual", errors_count=2)
    bad.errors = [
        ParserError(message="HTTP 403: доступ запрещён", url="https://www.regard.ru/catalog?search=x"),
        ParserError(message="страница защиты от ботов", url=None),
    ]
    db.add_all([ok, bad])
    db.commit()

    page = client.get("/api/admin/parsers/runs", headers=admin_headers).json()
    assert page["total"] == 2 and [r["id"] for r in page["items"]] == [bad.id, ok.id]
    assert [
        r["id"]
        for r in client.get("/api/admin/parsers/runs", params={"store": "dns"}, headers=admin_headers).json()[
            "items"
        ]
    ] == [ok.id]
    assert [
        r["id"]
        for r in client.get(
            "/api/admin/parsers/runs", params={"status": "failed"}, headers=admin_headers
        ).json()["items"]
    ] == [bad.id]

    detail = client.get(f"/api/admin/parsers/runs/{bad.id}", headers=admin_headers).json()
    assert detail["errors_count"] == 2
    assert [e["message"] for e in detail["errors"]] == [
        "HTTP 403: доступ запрещён",
        "страница защиты от ботов",
    ]
    assert detail["errors"][0]["url"].startswith("https://www.regard.ru")
    assert client.get("/api/admin/parsers/runs/999999", headers=admin_headers).status_code == 404


def test_store_status(client, admin_headers, make_component, db) -> None:
    make_component("cpu", prices={"dns": 100, "citilink": 110}, demo=True)
    make_component("gpu", prices={"dns": 200}, demo=True)
    db.add(ParserRun(store="dns", status="partial", items_processed=5, errors_count=1))
    db.add(ParserRun(store="dns", status="queued", trigger="manual"))
    db.commit()
    body = {s["store"]: s for s in client.get("/api/admin/parsers/status", headers=admin_headers).json()}
    assert body["dns"]["offers_count"] == 2 and body["dns"]["demo_offers_count"] == 2
    assert body["dns"]["last_run"]["status"] == "partial"
    assert body["dns"]["active_run"]["status"] == "queued"
    assert body["dns"]["last_price_update"] is None  # only demo prices so far
    assert body["citilink"]["offers_count"] == 1 and body["citilink"]["last_run"] is None
    assert body["regard"]["offers_count"] == 0


def test_rules_list_and_update(client, admin_headers) -> None:
    rules = client.get("/api/admin/rules", headers=admin_headers).json()
    assert {r["code"] for r in rules} == {r.code for r in ALL_RULES}
    wattage = next(r for r in rules if r["code"] == "psu_wattage")
    assert wattage["severity"] == "error" and wattage["enabled"] is True
    assert wattage["params"] == {"base_load_w": 75, "cpu_tdp_factor": 1.3}
    assert wattage["description"]

    updated = client.patch(
        "/api/admin/rules/psu_wattage",
        json={"enabled": False, "severity": "warning", "params": {"base_load_w": 100}},
        headers=admin_headers,
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["enabled"] is False and body["severity"] == "warning" and body["default_severity"] == "error"
    assert body["params"] == {"base_load_w": 100, "cpu_tdp_factor": 1.3}
    again = next(
        r for r in client.get("/api/admin/rules", headers=admin_headers).json() if r["code"] == "psu_wattage"
    )
    assert again["params"]["base_load_w"] == 100 and again["enabled"] is False


def test_rule_update_validation(client, admin_headers) -> None:
    url = "/api/admin/rules/psu_wattage"
    assert client.patch(url, json={"params": {"unknown": 1}}, headers=admin_headers).status_code == 422
    assert (
        client.patch(url, json={"params": {"base_load_w": "много"}}, headers=admin_headers).status_code == 422
    )
    assert client.patch(url, json={"params": {"base_load_w": -5}}, headers=admin_headers).status_code == 422
    assert client.patch(url, json={"severity": "fatal"}, headers=admin_headers).status_code == 422
    assert (
        client.patch(
            "/api/admin/rules/no_such_rule", json={"enabled": False}, headers=admin_headers
        ).status_code
        == 404
    )
    assert (
        client.patch(
            "/api/admin/rules/category_limit",
            json={"params": {"single_categories": "cpu"}},
            headers=admin_headers,
        ).status_code
        == 422
    )


def test_rule_params_change_check_result(client, admin_headers, make_component) -> None:
    gpu = make_component("gpu", length_mm=355)
    case = make_component("case", max_gpu_length_mm=360)
    payload = {"items": [{"component_id": gpu.id}, {"component_id": case.id}]}
    assert "gpu_case_length" not in {
        i["code"] for i in client.post("/api/compat/check", json=payload).json()["issues"]
    }
    client.patch(
        "/api/admin/rules/gpu_case_length", json={"params": {"clearance_mm": 10}}, headers=admin_headers
    )
    assert "gpu_case_length" in {
        i["code"] for i in client.post("/api/compat/check", json=payload).json()["issues"]
    }


def test_run_report_lists_found_and_missing_parts_with_links(
    client, admin_headers, db, make_component
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.models import Offer, StoreSearch

    start = datetime.now(UTC) - timedelta(hours=1)
    found = make_component("cpu", brand="AMD", model="Ryzen 5 7600", prices={"citilink": 15990})
    missing = make_component("case", brand="Zalman", model="S2 Black", prices={"citilink": 4990})
    earlier = make_component("psu", brand="Be Quiet", model="Pure Power 12 750W", prices={})
    db.scalar(
        select(Offer).where(Offer.component_id == missing.id)
    ).is_demo = True  # a demo price is not "found"
    run = ParserRun(
        store="citilink",
        trigger="manual",
        status="success",
        started_at=start,
        finished_at=start + timedelta(minutes=30),
    )
    imported = ParserRun(
        store="citilink", trigger="import", status="success", started_at=start, finished_at=start
    )
    db.add_all([run, imported])
    minute = timedelta(minutes=1)
    db.add_all(
        [
            StoreSearch(component_id=found.id, store="citilink", searched_at=start + 5 * minute, found=True),
            StoreSearch(
                component_id=missing.id, store="citilink", searched_at=start + 6 * minute, found=False
            ),
            StoreSearch(
                component_id=earlier.id, store="citilink", searched_at=start - 60 * minute, found=False
            ),
            # the same part in another store is not this run's business
            StoreSearch(component_id=found.id, store="regard", searched_at=start + 5 * minute, found=False),
        ]
    )
    db.commit()

    response = client.get(f"/api/admin/parsers/runs/{run.id}/report", headers=admin_headers)
    assert response.status_code == 200, response.text
    report = response.json()
    assert (report["found_count"], report["not_found_count"]) == (1, 1)
    first, second = report["items"]
    assert first["component_id"] == found.id and first["found"] is True
    assert float(first["price"]) == 15990 and first["offer_url"]
    assert first["search_url"] == "https://www.citilink.ru/search/?text=AMD%20Ryzen%205%207600"
    assert second["component_id"] == missing.id and second["found"] is False
    assert second["price"] is None and second["offer_url"] is None
    assert second["search_url"].startswith("https://www.citilink.ru/search/?text=Zalman")

    assert (
        client.get(f"/api/admin/parsers/runs/{imported.id}/report", headers=admin_headers).json()["items"]
        == []
    )
    assert client.get("/api/admin/parsers/runs/999999/report", headers=admin_headers).status_code == 404


def test_run_report_is_for_admins_only(client, register) -> None:
    headers = register()["headers"]
    assert client.get("/api/admin/parsers/runs/1/report", headers=headers).status_code == 403
    assert client.get("/api/admin/parsers/runs/1/report").status_code == 401


def test_admin_clears_the_search_journal(client, admin_headers, register, db, make_component) -> None:
    from datetime import UTC, datetime

    from app.models import Offer, StoreSearch

    parts = [make_component("cpu", prices={"dns": 1000}) for _ in range(2)]
    now = datetime.now(UTC)
    db.add_all(
        [
            StoreSearch(component_id=p.id, store=store, searched_at=now, found=False)
            for p in parts
            for store in ("dns", "regard")
        ]
    )
    db.commit()
    assert client.delete("/api/admin/parsers/searches", headers=register()["headers"]).status_code == 403

    one = client.delete("/api/admin/parsers/searches", params={"store": "regard"}, headers=admin_headers)
    assert one.status_code == 200 and one.json() == {"deleted": 2}
    db.expire_all()
    assert {s.store for s in db.scalars(select(StoreSearch))} == {"dns"}

    assert client.delete("/api/admin/parsers/searches", headers=admin_headers).json() == {"deleted": 2}
    db.expire_all()
    assert db.scalars(select(StoreSearch)).all() == []
    assert len(db.scalars(select(Offer)).all()) == 2  # prices are kept


def test_trusted_sellers_api_is_gone(client, admin_headers) -> None:
    """Ozon (the only marketplace) was replaced by Regard: no seller list any more."""
    assert client.get("/api/admin/trusted-sellers", headers=admin_headers).status_code == 404
