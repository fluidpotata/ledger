# Android API v1

Deploy this updated Flask project, keep your existing environment variables and MongoDB database, then run `python -m flask --app app init-db` once to add the API session index. The web interface continues to use its original login.

All routes below start with `/api/v1`. API requests and responses use JSON.

## Sign in

```http
POST /api/v1/auth/login
Content-Type: application/json

{"username":"your-username","password":"your-password"}
```

A successful response is `{"data":{"access_token":"...","token_type":"Bearer","expires_at":"...","user":{"id":"person1","name":"Alif"}}}`.

Send `Authorization: Bearer <access_token>` on subsequent requests. Tokens expire after 30 days. The server stores a hash of each token and enforces its expiry on every request. Changing a profile's password hash, rotating `SECRET_KEY` or signing out invalidates affected sessions.

API authentication is independent of browser cookies. JSON requests with a bearer credential use the existing database and money operations.

## Request conventions

- Input field values are strings, including decimal amounts, dates and revisions. Use `"amount":"1250.50"` for BDT.
- Response fields ending in `_minor` contain integer paisa. Divide by 100 for taka.
- Document IDs are returned as `id`.
- Successful responses wrap their result in `data`.
- Errors use `{"error":{"code":"validation_error","message":"..."}}` with an HTTP error status.
- Wallet, entry, transfer, target and loan mutations require an `Idempotency-Key` header of 16–128 letters, numbers, hyphens or underscores. Generate one UUID per submitted action and reuse it if that action needs retrying.
- Dates use `YYYY-MM-DD`, report months use `YYYY-MM`. Completed entries use today's Dhaka date or an earlier date.
- Slugs are `alif`, `samira`, `joined`. Internal account keys used in loan bodies are `person1`, `person2`, `shared`. Read these mappings from `GET /config`.
- The configured account mode applies to every API route. In Joined mode only `joined` appears in configuration and personal routes return 404.

## Routes

| Method | Path | Fields or result |
| --- | --- | --- |
| POST | `/auth/login` | `username, password` |
| POST | `/auth/logout` | Revoke the current session |
| GET | `/config` | User, mode, accounts, date, categories, wallet kinds |
| GET | `/overview?month=YYYY-MM` | Household and account totals |
| GET | `/accounts/{slug}/dashboard?month=YYYY-MM` | Cash, wallets, goals, monthly report, expected total, notes, budget |
| GET / POST | `/accounts/{slug}/wallets` | Create with `name, kind, amount, details` |
| PUT | `/accounts/{slug}/wallets/{id}` | `name, details` |
| POST | `/accounts/{slug}/wallets/{id}/reconcile` | `amount, details` |
| POST | `/accounts/{slug}/transfers` | `source, destination, amount, details` |
| GET | `/accounts/{slug}/entries?month=YYYY-MM&page=1` | Posted entries, 25 per page, `has_more` |
| GET | `/accounts/{slug}/entries?status=expected&page=1` | Pending income, all dates |
| POST | `/accounts/{slug}/entries` | `description, wallet, amount, date, kind, category, details`. Add `status=expected` for pending income. |
| PUT | `/accounts/{slug}/entries/{id}` | Updated entry fields and `revision` |
| DELETE | `/accounts/{slug}/entries/{id}` | JSON body containing `revision` |
| POST | `/accounts/{slug}/entries/{id}/receive` | `wallet, amount, date, revision` |
| GET / POST | `/accounts/{slug}/goals` | Create with `name, amount, due_date, details` |
| PUT | `/accounts/{slug}/goals/{id}` | `name, amount, due_date, details` |
| POST | `/accounts/{slug}/goals/{id}/fund` | `wallet=all` or wallet ID, `method=fixed` or `percent`, `amount` |
| POST | `/accounts/{slug}/goals/{id}/release` | `amount` |
| POST | `/accounts/{slug}/goals/{id}/spend` | `wallet, amount, category, details` |
| GET / POST | `/accounts/{slug}/loans` | Create with `lender, borrower, source, destination, purpose, amount, date, due_date, details` |
| POST | `/accounts/{slug}/loans/{id}/repayments` | `source, destination, amount, date` |
| GET / PUT | `/accounts/{slug}/details` | `details` |
| PUT | `/accounts/{slug}/budget` | `month, amount`, or `month, clear=1` |

Optional notes and dates may be omitted or sent as empty strings. Valid wallet kinds are `cash`, `bank`, `mfs`, `card`, `other`.

The Android app uses these routes directly. Deploying the backend at a new URL requires changing the app's saved Backend setting, which clears its previous login.
