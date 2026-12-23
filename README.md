# Monuali

Monuali - Multi-Vendor Online Shopping Marketplace. Customers can browse products and place Cash on Delivery orders. Sellers can manage products and stock. Admin can approve sellers and manage orders and commissions.

This Flask/SQLite multi-vendor marketplace lets customers browse, search, place Cash on Delivery (COD) orders, and track their order status. Sellers can apply, submit products for approval, and view orders containing their products. The admin can approve sellers and listings, update order status, and configure the commission rate.

## Run locally

Requires Python 3.10 or later.

```bash
cd monuali
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Set the owner/admin credentials before starting the app. Use a unique long password and a random secret:

```bash
export MONUALI_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export ADMIN_EMAIL="you@example.com"
export ADMIN_PASSWORD="use-a-unique-strong-password"
python app.py
```

Open `http://127.0.0.1:5000`. The first startup creates the SQLite database and admin account. The default commission is 10%; change it in the admin dashboard. To use a non-default database path, set `MONUALI_DB`.

## Publish on a host

Push this project to your GitHub repository and connect that repository to a Python web host. Configure the build command as `pip install -r requirements.txt` and the start command as `gunicorn --bind 0.0.0.0:$PORT app:app` (or use the included `Procfile`). Add `MONUALI_SECRET`, `ADMIN_EMAIL`, and `ADMIN_PASSWORD` as private environment variables in the host dashboard. Do not commit credentials. Confirm that the host supports persistent writable storage and point `MONUALI_DB` to that persistent location before using the app for real orders.

Free hosting availability, sleep limits, and persistent disks change over time. A host without persistent storage can lose users, products, and orders on restart/redeploy; that is not safe for a real marketplace.

## Test

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Important launch limitations

- COD is the only payment method. The app does not collect payments, transfer seller payouts, or automatically collect your commission. It records the configured commission on each order; COD commission settlement must be handled between the platform owner and each seller until a payment provider and payout process are integrated.
- Order tracking is the status entered by the admin, not carrier/live tracking.
- SQLite is suitable for local development and a small pilot. A free hosting tier may sleep or erase local files, including SQLite data. Before accepting real customer orders, confirm the host's current storage/backups policy and move to persistent storage. Do not put real customer data on an ephemeral deployment.
- HTTPS, a persistent database, backups, delivery operations, seller terms, privacy/return policies, and Indian tax/compliance requirements need to be handled before a public commercial launch. There is no way to guarantee a durable, production marketplace with zero operating cost.
- Set a stable `MONUALI_SECRET` in production and keep `ADMIN_PASSWORD` private. Never commit `.env` or `store.db`.
