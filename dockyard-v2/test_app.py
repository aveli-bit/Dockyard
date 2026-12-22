import json
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from app import make_server


@pytest.fixture
def base_url():
    with make_server(port=0) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join(timeout=5)


def request(base, path, *, key=None, sku="A", quantity=3):
    headers = {"Idempotency-Key": key, "Content-Type": "application/json"} if key else {}
    body = json.dumps({"sku": sku, "quantity": quantity}).encode() if key else None
    try:
        response = urlopen(Request(base + path, data=body, headers=headers), timeout=5)
    except HTTPError as error:
        response = error
    with response:
        return response.code, json.load(response)


def test_healthz(base_url):
    assert request(base_url, "/healthz") == (200, {"status": "ok"})


def test_same_key_same_payload(base_url):
    first = request(base_url, "/reservations", key="K")
    assert first[0] == 201
    assert request(base_url, "/reservations", key="K") == first
    assert request(base_url, "/stock/A")[1]["remaining"] == 7


@pytest.mark.parametrize("sku,quantity", [("A", 4), ("B", 3)])
def test_conflict_leaves_stock_unchanged(base_url, sku, quantity):
    first = request(base_url, "/reservations", key="K")
    assert first[0] == 201
    assert request(base_url, "/reservations", key="K", sku=sku, quantity=quantity) == (
        409, {"error": "idempotency_conflict"}
    )
    assert request(base_url, "/stock/A")[1]["remaining"] == 7
    assert request(base_url, "/stock/B")[1]["remaining"] == 6
    assert request(base_url, "/reservations", key="K") == first


def test_new_key_applies_independent_reservation(base_url):
    first = request(base_url, "/reservations", key="K")
    second = request(base_url, "/reservations", key="K2")
    assert first[0] == second[0] == 201
    assert first[1]["reservation_id"] != second[1]["reservation_id"]
    assert request(base_url, "/stock/A")[1]["remaining"] == 4

from app import Inventory


def post(base, path, payload, key=None):
    req = Request(
        base + path, data=json.dumps(payload).encode(),
        headers={"Idempotency-Key": key} if key else {},
    )
    try:
        response = urlopen(req, timeout=5)
    except HTTPError as error:
        response = error
    with response:
        return response.code, json.load(response)


@pytest.mark.parametrize("change", [{"dock": "B"}, {"ship": "T"}, {"quantity": 4}])
def test_v1_http_each_payload_field(base_url, change):
    url = "/reservations"
    data = {"dock": "A", "ship": "S", "quantity": 3}
    first = post(base_url, url, data, "K")
    assert first[0] == 201
    assert post(base_url, url, data, "K") == first
    assert post(base_url, url, data | change, "K") == (409, {"error": "idempotency_conflict"})
    assert request(base_url, "/stock/A")[1]["remaining"] == 7
    assert request(base_url, "/stock/B")[1]["remaining"] == 6


def test_v1_service_ship_conflict():
    inventory = Inventory()
    first = inventory.reserve("K", "A", 3, "S")
    assert first[0] == 201
    assert inventory.reserve("K", "A", 3, "S") == first
    assert inventory.reserve("K", "A", 3, "T") == (409, {"error": "idempotency_conflict"})
    assert inventory.stock == {"A": 7, "B": 6}


def test_v1_http_refusal_key_available(base_url):
    data = {"dock": "A", "ship": "S", "quantity": 11}
    assert post(base_url, "/reservations", data, "K") == (409, {"error": "insufficient_stock"})
    assert request(base_url, "/stock/A")[1]["remaining"] == 10
    assert post(base_url, "/reservations", data | {"quantity": 2}, "K")[0] == 201
    assert request(base_url, "/stock/A")[1]["remaining"] == 8


def test_v2_http_cancel_and_rebook(base_url):
    data = {"dock": "A", "ship": "S", "quantity": 3}
    path = "/reservations"
    status, reservation = post(base_url, path, data, "K")
    assert status == 201
    reservation_id = reservation["reservation_id"]
    cancel_path = f"{path}/{reservation_id}/cancel"
    assert post(base_url, f"{path}/999/cancel", {})[0] == 404
    assert request(base_url, "/stock/A")[1]["remaining"] == 7
    for _ in range(2):
        assert post(base_url, cancel_path, {}) == (200, {"reservation_id": reservation_id, "status": "cancelled"})
        assert request(base_url, "/stock/A")[1]["remaining"] == 10
    assert post(base_url, path, data, "K") == (409, {"error": "idempotency_conflict"})
    assert request(base_url, "/stock/A")[1]["remaining"] == 10
    status, rebooked = post(base_url, path, data, "K2")
    assert status == 201
    assert rebooked["reservation_id"] != reservation_id
    assert request(base_url, "/stock/A")[1]["remaining"] == 7
    assert post(base_url, cancel_path, {})[0] == 200
    assert request(base_url, "/stock/A")[1]["remaining"] == 7


def test_v2_service_parallel_cancel():
    from concurrent.futures import ThreadPoolExecutor

    inventory = Inventory()
    status, reservation = inventory.reserve("K", "A", 3, "S")
    assert status == 201
    reservation_id = reservation["reservation_id"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(inventory.cancel, [reservation_id] * 8))
    assert all(result == (200, {"reservation_id": reservation_id, "status": "cancelled"}) for result in results)
    assert inventory.stock == {"A": 10, "B": 6}
    assert inventory.cancel(999)[0] == 404
