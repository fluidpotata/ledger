import hashlib
import ipaddress
import os
import re
import secrets
from datetime import UTC, datetime, timedelta

import click
from dotenv import load_dotenv
from flask import (
    Flask, abort, flash, g, redirect, render_template, request, session, url_for,
)
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from werkzeug.security import check_password_hash

from finance import FIRST_YEAR, LAST_YEAR, format_amount, format_money
from ledger_web import ACCOUNTS, PEOPLE, account, enabled_accounts, today
from migrate import initialize
from money import SCHEMA
from views import views
from api import create_api, api_error

LOGIN_WINDOW = 10 * 60
LOGIN_LIMIT = 12
PASSWORD_HASH = re.compile(r"scrypt:32768:8:1\$[A-Za-z0-9]{16}\$[0-9a-f]{128}")
HOSTED = os.getenv("VERCEL") == "1"
ERRORS = {
    400: ("Request expired or invalid", "Return to the ledger and try again."),
    403: ("This entry has target history", "Use the account’s Targets tab to manage its reserved money."),
    404: ("Page not found", "Check the link or return to your ledger."),
    409: ("This entry changed", "Reopen the entry to see the latest version before trying again."),
    413: ("Request too large", "Return to the ledger and check what you entered."),
    503: ("Ledger temporarily unavailable", "The database could not be reached. Try again in a moment."),
}


def read_profiles():
    return {
        key: {
            "id": key,
            "name": os.getenv(f"PERSON{index}_NAME", "").strip(),
            "username": os.getenv(f"PERSON{index}_USERNAME", "").strip().lower(),
            "hash": os.getenv(f"PERSON{index}_PASSWORD_HASH", ""),
        }
        for index, key in enumerate(PEOPLE, 1)
    }


def validate_config(app):
    if app.config["ACCOUNT_MODE"] not in {"individual", "joined"}:
        raise RuntimeError("Set ACCOUNT_MODE to individual or joined.")
    if not app.secret_key or len(app.secret_key) < 32:
        raise RuntimeError("Set SECRET_KEY to a random string of at least 32 characters.")
    for person in app.config["PROFILES"].values():
        if not 1 <= len(person["name"]) <= 40:
            raise RuntimeError("Set both PERSON names to 1–40 characters.")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", person["username"]):
            raise RuntimeError("Set both PERSON usernames using letters, numbers, dots, hyphens or underscores.")
        if not PASSWORD_HASH.fullmatch(person["hash"]):
            raise RuntimeError("Set both PERSON password hashes using setup_secrets.py.")
    first, second = (app.config["PROFILES"][key] for key in PEOPLE)
    if first["username"] == second["username"] or first["hash"] == second["hash"]:
        raise RuntimeError("Configure distinct usernames and password hashes for both people.")


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def credential_stamp(person):
    return hashlib.sha256(f'{person["username"]}:{person["hash"]}'.encode()).hexdigest()


def login_allowed(db, secret):
    address = request.headers.get("X-Forwarded-For", "") if HOSTED else request.remote_addr
    try:
        address = ipaddress.ip_address(address or "").compressed
    except ValueError:
        address = "unknown"
    now = datetime.now(UTC)
    bucket = int(now.timestamp()) // LOGIN_WINDOW
    key = hashlib.blake2s(address.encode(), key=hashlib.sha256(secret.encode()).digest()).hexdigest()
    query = {"_id": f"{bucket}:{key}"}
    increment = {"$inc": {"attempts": 1}}
    try:
        attempt = db.login_attempts.find_one_and_update(
            query, {
                **increment,
                "$setOnInsert": {"expires_at": datetime.fromtimestamp((bucket + 1) * LOGIN_WINDOW, UTC)},
            },
            upsert=True, return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        attempt = db.login_attempts.find_one_and_update(
            query, increment, return_document=ReturnDocument.AFTER,
        )
    return attempt is not None and attempt["attempts"] <= LOGIN_LIMIT


def create_app(config=None, *, database=None):
    app = Flask(__name__, static_folder="public", static_url_path="")
    app.config.from_mapping(
        SECRET_KEY=os.getenv("SECRET_KEY"),
        PROFILES=read_profiles(),
        SESSION_COOKIE_NAME="potata_ledger",
        SESSION_COOKIE_SECURE=HOSTED or os.getenv("COOKIE_SECURE") == "1",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_REFRESH_EACH_REQUEST=False,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        ACCOUNT_MODE=os.getenv("ACCOUNT_MODE", "individual").lower(),
        MAX_CONTENT_LENGTH=16 * 1024,
        MAX_FORM_MEMORY_SIZE=16 * 1024,
    )
    if config:
        app.config.update(config)
    validate_config(app)
    profiles = app.config["PROFILES"]
    if database is None:
        uri = os.getenv("MONGODB_URI")
        if not uri:
            raise RuntimeError("Set MONGODB_URI before starting the ledger.")
        mongo = MongoClient(uri, connect=False, maxPoolSize=8, maxIdleTimeMS=60_000,
                            serverSelectionTimeoutMS=4_000, timeoutMS=20_000)
        database = mongo[os.getenv("MONGODB_DB", "potata_ledger")]

    app.extensions["ledger_db"] = database
    app.register_blueprint(views)
    app.register_blueprint(create_api(login_allowed, credential_stamp))

    app.jinja_env.filters["money"] = format_money
    app.jinja_env.filters["amount_input"] = format_amount
    app.jinja_env.globals.update(
        csrf_token=csrf_token, people=profiles, first_year=FIRST_YEAR, last_year=LAST_YEAR,
        accounts=ACCOUNTS, enabled_accounts=enabled_accounts, wallet_today=today,
    )

    @app.before_request
    def authenticate():
        g.person = profiles.get(session.get("person"))
        if g.person and session.get("credential") != credential_stamp(g.person):
            session.clear()
            g.person = None
        if request.path.startswith("/api/v1/"):
            g.person = None
            return
        if request.endpoint is None:
            return
        if request.endpoint == "static":
            # Only the public asset directory is eligible for local static serving.
            if not request.view_args["filename"].startswith("assets/"):
                abort(404)
            return
        if request.endpoint != "login" and not g.person:
            return redirect(url_for("login"), code=303)
        if g.person and request.endpoint not in {"login", "logout"}:
            ready = database.settings.find_one({"_id": "wallet_schema", "version": SCHEMA})
            if not ready:
                return render_template("error.html", code=503, title="Finish the account upgrade",
                                       message="Run the init-db command from the setup guide, then reload."), 503
        if request.method == "POST":
            expected = session.get("csrf", "")
            submitted = request.form.get("csrf_token", "")
            if not expected or not secrets.compare_digest(expected.encode(), submitted.encode()):
                abort(400)

    @app.after_request
    def security_headers(response):
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
            "form-action 'self'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/")
    def home():
        return redirect(url_for("views.dashboard", slug=default_slug()))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.person:
            return redirect(url_for("home"))
        if request.method == "GET":
            return render_template("login.html", username="")
        username = request.form.get("username", "").strip().lower()
        if not login_allowed(database, app.secret_key):
            return render_template("login.html", username=username[:64],
                                   error="Too many attempts. Try again in a few minutes."), 429
        person = next((profile for profile in profiles.values() if profile["username"] == username), None)
        password = request.form.get("password", "")
        hashed = (person or profiles[PEOPLE[0]])["hash"]
        if len(password) > 256 or not check_password_hash(hashed, password) or person is None:
            return render_template("login.html", username=username[:64],
                                   error="Check your username and password."), 401
        session.clear()
        session.permanent = True
        session.update(person=person["id"], credential=credential_stamp(person))
        return redirect(url_for("views.dashboard", slug=default_slug()), code=303)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"), code=303)

    def default_slug():
        return "joined" if app.config["ACCOUNT_MODE"] == "joined" else ("alif" if session.get("person") == "person1" else "samira")

    @app.get("/ledger/<scope>")
    @app.get("/ledger/<scope>/plan")
    def legacy(scope):
        if scope == "shared":
            slug = "joined"
        elif scope == "personal":
            slug = "alif" if g.person["id"] == "person1" else "samira"
        elif scope == "partner":
            slug = "samira" if g.person["id"] == "person1" else "alif"
        else:
            abort(404)
        account(slug)
        return redirect(url_for("views.dashboard", slug=slug))

    @app.cli.command("init-db")
    def init_db():
        """Create indexes and migrate existing ledger data into wallets."""
        initialize(database)
        click.echo("Wallets and indexes are ready.")

    def error_page(code):
        title, message = ERRORS[code]
        if request.path.startswith("/api/v1/"):
            return api_error(str(code), message, code)
        return render_template("error.html", code=code, title=title, message=message), code

    for status in ERRORS:
        app.register_error_handler(status, lambda error: error_page(error.code))

    @app.errorhandler(PyMongoError)
    def database_unavailable(error):
        # Driver errors can include connection and query details.
        app.logger.warning("MongoDB operation failed (%s)", type(error).__name__)
        return error_page(503)

    from werkzeug.exceptions import HTTPException

    @app.errorhandler(HTTPException)
    def http_error(error):
        if request.path.startswith("/api/v1/"):
            return api_error(error.name.lower().replace(" ", "_"), error.description, error.code)
        return error

    return app


# Deployment injects environment variables. The Flask CLI also loads .env locally.
if not HOSTED:
    load_dotenv()
app = create_app()
