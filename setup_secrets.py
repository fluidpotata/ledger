"""Create a local .env for two people, or generate a replacement password hash."""
import argparse
import getpass
import json
import os
import re
import secrets
from pathlib import Path

from werkzeug.security import generate_password_hash


def read_password(label):
    while True:
        password = getpass.getpass(f"{label} password (16–256 characters): ")
        if not 16 <= len(password) <= 256:
            print("Choose a longer passphrase or a password from a password manager.")
        elif password != getpass.getpass("Confirm password: "):
            print("The passwords differ. Try again.")
        else:
            return password


def hash_password(password):
    return generate_password_hash(password, method="scrypt:32768:8:1")


def read_profile(number):
    while True:
        name = input(f"Person {number} display name: ").strip()
        username = input(f"Person {number} username: ").strip().lower()
        if 1 <= len(name) <= 40 and re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", username):
            return name, username
        print("Use a name of 1–40 characters and a username with letters, numbers, dots, underscores or hyphens.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hash-only", action="store_true", help="Print a hash for password rotation.")
    args = parser.parse_args()
    if args.hash_only:
        print(hash_password(read_password("New")))
        return

    destination = Path(".env")
    if destination.exists():
        parser.error(".env already exists. Use --hash-only to rotate a password.")
    values = {
        "MONGODB_URI": "mongodb://127.0.0.1:27017/?replicaSet=rs0&directConnection=true",
        "ACCOUNT_MODE": "individual",
        "MONGODB_DB": "potata_ledger",
        "SECRET_KEY": secrets.token_urlsafe(48),
    }
    first_password = None
    for number in (1, 2):
        name, username = read_profile(number)
        if number == 2 and username == values["PERSON1_USERNAME"]:
            parser.error("Choose different usernames. No .env was written.")
        password = read_password(f"Person {number}")
        if password == first_password:
            parser.error("Choose different passwords. No .env was written.")
        first_password = password
        values.update({
            f"PERSON{number}_NAME": name,
            f"PERSON{number}_USERNAME": username,
            f"PERSON{number}_PASSWORD_HASH": hash_password(password),
        })

    with os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                   encoding="utf-8") as output:
        for key, value in values.items():
            output.write(f"{key}={json.dumps(value, ensure_ascii=False)}\n")
    print("Created .env with two logins and a local MongoDB URI.")


if __name__ == "__main__":
    main()
