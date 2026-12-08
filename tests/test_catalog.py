from __future__ import annotations


def ids(response) -> list[int]:
    assert response.status_code == 200, response.text
    return [c["id"] for c in response.json()["items"]]


def test_categories_with_counts(client, make_component) -> None:
    make_component("cpu")
    make_component("cpu")
    make_component("gpu")
    body = client.get("/api/categories").json()
    assert [c["code"] for c in body] == [
        "cpu",
        "motherboard",
        "ram",
        "gpu",
        "psu",
        "case",
        "cooler",
        "storage",
    ]
    counts = {c["code"]: c["components_count"] for c in body}
    assert counts["cpu"] == 2 and counts["gpu"] == 1 and counts["ram"] == 0
    assert body[0]["name"] == "Процессоры"


def test_component_card(client, make_component) -> None:
    cpu = make_component(
        "cpu",
        brand="AMD",
        model="Ryzen 5 7600",
        mpn="100-100001015BOX",
        prices={"dns": 20000, "citilink": 19000, "regard": (18000, False)},
    )
    body = client.get(f"/api/components/{cpu.id}").json()
    assert body["title"] == "AMD Ryzen 5 7600"
    assert body["specs"]["socket"] == "AM5"
    assert {o["store"] for o in body["offers"]} == {"dns", "citilink", "regard"}
    assert all("seller" not in o for o in body["offers"])
    # the cheapest IN-STOCK offer wins; the out-of-stock Regard price is ignored
    assert body["min_price"] == 19000 and body["min_price_store"] == "citilink"
    assert all(o["url"].startswith("https://") and "updated_at" in o for o in body["offers"])
    assert client.get("/api/components/999999").status_code == 404


def test_filter_by_category_brand_and_search(client, make_component) -> None:
    a = make_component("cpu", brand="AMD", model="Ryzen 7 7800X3D", mpn="100-100000910WOF")
    b = make_component("cpu", brand="Intel", model="Core i5-14600KF", mpn="BX8071514600KF")
    g = make_component("gpu", brand="MSI", model="GeForce RTX 4070 Ventus")

    assert set(ids(client.get("/api/components", params={"category": "cpu"}))) == {a.id, b.id}
    assert ids(client.get("/api/components", params={"brand": "amd"})) == [a.id]
    assert set(ids(client.get("/api/components", params={"brand": ["AMD", "MSI"]}))) == {a.id, g.id}
    assert ids(client.get("/api/components", params={"q": "ryzen 7800"})) == [a.id]
    assert ids(client.get("/api/components", params={"q": "bx8071514600kf"})) == [b.id]
    assert ids(client.get("/api/components", params={"q": "нет такого"})) == []
    assert client.get("/api/components", params={"category": "unknown"}).status_code == 422


def test_filter_by_price_and_stock_and_sort(client, make_component) -> None:
    cheap = make_component("gpu", model="A", prices={"dns": 30000})
    mid = make_component("gpu", model="B", prices={"dns": 60000, "citilink": 55000})
    top = make_component("gpu", model="C", prices={"dns": 150000})
    gone = make_component("gpu", model="D", prices={"dns": (40000, False)})

    assert ids(client.get("/api/components", params={"price_min": 50000, "price_max": 60000})) == [mid.id]
    assert ids(client.get("/api/components", params={"price_max": 30000})) == [cheap.id]
    assert gone.id not in ids(client.get("/api/components", params={"in_stock": True}))
    # parts without an in-stock price go last in both directions
    assert ids(client.get("/api/components", params={"sort": "price_asc"})) == [
        cheap.id,
        mid.id,
        top.id,
        gone.id,
    ]
    assert ids(client.get("/api/components", params={"sort": "price_desc"})) == [
        top.id,
        mid.id,
        cheap.id,
        gone.id,
    ]
    assert ids(client.get("/api/components", params={"sort": "name"})) == [cheap.id, mid.id, top.id, gone.id]


def test_filter_by_specs(client, make_component) -> None:
    am5 = make_component("cpu", socket="AM5")
    am4 = make_component("cpu", socket="AM4", mem_type=["DDR4"])
    intel = make_component("cpu", socket="LGA1700", mem_type=["DDR4", "DDR5"])

    assert ids(client.get("/api/components", params={"spec": "socket:AM4"})) == [am4.id]
    # same key = OR
    assert set(ids(client.get("/api/components", params={"spec": ["socket:AM4", "socket:AM5"]}))) == {
        am5.id,
        am4.id,
    }
    # list-valued spec: containment
    assert set(ids(client.get("/api/components", params={"spec": "mem_type:DDR4"}))) == {am4.id, intel.id}
    # different keys = AND
    assert ids(client.get("/api/components", params={"spec": ["mem_type:DDR4", "socket:LGA1700"]})) == [
        intel.id
    ]
    # numeric spec
    assert set(ids(client.get("/api/components", params={"spec": "tdp:105"}))) == {am5.id, am4.id, intel.id}
    assert client.get("/api/components", params={"spec": "broken"}).status_code == 422


def test_pagination(client, make_component) -> None:
    created = [make_component("storage", prices={"dns": 1000 + i}) for i in range(5)]
    first = client.get("/api/components", params={"page_size": 2}).json()
    assert first["total"] == 5 and first["page"] == 1 and len(first["items"]) == 2
    third = client.get("/api/components", params={"page_size": 2, "page": 3}).json()
    assert [c["id"] for c in third["items"]] == [created[4].id]
    assert client.get("/api/components", params={"page_size": 1000}).status_code == 422


def test_facets(client, make_component) -> None:
    make_component("cpu", brand="AMD", socket="AM5", prices={"dns": 20000})
    make_component("cpu", brand="AMD", socket="AM5", mem_type="DDR5", prices={"dns": 25000})
    make_component("cpu", brand="Intel", socket="LGA1700", mem_type=["DDR4", "DDR5"], prices={"dns": 35000})
    make_component("gpu", brand="MSI")
    body = client.get("/api/components/facets", params={"category": "cpu"}).json()
    assert body["brands"] == ["AMD", "Intel"]
    assert body["brand_counts"] == {"AMD": 2, "Intel": 1}
    assert body["price_min"] == 20000 and body["price_max"] == 35000
    by_key = {f["key"]: f for f in body["specs"]}
    assert by_key["socket"]["values"] == ["AM5", "LGA1700"]
    assert by_key["socket"]["counts"] == {"AM5": 2, "LGA1700": 1}
    assert by_key["socket"]["label"] == "Сокет"
    assert by_key["mem_type"]["values"] == ["DDR4", "DDR5"]
    # a list spec counts the component under each of its values
    assert by_key["mem_type"]["counts"] == {"DDR4": 1, "DDR5": 3}
    # without a category: brands of every category
    assert client.get("/api/components/facets").json()["brand_counts"] == {"AMD": 2, "Intel": 1, "MSI": 1}


def test_facet_counts_follow_other_filters(client, make_component) -> None:
    for _ in range(3):
        make_component("gpu", brand="KFA2", vram_gb=8)
    make_component("gpu", brand="KFA2", vram_gb=16)
    for _ in range(2):
        make_component("gpu", brand="MSI", vram_gb=16)

    def facets(**params):
        body = client.get("/api/components/facets", params={"category": "gpu", **params}).json()
        return body["brand_counts"], {f["key"]: f for f in body["specs"]}["vram_gb"]

    brands, vram = facets()
    assert brands == {"KFA2": 4, "MSI": 2}
    assert vram["counts"] == {"8": 3, "16": 3}

    # a brand selected: brand counts stay whole, memory counts are for that brand
    brands, vram = facets(brand="KFA2")
    assert brands == {"KFA2": 4, "MSI": 2}
    assert vram["values"] == ["8", "16"] and vram["counts"] == {"8": 3, "16": 1}

    # memory selected: brand counts narrow, memory counts stay whole
    brands, vram = facets(spec="vram_gb:16")
    assert brands == {"KFA2": 1, "MSI": 2}
    assert vram["counts"] == {"8": 3, "16": 3}

    # both, plus a value that leaves a brand empty: it stays listed with 0
    brands, vram = facets(brand="MSI", spec="vram_gb:8")
    assert brands == {"KFA2": 3, "MSI": 0}
    assert vram["counts"] == {"8": 0, "16": 2}
    assert client.get("/api/components/facets", params={"spec": "broken"}).status_code == 422


def test_regard_price_is_an_ordinary_store_price(client, make_component) -> None:
    """Regard is a regular retailer: no marketplace rules, a price far from DNS is still shown."""
    cheap = make_component("ram", prices={"dns": 10000, "citilink": 10500, "regard": 6000})
    alone = make_component("ram", prices={"regard": 4000})
    body = client.get(f"/api/components/{cheap.id}").json()
    assert [o["store"] for o in body["offers"]] == ["citilink", "dns", "regard"]
    assert body["min_price"] == 6000 and body["min_price_store"] == "regard"
    # the catalogue price filter uses the same visible prices
    assert set(ids(client.get("/api/components", params={"category": "ram", "price_max": 7000}))) == {
        cheap.id,
        alone.id,
    }


def test_demo_prices_are_hidden(client, make_component, db) -> None:
    part = make_component("ram", prices={"dns": 9000, "citilink": 5000})
    next(o for o in part.offers if o.store == "citilink").is_demo = True  # a seed placeholder
    db.commit()
    body = client.get(f"/api/components/{part.id}").json()
    assert [o["store"] for o in body["offers"]] == ["dns"]
    assert body["min_price"] == 9000 and body["min_price_store"] == "dns"
    assert ids(client.get("/api/components", params={"price_max": 6000})) == []
