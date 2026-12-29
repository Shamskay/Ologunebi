from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.urls import reverse
from decimal import Decimal

from .models import Category, MenuItem, Order, OrderItem, PaymentReceipt, PaymentSettings, Review


class CategoryModelTest(TestCase):
    def test_category_creation(self):
        cat = Category.objects.create(name="Soups", slug="soups", description="Nigerian soups")
        self.assertEqual(str(cat), "Soups")
        self.assertTrue(cat.is_active)


class MenuItemModelTest(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="Main Dishes", slug="main-dishes")

    def test_menu_item_creation(self):
        item = MenuItem.objects.create(
            category=self.category,
            name="Jollof Rice",
            slug="jollof-rice",
            price=Decimal("2500.00"),
            is_available=True,
        )
        self.assertEqual(str(item), "Jollof Rice")
        self.assertTrue(item.is_in_stock)

    def test_track_inventory_out_of_stock(self):
        item = MenuItem.objects.create(
            category=self.category,
            name="Limited Special",
            slug="limited-special",
            price=Decimal("5000.00"),
            is_available=True,
            track_inventory=True,
            stock_quantity=0,
        )
        self.assertFalse(item.is_in_stock)

    def test_no_inventory_tracking_always_in_stock(self):
        item = MenuItem.objects.create(
            category=self.category,
            name="Made to Order",
            slug="made-to-order",
            price=Decimal("3000.00"),
            is_available=True,
            track_inventory=False,
        )
        self.assertTrue(item.is_in_stock)


class OrderModelTest(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="Test", slug="test")
        self.item = MenuItem.objects.create(
            category=self.category, name="Test Item", slug="test-item", price=Decimal("1000.00")
        )
        self.order = Order.objects.create(
            customer_name="John Doe",
            customer_phone="08012345678",
            customer_address="123 Test St",
            total=Decimal("1000.00"),
        )

    def test_order_creation(self):
        self.assertEqual(str(self.order), f"Order #{self.order.pk} - John Doe")
        self.assertEqual(self.order.status, "pending")

    def test_items_total_property(self):
        OrderItem.objects.create(
            order=self.order, menu_item=self.item, quantity=2, price=Decimal("1000.00")
        )
        self.order.total = Decimal("2000.00")
        self.order.save()
        self.assertEqual(self.order.items_total, Decimal("2000.00"))


class ReviewModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="testuser", password="testpass123")
        self.category = Category.objects.create(name="Test", slug="test")
        self.item = MenuItem.objects.create(
            category=self.category, name="Test Item", slug="test-item", price=Decimal("1000.00")
        )

    def test_review_creation(self):
        review = Review.objects.create(
            menu_item=self.item, user=self.user, rating=5, comment="Great food!"
        )
        self.assertEqual(str(review), "testuser rated Test Item 5/5")

    def test_unique_together_constraint(self):
        Review.objects.create(menu_item=self.item, user=self.user, rating=5)
        with self.assertRaises(Exception):
            Review.objects.create(menu_item=self.item, user=self.user, rating=3)


class ViewsTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="customer", password="customerpass123")
        self.category = Category.objects.create(name="Main", slug="main")
        self.item = MenuItem.objects.create(
            category=self.category, name="Jollof Rice", slug="jollof-rice", price=Decimal("2500.00")
        )
        PaymentSettings.objects.create(
            bank_name="Test Bank",
            account_name="Test Account",
            account_number="1234567890",
            delivery_fee=Decimal("500.00"),
            tax_rate=Decimal("5.00"),
        )

    def test_menu_list_view(self):
        response = self.client.get(reverse("orders:menu_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Jollof Rice")

    def test_menu_detail_view(self):
        response = self.client.get(reverse("orders:menu_detail", kwargs={"slug": "jollof-rice"}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Jollof Rice")

    def test_search_menu_items(self):
        response = self.client.get(reverse("orders:menu_list") + "?search=jollof")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Jollof Rice")

    def test_cart_add_requires_post(self):
        response = self.client.get(reverse("orders:cart_add"))
        self.assertEqual(response.status_code, 405)

    def test_checkout_requires_cart_items(self):
        response = self.client.get(reverse("orders:checkout"))
        self.assertEqual(response.status_code, 302)  # redirects to cart

    def test_review_requires_login(self):
        response = self.client.get(reverse("orders:menu_detail", kwargs={"slug": "jollof-rice"}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "log in")

    def test_admin_requires_staff(self):
        self.client.login(username="customer", password="customerpass123")
        response = self.client.get(reverse("orders:admin_dashboard"))
        self.assertEqual(response.status_code, 302)  # redirects, not staff

    def test_admin_dashboard_staff_access(self):
        staff = User.objects.create_superuser("admin", "admin@test.com", "adminpass123")
        self.client.login(username="admin", password="adminpass123")
        response = self.client.get(reverse("orders:admin_dashboard"))
        self.assertEqual(response.status_code, 200)

    def test_review_submission_authenticated(self):
        self.client.login(username="customer", password="customerpass123")
        response = self.client.post(
            reverse("orders:add_review", kwargs={"slug": "jollof-rice"}),
            {"rating": "4", "comment": "Tasty!"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Review.objects.filter(menu_item=self.item, user=self.user).exists())
