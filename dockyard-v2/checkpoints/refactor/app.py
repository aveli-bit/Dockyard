import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock


class Inventory:
    def __init__(self):
        self.stock = {"A": 10, "B": 6}
        self.operations = {}
        self.by_id = {}
        self.cancelled = set()
        self.lock = Lock()

    def remaining(self, sku):
        with self.lock:
            return self.stock.get(sku)

    def reserve(self, key, sku, quantity, ship=None):
        with self.lock:
            payload = (sku, ship, quantity)
            if key in self.operations:
                original, result = self.operations[key]
                if original == payload and result["reservation_id"] not in self.cancelled:
                    return 201, result.copy()
                return 409, {"error": "idempotency_conflict"}
            if sku not in self.stock:
                return 404, {"error": "unknown_sku"}
            if quantity > self.stock[sku]:
                return 409, {"error": "insufficient_stock"}
            self.stock[sku] -= quantity
            result = {"reservation_id": len(self.operations) + 1, "sku": sku,
                      "quantity": quantity, "remaining": self.stock[sku]}
            self.operations[key] = (payload, result)
            self.by_id[result["reservation_id"]] = result
            return 201, result.copy()

    def cancel(self, reservation_id):
        with self.lock:
            result = self.by_id.get(reservation_id)
            if result is None:
                return 404, {"error": "not_found"}
            if reservation_id not in self.cancelled:
                self.stock[result["sku"]] += result["quantity"]
                self.cancelled.add(reservation_id)
            return 200, {"reservation_id": reservation_id, "status": "cancelled"}


def make_server(host="127.0.0.1", port=8080):
    inventory = Inventory()

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, value):
            data = json.dumps(value).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/healthz":
                return self.respond(200, {"status": "ok"})
            if self.path.startswith("/stock/"):
                sku = self.path.removeprefix("/stock/")
                stock = inventory.remaining(sku)
                if stock is not None:
                    return self.respond(200, {"sku": sku, "remaining": stock})
            self.respond(404, {"error": "not_found"})

        def do_POST(self):
            parts = self.path.split("/")
            if len(parts) == 4 and parts[1] == "reservations" and parts[3] == "cancel":
                try:
                    reservation_id = int(parts[2])
                except ValueError:
                    return self.respond(404, {"error": "not_found"})
                return self.respond(*inventory.cancel(reservation_id))
            if self.path != "/reservations":
                return self.respond(404, {"error": "not_found"})
            key = self.headers.get("Idempotency-Key", "").strip()
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096:
                    raise ValueError("invalid length")
                payload = json.loads(self.rfile.read(length))
                sku = payload.get("dock", payload.get("sku"))
                quantity = payload["quantity"]
                ship = payload.get("ship")
                if ("dock" in payload and not ship) or ("ship" in payload and not isinstance(ship, str)):
                    raise ValueError("invalid ship")
                if "dock" in payload and payload.get("sku", sku) != sku:
                    raise ValueError("ambiguous dock")
                if not key or not isinstance(sku, str) or type(quantity) is not int or quantity <= 0:
                    raise ValueError("invalid reservation")
            except (ValueError, KeyError, TypeError):
                return self.respond(400, {"error": "invalid_request"})
            self.respond(*inventory.reserve(key, sku, quantity, ship))

    return ThreadingHTTPServer((host, port), Handler)


if __name__ == "__main__":
    with make_server() as server:
        server.serve_forever()
