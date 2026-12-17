"""Atomic wallet, savings target, and loan operations."""
import hashlib
import json
from decimal import Decimal, InvalidOperation

from bson import ObjectId
from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from finance import entry_fields, parse_amount, parse_date
from ledger_web import document_id, today

WALLET_KINDS = {"cash": "Liquid cash", "bank": "Bank", "mfs": "MFS", "card": "Card", "other": "Other"}
SCHEMA = 3


def text(value, label, limit=100, *, required=True):
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise ValueError(f"Enter {label.lower()} using {'1–' if required else 'up to '}{limit} characters.")
    return value


def amount(value, *, zero=False):
    return parse_amount(value.strip(), allow_zero=zero)


def operation(db, op_id, actor, action, values, callback):
    """Persist a form operation exactly once, including all balance changes."""
    op_id = document_id(op_id)
    fingerprint = hashlib.sha256(json.dumps(
        [actor, action, values], sort_keys=True, default=str,
    ).encode()).hexdigest()

    def existing(record):
        if record["fingerprint"] != fingerprint:
            raise ValueError("This form was already used. Open a new form for another change.")
        return record["result"]

    def transact(session):
        previous = db.operations.find_one({"_id": op_id}, session=session)
        if previous:
            return existing(previous)
        result = callback(session, op_id)
        db.operations.insert_one({
            "_id": op_id, "actor": actor, "action": action, "fingerprint": fingerprint, "result": result,
        }, session=session)
        return result

    try:
        with db.client.start_session() as session:
            return session.with_transaction(
                transact, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
                max_commit_time_ms=5000,
            )
    except DuplicateKeyError:
        previous = db.operations.find_one({"_id": op_id})
        if previous:
            return existing(previous)
        raise


def wallet(db, wallet_id, ledger, session):
    result = db.wallets.find_one({"_id": document_id(wallet_id), "ledger": ledger}, session=session)
    if result is None:
        raise ValueError("Choose a wallet belonging to this account.")
    return result


def shift_wallet(db, wallet_id, delta, session, *, reserved_delta=0):
    """Keep unreserved funds sufficient for every debit and reservation."""
    if delta < 0 or reserved_delta > 0:
        required = reserved_delta - delta
        query = {
            "_id": wallet_id,
            "$expr": {"$gte": [{"$subtract": ["$balance_minor", "$reserved_minor"]}, required]},
        }
    else:
        query = {"_id": wallet_id}
    if reserved_delta < 0:
        query["reserved_minor"] = {"$gte": -reserved_delta}
    result = db.wallets.update_one(
        query, {"$inc": {"balance_minor": delta, "reserved_minor": reserved_delta}}, session=session,
    )
    if not result.matched_count:
        raise ValueError("This wallet has insufficient available money. Release a reserve or choose another wallet.")


def create_wallet(db, ledger, values, session, op_id):
    kind = values.get("kind")
    if kind not in WALLET_KINDS:
        raise ValueError("Choose a wallet type.")
    db.wallets.insert_one({
        "_id": op_id, "ledger": ledger, "name": text(values.get("name", ""), "Wallet name", 60),
        "kind": kind, "details": text(values.get("details", ""), "Details", 2000, required=False),
        "balance_minor": amount(values.get("amount", "0"), zero=True), "reserved_minor": 0,
    }, session=session)
    return str(op_id)


def update_wallet(db, ledger, values, session, op_id):
    current = wallet(db, values.get("wallet", ""), ledger, session)
    fields = {"name": text(values.get("name", ""), "Wallet name", 60),
              "details": text(values.get("details", ""), "Details", 2000, required=False)}
    db.wallets.update_one({"_id": current["_id"]}, {"$set": fields}, session=session)
    return str(current["_id"])


def reconcile(db, ledger, values, session, op_id):
    current = wallet(db, values.get("wallet", ""), ledger, session)
    actual = amount(values.get("amount", ""), zero=True)
    delta = actual - current["balance_minor"]
    shift_wallet(db, current["_id"], delta, session)
    db.movements.insert_one({
        "_id": op_id, "ledgers": [ledger], "type": "adjustment",
        "description": f'Balance adjustment · {current["name"]}',
        "amount_minor": delta, "date": today().isoformat(),
        "details": text(values.get("details", ""), "Details", 2000, required=False),
    }, session=session)
    return str(current["_id"])


def post_entry(db, ledger, values, session, op_id, actor, *, expected=False):
    fields = entry_fields(values)
    current = wallet(db, values.get("wallet", ""), ledger, session)
    if not expected and fields["date"] > today().isoformat():
        raise ValueError("Choose today or an earlier date for a completed transaction.")
    if expected and fields["kind"] != "income":
        raise ValueError("Expected earnings must be income.")
    if not expected:
        delta = fields["amount_minor"] if fields["kind"] == "income" else -fields["amount_minor"]
        shift_wallet(db, current["_id"], delta, session)
    db.entries.insert_one({
        **fields, "_id": op_id, "ledger": ledger, "wallet_id": current["_id"],
        "status": "expected" if expected else "posted", "created_by": actor, "revision": 1,
        "details": text(values.get("details", ""), "Details", 2000, required=False),
    }, session=session)
    return str(op_id)


def entry_change(db, ledger, entry_id, values, session, op_id):
    entry = db.entries.find_one({"_id": document_id(entry_id), "ledger": ledger}, session=session)
    if entry is None or str(entry["revision"]) != values.get("revision"):
        raise ValueError("This transaction changed. Reopen it and try again.")
    action = values.get("action")
    if action == "receive" and entry.get("status") == "expected":
        current = wallet(db, values.get("wallet", ""), ledger, session)
        fields = {"amount_minor": amount(values.get("amount", "")), "date": parse_date(values.get("date", "")),
                  "wallet_id": current["_id"], "status": "posted", "expected_date": entry["date"]}
        if fields["date"] > today().isoformat():
            raise ValueError("Choose today or an earlier receipt date.")
        shift_wallet(db, current["_id"], fields["amount_minor"], session)
    elif action in {"delete", "update"}:
        if entry.get("goal_id"):
            raise ValueError("Goal spending is recorded in the target history.")
        old_delta = entry["amount_minor"] * (1 if entry["kind"] == "income" else -1)
        posted = entry.get("status") != "expected"
        if action == "delete":
            if posted:
                shift_wallet(db, entry["wallet_id"], -old_delta, session)
            db.entries.delete_one({"_id": entry["_id"]}, session=session)
            return str(entry["_id"])
        fields = entry_fields(values)
        current = wallet(db, values.get("wallet", ""), ledger, session)
        fields.update(wallet_id=current["_id"], details=text(values.get("details", ""), "Details", 2000, required=False))
        if posted:
            if fields["date"] > today().isoformat():
                raise ValueError("Choose today or an earlier transaction date.")
            new_delta = fields["amount_minor"] * (1 if fields["kind"] == "income" else -1)
            if current["_id"] == entry["wallet_id"]:
                shift_wallet(db, current["_id"], new_delta - old_delta, session)
            else:
                shift_wallet(db, entry["wallet_id"], -old_delta, session)
                shift_wallet(db, current["_id"], new_delta, session)
        elif fields["kind"] != "income":
            raise ValueError("Expected earnings must be income.")
    else:
        raise ValueError("Choose a valid transaction action.")
    db.entries.update_one({"_id": entry["_id"]}, {"$set": fields, "$inc": {"revision": 1}}, session=session)
    return str(entry["_id"])


def move_money(db, ledger, values, session, op_id):
    source = wallet(db, values.get("source", ""), ledger, session)
    destination = wallet(db, values.get("destination", ""), ledger, session)
    if source["_id"] == destination["_id"]:
        raise ValueError("Choose two different wallets.")
    moved = amount(values.get("amount", ""))
    shift_wallet(db, source["_id"], -moved, session)
    shift_wallet(db, destination["_id"], moved, session)
    db.movements.insert_one({
        "_id": op_id, "type": "transfer", "ledgers": [ledger], "amount_minor": moved,
        "description": f'{source["name"]} → {destination["name"]}', "date": today().isoformat(),
        "details": text(values.get("details", ""), "Details", 2000, required=False),
    }, session=session)
    return str(op_id)


def create_goal(db, ledger, values, session, op_id):
    due = values.get("due_date", "")
    if due:
        parse_date(due)
    db.goals.insert_one({
        "_id": op_id, "ledger": ledger, "name": text(values.get("name", ""), "Target name"),
        "target_minor": amount(values.get("amount", "")), "allocations": {}, "spent_minor": 0,
        "details": text(values.get("details", ""), "Details", 2000, required=False), "due_date": due,
    }, session=session)
    return str(op_id)


def allocation_amount(values, available, remaining):
    if values.get("method") == "fixed":
        result = amount(values.get("amount", ""))
        if result > remaining:
            raise ValueError("This amount exceeds the unfunded part of the target.")
    elif values.get("method") == "percent":
        raw = values.get("amount", "").strip()
        try:
            percent = Decimal(raw)
        except InvalidOperation:
            raise ValueError("Enter a percentage greater than 0 and up to 100.") from None
        if not percent.is_finite() or not Decimal(0) < percent <= 100 or percent.as_tuple().exponent < -2:
            raise ValueError("Enter a percentage greater than 0 and up to 100, with up to two decimal places.")
        result = min(int(available * percent / 100), remaining)
    else:
        raise ValueError("Choose fixed amount or percentage.")
    if result <= 0 or result > available:
        raise ValueError("There is insufficient available money for this allocation.")
    return result


def fund_goal(db, ledger, goal_id, values, session, op_id):
    goal = db.goals.find_one({"_id": document_id(goal_id), "ledger": ledger}, session=session)
    if goal is None:
        raise ValueError("This target no longer exists.")
    source = values.get("wallet", "all")
    query = {"ledger": ledger}
    if source != "all":
        query["_id"] = wallet(db, source, ledger, session)["_id"]
    wallets = list(db.wallets.find(query, session=session).sort("_id", 1))
    capacities = [max(0, row["balance_minor"] - row["reserved_minor"]) for row in wallets]
    available = sum(capacities)
    allocated = sum(goal["allocations"].values())
    reserved = allocation_amount(values, available, goal["target_minor"] - allocated - goal["spent_minor"])
    remaining = reserved
    # Proportional allocation preserves wallet-level spending availability.
    for row, capacity in zip(wallets, capacities):
        share = reserved * capacity // available
        share = min(capacity, share)
        if share:
            shift_wallet(db, row["_id"], 0, session, reserved_delta=share)
            key = str(row["_id"])
            goal["allocations"][key] = goal["allocations"].get(key, 0) + share
            remaining -= share
    for row, capacity in zip(wallets, capacities):
        if not remaining:
            break
        # Floor rounding leaves less than one minor unit per wallet.
        share = min(remaining, capacity - reserved * capacity // available)
        if share:
            shift_wallet(db, row["_id"], 0, session, reserved_delta=share)
            key = str(row["_id"])
            goal["allocations"][key] = goal["allocations"].get(key, 0) + share
            remaining -= share
    db.goals.update_one({"_id": goal["_id"]}, {"$set": {"allocations": goal["allocations"]}}, session=session)
    return str(goal["_id"])


def use_goal(db, ledger, goal_id, values, session, op_id, actor):
    goal = db.goals.find_one({"_id": document_id(goal_id), "ledger": ledger}, session=session)
    if goal is None:
        raise ValueError("This target no longer exists.")
    action = values.get("action")
    used = amount(values.get("amount", ""))
    if action == "spend":
        current = wallet(db, values.get("wallet", ""), ledger, session)
        key = str(current["_id"])
        if used > goal["allocations"].get(key, 0):
            raise ValueError("This amount exceeds the target money reserved in this wallet.")
        category = values.get("category", "")
        fields = entry_fields({
            "description": goal["name"], "kind": "expense", "amount": values["amount"],
            "category": category, "date": today().isoformat(),
        })
        shift_wallet(db, current["_id"], -used, session, reserved_delta=-used)
        goal["allocations"][key] -= used
        goal["spent_minor"] += used
        db.entries.insert_one({
            **fields, "_id": op_id, "wallet_id": current["_id"], "ledger": ledger,
            "goal_id": goal["_id"], "created_by": actor, "revision": 1, "status": "posted",
            "details": text(values.get("details", ""), "Details", 2000, required=False),
        }, session=session)
    elif action == "release":
        if used > sum(goal["allocations"].values()):
            raise ValueError("The release exceeds this target's reserved money.")
        remaining = used
        for key, value in goal["allocations"].items():
            share = min(remaining, value)
            if share:
                shift_wallet(db, ObjectId(key), 0, session, reserved_delta=-share)
                goal["allocations"][key] -= share
                remaining -= share
    else:
        raise ValueError("Choose release or spend.")
    db.goals.update_one({"_id": goal["_id"]}, {
        "$set": {"allocations": goal["allocations"], "spent_minor": goal["spent_minor"]},
    }, session=session)
    return str(goal["_id"])


def save_goal(db, ledger, goal_id, values, session, op_id):
    goal = db.goals.find_one({"_id": document_id(goal_id), "ledger": ledger}, session=session)
    if goal is None:
        raise ValueError("This target no longer exists.")
    target = amount(values.get("amount", ""))
    if target < sum(goal["allocations"].values()) + goal["spent_minor"]:
        raise ValueError("Release reserved money before reducing the target below its funded amount.")
    due = values.get("due_date", "")
    if due:
        parse_date(due)
    db.goals.update_one({"_id": goal["_id"]}, {"$set": {
        "name": text(values.get("name", ""), "Target name"), "target_minor": target,
        "due_date": due, "details": text(values.get("details", ""), "Details", 2000, required=False),
    }}, session=session)
    return str(goal["_id"])


def create_loan(db, accounts, values, session, op_id, actor):
    lender = values.get("lender")
    borrower = values.get("borrower")
    if lender not in accounts or borrower not in accounts or lender == borrower:
        raise ValueError("Choose two different household accounts.")
    source = wallet(db, values.get("source", ""), lender, session)
    destination = wallet(db, values.get("destination", ""), borrower, session)
    borrowed = amount(values.get("amount", ""))
    date = parse_date(values.get("date", ""))
    due = values.get("due_date", "")
    if date > today().isoformat() or (due and parse_date(due) < date):
        raise ValueError("Choose a loan date through today and a due date on or after it.")
    shift_wallet(db, source["_id"], -borrowed, session)
    shift_wallet(db, destination["_id"], borrowed, session)
    db.loans.insert_one({
        "_id": op_id, "lender": lender, "borrower": borrower,
        "lender_wallet": source["_id"], "borrower_wallet": destination["_id"],
        "purpose": text(values.get("purpose", ""), "Description", 120),
        "details": text(values.get("details", ""), "Details", 2000, required=False),
        "amount_minor": borrowed, "outstanding_minor": borrowed, "date": date, "due_date": due,
        "repayments": [], "created_by": actor,
    }, session=session)
    return str(op_id)


def repay_loan(db, accounts, loan_id, values, session, op_id, actor):
    loan = db.loans.find_one({"_id": document_id(loan_id)}, session=session)
    if loan is None:
        raise ValueError("Choose an existing loan.")
    used = amount(values.get("amount", ""))
    paid_date = parse_date(values.get("date", ""))
    if not loan["date"] <= paid_date <= today().isoformat() or used > loan["outstanding_minor"]:
        raise ValueError("Check the date and the outstanding loan amount.")
    source = destination = None
    if loan["borrower"] in accounts:
        source = wallet(db, values.get("source", ""), loan["borrower"], session)
        shift_wallet(db, source["_id"], -used, session)
    if loan["lender"] in accounts:
        destination = wallet(db, values.get("destination", ""), loan["lender"], session)
        shift_wallet(db, destination["_id"], used, session)
    db.loans.update_one({"_id": loan["_id"]}, {
        "$inc": {"outstanding_minor": -used},
        "$push": {"repayments": {
            "_id": op_id, "date": paid_date, "amount_minor": used, "created_by": actor,
            "source": source["_id"] if source else None, "destination": destination["_id"] if destination else None,
        }},
    }, session=session)
    return str(loan["_id"])


def snapshot(wallets):
    total = sum(row["balance_minor"] for row in wallets)
    reserved = sum(row["reserved_minor"] for row in wallets)
    return {
        "total": total, "reserved": reserved, "available": total - reserved,
        "liquid": sum(row["balance_minor"] for row in wallets if row["kind"] == "cash"),
        "stashed": sum(row["balance_minor"] for row in wallets if row["kind"] != "cash"),
    }
