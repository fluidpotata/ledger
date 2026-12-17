import hashlib
import os
import unittest
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pymongo import MongoClient

from test_app import PROFILES
from app import create_app
from migrate import initialize
from ledger_web import today


@unittest.skipUnless(os.getenv("TEST_MONGODB_URI"), "Set TEST_MONGODB_URI to a local replica set.")
class ApiTests(unittest.TestCase):
    def setUp(self):
        self.mongo = MongoClient(os.environ["TEST_MONGODB_URI"], serverSelectionTimeoutMS=5000)
        self.db = self.mongo[f"api_test_{uuid4().hex}"]
        self.addCleanup(self.mongo.close)
        self.addCleanup(self.mongo.drop_database, self.db.name)
        initialize(self.db)
        self.config = {"TESTING": True, "ACCOUNT_MODE": "individual", "PROFILES": PROFILES,
                       "SECRET_KEY": "testing-session-key-0000000000000000000000"}
        self.app = create_app(self.config, database=self.db)
        self.client = self.app.test_client()
        login = self.client.post("/api/v1/auth/login", json={
            "username": "alif", "password": "Alif testing passphrase",
        })
        self.assertEqual(login.status_code, 200, login.data)
        self.token = login.json["data"]["access_token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def write(self, path, payload, method="POST", key=None, client=None):
        return (client or self.client).open("/api/v1" + path, method=method, json=payload,
                headers={**self.headers, "Idempotency-Key": key or str(uuid4())})

    def wallet(self, slug, name, balance):
        result = self.write(f"/accounts/{slug}/wallets", {
            "name": name, "kind": "cash", "amount": balance, "details": "",
        })
        self.assertEqual(result.status_code, 200, result.data)
        return result.json["data"]["id"]

    def get(self, path, client=None):
        return (client or self.client).get("/api/v1" + path, headers=self.headers)

    def test_bearer_auth_revocation_and_json_errors(self):
        response = self.client.get("/api/v1/config")
        self.assertEqual(response.status_code, 401)
        self.assertIsNotNone(response.json["error"])
        self.assertNotIn(b"<html", response.data)
        self.assertEqual(self.get("/does-not-exist").status_code, 404)
        self.assertTrue(self.get("/does-not-exist").is_json)
        self.assertEqual(self.write("/config", {}).status_code, 405)
        self.assertTrue(self.write("/config", {}).is_json)
        stored = self.db.api_sessions.find_one()
        self.assertNotEqual(stored["_id"], self.token)
        self.assertEqual(stored["_id"], hashlib.sha256(self.token.encode()).hexdigest())
        self.assertNotIn("hash", self.get("/config").json["data"]["user"])
        self.assertEqual(self.write("/auth/logout", {}).status_code, 200)
        self.assertEqual(self.get("/config").status_code, 401)

    def test_expiry_enforced_before_ttl_cleanup(self):
        self.db.api_sessions.update_one({}, {"$set": {"expires_at": datetime.now(UTC)-timedelta(seconds=10)}})
        self.assertEqual(self.get("/config").status_code, 401)

    def test_wallet_goal_and_idempotent_money_operations(self):
        key = str(uuid4())
        payload = {"name": "Cash", "kind": "cash", "amount": "20000", "details": "Pocket"}
        for _ in range(2):
            response = self.write("/accounts/alif/wallets", payload, key=key)
            self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.db.wallets.count_documents({}), 1)
        cash = response.json["data"]["id"]
        self.wallet("alif", "Bank", "50000")
        goal = self.write("/accounts/alif/goals", {"name": "iPhone", "amount": "60000"}).json["data"]["id"]
        result = self.write(f"/accounts/alif/goals/{goal}/fund", {"method": "percent", "amount": "50", "wallet": "all"})
        self.assertEqual(result.status_code, 200, result.data)
        dashboard = self.get("/accounts/alif/dashboard").json["data"]
        self.assertEqual(dashboard["cash"]["available"], 3500000)
        self.assertEqual(dashboard["goals"][0]["reserved_minor"], 3500000)
        income = {"wallet": cash, "description": "Salary", "kind": "income",
                  "category": "Salary", "amount": "1000.25", "date": today().isoformat(), "details": ""}
        entry = self.write("/accounts/alif/entries", income).json["data"]["id"]
        activity = self.get("/accounts/alif/entries").json["data"]
        self.assertEqual(activity["items"][0]["id"], entry)
        delete_key = str(uuid4())
        for _ in range(2):
            result = self.write(f"/accounts/alif/entries/{entry}", {"revision": "1"}, "DELETE", delete_key)
            self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(self.get("/accounts/alif/dashboard").json["data"]["cash"]["total"], 7000000)
        self.assertEqual(self.write("/accounts/alif/wallets", {**payload, "amount": 100}).status_code, 400)
        result = self.write("/accounts/alif/entries", {**income, "amount": "999999", "kind": "expense", "category": "Groceries"})
        self.assertEqual(result.status_code, 422)
        self.assertIsNotNone(result.json["error"]["message"])

    def test_expected_receipt_and_internal_loan(self):
        cash = self.wallet("alif", "Cash", "20000")
        joined = self.wallet("joined", "Joined", "0")
        payload = {"wallet": cash, "description": "Expected", "kind": "income", "status": "expected",
                   "category": "Freelance", "amount": "500", "date": today().isoformat()}
        entry = self.write("/accounts/alif/entries", payload).json["data"]["id"]
        self.assertEqual(self.get("/accounts/alif/dashboard").json["data"]["cash"]["total"], 2000000)
        result = self.write(f"/accounts/alif/entries/{entry}/receive", {
            "wallet": cash, "revision": "1", "amount": "400", "date": today().isoformat(),
        })
        self.assertEqual(result.status_code, 200, result.data)
        result = self.write("/accounts/alif/loans", {
            "lender": "person1", "borrower": "shared", "source": cash, "destination": joined,
            "amount": "200", "purpose": "Loan", "date": today().isoformat(),
        })
        self.assertEqual(result.status_code, 200, result.data)
        loan = result.json["data"]["id"]
        result = self.write(f"/accounts/joined/loans/{loan}/repayments", {
            "source": joined, "destination": cash, "amount": "50", "date": today().isoformat(),
        })
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(self.get("/overview").json["data"]["cash"]["total"], 2040000)
        self.assertEqual(self.get("/accounts/joined/loans").json["data"]["items"][0]["outstanding_minor"], 15000)

    def test_joined_mode_and_cross_account_wallet_validation(self):
        foreign = self.wallet("alif", "Personal", "100")
        joined_app = create_app({**self.config, "ACCOUNT_MODE": "joined"}, database=self.db)
        client = joined_app.test_client()
        self.assertEqual([a["slug"] for a in self.get("/config", client).json["data"]["accounts"]], ["joined"])
        for path in ("/accounts/alif/dashboard", "/accounts/samira/wallets", "/accounts/joined/loans"):
            result = self.get(path, client)
            self.assertEqual(result.status_code, 404)
            self.assertTrue(result.is_json)
        result = self.write("/accounts/joined/entries", {
            "wallet": foreign, "description": "Attack", "kind": "expense",
            "category": "Groceries", "amount": "1", "date": today().isoformat(),
        }, client=client)
        self.assertEqual(result.status_code, 422)
        self.assertEqual(self.db.entries.count_documents({}), 0)


if __name__ == "__main__":
    unittest.main()
