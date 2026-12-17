# Potata Ledger

A Flask and MongoDB household finance app with wallets, savings targets, expected earnings and borrowing between household accounts.

Use the sun/moon button to switch between light and dark mode. The choice is saved per browser and defaults to your device preference.

## Accounts and modes

| Account | Theme | Typical wallets |
| --- | --- | --- |
| Alif | Green | Cash, bank, MFS, card |
| Samira | Pink | Cash, bank, MFS, card |
| Joined | Blue | Shared cash, shared bank, shared MFS |

Configure one environment variable in your local `.env` or hosting settings.

```dotenv
ACCOUNT_MODE=individual
```

Individual mode shows all three accounts in the left sidebar and includes an All accounts view. Both authenticated users can manage the household's three accounts.

```dotenv
ACCOUNT_MODE=joined
```

Joined mode opens the blue Joined account directly. The account-selection sidebar disappears. Personal account URLs, the combined view and inter-account borrowing routes are disabled. Wallet transfers within Joined remain available. Changing the mode keeps the stored account data so you can switch back later.

The two login slots are still `PERSON1` and `PERSON2`. Set their display names to Alif and Samira during setup. The account identities in the money interface are Alif, Samira and Joined.

## Wallets and details

Create one wallet for each place you keep money. Use **Liquid cash** for physical cash and a stashed wallet for **Bank**, **MFS**, **Card** or **Other**. Wallets have a name, an opening balance and a details area for helpful references and notes. Cards track stored debit or prepaid money. Each account also has a Details tab for general notes.

Use **Add money** and **Record expense** for completed income and spending, choosing the wallet involved. Use **Move money** for a transfer between wallets of the same account. Use **Update balance** to reconcile a wallet with the balance you actually have. Reconciliations appear in wallet movement history.

## Targets and availability

- **Total money** is the sum of all wallet balances for the selected account.
- **Reserved** is money allocated to active targets across those wallets.
- **Available money** equals total money minus reserved money.
- Liquid and stashed totals include their reserved portions. Each wallet shows its own total, reserved and available amounts.

Create a target with a name, total cost, optional target date and notes. Then choose **Reserve money**, select all wallets or one specific wallet, and choose a fixed amount in BDT or a percentage.

Percentage funding applies once to the selected wallets' currently available money. It is capped at the target's remaining cost. A target's cost by itself reserves zero. Funding across all wallets is split in proportion to their available amounts, with exact rounding to paisa.

For example, Alif has ৳20,000 in cash and ৳50,000 in a bank wallet. An iPhone target costs ৳60,000.

| Action | Total money | Reserved | Available |
| --- | --- | --- | --- |
| Create the target | ৳70,000 | ৳0 | ৳70,000 |
| Reserve 50% from all wallets | ৳70,000 | ৳35,000 | ৳35,000 |
| Reserve another fixed ৳10,000 | ৳70,000 | ৳45,000 | ৳25,000 |

After the 50% action, ৳10,000 is reserved in cash and ৳25,000 in the bank. Transfers, expenses and lending can use each wallet's remaining available money. Multiple targets share that limit, which prevents reserving the same money twice.

**Release** returns an amount from a target to available money. **Spend** uses money reserved in a selected wallet, records an expense and moves that amount into the target's spent history. The target's progress shows reserved plus already spent money. Edit the target's details to adjust its cost or notes. Recorded target spending stays in its history.

## Borrowing between accounts

Use **Borrow / lend** to select the lending account, its source wallet, the borrowing account and its receiving wallet. All pairs among Alif, Samira and Joined are supported. For example, Alif's bank can lend to Joined's cash, or Joined's MFS can lend to Samira's bank.

The lending wallet decreases and the receiving wallet increases together. The loan records its original amount, outstanding balance, date, optional due date and details. Add partial or full repayments, selecting a wallet from each account for the return movement.

Loans and repayments are tracked separately from earnings and expenses. They cancel out in the All accounts total. Reserved money must be released before it can be lent. Resubmitting a completed form uses the original operation, protecting against duplicate balance changes.

## Expected earnings and reports

The Expected tab records pending income with a destination wallet, amount and expected date. On receipt, enter the actual amount and date. The same entry becomes completed income and increases the selected wallet exactly once.

The monthly report summarizes completed earnings and expenses, with an optional spending budget. Wallet totals and target reserves always reflect current money while the month filter applies to earnings and spending.

## Run locally

Python 3.12 and a MongoDB replica set are required. Atlas supports transactions. The included Docker Compose setup runs a local single-node replica set.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python setup_secrets.py
docker compose up -d --wait mongodb
python -m flask --app app init-db
python -m flask --app app run
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000). Use the logins you created. To use both logins at once, open separate browser profiles.

The setup script creates a private local `.env`, including `ACCOUNT_MODE=individual`, both password hashes and a random session signing key. The default database URI is `mongodb://127.0.0.1:27017/?replicaSet=rs0&directConnection=true`.

## Upgrade an existing installation

Keep your existing `.env`, database and profile slots. Install this release's dependencies, update Docker Compose if you use the local database, and run `python -m flask --app app init-db` before starting the new app.

The migration creates an **Imported cash** wallet for each account with existing activity. It carries over opening cash, posted earnings, expenses and outstanding loans into the wallet balance. Existing reserves become funded targets. Transactions keep their IDs and are linked to the imported wallet. The migration is atomic and safe to rerun.

After upgrading, create your real bank and MFS wallets with zero opening balances and move available money from Imported cash into them. Release imported target allocations first if the reserved money also needs to move. Review any negative balances inherited from incomplete older records and use Update balance to reconcile them.

## Deploy to Vercel with MongoDB Atlas

1. In Atlas, create a database user with `readWrite` on the app database only. Copy the [Python driver connection string](https://www.mongodb.com/docs/atlas/driver-connection/). URL-encode special characters in the database password when substituting it into the URI.
2. Add your setup machine to the Atlas IP access list temporarily. Set `MONGODB_URI` to the Atlas connection string in your local `.env` and run `python -m flask --app app init-db` once to create indexes. This command is safe to rerun.
3. [Import the project in Vercel](https://vercel.com/docs/frameworks/backend/flask) with the Flask preset and default build settings. Set the following environment variables for **Production** before deploying. Keep the real database and credentials out of preview deployments.
4. Configure [static egress IPs](https://vercel.com/docs/networking/static-ips) or another restricted network path for the Vercel Function. Static IPs are available on supported paid plans. Allowlist that egress in Atlas. Use a Function region close to the Atlas cluster. Keep Atlas network access limited to the hosts that need it.
5. Deploy and open the deployment URL over HTTPS. Check the three account themes, wallet balances and the configured account mode. Remove your temporary Atlas setup IP when you no longer need it.

| Variable | Value |
| --- | --- |
| `MONGODB_URI` | Atlas driver URI including database credentials |
| `ACCOUNT_MODE` | `individual` for Alif, Samira and Joined, or `joined` for Joined alone |
| `MONGODB_DB` | App database name, such as `potata_ledger` |
| `SECRET_KEY` | Random session signing key generated by `setup_secrets.py` |
| `PERSON1_NAME`, `PERSON2_NAME` | Display names |
| `PERSON1_USERNAME`, `PERSON2_USERNAME` | Two distinct usernames |
| `PERSON1_PASSWORD_HASH`, `PERSON2_PASSWORD_HASH` | The corresponding hash values from `.env` |
| `COOKIE_SECURE` | Set to `1` for HTTPS hosting |

Copy raw variable values into Vercel without the surrounding quotes from `.env`. Only share each person's own login with them. To rotate a password, run `python setup_secrets.py --hash-only`, update the relevant hash and redeploy. The previous sessions for that profile expire when the app sees the new hash. Keep the two profile slots attached to the same people because the ledger belongs to the slot. To invalidate every session, rotate `SECRET_KEY` and redeploy.

The entrypoint is `app.py`. Vercel serves `public/assets/` and runs Flask as a Function. Flask reuses one MongoDB client per warm process. Wallets, targets, earnings, expenses, loans and login counters live in MongoDB. The app uses a signed session cookie and checks CSRF tokens on form submissions. The production login limiter uses Vercel's platform-provided client IP.

## Android client

The Android app connects to this server through `/api/v1`. Deploy this version, rerun `python -m flask --app app init-db`, then enter its HTTPS base URL in the app. See [API.md](API.md) for the endpoint contract.

## Verify changes

Run the integration checks against a local test replica set.

```bash
TEST_MONGODB_URI='mongodb://127.0.0.1:27017/?replicaSet=rs0&directConnection=true' \
  python -m unittest discover -s tests -v
```

The tests create and remove randomly named databases. They cover the ৳70,000 savings example, percentage and fixed funding, simultaneous reservations, spending from a target, expected-income receipts, loan repayments, form retries, account themes, Joined-only access and migration.

Writes that affect balances use MongoDB transactions with idempotent form operations. Local standalone MongoDB requires conversion to a replica set before using these operations. Consult the [MongoDB transaction guide](https://www.mongodb.com/docs/languages/python/pymongo-driver/current/crud/transactions/).
