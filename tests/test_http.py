import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from memberops.app import create_app
from memberops.chat import handle_command


class HttpTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.app = create_app({"TESTING": True, "DATABASE": Path(temporary.name) / "demo.sqlite3"})
        self.client = self.app.test_client()
        self.token = self.client.get("/api/session").get_json()["csrf_token"]

    def post(self, path, **data):
        return self.client.post(path, json=data, headers={"X-CSRF-Token": self.token})

    def test_pages_and_reports(self):
        for path in ["/", "/store"]:
            self.assertIn(b"MemberOps", self.client.get(path).data)
        report = self.client.get("/reports/sales.csv")
        self.assertEqual(report.mimetype, "text/csv")
        self.assertIn(b"date,customer_id,amount_minor", report.data)
        self.assertTrue(self.client.get("/api/insights").get_json()["forecast"]["points"])

    def test_mutations_require_same_session_token(self):
        self.assertEqual(self.client.post("/customers", json={"name": "Example"}).status_code, 403)
        with self.app.test_client() as second:
            second.get("/api/session")
            response = second.post("/customers", json={"name": "Example"}, headers={"X-CSRF-Token": self.token})
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get("/", headers={"Host": "foreign.example"}).status_code, 400)

    def test_plan_customer_and_checkout_form(self):
        plan = self.post("/plans", name="Trial class", duration_days=14, amount_minor=1100)
        self.assertEqual(plan.status_code, 201)
        member = self.post("/customers", name="Example Member").get_json()
        form = {
            "customer_id": member["id"], "plan_id": plan.get_json()["id"],
            "return_to": "store", "request_id": "sample-order", "csrf_token": self.token,
        }
        result = self.client.post("/orders", data=form)
        self.assertEqual(result.status_code, 303)
        self.assertIn("/store?order=", result.headers["Location"])
        self.assertEqual(self.client.get(result.headers["Location"]).status_code, 200)

    def test_conflict_and_validation_have_stable_statuses(self):
        plans = self.client.get("/api/plans").get_json()
        customers = self.client.get("/api/customers").get_json()
        data = {"customer_id": customers[0]["id"], "plan_id": plans[0]["id"], "request_id": "conflict-example"}
        order = self.post("/orders", **data).get_json()
        self.assertEqual(self.post("/orders", **{**data, "plan_id": plans[1]["id"]}).status_code, 409)
        self.assertEqual(self.post(f"/orders/{order['id']}/payment", event_id="example", amount_minor=True).status_code, 400)
        self.assertEqual(self.post("/subscriptions/987654/renew", request_id="missing-example").status_code, 404)

    def test_chat_checkout_uses_the_same_store(self):
        ops = self.app.extensions["memberops"]
        plan = handle_command(ops, "/plans")[0]
        customer = handle_command(ops, '/account "Example Member"')
        order = handle_command(ops, f"/buy {customer['id']} {plan['id']} chat-example")
        paid = handle_command(ops, f"/pay {order['id']} chat-example")
        self.assertEqual(paid["status"], "paid")
        self.assertTrue(handle_command(ops, f"/status {customer['id']}"))
        self.assertTrue(any(item["id"] == order["id"] for item in self.client.get("/api/orders").get_json()))
