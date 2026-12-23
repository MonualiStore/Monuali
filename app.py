import json
import os
import re
import secrets
import sqlite3
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import wraps
from pathlib import Path

from flask import (
    Flask, abort, flash, g, redirect, render_template, request, session, url_for
)
from werkzeug.security import check_password_hash, generate_password_hash


ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("MONUALI_DB", ROOT / "store.db"))
ORDER_STATUSES = ("Pending", "Processing", "Shipped", "Delivered", "Cancelled")

app = Flask(__name__)
app.secret_key = os.environ.get("MONUALI_SECRET") or secrets.token_hex(32)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024


def db():
    connection = sqlite3.connect(DB_PATH, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db() as connection:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('customer', 'seller', 'admin')),
                approved INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY,
                seller_id INTEGER NOT NULL REFERENCES users(id),
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL,
                price_cents INTEGER NOT NULL CHECK(price_cents > 0),
                stock INTEGER NOT NULL CHECK(stock >= 0),
                image_url TEXT NOT NULL DEFAULT '',
                approved INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY,
                buyer_id INTEGER NOT NULL REFERENCES users(id),
                buyer_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                address TEXT NOT NULL,
                total_cents INTEGER NOT NULL,
                commission_cents INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'Pending',
                items TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            INSERT OR IGNORE INTO settings(key, value) VALUES ('commission_bps', '1000');
            CREATE INDEX IF NOT EXISTS products_public_idx ON products(approved, category);
            CREATE INDEX IF NOT EXISTS orders_buyer_idx ON orders(buyer_id, id);
        """)

        admin_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
        admin_password = os.environ.get("ADMIN_PASSWORD", "")
        if bool(admin_email) != bool(admin_password):
            raise RuntimeError("Set both ADMIN_EMAIL and ADMIN_PASSWORD to create the admin account.")
        if admin_email and not connection.execute(
            "SELECT 1 FROM users WHERE role='admin'"
        ).fetchone():
            connection.execute(
                "INSERT INTO users(name,email,password,role,approved) VALUES(?,?,?,?,1)",
                ("Monuali Admin", admin_email, generate_password_hash(admin_password), "admin"),
            )


init_db()


@app.template_filter("money")
def money(cents):
    return f"₹{(cents or 0) / 100:,.2f}"


@app.template_filter("fromjson")
def fromjson(value):
    return json.loads(value)


@app.context_processor
def inject_globals():
    with db() as connection:
        categories = connection.execute(
            "SELECT DISTINCT category FROM products WHERE approved=1 ORDER BY category"
        ).fetchall()
    return {
        "categories": [row["category"] for row in categories],
        "csrf_token": csrf_token,
    }


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


@app.before_request
def verify_csrf():
    if request.method == "GET":
        csrf_token()
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        submitted = request.form.get("csrf_token", "")
        if not submitted or not secrets.compare_digest(
            submitted, session.get("csrf_token", "")
        ):
            abort(400, description="Invalid or missing form token. Reload the page and try again.")


def current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    with db() as connection:
        return connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()


def login_required(role=None):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if not user:
                flash("Please sign in first.")
                return redirect(url_for("login", next=request.path))
            if role and user["role"] != role:
                abort(403)
            g.user = user
            return view(*args, **kwargs)
        return wrapped
    return decorator


def to_cents(value):
    try:
        amount = Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError):
        raise ValueError("Enter a valid product price.")
    if not amount.is_finite() or amount <= 0 or amount > Decimal("99999999"):
        raise ValueError("Price must be greater than zero and within the supported limit.")
    return int(amount * 100)


def get_commission_bps(connection):
    row = connection.execute(
        "SELECT value FROM settings WHERE key='commission_bps'"
    ).fetchone()
    return int(row["value"]) if row else 1000


@app.route("/")
def home():
    query = request.args.get("q", "").strip()[:100]
    category = request.args.get("category", "").strip()[:80]
    with db() as connection:
        products = connection.execute("""
            SELECT p.*, u.name AS seller_name
            FROM products p JOIN users u ON u.id=p.seller_id
            WHERE p.approved=1 AND u.approved=1 AND p.stock>0
              AND (?='' OR p.name LIKE ? OR p.description LIKE ?)
              AND (?='' OR p.category=?)
            ORDER BY p.created_at DESC
        """, (query, f"%{query}%", f"%{query}%", category, category)).fetchall()
    return render_template("home.html", products=products, q=query, selected_category=category)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:100]
        email = request.form.get("email", "").strip().lower()[:254]
        password = request.form.get("password", "")
        role = request.form.get("role", "customer")
        if not name or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            flash("Enter your name and a valid email address.")
        elif len(password) < 8:
            flash("Password must contain at least 8 characters.")
        elif role not in ("customer", "seller"):
            abort(400)
        else:
            with db() as connection:
                try:
                    connection.execute(
                        "INSERT INTO users(name,email,password,role,approved) VALUES(?,?,?,?,?)",
                        (name, email, generate_password_hash(password), role, 0 if role == "seller" else 1),
                    )
                except sqlite3.IntegrityError:
                    flash("That email address is already registered.")
                else:
                    flash("Seller account submitted for admin approval." if role == "seller"
                          else "Account created. You can now sign in.")
                    return redirect(url_for("login"))
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        with db() as connection:
            user = connection.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if user and check_password_hash(user["password"], request.form.get("password", "")):
            if user["role"] == "seller" and not user["approved"]:
                flash("Your seller account is awaiting admin approval.")
            else:
                session.clear()
                session["user_id"] = user["id"]
                destination = request.args.get("next", "")
                return redirect(destination if destination.startswith("/") and not destination.startswith("//")
                                else url_for("panel" if user["role"] in ("seller", "admin") else "home"))
        else:
            flash("Email or password is incorrect.")
    return render_template("login.html")


@app.post("/logout")
@login_required()
def logout():
    session.clear()
    return redirect(url_for("home"))


@app.route("/panel", methods=["GET", "POST"])
@login_required()
def panel():
    user = g.user
    with db() as connection:
        if request.method == "POST":
            action = request.form.get("action", "")
            if user["role"] == "admin":
                record_id = request.form.get("id", type=int)
                if action == "approve_seller" and record_id:
                    connection.execute(
                        "UPDATE users SET approved=1 WHERE id=? AND role='seller'", (record_id,)
                    )
                elif action == "approve_product" and record_id:
                    connection.execute("UPDATE products SET approved=1 WHERE id=?", (record_id,))
                elif action == "set_status" and record_id:
                    status = request.form.get("status", "")
                    if status not in ORDER_STATUSES:
                        abort(400)
                    order = connection.execute("SELECT * FROM orders WHERE id=?", (record_id,)).fetchone()
                    if not order:
                        abort(404)
                    if order["status"] == "Cancelled" and status != "Cancelled":
                        flash("Cancelled orders cannot be reopened.")
                        return redirect(url_for("panel"))
                    if order["status"] != "Cancelled" and status == "Cancelled":
                        for item in json.loads(order["items"]):
                            connection.execute(
                                "UPDATE products SET stock=stock+? WHERE id=?",
                                (item["qty"], item["product_id"]),
                            )
                    connection.execute("UPDATE orders SET status=? WHERE id=?", (status, record_id))
                elif action == "set_commission":
                    try:
                        percent = Decimal(request.form.get("commission", ""))
                        if not percent.is_finite() or percent < 0 or percent > 50:
                            raise ValueError
                    except (InvalidOperation, ValueError):
                        flash("Commission must be between 0% and 50%.")
                    else:
                        bps = int((percent * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                        connection.execute(
                            "UPDATE settings SET value=? WHERE key='commission_bps'", (str(bps),)
                        )
                else:
                    abort(400)
            elif user["role"] == "seller" and user["approved"] and action == "add_product":
                name = request.form.get("name", "").strip()[:120]
                description = request.form.get("description", "").strip()[:2000]
                category = request.form.get("category", "").strip()[:80]
                image_url = request.form.get("image_url", "").strip()[:500]
                try:
                    price_cents = to_cents(request.form.get("price", ""))
                    stock = int(request.form.get("stock", ""))
                    if not name or not category or stock < 0 or stock > 1_000_000:
                        raise ValueError
                    if image_url and not image_url.startswith("https://"):
                        raise ValueError
                except (ValueError, TypeError):
                    flash("Enter a product name, category, valid price and non-negative stock. Images must use HTTPS.")
                else:
                    connection.execute("""
                        INSERT INTO products(seller_id,name,description,category,price_cents,stock,image_url)
                        VALUES(?,?,?,?,?,?,?)
                    """, (user["id"], name, description, category, price_cents, stock, image_url))
                    flash("Product submitted; it will appear in the shop after admin approval.")
            else:
                abort(403)
            return redirect(url_for("panel"))

        if user["role"] == "admin":
            pending_sellers = connection.execute(
                "SELECT id,name,email FROM users WHERE role='seller' AND approved=0 ORDER BY id"
            ).fetchall()
            pending_products = connection.execute("""
                SELECT p.*,u.name AS seller_name FROM products p JOIN users u ON u.id=p.seller_id
                WHERE p.approved=0 ORDER BY p.id
            """).fetchall()
            orders = connection.execute("""
                SELECT * FROM orders ORDER BY id DESC LIMIT 100
            """).fetchall()
            commission_bps = get_commission_bps(connection)
            sales_cents = connection.execute(
                "SELECT COALESCE(SUM(total_cents),0) AS total FROM orders WHERE status!='Cancelled'"
            ).fetchone()["total"]
            commission_cents = connection.execute(
                "SELECT COALESCE(SUM(commission_cents),0) AS total FROM orders WHERE status!='Cancelled'"
            ).fetchone()["total"]
            return render_template(
                "admin_panel.html", pending_sellers=pending_sellers,
                pending_products=pending_products, orders=orders,
                commission_bps=commission_bps, sales_cents=sales_cents,
                commission_cents=commission_cents, statuses=ORDER_STATUSES
            )

        products = connection.execute(
            "SELECT * FROM products WHERE seller_id=? ORDER BY id DESC", (user["id"],)
        ).fetchall()
        all_orders = connection.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
        seller_orders = []
        for order in all_orders:
            items = [item for item in json.loads(order["items"]) if item["seller_id"] == user["id"]]
            if items:
                seller_orders.append({"order": order, "items": items})
        return render_template("seller_panel.html", products=products, seller_orders=seller_orders)


@app.post("/cart/add")
def add_to_cart():
    product_id = request.form.get("product_id", type=int)
    with db() as connection:
        product = connection.execute("""
            SELECT p.* FROM products p JOIN users u ON u.id=p.seller_id
            WHERE p.id=? AND p.approved=1 AND u.approved=1 AND p.stock>0
        """, (product_id,)).fetchone()
    if not product:
        flash("That product is unavailable.")
        return redirect(url_for("home"))
    cart = dict(session.get("cart", {}))
    key = str(product["id"])
    cart[key] = min(int(cart.get(key, 0)) + 1, product["stock"])
    session["cart"] = cart
    flash("Added to your cart.")
    return redirect(url_for("cart"))


@app.route("/cart")
def cart():
    cart_items, total_cents = [], 0
    valid_cart = {}
    with db() as connection:
        for product_id, quantity in session.get("cart", {}).items():
            product = connection.execute("""
                SELECT p.* FROM products p JOIN users u ON u.id=p.seller_id
                WHERE p.id=? AND p.approved=1 AND u.approved=1
            """, (product_id,)).fetchone()
            if product and product["stock"] > 0:
                try:
                    quantity = min(max(int(quantity), 1), product["stock"])
                except (TypeError, ValueError):
                    continue
                valid_cart[str(product["id"])] = quantity
                cart_items.append({"product": product, "qty": quantity})
                total_cents += product["price_cents"] * quantity
    if valid_cart != session.get("cart", {}):
        session["cart"] = valid_cart
    return render_template("cart.html", cart_items=cart_items, total_cents=total_cents)


@app.post("/cart/clear")
def clear_cart():
    session.pop("cart", None)
    return redirect(url_for("cart"))


@app.route("/checkout", methods=["GET", "POST"])
@login_required("customer")
def checkout():
    cart_data = session.get("cart", {})
    with db() as connection:
        products = []
        for product_id, quantity in cart_data.items():
            product = connection.execute("""
                SELECT p.* FROM products p JOIN users u ON u.id=p.seller_id
                WHERE p.id=? AND p.approved=1 AND u.approved=1
            """, (product_id,)).fetchone()
            if not product or int(quantity) < 1 or int(quantity) > product["stock"]:
                flash("A cart item is unavailable or has insufficient stock. Please review your cart.")
                return redirect(url_for("cart"))
            products.append((product, int(quantity)))
        if not products:
            flash("Your cart is empty.")
            return redirect(url_for("cart"))
        total_cents = sum(product["price_cents"] * quantity for product, quantity in products)
        if request.method == "POST":
            phone = request.form.get("phone", "").strip()[:30]
            address = request.form.get("address", "").strip()[:1000]
            if not phone or not address:
                flash("Phone number and delivery address are required.")
                return render_template("checkout.html", products=products, total_cents=total_cents)
            commission_bps = get_commission_bps(connection)
            items = []
            commission_total = 0
            connection.execute("BEGIN IMMEDIATE")
            for product, quantity in products:
                updated = connection.execute(
                    "UPDATE products SET stock=stock-? WHERE id=? AND stock>=?",
                    (quantity, product["id"], quantity),
                )
                if updated.rowcount != 1:
                    connection.rollback()
                    flash("Stock changed while you were checking out. Please review your cart.")
                    return redirect(url_for("cart"))
                commission = (product["price_cents"] * quantity * commission_bps + 5000) // 10000
                commission_total += commission
                items.append({
                    "product_id": product["id"], "product": product["name"],
                    "qty": quantity, "seller_id": product["seller_id"],
                    "price_cents": product["price_cents"], "commission_cents": commission,
                })
            connection.execute("""
                INSERT INTO orders(buyer_id,buyer_name,phone,address,total_cents,commission_cents,items)
                VALUES(?,?,?,?,?,?,?)
            """, (g.user["id"], g.user["name"], phone, address, total_cents,
                  commission_total, json.dumps(items, ensure_ascii=False)))
            session.pop("cart", None)
            flash("Order placed with Cash on Delivery.")
            return redirect(url_for("my_orders"))
    return render_template("checkout.html", products=products, total_cents=total_cents)


@app.route("/orders")
@login_required("customer")
def my_orders():
    with db() as connection:
        orders = connection.execute(
            "SELECT * FROM orders WHERE buyer_id=? ORDER BY id DESC", (g.user["id"],)
        ).fetchall()
    return render_template("orders.html", orders=orders)


@app.errorhandler(400)
def bad_request(error):
    return render_template("error.html", code=400, message=getattr(error, "description", "Bad request")), 400


@app.errorhandler(403)
def forbidden(_error):
    return render_template("error.html", code=403, message="You do not have permission to access this page."), 403


@app.errorhandler(404)
def not_found(_error):
    return render_template("error.html", code=404, message="The page or item was not found."), 404


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")))
