"""Account dashboards and wallet-based money forms."""
from bson import ObjectId
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from finance import CATEGORIES, actual_month, format_amount, monthly_summary
from ledger_web import account, database, document_id, enabled_accounts, month_context, selected_month, today
import money

views = Blueprint("views", __name__)


def page_data(slug):
    profile = account(slug)
    db = database()
    wallets = list(db.wallets.find({"ledger": profile["key"]}).sort([("kind", 1), ("name", 1)]))
    return profile, wallets


def field(name, label, kind="text", *, options=None, value="", required=True):
    return {"name": name, "label": label, "kind": kind, "options": options,
            "value": value, "required": required}


def wallet_options(wallets):
    return [(str(w["_id"]), f'{w["name"]} · {money.WALLET_KINDS[w["kind"]]} · {money_label(w)}') for w in wallets]


def money_label(w):
    from finance import format_money
    return f'{format_money(w["balance_minor"] - w["reserved_minor"])} available'


def fields_for(action, wallets, existing=None):
    existing = existing or {}
    wallets_select = wallet_options(wallets)
    detail = field("details", "Details and notes", "textarea", required=False)
    amount = field("amount", "Amount in BDT", "decimal")
    wallet = field("wallet", "Wallet", "select", options=wallets_select)
    date = field("date", "Date", "date", value=today().isoformat())
    if action == "wallet":
        return [field("name", "Wallet name"), field("kind", "Type", "select", options=list(money.WALLET_KINDS.items())),
                field("amount", "Opening balance in BDT", "decimal", value="0"), detail]
    if action == "wallet-edit":
        return [field("name", "Wallet name"), detail]
    if action == "reconcile":
        return [amount, detail]
    if action in {"income", "expense", "expected", "entry-edit"}:
        kinds = [("income", "Income")] if action == "expected" or existing.get("status") == "expected" else [("expense", "Expense"), ("income", "Income")]
        kind = existing.get("kind", "income" if action in {"income", "expected"} else "expense")
        category = field("category", "Category", "category", options=CATEGORIES, value=existing.get("category", ""))
        return [field("description", "Description"), wallet, amount, date,
                field("kind", "Type", "select", options=kinds, value=kind), category, detail]
    if action == "receive":
        return [wallet, amount, date]
    if action == "transfer":
        return [field("source", "From wallet", "select", options=wallets_select),
                field("destination", "To wallet", "select", options=wallets_select), amount, detail]
    if action in {"goal", "goal-edit"}:
        return [field("name", "Target name"), field("amount", "Target cost in BDT", "decimal"),
                field("due_date", "Target date (optional)", "date", required=False), detail]
    if action == "fund":
        return [
            field("wallet", "Reserve from", "select", options=[("all", "All wallets in this account"), *wallets_select]),
            field("method", "Funding method", "select", options=[("fixed", "Fixed amount in BDT"), ("percent", "Percentage of available money")]),
            field("amount", "Amount or percentage", "decimal"),
        ]
    if action == "release":
        return [amount]
    if action == "spend":
        return [wallet, amount, field("category", "Expense category", "select", options=[(c, c) for c in CATEGORIES["expense"]]), detail]
    return []


def save_form(action, profile, wallets, *, resource=None, existing=None):
    db = database()
    key = profile["key"]
    existing = existing or {}
    titles = {
        "wallet": "Add a wallet", "wallet-edit": "Wallet details", "reconcile": "Update actual balance",
        "income": "Record income", "expense": "Record expense", "expected": "Expected earnings",
        "entry-edit": "Edit transaction", "receive": "Receive expected earnings",
        "transfer": "Move between wallets", "goal": "Create a target", "goal-edit": "Target details",
        "fund": "Reserve for this target", "release": "Release reserved money", "spend": "Spend from target",
    }
    fields = fields_for(action, wallets, existing)
    for item in fields:
        name = item["name"]
        if name in existing:
            item["value"] = existing[name]
    op_id = str(ObjectId())
    error = None
    if request.method == "POST":
        values = {key: value for key, value in request.form.items() if key not in {"csrf_token", "op_id"}}
        op_id = request.form.get("op_id", "")
        for item in fields:
            item["value"] = values.get(item["name"], "")
        if action == "expected":
            values["kind"] = "income"
        actions = {
            "wallet": lambda s, oid: money.create_wallet(db, key, values, s, oid),
            "wallet-edit": lambda s, oid: money.update_wallet(db, key, {**values, "wallet": resource}, s, oid),
            "reconcile": lambda s, oid: money.reconcile(db, key, {**values, "wallet": resource}, s, oid),
            "income": lambda s, oid: money.post_entry(db, key, values, s, oid, g.person["id"]),
            "expense": lambda s, oid: money.post_entry(db, key, values, s, oid, g.person["id"]),
            "expected": lambda s, oid: money.post_entry(db, key, values, s, oid, g.person["id"], expected=True),
            "entry-edit": lambda s, oid: money.entry_change(db, key, resource, {**values, "action": "update"}, s, oid),
            "receive": lambda s, oid: money.entry_change(db, key, resource, {**values, "action": "receive"}, s, oid),
            "transfer": lambda s, oid: money.move_money(db, key, values, s, oid),
            "goal": lambda s, oid: money.create_goal(db, key, values, s, oid),
            "goal-edit": lambda s, oid: money.save_goal(db, key, resource, values, s, oid),
            "fund": lambda s, oid: money.fund_goal(db, key, resource, values, s, oid),
            "release": lambda s, oid: money.use_goal(db, key, resource, {**values, "action": "release"}, s, oid, g.person["id"]),
            "spend": lambda s, oid: money.use_goal(db, key, resource, {**values, "action": "spend"}, s, oid, g.person["id"]),
        }
        try:
            money.operation(db, op_id, g.person["id"], f"{profile['slug']}:{action}:{resource}", values, actions[action])
        except ValueError as exc:
            error = str(exc)
        else:
            flash("Saved.")
            tab = "goals" if action in {"goal", "goal-edit", "fund", "release", "spend"} else "overview"
            return redirect(url_for("views.dashboard", slug=profile["slug"], tab=tab), code=303)
    return render_template("form.html", profile=profile, title=titles[action],
                           fields=fields, error=error, op_id=op_id, existing=existing,
                           form_action=action, resource=resource), 422 if error else 200


@views.get("/account/<slug>")
def dashboard(slug):
    profile, wallets = page_data(slug)
    db = database()
    key = profile["key"]
    tab = request.args.get("tab", "overview")
    if tab not in {"overview", "wallets", "goals", "activity", "expected", "details", "loans"}:
        abort(404)
    if tab == "loans" and len(enabled_accounts()) == 1:
        abort(404)
    month = selected_month(request.args.get("month"))
    summary = monthly_summary(db.entries, actual_month([key], month), show_categories=True)
    page = request.args.get("page", "1")
    if not page.isdigit() or len(page) > 6 or int(page) < 1:
        abort(400)
    page = int(page)
    entries = list(db.entries.find(actual_month([key], month)).sort([("date", -1), ("_id", -1)])
                   .skip((page - 1) * 25).limit(26))
    expected = list(db.entries.find({"ledger": key, "status": "expected"}).sort("date", 1))
    goals = list(db.goals.find({"ledger": key}).sort("_id", -1))
    for goal in goals:
        goal["reserved"] = sum(goal["allocations"].values())
        goal["funded"] = goal["reserved"] + goal["spent_minor"]
    loans = list(db.loans.find({"$or": [{"lender": key}, {"borrower": key}]}).sort("_id", -1))
    names = {a["key"]: a["name"] for a in enabled_accounts()}
    names.update((c["_id"], c["name"]) for c in db.contacts.find({}))
    details = db.account_details.find_one({"_id": key}) or {"details": ""}
    budget = db.budgets.find_one({"_id": f"{key}:{month}"})
    return render_template(
        "dashboard.html", profile=profile, tab=tab, wallets=wallets, cash=money.snapshot(wallets),
        summary=summary, entries=entries[:25], more=len(entries)>25, page=page,
        wallet_map={str(w["_id"]): w for w in wallets}, goals=goals, expected=expected,
        expected_total=sum(e["amount_minor"] for e in expected), loans=loans, names=names,
        details=details["details"], budget=budget, op_id=ObjectId(),
        movements=list(db.movements.find({"ledgers": key}).sort("_id", -1).limit(25)),
        **month_context(month),
    )


@views.route("/account/<slug>/new/<action>", methods=["GET", "POST"])
def new(slug, action):
    profile, wallets = page_data(slug)
    if action not in {"wallet", "income", "expense", "expected", "transfer", "goal"}:
        abort(404)
    if action in {"income", "expense", "expected", "transfer"} and not wallets:
        flash("Add a wallet first.")
        return redirect(url_for("views.new", slug=slug, action="wallet"), code=303)
    return save_form(action, profile, wallets)


@views.route("/account/<slug>/wallet/<resource>/<action>", methods=["GET", "POST"])
def wallet_form(slug, resource, action):
    profile, wallets = page_data(slug)
    current = next((row for row in wallets if str(row["_id"]) == resource), None)
    if action not in {"wallet-edit", "reconcile"} or not current:
        abort(404)
    existing = {**current, "amount": format_amount(max(0, current["balance_minor"]))}
    return save_form(action, profile, wallets, resource=resource, existing=existing)


@views.route("/account/<slug>/target/<resource>/<action>", methods=["GET", "POST"])
def goal_form(slug, resource, action):
    profile, wallets = page_data(slug)
    try:
        goal = database().goals.find_one({"_id": document_id(resource), "ledger": profile["key"]})
    except ValueError:
        abort(404)
    if goal is None or action not in {"goal-edit", "fund", "release", "spend"}:
        abort(404)
    existing = {**goal, "amount": format_amount(goal["target_minor"])} if action == "goal-edit" else {}
    return save_form(action, profile, wallets, resource=resource, existing=existing)


@views.route("/account/<slug>/entry/<resource>/<action>", methods=["GET", "POST"])
def entry_form(slug, resource, action):
    profile, wallets = page_data(slug)
    try:
        entry = database().entries.find_one({"_id": document_id(resource), "ledger": profile["key"]})
    except ValueError:
        abort(404)
    if not entry or action not in {"entry-edit", "receive"}:
        abort(404)
    if action == "receive" and entry.get("status") != "expected":
        abort(409)
    if entry.get("goal_id"):
        abort(403)
    existing = {**entry, "wallet": str(entry["wallet_id"]), "amount": format_amount(entry["amount_minor"]),
                "revision": str(entry["revision"])}
    if action == "receive":
        existing["date"] = today().isoformat()
    return save_form(action, profile, wallets, resource=resource, existing=existing)


@views.post("/account/<slug>/entry/<resource>/delete")
def delete_entry(slug, resource):
    profile = account(slug)
    try:
        money.operation(database(), request.form.get("op_id", ""), g.person["id"], f"delete:{resource}",
                        {"ledger": profile["key"], "revision": request.form.get("revision")},
                        lambda s, oid: money.entry_change(
                            database(), profile["key"], resource,
                            {"revision": request.form.get("revision"), "action": "delete"}, s, oid))
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("views.dashboard", slug=slug, tab="activity"), code=303)


@views.post("/account/<slug>/details")
def details(slug):
    profile = account(slug)
    try:
        notes = money.text(request.form.get("details", ""), "Details", 4000, required=False)
    except ValueError as exc:
        flash(str(exc), "error")
    else:
        database().account_details.update_one({"_id": profile["key"]}, {"$set": {"details": notes}}, upsert=True)
        flash("Details saved.")
    return redirect(url_for("views.dashboard", slug=slug, tab="details"), code=303)


@views.post("/account/<slug>/budget")
def budget(slug):
    profile = account(slug)
    month = selected_month(request.form.get("month"))
    query = {"_id": f"{profile['key']}:{month}"}
    try:
        if request.form.get("clear") == "1":
            database().budgets.delete_one(query)
        else:
            database().budgets.update_one(query, {"$set": {"amount_minor": money.amount(request.form.get("amount", ""))}}, upsert=True)
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("views.dashboard", slug=slug, month=month), code=303)


@views.get("/combined")
def combined():
    profiles = enabled_accounts()
    if len(profiles) == 1:
        abort(404)
    wallets = list(database().wallets.find({"ledger": {"$in": [a["key"] for a in profiles]}}))
    month = selected_month(request.args.get("month"))
    summary = monthly_summary(database().entries, actual_month([a["key"] for a in profiles], month), show_categories=False)
    return render_template("combined.html", profile=account("joined"), cash=money.snapshot(wallets),
                           summary=summary, **month_context(month),
                           profiles=profiles, snapshots={a["slug"]:money.snapshot([w for w in wallets if w["ledger"] == a["key"]]) for a in profiles})


@views.route("/account/<slug>/borrow", methods=["GET", "POST"])
def loan_form(slug):
    profile = account(slug)
    profiles = enabled_accounts()
    if len(profiles) == 1:
        abort(404)
    names = {a["key"]: a["name"] for a in profiles}
    all_wallets = list(database().wallets.find({"ledger": {"$in": list(names)}}).sort("name", 1))
    choices = [(str(w["_id"]), f'{names[w["ledger"]]} · {w["name"]} · {money_label(w)}', w["ledger"]) for w in all_wallets]
    fields = [
        field("lender", "Lending account", "select", options=list(names.items()), value=profile["key"]),
        field("source", "From wallet", "linked-wallet", options=choices),
        field("borrower", "Borrowing account", "select", options=list(names.items()), value=next(k for k in names if k != profile["key"])),
        field("destination", "To wallet", "linked-wallet", options=choices),
        field("purpose", "What is the loan for?"),
        field("amount", "Amount in BDT", "decimal"),
        field("date", "Date", "date", value=today().isoformat()),
        field("due_date", "Due date (optional)", "date", required=False),
        field("details", "Details and notes", "textarea", required=False),
    ]
    return lending_form(profile, fields, "Borrow between accounts",
                        lambda values, s, oid: money.create_loan(database(), names, values, s, oid, g.person["id"]))


def lending_form(profile, fields, title, callback, resource="new"):
    op_id = str(ObjectId())
    error = None
    if request.method == "POST":
        values = {k:v for k,v in request.form.items() if k not in {"csrf_token", "op_id"}}
        op_id = request.form.get("op_id", "")
        for item in fields:
            item["value"] = values.get(item["name"], "")
        try:
            money.operation(database(), op_id, g.person["id"], f"loan:{resource}", values,
                            lambda s, oid: callback(values, s, oid))
        except ValueError as exc:
            error = str(exc)
        else:
            flash("Loan balance updated.")
            return redirect(url_for("views.dashboard", slug=profile["slug"], tab="loans"), code=303)
    return render_template("form.html", profile=profile, title=title, fields=fields, op_id=op_id,
                           error=error, existing={}, form_action="loan"), 422 if error else 200


@views.route("/account/<slug>/loan/<resource>/repay", methods=["GET", "POST"])
def repay_form(slug, resource):
    profile = account(slug)
    profiles = enabled_accounts()
    if len(profiles) == 1:
        abort(404)
    names = {a["key"]:a["name"] for a in profiles}
    try:
        loan = database().loans.find_one({
            "_id": document_id(resource),
            "$or": [{"lender": profile["key"]}, {"borrower": profile["key"]}],
        })
    except ValueError:
        abort(404)
    if not loan:
        abort(404)
    fields = []
    for key, owner, label in (("source", loan["borrower"], "From borrower's wallet"),
                              ("destination", loan["lender"], "To lender's wallet")):
        if owner in names:
            wallets = list(database().wallets.find({"ledger": owner}))
            fields.append(field(key, label, "select", options=wallet_options(wallets)))
    fields += [field("amount", "Repayment in BDT", "decimal", value=format_amount(loan["outstanding_minor"])),
               field("date", "Repayment date", "date", value=today().isoformat())]
    return lending_form(profile, fields, f'Repay · {loan["purpose"]}',
                        lambda values, s, oid: money.repay_loan(database(), names, resource, values, s, oid, g.person["id"]), resource)
