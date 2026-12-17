"""Money, calendar, and monthly ledger queries."""
import re
from datetime import date

CATEGORIES = {
    "expense": ("Groceries", "Eating out", "Transport", "Housing", "Utilities",
                "Health", "Shopping", "Entertainment", "Education", "Gifts", "Other expense"),
    "income": ("Salary", "Freelance", "Business", "Gift received", "Other income"),
}
FIRST_YEAR, LAST_YEAR = 2000, 2099
PAGE_SIZE = 25


def parse_amount(value, *, allow_zero=False):
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", value):
        raise ValueError("Enter a positive amount with up to two decimal places, such as 1250.50.")
    whole, _, fraction = value.partition(".")
    minor = int(whole) * 100 + int(fraction.ljust(2, "0"))
    if not minor and not allow_zero:
        raise ValueError("Enter an amount greater than zero.")
    return minor


def format_money(minor):
    return ("−" if minor < 0 else "") + "৳" + format_amount(abs(minor), grouping=True)


def format_amount(minor, *, grouping=False):
    whole, fraction = divmod(minor, 100)
    return f"{whole:,}.{fraction:02d}" if grouping else f"{whole}.{fraction:02d}"


def valid_month(value):
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value):
        return False
    return FIRST_YEAR <= int(value[:4]) <= LAST_YEAR


def shift_month(month, offset):
    year, number = map(int, month.split("-"))
    year, number = divmod(year * 12 + number - 1 + offset, 12)
    return f"{year:04d}-{number + 1:02d}"


def month_query(ledgers, month):
    return {
        "ledger": {"$in": ledgers},
        "date": {"$gte": f"{month}-01", "$lt": f"{shift_month(month, 1)}-01"},
    }


def parse_date(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Enter a valid date.")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError("Enter a valid date.") from None
    if not FIRST_YEAR <= parsed.year <= LAST_YEAR:
        raise ValueError(f"Choose a date between {FIRST_YEAR} and {LAST_YEAR}.")
    return value


def entry_fields(form):
    description = form.get("description", "").strip()
    if not 1 <= len(description) <= 120:
        raise ValueError("Enter a description between 1 and 120 characters.")

    kind = form.get("kind", "")
    category = form.get("category", "")
    if category not in CATEGORIES.get(kind, ()):
        raise ValueError("Choose a category for the selected transaction type.")

    entry_date = parse_date(form.get("date", ""))
    return {
        "description": description,
        "kind": kind,
        "category": category,
        "date": entry_date,
        "amount_minor": parse_amount(form.get("amount", "").strip()),
    }


def monthly_summary(entries, query, *, show_categories):
    group_key = {"kind": "$kind"}
    if show_categories:
        group_key["category"] = "$category"
    totals = {"income": 0, "expense": 0, "count": 0}
    categories = []
    for row in entries.aggregate([
        {"$match": query},
        {"$group": {
            "_id": group_key,
            "total": {"$sum": "$amount_minor"},
            "count": {"$sum": 1},
        }},
    ]):
        kind = row["_id"]["kind"]
        totals[kind] += row["total"]
        totals["count"] += row["count"]
        if show_categories and kind == "expense":
            categories.append((row["_id"]["category"], row["total"]))

    totals["net"] = totals["income"] - totals["expense"]
    totals["categories"] = sorted(categories, key=lambda row: (-row[1], row[0]))
    return totals


def actual_month(ledgers, month):
    return {**month_query(ledgers, month), "status": {"$ne": "expected"}}


def sum_amount(collection, match):
    rows = collection.aggregate([
        {"$match": match},
        {"$group": {"_id": None, "total": {"$sum": "$amount_minor"}}},
    ])
    return next(rows, {"total": 0})["total"]

