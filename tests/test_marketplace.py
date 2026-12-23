import tempfile
import unittest
from pathlib import Path

from werkzeug.security import generate_password_hash

import app as monuali


class MarketplaceFlowTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        monuali.DB_PATH = Path(self.temp_dir.name) / "test.db"
        monuali.app.config.update(TESTING=True)
        monuali.init_db()
        with monuali.db() as connection:
            connection.execute(
                "INSERT INTO users(name,email,password,role,approved) VALUES(?,?,?,?,1)",
                ("Admin", "admin@example.com", generate_password_hash("admin-password"), "admin"),
            )
        self.client = monuali.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def token(self):
        with self.client.session_transaction() as session:
            token = session.get("csrf_token")
        if not token:
            self.client.get("/")
            with self.client.session_transaction() as session:
                token = session["csrf_token"]
        return token

    def post(self, url, data, **kwargs):
        return self.client.post(url, data={**data, "csrf_token": self.token()}, **kwargs)

    def test_seller_product_order_and_admin_commission(self):
        response = self.client.get("/register")
        self.assertEqual(response.status_code, 200)
        self.post("/register", {
            "name": "Local Shop", "email": "seller@example.com",
            "password": "seller-password", "role": "seller",
        })
        self.post("/login", {"email": "admin@example.com", "password": "admin-password"})
        with monuali.db() as connection:
            seller_id = connection.execute(
                "SELECT id FROM users WHERE email='seller@example.com'"
            ).fetchone()["id"]
        self.post("/panel", {"action": "approve_seller", "id": seller_id}, follow_redirects=True)
        self.post("/logout", {}, follow_redirects=True)
        self.post("/login", {"email": "seller@example.com", "password": "seller-password"})
        self.post("/panel", {
            "action": "add_product", "name": "Cotton Shirt", "description": "Blue shirt",
            "category": "Clothing", "price": "250.00", "stock": "3", "image_url": "",
        }, follow_redirects=True)
        with monuali.db() as connection:
            product_id = connection.execute(
                "SELECT id FROM products WHERE name='Cotton Shirt'"
            ).fetchone()["id"]
        self.post("/logout", {}, follow_redirects=True)
        self.post("/login", {"email": "admin@example.com", "password": "admin-password"})
        self.post("/panel", {"action": "approve_product", "id": product_id}, follow_redirects=True)
        self.post("/logout", {}, follow_redirects=True)

        self.post("/register", {
            "name": "Buyer", "email": "buyer@example.com",
            "password": "buyer-password", "role": "customer",
        })
        self.post("/login", {"email": "buyer@example.com", "password": "buyer-password"})
        self.post("/cart/add", {"product_id": product_id}, follow_redirects=True)
        response = self.post(
            "/checkout", {"phone": "9999999999", "address": "1 Market Road"},
            follow_redirects=True,
        )
        self.assertIn(b"Order placed with Cash on Delivery", response.data)
        self.assertIn(b"Order #1", response.data)
        with monuali.db() as connection:
            product = connection.execute("SELECT stock FROM products WHERE id=?", (product_id,)).fetchone()
            order = connection.execute("SELECT * FROM orders WHERE id=1").fetchone()
        self.assertEqual(product["stock"], 2)
        self.assertEqual(order["total_cents"], 25000)
        self.assertEqual(order["commission_cents"], 2500)

    def test_post_without_csrf_token_is_rejected(self):
        response = self.client.post("/cart/clear")
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
