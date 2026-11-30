"""Exercise a real MemberOps HTTP server in a disposable demo database."""

import json
import sys
from http.cookiejar import CookieJar
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import uuid4


def verify(base_url):
    http = build_opener(HTTPCookieProcessor(CookieJar()))

    def read(path):
        with http.open(base_url + path, timeout=10) as response:
            return response.read()

    def get(path):
        return json.loads(read(path))

    token = get("/api/session")["csrf_token"]

    def post(path, **data):
        request = Request(
            base_url + path,
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", "X-CSRF-Token": token},
        )
        with http.open(request, timeout=10) as response:
            return json.load(response)

    assert get("/health") == {"status": "ready"}
    assert b"MemberOps" in read("/") and b"MemberOps" in read("/store")
    plan = get("/api/plans")[0]
    trace = uuid4().hex
    customer = post("/customers", name="Smoke Test Member")
    resource = {"customer_id": customer["id"], "plan_id": plan["id"], "request_id": trace}
    order = post("/orders", **resource)
    assert order["id"] == post("/orders", **resource)["id"]
    payment = {"event_id": trace, "amount_minor": order["amount_minor"], "currency": order["currency"]}
    order_path = f"/orders/{order['id']}/payment"
    paid = post(order_path, **payment)
    assert paid["status"] == "paid"
    assert post(order_path, **payment)["subscription_id"] == paid["subscription_id"]
    subscription = paid["subscription_id"]
    renewal = post(f"/subscriptions/{subscription}/renew", request_id=trace)
    assert post("/jobs/run")["applied"] >= 1
    assert any(job["id"] == renewal["id"] and job["status"] == "applied" for job in get("/api/jobs"))
    assert get("/api/insights")["forecast"]["points"]
    assert b"date,customer_id,amount_minor" in read("/reports/sales.csv")
    print("Storefront, dashboard, checkout, payment replay, renewal, analytics, and export verified.")


if __name__ == "__main__":
    verify((sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/"))
