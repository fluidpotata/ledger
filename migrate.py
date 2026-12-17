"""Upgrade existing ledgers into the wallet model without changing document IDs."""
from bson import ObjectId
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from money import SCHEMA


def initialize(db):
    for name in ("settings", "wallets", "goals", "operations", "entries", "loans",
                 "movements", "budgets", "account_details", "login_attempts", "api_sessions"):
        if name not in db.list_collection_names():
            db.create_collection(name)
    db.api_sessions.create_index("expires_at", expireAfterSeconds=0)
    db.wallets.create_index("ledger")
    db.goals.create_index("ledger")
    db.entries.create_index([("ledger", 1), ("date", -1), ("_id", -1)])
    db.movements.create_index([("ledgers", 1), ("date", -1)])
    db.login_attempts.create_index("expires_at", expireAfterSeconds=0)
    db.loans.create_index("lender")
    db.loans.create_index("borrower")

    def migrate(session):
        if db.settings.find_one({"_id": "wallet_schema", "version": SCHEMA}, session=session):
            return
        ids = {}
        for key in ("person1", "person2", "shared"):
            entries = list(db.entries.find({"ledger": key}, session=session))
            opening = db.opening_balances.find_one({"_id": key}, session=session)
            balance = opening["amount_minor"] if opening else 0
            for entry in entries:
                if entry.get("status") != "expected":
                    balance += entry["amount_minor"] * (1 if entry["kind"] == "income" else -1)
            for loan in db.loans.find({"$or": [{"lender": key}, {"borrower": key}]}, session=session):
                balance += loan["outstanding_minor"] * (1 if loan["borrower"] == key else -1)
            reserves = list(db.reserves.find({"ledger": key}, session=session))
            if not entries and not opening and not reserves and not balance:
                continue
            wallet_id = ObjectId()
            ids[key] = wallet_id
            reserved = sum(row["amount_minor"] for row in reserves)
            db.wallets.insert_one({
                "_id": wallet_id, "ledger": key, "name": "Imported cash", "kind": "cash",
                "balance_minor": balance, "reserved_minor": reserved,
                "details": "Balance and reserves carried over from the previous version.",
            }, session=session)
            db.entries.update_many({"ledger": key}, {"$set": {"wallet_id": wallet_id}}, session=session)
            for reserve in reserves:
                db.goals.insert_one({
                    "_id": reserve["_id"], "ledger": key, "name": reserve["purpose"],
                    "target_minor": reserve["amount_minor"], "spent_minor": 0,
                    "allocations": {str(wallet_id): reserve["amount_minor"]},
                    "details": "Imported reserve", "due_date": "",
                }, session=session)
        for loan in db.loans.find({}, session=session):
            db.loans.update_one({"_id": loan["_id"]}, {"$set": {
                "lender_wallet": ids.get(loan["lender"]), "borrower_wallet": ids.get(loan["borrower"]),
            }}, session=session)
        db.settings.replace_one(
            {"_id": "wallet_schema"}, {"_id": "wallet_schema", "version": SCHEMA}, upsert=True, session=session,
        )
    with db.client.start_session() as session:
        session.with_transaction(
            migrate, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
        )
