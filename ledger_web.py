"""Profile identities, dates, and database access."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from bson import ObjectId
from flask import abort, current_app

from finance import shift_month, valid_month

PEOPLE = ("person1", "person2")
ACCOUNTS = {
    "alif": {"key": "person1", "name": "Alif", "color": "green", "initial": "A"},
    "samira": {"key": "person2", "name": "Samira", "color": "pink", "initial": "S"},
    "joined": {"key": "shared", "name": "Joined", "color": "blue", "initial": "J"},
}
DHAKA = ZoneInfo("Asia/Dhaka")


def today():
    return datetime.now(DHAKA).date()


def selected_month(value):
    value = value or today().strftime("%Y-%m")
    if not valid_month(value):
        abort(400)
    return value


def month_context(month):
    previous, following = shift_month(month, -1), shift_month(month, 1)
    return {
        "month": month,
        "month_name": date.fromisoformat(f"{month}-01").strftime("%B %Y"),
        "previous": previous if valid_month(previous) else None,
        "following": following if valid_month(following) else None,
    }


def database():
    return current_app.extensions["ledger_db"]


def account(slug):
    if slug not in ACCOUNTS or (current_app.config["ACCOUNT_MODE"] == "joined" and slug != "joined"):
        abort(404)
    return {**ACCOUNTS[slug], "slug": slug}


def enabled_accounts():
    slugs = ("joined",) if current_app.config["ACCOUNT_MODE"] == "joined" else ACCOUNTS
    return [account(slug) for slug in slugs]


def document_id(value):
    if not ObjectId.is_valid(value):
        raise ValueError("Reopen the form and try again.")
    return ObjectId(value)
