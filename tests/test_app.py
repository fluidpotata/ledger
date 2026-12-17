"""Run against a local MongoDB replica set using TEST_MONGODB_URI."""
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from bson import ObjectId
from pymongo import MongoClient
from werkzeug.security import generate_password_hash

PROFILES = {
    "person1": {"id": "person1", "name": "Alif", "username": "alif", "hash": generate_password_hash("Alif testing passphrase")},
    "person2": {"id": "person2", "name": "Samira", "username": "samira", "hash": generate_password_hash("Samira testing passphrase")},
}
for key, value in {
    "SECRET_KEY": "testing-session-key-0000000000000000000000",
    "MONGODB_URI": os.getenv("TEST_MONGODB_URI", "mongodb://127.0.0.1:27017/"),
    **{f"PERSON{i}_{suffix}": PROFILES[key][field]
       for i, key in enumerate(PROFILES, 1)
       for suffix, field in (("NAME", "name"), ("USERNAME", "username"), ("PASSWORD_HASH", "hash"))},
}.items():
    os.environ.setdefault(key, value)

from app import create_app
from ledger_web import today
from migrate import initialize
import money


def hidden(response, name):
    match = re.search(f'name="{name}" value="([^"]+)"', response.get_data(as_text=True))
    if not match:
        raise AssertionError(f"Missing {name} in {response.status_code} response")
    return match.group(1)


@unittest.skipUnless(os.getenv("TEST_MONGODB_URI"), "Set TEST_MONGODB_URI to a MongoDB replica set.")
class WalletTests(unittest.TestCase):
    def setUp(self):
        self.mongo = MongoClient(os.environ["TEST_MONGODB_URI"], serverSelectionTimeoutMS=5000)
        self.db_name = f"wallet_test_{uuid4().hex}"
        self.db = self.mongo[self.db_name]
        self.addCleanup(self.mongo.close)
        self.addCleanup(self.mongo.drop_database, self.db_name)
        initialize(self.db)
        self.app = create_app({"TESTING": True, "ACCOUNT_MODE": "individual", "PROFILES": PROFILES,
                               "SECRET_KEY": "testing-session-key-0000000000000000000000"}, database=self.db)
        self.client = self.app.test_client()
        self.login(self.client)

    def login(self, client):
        form = client.get("/login")
        response = client.post("/login", data={
            "csrf_token": hidden(form, "csrf_token"), "username": "alif", "password": "Alif testing passphrase",
        })
        self.assertEqual(response.status_code, 303)

    def submit(self, path, values, *, client=None):
        client = client or self.client
        form = client.get(path)
        self.assertEqual(form.status_code, 200, form.data)
        data = {**values, "csrf_token": hidden(form, "csrf_token"), "op_id": hidden(form, "op_id")}
        response = client.post(path, data=data)
        return response, data

    def run_money(self, action, values, callback, op_id=None):
        return money.operation(self.db, str(op_id or ObjectId()), "person1", action, values, callback)

    def new_wallet(self, ledger, name, balance, kind="cash"):
        values = {"name": name, "kind": kind, "amount": balance}
        result = self.run_money("wallet", values, lambda s, oid: money.create_wallet(self.db, ledger, values, s, oid))
        return self.db.wallets.find_one({"_id": ObjectId(result)})

    def new_goal(self, ledger="person1", name="iPhone", cost="60000"):
        values = {"name": name, "amount": cost}
        result = self.run_money("goal", values, lambda s, oid: money.create_goal(self.db, ledger, values, s, oid))
        return ObjectId(result)

    def fund(self, goal, amount="50", method="percent", wallet="all"):
        values = {"amount": amount, "method": method, "wallet": wallet}
        return self.run_money("fund", values, lambda s, oid: money.fund_goal(self.db, "person1", goal, values, s, oid))

    def test_example_percentage_funding_and_wallet_availability(self):
        cash = self.new_wallet("person1", "Cash", "20000")
        bank = self.new_wallet("person1", "Bank", "50000", "bank")
        goal = self.new_goal()
        self.fund(goal)
        snapshot = money.snapshot(list(self.db.wallets.find({})))
        self.assertEqual(snapshot, {"total": 7000000, "reserved": 3500000, "available": 3500000,
                                    "liquid": 2000000, "stashed": 5000000})
        self.assertEqual(self.db.wallets.find_one({"_id":cash["_id"]})["reserved_minor"], 1000000)
        self.assertEqual(self.db.wallets.find_one({"_id":bank["_id"]})["reserved_minor"], 2500000)
        self.fund(goal, amount="2000", method="fixed", wallet=str(cash["_id"]))
        self.assertEqual(self.db.wallets.find_one({"_id":cash["_id"]})["reserved_minor"], 1200000)
        second = self.new_goal(name="Travel", cost="50000")
        with self.assertRaises(ValueError):
            self.fund(second, amount="40000", method="fixed")
        self.assertEqual(self.db.goals.find_one({"_id":second})["allocations"], {})

    def test_atomic_lending_repayment_and_reserved_funds(self):
        cash = self.new_wallet("person1", "Cash", "20000")
        joined = self.new_wallet("shared", "Joined cash", "0")
        self.fund(self.new_goal(cost="20000"), "15000", "fixed")
        values = {"lender": "person1", "borrower": "shared", "source":str(cash["_id"]),
                  "destination":str(joined["_id"]), "amount":"6000", "purpose":"Shopping",
                  "date":today().isoformat()}
        create = lambda s, oid: money.create_loan(self.db, ("person1","person2","shared"), values,s,oid,"person1")
        with self.assertRaises(ValueError):
            self.run_money("loan", values, create)
        self.assertEqual(self.db.wallets.find_one({"_id":joined["_id"]})["balance_minor"],0)
        self.assertEqual(self.db.loans.count_documents({}),0)
        values["amount"]="4000"
        loan = self.run_money("loan", values, create)
        self.assertEqual(money.snapshot(list(self.db.wallets.find({})))["total"],2000000)
        pay = {"source":str(joined["_id"]), "destination":str(cash["_id"]),
               "amount":"1000", "date":today().isoformat()}
        oid=ObjectId()
        for _ in range(2):
            self.run_money("repay", pay, lambda s, op: money.repay_loan(
                self.db,("person1","person2","shared"),loan,pay,s,op,"person1"), oid)
        self.assertEqual(self.db.loans.find_one()["outstanding_minor"],300000)
        self.assertEqual(self.db.wallets.find_one({"_id":joined["_id"]})["balance_minor"],300000)
        self.assertEqual(self.db.entries.count_documents({}),0)

    def test_concurrent_targets_cannot_overreserve(self):
        self.new_wallet("person1", "Cash", "100")
        goals = [self.new_goal(name=name,cost="100") for name in ("One","Two")]
        def reserve(goal):
            try:
                self.fund(goal,"80","fixed")
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(reserve,goals))
        self.assertEqual(sum(results),1)
        self.assertEqual(self.db.wallets.find_one()["reserved_minor"],8000)

    def test_expected_income_receipt_is_idempotent_and_funds_usable(self):
        wallet=self.new_wallet("person1","Cash","100")
        values={"description":"Contract", "wallet":str(wallet["_id"]), "kind":"income",
                "category":"Freelance","amount":"250","date":today().isoformat(),"details":"Invoice 123"}
        entry=self.run_money("expected",values, lambda s,oid:money.post_entry(self.db,"person1",values,s,oid,"person1",expected=True))
        self.assertEqual(self.db.wallets.find_one()["balance_minor"],10000)
        receipt={"action":"receive","revision":"1","wallet":str(wallet["_id"]),"date":today().isoformat(),"amount":"240"}
        oid=ObjectId()
        for _ in range(2):
            self.run_money("receive",receipt,lambda s,op:money.entry_change(self.db,"person1",entry,receipt,s,op),oid)
        self.assertEqual(self.db.wallets.find_one()["balance_minor"],34000)
        self.assertEqual(self.db.entries.count_documents({}),1)
        self.assertEqual(self.db.entries.find_one()["status"],"posted")

    def test_target_spend_and_release(self):
        cash=self.new_wallet("person1","Cash","1000")
        goal=self.new_goal(cost="500")
        self.fund(goal,"500","fixed")
        spending={"action":"spend","wallet":str(cash["_id"]),"amount":"200","category":"Shopping"}
        self.run_money("spend",spending,lambda s,op:money.use_goal(self.db,"person1",goal,spending,s,op,"person1"))
        self.assertEqual(money.snapshot(list(self.db.wallets.find({})))["available"],50000)
        release={"action":"release","amount":"100"}
        self.run_money("release",release,lambda s,op:money.use_goal(self.db,"person1",goal,release,s,op,"person1"))
        snap=money.snapshot(list(self.db.wallets.find({})))
        self.assertEqual((snap["total"],snap["reserved"],snap["available"]),(80000,20000,60000))
        self.assertEqual(self.db.goals.find_one()["spent_minor"],20000)

    def test_modes_themes_and_normal_form_routes(self):
        for slug,color in (("alif","green"),("samira","pink"),("joined","blue")):
            page=self.client.get(f"/account/{slug}")
            self.assertEqual(page.status_code,200)
            self.assertIn(f"theme-{color}".encode(),page.data)
            self.assertIn(b'aria-label="Choose account"',page.data)
        response,data=self.submit("/account/alif/new/wallet",{"name":"Pocket","kind":"cash","amount":"20000","details":"Cash at home"})
        self.assertEqual(response.status_code,303)
        self.assertEqual(self.client.post("/account/alif/new/wallet",data=data).status_code,303)
        self.assertEqual(self.db.wallets.count_documents({}),1)
        for tab in ("wallets","goals","activity","expected","loans","details"):
            self.assertEqual(self.client.get(f"/account/alif?tab={tab}").status_code,200)
        self.assertEqual(self.client.get("/account/alif/new/goal").status_code,200)
        self.assertEqual(self.client.get("/combined").status_code,200)
        self.assertEqual(self.client.post("/account/alif/new/wallet",data={"name":"bad"}).status_code,400)
        joined_app=create_app({"TESTING":True,"ACCOUNT_MODE":"joined","PROFILES":PROFILES,
                              "SECRET_KEY":"testing-session-key-0000000000000000000000"},database=self.db)
        client=joined_app.test_client()
        self.login(client)
        page=client.get("/account/joined")
        self.assertNotIn(b'aria-label="Choose account"',page.data)
        self.assertNotIn(b'class="sidebar"',page.data)
        self.assertIn(b"theme-blue",page.data)
        for route in ("/account/alif","/account/samira","/combined","/account/joined/borrow",
                      "/account/joined?tab=loans","/account/alif/new/wallet"):
            self.assertEqual(client.get(route).status_code,404,route)
        token=hidden(page,"csrf_token")
        result=client.post("/account/alif/new/wallet",data={"csrf_token":token})
        self.assertEqual(result.status_code,404)
        response,_=self.submit("/account/joined/new/wallet",{"name":"Shared MFS","kind":"mfs","amount":"500"},client=client)
        self.assertEqual(response.status_code,303)

    def test_full_target_and_borrowing_form_flow(self):
        cash=self.new_wallet("person1","Cash","20000")
        self.new_wallet("person1","Bank","50000","bank")
        joined=self.new_wallet("shared","Joined cash","0")
        response,_=self.submit("/account/alif/new/goal",{"name":"iPhone","amount":"60000","details":"Phone fund"})
        self.assertEqual(response.status_code,303)
        goal=self.db.goals.find_one()
        url=f"/account/alif/target/{goal['_id']}"
        response,_=self.submit(f"{url}/fund",{"method":"percent","amount":"50","wallet":"all"})
        self.assertEqual(response.status_code,303)
        page=self.client.get("/account/alif?tab=goals").get_data(as_text=True)
        self.assertIn("৳35,000.00",page)
        self.assertIn("iPhone",page)
        response,_=self.submit("/account/alif/borrow",{
            "lender":"person1","borrower":"shared","source":str(cash["_id"]),
            "destination":str(joined["_id"]),"purpose":"Dinner","amount":"500",
            "date":today().isoformat(),"details":"Borrowed from cash",
        })
        self.assertEqual(response.status_code,303)
        loan=self.db.loans.find_one()
        self.assertEqual(self.client.get("/account/joined?tab=loans").status_code,200)
        response,_=self.submit(f"/account/joined/loan/{loan['_id']}/repay",{
            "source":str(joined["_id"]),"destination":str(cash["_id"]),
            "amount":"200","date":today().isoformat(),
        })
        self.assertEqual(response.status_code,303)
        self.assertEqual(self.db.loans.find_one()["outstanding_minor"],30000)
        response,_=self.submit("/account/alif/new/expected",{
            "description":"Freelancing","wallet":str(cash["_id"]),"amount":"1200",
            "date":today().isoformat(),"category":"Freelance","kind":"income",
        })
        self.assertEqual(response.status_code,303)
        entry=self.db.entries.find_one()
        response,_=self.submit(f"/account/alif/entry/{entry['_id']}/receive",{
            "wallet":str(cash["_id"]),"amount":"1000","date":today().isoformat(),"revision":"1",
        })
        self.assertEqual(response.status_code,303)
        entry=self.db.entries.find_one()
        # Existing income can be annotated after some of its money is reserved or spent.
        response,_=self.submit(f"/account/alif/entry/{entry['_id']}/entry-edit",{
            "wallet":str(cash["_id"]),"amount":"1000","date":today().isoformat(),"revision":"2",
            "description":"Freelancing","category":"Freelance","kind":"income","details":"Received invoice",
        })
        self.assertEqual(response.status_code,303)
        for tab in ("overview","goals","wallets","expected","activity","loans","details"):
            self.assertEqual(self.client.get(f"/account/alif?tab={tab}").status_code,200,tab)

    def test_migration_preserves_legacy_cash_reserves_and_is_repeatable(self):
        db=self.mongo[f"wallet_legacy_{uuid4().hex}"]
        self.addCleanup(self.mongo.drop_database,db.name)
        db.entries.insert_one({"ledger":"person1","kind":"income","category":"Salary","amount_minor":50000,
                               "description":"Salary","date":"2026-10-01","revision":1})
        db.opening_balances.insert_one({"_id":"person1","amount_minor":10000})
        db.reserves.insert_one({"ledger":"person1","purpose":"Phone","amount_minor":20000})
        db.loans.insert_one({"lender":"person1","borrower":"shared","amount_minor":5000,"outstanding_minor":3000,
                             "purpose":"Legacy loan","date":"2026-10-02","repayments":[]})
        initialize(db)
        initialize(db)
        self.assertEqual(db.wallets.count_documents({}),2)
        self.assertEqual(money.snapshot(list(db.wallets.find({"ledger":"person1"})))["total"],57000)
        self.assertEqual(money.snapshot(list(db.wallets.find({})))["total"],60000)
        self.assertEqual(db.goals.count_documents({}),1)
        self.assertEqual(db.wallets.find_one({"ledger":"person1"})["reserved_minor"],20000)
        self.assertIn("wallet_id",db.entries.find_one())
        self.assertIsNotNone(db.loans.find_one()["borrower_wallet"])


if __name__=="__main__":
    unittest.main()
