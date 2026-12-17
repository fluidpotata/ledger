"""Versioned JSON API for the Android client."""
import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta

from bson import ObjectId
from flask import Blueprint, abort, current_app, g, jsonify, request
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash

from finance import CATEGORIES, actual_month, monthly_summary
from ledger_web import account, database, document_id, enabled_accounts, selected_month, today
import money


def encode(value):
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {("id" if key == "_id" else key): encode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode(item) for item in value]
    return value


def reply(value, status=200):
    return jsonify(data=encode(value)), status


def api_error(code, message, status):
    return jsonify(error={"code": code, "message": message}), status


def body():
    values = request.get_json(silent=True)
    if not isinstance(values, dict) or not all(isinstance(value, str) for value in values.values()):
        abort(400, description="Send a JSON object with string field values.")
    return values


def run(action, values, callback):
    key = request.headers.get("Idempotency-Key", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key):
        abort(400, description="Provide an Idempotency-Key of 16–128 letters, numbers, hyphens or underscores.")
    operation_id = hashlib.sha256(f'{g.person["id"]}:{key}'.encode()).hexdigest()[:24]
    result = money.operation(database(), operation_id, g.person["id"], action, values, callback)
    return reply({"id": result})


def load_document(collection, resource, ledger):
    try:
        identifier = document_id(resource)
    except ValueError:
        abort(404)
    result = collection.find_one({"_id": identifier, "ledger": ledger})
    if result is None:
        abort(404)
    return result


def wallet_list(ledger):
    return list(database().wallets.find({"ledger": ledger}).sort([("kind", 1), ("name", 1)]))


def goal_list(ledger):
    goals = list(database().goals.find({"ledger": ledger}).sort("_id", -1))
    for goal in goals:
        goal["reserved_minor"] = sum(goal["allocations"].values())
        goal["funded_minor"] = goal["reserved_minor"] + goal["spent_minor"]
    return goals


def create_api(login_allowed, credential_stamp):
    api = Blueprint("api_v1", __name__, url_prefix="/api/v1")

    @api.before_request
    def authenticate():
        g.person = None
        if request.endpoint == "api_v1.login":
            return
        authorization = request.headers.get("Authorization", "")
        if not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", authorization):
            return api_error("unauthorized", "Sign in to continue.", 401)
        digest = hashlib.sha256(authorization[7:].encode()).hexdigest()
        record = database().api_sessions.find_one({"_id": digest})
        person = current_app.config["PROFILES"].get(record.get("person")) if record else None
        valid = (
            record is not None and person is not None
            and record["expires_at"].replace(tzinfo=UTC) > datetime.now(UTC)
            and secrets.compare_digest(record["credential"], credential_stamp(person))
            and secrets.compare_digest(record["secret_stamp"], hashlib.sha256(current_app.secret_key.encode()).hexdigest())
        )
        if not valid:
            return api_error("unauthorized", "Your session expired. Sign in again.", 401)
        g.person = person
        g.api_session = digest
        if not database().settings.find_one({"_id": "wallet_schema", "version": money.SCHEMA}):
            return api_error("setup_required", "Run init-db on the backend.", 503)

    @api.errorhandler(ValueError)
    def validation(error):
        return api_error("validation_error", str(error), 422)

    @api.errorhandler(HTTPException)
    def http_error(error):
        return api_error(error.name.lower().replace(" ", "_"), error.description, error.code)

    @api.post("/auth/login")
    def login():
        values = body()
        if not login_allowed(database(), current_app.secret_key):
            return api_error("rate_limited", "Too many attempts. Try again in a few minutes.", 429)
        username = values.get("username", "").strip().lower()
        password = values.get("password", "")
        profiles = current_app.config["PROFILES"]
        person = next((row for row in profiles.values() if row["username"] == username), None)
        hashed = (person or next(iter(profiles.values())))["hash"]
        if len(password) > 256 or not check_password_hash(hashed, password) or not person:
            return api_error("invalid_credentials", "Check your username and password.", 401)
        if not database().settings.find_one({"_id": "wallet_schema", "version": money.SCHEMA}):
            return api_error("setup_required", "Run the backend init-db command before using the app.", 503)
        token = secrets.token_urlsafe(32)
        expires = datetime.now(UTC) + timedelta(days=30)
        database().api_sessions.insert_one({
            "_id": hashlib.sha256(token.encode()).hexdigest(), "person": person["id"],
            "credential": credential_stamp(person),
            "secret_stamp": hashlib.sha256(current_app.secret_key.encode()).hexdigest(),
            "expires_at": expires,
        })
        return reply({"access_token": token, "token_type": "Bearer", "expires_at": expires,
                      "user": {"id": person["id"], "name": person["name"]}})

    @api.post("/auth/logout")
    def logout():
        database().api_sessions.delete_one({"_id": g.api_session})
        return reply({"signed_out": True})

    @api.get("/config")
    def config():
        return reply({
            "api_version": "v1", "account_mode": current_app.config["ACCOUNT_MODE"],
            "currency": "BDT", "today": today().isoformat(),
            "user": {"id": g.person["id"], "name": g.person["name"]},
            "accounts": enabled_accounts(), "categories": CATEGORIES, "wallet_kinds": money.WALLET_KINDS,
        })

    @api.get("/overview")
    def overview():
        profiles = enabled_accounts()
        keys = [row["key"] for row in profiles]
        wallets = list(database().wallets.find({"ledger": {"$in": keys}}))
        month = selected_month(request.args.get("month"))
        return reply({
            "cash": money.snapshot(wallets),
            "summary": monthly_summary(database().entries, actual_month(keys, month), show_categories=False),
            "accounts": [{**row, "cash": money.snapshot([w for w in wallets if w["ledger"] == row["key"]])}
                         for row in profiles], "month": month,
        })

    @api.get("/accounts/<slug>/dashboard")
    def dashboard(slug):
        profile = account(slug)
        ledger = profile["key"]
        db = database()
        month = selected_month(request.args.get("month"))
        wallets = wallet_list(ledger)
        expected_query = {"ledger": ledger, "status": "expected"}
        expected_total = next(db.entries.aggregate([
            {"$match": expected_query},
            {"$group": {"_id": None, "amount": {"$sum": "$amount_minor"}}},
        ]), {"amount": 0})["amount"]
        return reply({
            "account": profile, "cash": money.snapshot(wallets), "wallets": wallets,
            "goals": goal_list(ledger),
            "summary": monthly_summary(db.entries, actual_month([ledger], month), show_categories=True),
            "expected_total_minor": expected_total, "month": month,
            "budget": db.budgets.find_one({"_id": f"{ledger}:{month}"}),
            "details": (db.account_details.find_one({"_id": ledger}) or {}).get("details", ""),
        })

    @api.route("/accounts/<slug>/wallets", methods=["GET", "POST"])
    def wallets(slug):
        ledger = account(slug)["key"]
        if request.method == "GET":
            return reply(wallet_list(ledger))
        values = body()
        return run(f"wallet:{ledger}", values,
                   lambda s, oid: money.create_wallet(database(), ledger, values, s, oid))

    @api.put("/accounts/<slug>/wallets/<resource>")
    def update_wallet(slug, resource):
        ledger = account(slug)["key"]
        load_document(database().wallets, resource, ledger)
        values = {**body(), "wallet": resource}
        return run(f"wallet-update:{ledger}:{resource}", values,
                   lambda s, oid: money.update_wallet(database(), ledger, values, s, oid))

    @api.post("/accounts/<slug>/wallets/<resource>/reconcile")
    def reconcile(slug, resource):
        ledger = account(slug)["key"]
        load_document(database().wallets, resource, ledger)
        values = {**body(), "wallet": resource}
        return run(f"wallet-reconcile:{ledger}:{resource}", values,
                   lambda s, oid: money.reconcile(database(), ledger, values, s, oid))

    @api.post("/accounts/<slug>/transfers")
    def transfer(slug):
        ledger = account(slug)["key"]
        values = body()
        return run(f"transfer:{ledger}", values,
                   lambda s, oid: money.move_money(database(), ledger, values, s, oid))

    @api.route("/accounts/<slug>/entries", methods=["GET", "POST"])
    def entries(slug):
        ledger = account(slug)["key"]
        if request.method == "GET":
            raw = request.args.get("page", "1")
            if not re.fullmatch(r"[1-9][0-9]{0,5}", raw):
                abort(400, description="Choose a valid page.")
            page = int(raw)
            status = request.args.get("status", "posted")
            if status not in {"posted", "expected"}:
                abort(400, description="Choose posted or expected entries.")
            query = ({"ledger": ledger, "status": "expected"} if status == "expected"
                     else actual_month([ledger], selected_month(request.args.get("month"))))
            rows = list(database().entries.find(query).sort([("date", -1), ("_id", -1)])
                        .skip((page - 1) * 25).limit(26))
            return reply({"items": rows[:25], "has_more": len(rows) > 25, "page": page})
        values = body()
        expected = values.get("status") == "expected"
        if expected:
            values["kind"] = "income"
        return run(f"entry:{ledger}", values, lambda s, oid: money.post_entry(
            database(), ledger, values, s, oid, g.person["id"], expected=expected))

    @api.route("/accounts/<slug>/entries/<resource>", methods=["PUT", "DELETE"])
    def entry_update(slug, resource):
        ledger = account(slug)["key"]
        values = {**body(), "action": "delete" if request.method == "DELETE" else "update"}
        return run(f"entry-update:{ledger}:{resource}", values,
                   lambda s, oid: money.entry_change(database(), ledger, resource, values, s, oid))

    @api.post("/accounts/<slug>/entries/<resource>/receive")
    def receive(slug, resource):
        ledger = account(slug)["key"]
        load_document(database().entries, resource, ledger)
        values = {**body(), "action": "receive"}
        return run(f"receive:{ledger}:{resource}", values,
                   lambda s, oid: money.entry_change(database(), ledger, resource, values, s, oid))

    @api.route("/accounts/<slug>/goals", methods=["GET", "POST"])
    def goals(slug):
        ledger = account(slug)["key"]
        if request.method == "GET":
            return reply(goal_list(ledger))
        values = body()
        return run(f"goal:{ledger}", values,
                   lambda s, oid: money.create_goal(database(), ledger, values, s, oid))

    @api.put("/accounts/<slug>/goals/<resource>")
    def goal_edit(slug, resource):
        ledger = account(slug)["key"]
        load_document(database().goals, resource, ledger)
        values = body()
        return run(f"goal-edit:{ledger}:{resource}", values,
                   lambda s, oid: money.save_goal(database(), ledger, resource, values, s, oid))

    @api.post("/accounts/<slug>/goals/<resource>/<action>")
    def goal_action(slug, resource, action):
        ledger = account(slug)["key"]
        load_document(database().goals, resource, ledger)
        if action not in {"fund", "release", "spend"}:
            abort(404)
        values = {**body(), "action": action}
        callback = (lambda s, oid: money.fund_goal(database(), ledger, resource, values, s, oid)
                    if action == "fund" else money.use_goal(database(), ledger, resource, values, s, oid, g.person["id"]))
        return run(f"goal-{action}:{ledger}:{resource}", values, callback)

    def require_borrowing():
        profiles = enabled_accounts()
        if len(profiles) == 1:
            abort(404)
        return {row["key"]: row["name"] for row in profiles}

    @api.route("/accounts/<slug>/loans", methods=["GET", "POST"])
    def loans(slug):
        ledger = account(slug)["key"]
        names = require_borrowing()
        if request.method == "GET":
            query = {"$or": [{"lender": ledger}, {"borrower": ledger}]}
            rows = list(database().loans.find(query).sort("_id", -1))
            return reply({"items": rows, "names": names})
        values = body()
        if ledger not in (values.get("lender"), values.get("borrower")):
            abort(422, description="The selected account must participate in this loan.")
        return run(f"loan:{ledger}", values,
                   lambda s, oid: money.create_loan(database(), names, values, s, oid, g.person["id"]))

    @api.post("/accounts/<slug>/loans/<resource>/repayments")
    def repayment(slug, resource):
        ledger = account(slug)["key"]
        names = require_borrowing()
        try:
            identifier = document_id(resource)
        except ValueError:
            abort(404)
        loan = database().loans.find_one({
            "_id": identifier, "$or": [{"lender": ledger}, {"borrower": ledger}],
        })
        if loan is None:
            abort(404)
        values = body()
        return run(f"repay:{ledger}:{resource}", values,
                   lambda s, oid: money.repay_loan(database(), names, resource, values, s, oid, g.person["id"]))

    @api.route("/accounts/<slug>/details", methods=["GET", "PUT"])
    def details(slug):
        ledger = account(slug)["key"]
        if request.method == "PUT":
            notes = money.text(body().get("details", ""), "Details", 4000, required=False)
            database().account_details.update_one({"_id": ledger}, {"$set": {"details": notes}}, upsert=True)
        return reply({"details": (database().account_details.find_one({"_id": ledger}) or {}).get("details", "")})

    @api.put("/accounts/<slug>/budget")
    def budget(slug):
        ledger = account(slug)["key"]
        values = body()
        month = selected_month(values.get("month"))
        query = {"_id": f"{ledger}:{month}"}
        if values.get("clear") == "1":
            database().budgets.delete_one(query)
        else:
            database().budgets.update_one(
                query, {"$set": {"amount_minor": money.amount(values.get("amount", ""))}}, upsert=True,
            )
        return reply(database().budgets.find_one(query))

    return api
