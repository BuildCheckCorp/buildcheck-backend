from __future__ import annotations

import time


def items(*components, **qty_by_id) -> dict:
    return {"items": [{"component_id": c.id, "qty": qty_by_id.get(str(c.id), 1)} for c in components]}


def test_compat_check_reports_conflict_and_marks_parts(client, make_component) -> None:
    cpu = make_component("cpu", socket="AM4", mem_type=["DDR4"])
    board = make_component("motherboard")
    ram = make_component("ram")
    body = client.post("/api/compat/check", json=items(cpu, board, ram)).json()
    assert body["compatible"] is False
    codes = {i["code"] for i in body["issues"]}
    assert {"cpu_mb_socket", "cpu_mb_mem_type"} <= codes
    assert body["errors_count"] == len([i for i in body["issues"] if i["severity"] == "error"])
    assert body["component_status"][str(cpu.id)] == "error"
    assert body["component_status"][str(board.id)] == "error"
    assert str(ram.id) not in body["component_status"]
    socket_issue = next(i for i in body["issues"] if i["code"] == "cpu_mb_socket")
    assert socket_issue["component_ids"] == [cpu.id, board.id]
    assert "AM4" in socket_issue["message"]


def test_compat_check_ok_and_empty(client, make_component) -> None:
    parts = [
        make_component(c) for c in ("cpu", "motherboard", "ram", "gpu", "psu", "case", "cooler", "storage")
    ]
    body = client.post("/api/compat/check", json=items(*parts)).json()
    assert body == {
        "compatible": True,
        "errors_count": 0,
        "warnings_count": 0,
        "issues": [],
        "component_status": {},
    }
    assert client.post("/api/compat/check", json={"items": []}).json()["compatible"] is True


def test_unknown_component_is_rejected(client) -> None:
    response = client.post("/api/compat/check", json={"items": [{"component_id": 424242}]})
    assert response.status_code == 422 and "424242" in response.json()["detail"]
    assert (
        client.post("/api/compat/check", json={"items": [{"component_id": 1, "qty": 0}]}).status_code == 422
    )


def test_disabled_rule_is_not_applied(client, make_component, admin_headers) -> None:
    cpu, board = make_component("cpu", socket="AM4"), make_component("motherboard")
    payload = items(cpu, board)
    assert client.post("/api/compat/check", json=payload).json()["compatible"] is False
    patched = client.patch("/api/admin/rules/cpu_mb_socket", json={"enabled": False}, headers=admin_headers)
    assert patched.status_code == 200
    assert client.post("/api/compat/check", json=payload).json()["compatible"] is True


def test_pricing_table_and_totals(client, make_component) -> None:
    cpu = make_component("cpu", prices={"dns": 20000, "citilink": 21000, "regard": 19000})
    ram = make_component("ram", prices={"dns": 8000, "citilink": 7000})  # no Regard offer
    ssd = make_component("storage", prices={"dns": (5000, False), "citilink": 6000, "regard": 6500})
    body = client.post(
        "/api/pricing/calculate",
        json={
            "items": [{"component_id": cpu.id}, {"component_id": ram.id, "qty": 2}, {"component_id": ssd.id}]
        },
    ).json()

    lines = {line["component_id"]: line for line in body["lines"]}
    assert lines[cpu.id]["best_offer"]["store"] == "regard"
    assert lines[ram.id]["best_offer"]["store"] == "citilink" and lines[ram.id]["line_min_total"] == 14000
    assert lines[ssd.id]["best_offer"]["store"] == "citilink"  # DNS is cheaper but out of stock
    assert len(lines[cpu.id]["offers"]) == 3 and "updated_at" in lines[cpu.id]["offers"][0]

    stores = {s["store"]: s for s in body["stores"]}
    assert stores["dns"] == {
        "store": "dns",
        "total": 36000,
        "available_count": 2,
        "missing_count": 1,
        "complete": False,
    }
    assert stores["citilink"]["total"] == 21000 + 14000 + 6000 and stores["citilink"]["complete"] is True
    assert stores["regard"]["total"] == 25500 and stores["regard"]["missing_count"] == 1
    # cheapest mix: Regard CPU + Citilink RAM x2 + Citilink SSD
    assert body["min_total"] == 19000 + 14000 + 6000
    assert body["min_total_complete"] is True and body["unavailable_component_ids"] == []
    assert body["best_single_store"] == "citilink"
    assert body["has_demo_prices"] is False  # demo prices are never shown


def test_pricing_with_unavailable_part(client, make_component) -> None:
    cpu = make_component("cpu", prices={"dns": 20000})
    rare = make_component("gpu", prices={"dns": (90000, False)})
    body = client.post("/api/pricing/calculate", json=items(cpu, rare)).json()
    assert body["min_total"] == 20000
    assert body["min_total_complete"] is False
    assert body["unavailable_component_ids"] == [rare.id]
    assert body["best_single_store"] is None


def test_evaluate_returns_everything(client, make_component) -> None:
    cpu, board = make_component("cpu"), make_component("motherboard")
    body = client.post("/api/configurator/evaluate", json=items(cpu, board)).json()
    assert [i["component"]["id"] for i in body["items"]] == [cpu.id, board.id]
    assert body["compat"]["compatible"] is True
    assert body["pricing"]["min_total"] == 9900 * 2


def test_duplicate_items_are_merged(client, make_component) -> None:
    ram = make_component("ram")
    body = client.post(
        "/api/configurator/evaluate",
        json={"items": [{"component_id": ram.id, "qty": 1}, {"component_id": ram.id, "qty": 1}]},
    ).json()
    assert len(body["items"]) == 1 and body["items"][0]["qty"] == 2


def test_recommendations_compatible_first_then_price(client, make_component) -> None:
    cpu = make_component("cpu", socket="AM5")
    fit_expensive = make_component("motherboard", model="Fit expensive", socket="AM5", prices={"dns": 30000})
    fit_cheap = make_component("motherboard", model="Fit cheap", socket="AM5", prices={"dns": 15000})
    wrong_cheapest = make_component(
        "motherboard", model="Wrong", socket="AM4", mem_type="DDR4", prices={"dns": 5000}
    )
    fit_no_price = make_component(
        "motherboard", model="Fit no stock", socket="AM5", prices={"dns": (1000, False)}
    )

    body = client.post("/api/recommendations", json={"category": "motherboard", **items(cpu)}).json()
    assert [i["component"]["id"] for i in body["items"]] == [
        fit_cheap.id,
        fit_expensive.id,
        fit_no_price.id,
        wrong_cheapest.id,
    ]
    assert [i["compatible"] for i in body["items"]] == [True, True, True, False]
    assert body["total"] == 4 and body["compatible_total"] == 3
    assert body["items"][0]["reasons"] == []
    assert any("AM4" in reason for reason in body["items"][3]["reasons"])

    only = client.post(
        "/api/recommendations",
        json={"category": "motherboard", "only_compatible": True, "in_stock_only": True, **items(cpu)},
    ).json()
    assert [i["component"]["id"] for i in only["items"]] == [fit_cheap.id, fit_expensive.id]


def test_recommendation_replaces_part_of_same_category(client, make_component) -> None:
    """Choosing another CPU must not be judged against the CPU already in the build."""
    old_cpu = make_component("cpu", socket="AM4", mem_type=["DDR4"])
    board = make_component("motherboard", socket="AM5")
    good = make_component("cpu", socket="AM5")
    body = client.post("/api/recommendations", json={"category": "cpu", **items(old_cpu, board)}).json()
    by_id = {i["component"]["id"]: i for i in body["items"]}
    assert by_id[good.id]["compatible"] is True
    assert by_id[old_cpu.id]["compatible"] is False


def test_recommendations_for_empty_build_and_filters(client, make_component) -> None:
    a = make_component("gpu", brand="MSI", model="RTX 4070", prices={"dns": 60000})
    b = make_component("gpu", brand="Palit", model="RTX 4060", prices={"dns": 35000})
    body = client.post("/api/recommendations", json={"category": "gpu", "items": []}).json()
    assert [i["component"]["id"] for i in body["items"]] == [b.id, a.id]
    assert all(i["compatible"] for i in body["items"])
    assert [
        i["component"]["id"]
        for i in client.post(
            "/api/recommendations", json={"category": "gpu", "items": [], "brands": ["msi"]}
        ).json()["items"]
    ] == [a.id]
    assert [
        i["component"]["id"]
        for i in client.post(
            "/api/recommendations", json={"category": "gpu", "items": [], "q": "4060"}
        ).json()["items"]
    ] == [b.id]
    paged = client.post(
        "/api/recommendations", json={"category": "gpu", "items": [], "limit": 1, "offset": 1}
    ).json()
    assert [i["component"]["id"] for i in paged["items"]] == [a.id] and paged["total"] == 2


def test_compat_check_is_fast(client, make_component) -> None:
    """Non-functional requirement: a compatibility check takes well under 1 second."""
    parts = [
        make_component(c) for c in ("cpu", "motherboard", "ram", "gpu", "psu", "case", "cooler", "storage")
    ]
    payload = items(*parts)
    client.post("/api/configurator/evaluate", json=payload)  # warm-up
    started = time.perf_counter()
    for _ in range(10):
        assert client.post("/api/configurator/evaluate", json=payload).status_code == 200
    average = (time.perf_counter() - started) / 10
    assert average < 1.0, f"evaluate took {average:.3f}s on average"
