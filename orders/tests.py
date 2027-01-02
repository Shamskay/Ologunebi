from django.test import TestCase, Client, override_settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlencode

from django.utils import timezone
from datetime import timedelta

from .models import Category, MenuItem, Order, OrderItem, PaymentReceipt, PaymentSettings, Review, Invoice, CreditNote, OrderAccessChallenge
from .views import make_order_token
from .utils import normalize_phone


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

    def test_checkout_invalid_receipt_does_not_create_order_or_deduct_stock(self):
        self.item.track_inventory = True
        self.item.stock_quantity = 5
        self.item.save()
        self.client.post(reverse("orders:cart_add"), {"item_id": self.item.pk, "quantity": 2})

        response = self.client.post(reverse("orders:checkout"), {
            "customer_name": "John Doe",
            "customer_phone": "08012345678",
            "customer_address": "123 Test St",
            "receipt": SimpleUploadedFile("note.txt", b"hello", content_type="text/plain"),
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Order.objects.count(), 0)
        self.item.refresh_from_db()
        self.assertEqual(self.item.stock_quantity, 5)
        self.assertEqual(self.client.session["cart"], {str(self.item.pk): 2})

    def test_checkout_valid_receipt_creates_order_and_deducts_stock(self):
        self.item.track_inventory = True
        self.item.stock_quantity = 5
        self.item.save()
        self.client.post(reverse("orders:cart_add"), {"item_id": self.item.pk, "quantity": 2})

        response = self.client.post(reverse("orders:checkout"), {
            "customer_name": "John Doe",
            "customer_phone": "08012345678",
            "customer_address": "123 Test St",
            "receipt": SimpleUploadedFile("receipt.pdf", b"%PDF-1.4", content_type="application/pdf"),
        })

        self.assertEqual(response.status_code, 302)
        order = Order.objects.get()
        self.assertEqual(order.total, Decimal("5750.00"))
        expected = f"{reverse('orders:order_status', args=[order.pk])}?{urlencode({'token': make_order_token(order)})}"
        self.assertEqual(response.url, expected)
        self.item.refresh_from_db()
        self.assertEqual(self.item.stock_quantity, 3)
        self.assertTrue(hasattr(order, "receipt"))
        self.assertEqual(self.client.session["cart"], {})

    def test_checkout_insufficient_stock_does_not_create_order(self):
        self.item.track_inventory = True
        self.item.stock_quantity = 1
        self.item.save()
        self.client.post(reverse("orders:cart_add"), {"item_id": self.item.pk, "quantity": 2})

        response = self.client.post(reverse("orders:checkout"), {
            "customer_name": "John Doe",
            "customer_phone": "08012345678",
            "customer_address": "123 Test St",
        })

        self.assertEqual(response.status_code, 200, f"status={response.status_code} url={getattr(response, 'url', '')}")
        self.assertEqual(Order.objects.count(), 0)
        self.item.refresh_from_db()
        self.assertEqual(self.item.stock_quantity, 1)
        self.assertEqual(self.client.session["cart"], {str(self.item.pk): 2})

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


class CartTemplateTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.category = Category.objects.create(name="Cart", slug="cart")
        self.item = MenuItem.objects.create(
            category=self.category, name="Jollof Rice", slug="cart-jollof", price=Decimal("2500.00")
        )
        session = self.client.session
        session["cart"] = {str(self.item.pk): 2}
        session.save()

    def test_cart_renders_whatsapp_script_inside_page(self):
        response = self.client.get(reverse("orders:cart_view"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("function orderViaWhatsApp()", content)
        self.assertIn("function validateCartUpdate(form)", content)
        self.assertIn('id="cart-grand-total"', content)
        self.assertIn("wa.me/2347030084980", content)


class RefundCancelTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="ownerpass123")
        self.staff = User.objects.create_user(username="staff", password="staffpass123", is_staff=True)
        self.category = Category.objects.create(name="Meals", slug="meals")
        self.tracked = MenuItem.objects.create(
            category=self.category,
            name="Tracked Item",
            slug="tracked-item",
            price=Decimal("2000.00"),
            track_inventory=True,
            stock_quantity=10,
        )
        self.untracked = MenuItem.objects.create(
            category=self.category,
            name="Untracked Item",
            slug="untracked-item",
            price=Decimal("1500.00"),
            track_inventory=False,
        )

    def make_order(self, user=None, status="pending", refund_status="none", items=None):
        order = Order.objects.create(
            customer_name="John Doe",
            customer_phone="08012345678",
            customer_email="john@example.com",
            customer_address="123 Test St",
            user=user,
            status=status,
            refund_status=refund_status,
            total=Decimal("3500.00"),
        )
        for item, quantity in (items or []):
            OrderItem.objects.create(order=order, menu_item=item, quantity=quantity, price=item.price)
        return order

    def test_customer_cancel_restores_tracked_stock_only_and_ignores_second_cancel(self):
        self.tracked.stock_quantity = 8
        self.tracked.save()
        order = self.make_order(status="pending", items=[(self.tracked, 2), (self.untracked, 1)])
        token = make_order_token(order)
        url = f"{reverse('orders:cancel_order', args=[order.pk])}?{urlencode({'token': token})}"

        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.tracked.refresh_from_db()
        self.assertEqual(self.tracked.stock_quantity, 10)
        self.assertIsNone(self.untracked.stock_quantity)

        self.client.post(url)
        self.tracked.refresh_from_db()
        self.assertEqual(self.tracked.stock_quantity, 10)

    def test_admin_cancel_restores_stock_and_sets_refund_pending(self):
        self.tracked.stock_quantity = 8
        self.tracked.save()
        order = self.make_order(user=self.owner, status="payment_received", items=[(self.tracked, 2)])
        self.client.login(username="staff", password="staffpass123")
        url = reverse("orders:admin_cancel_order", args=[order.pk])

        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.assertEqual(order.refund_status, "pending")
        self.tracked.refresh_from_db()
        self.assertEqual(self.tracked.stock_quantity, 10)

        self.client.post(url)
        self.tracked.refresh_from_db()
        self.assertEqual(self.tracked.stock_quantity, 10)

    def test_non_staff_cannot_use_admin_cancel(self):
        self.tracked.stock_quantity = 8
        self.tracked.save()
        order = self.make_order(status="pending", items=[(self.tracked, 2)])
        self.client.login(username="owner", password="ownerpass123")

        response = self.client.post(reverse("orders:admin_cancel_order", args=[order.pk]))

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")
        self.tracked.refresh_from_db()
        self.assertEqual(self.tracked.stock_quantity, 8)

    def add_receipt(self, order, verified=False):
        return PaymentReceipt.objects.create(
            order=order,
            file=SimpleUploadedFile("receipt.pdf", b"%PDF-1.4", content_type="application/pdf"),
            is_verified=verified,
        )

    def test_customer_cancel_pending_with_receipt_marks_refund_pending(self):
        order = self.make_order(status="pending", refund_status="none")
        self.add_receipt(order)
        token = make_order_token(order)
        url = f"{reverse('orders:cancel_order', args=[order.pk])}?{urlencode({'token': token})}"

        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.assertEqual(order.refund_status, "pending")

    def test_customer_can_submit_bank_details_and_admin_mark_refunded(self):
        order = self.make_order(status="pending", refund_status="none")
        self.add_receipt(order)
        token = make_order_token(order)
        cancel_url = f"{reverse('orders:cancel_order', args=[order.pk])}?{urlencode({'token': token})}"
        self.client.post(cancel_url)

        refund_url = f"{reverse('orders:submit_refund_details', args=[order.pk])}?{urlencode({'token': token})}"
        response = self.client.post(refund_url, {
            "refund_bank_name": "Test Bank",
            "refund_account_number": "1234567890",
            "refund_account_name": "John Doe",
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.refund_status, "pending")
        self.assertEqual(order.refund_bank_name, "Test Bank")

        self.client.login(username="staff", password="staffpass123")
        response = self.client.post(reverse("orders:admin_mark_refunded", args=[order.pk]), {
            "refund_note": "Refunded after receipt review",
            "refund_reference": "REF-456",
            "refund_method": "bank_transfer",
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.refund_status, "refunded")
        self.assertTrue(CreditNote.objects.filter(order=order).exists())

    def test_customer_cancel_pending_without_receipt_marks_no_refund(self):
        order = self.make_order(status="pending", refund_status="none")
        token = make_order_token(order)
        url = f"{reverse('orders:cancel_order', args=[order.pk])}?{urlencode({'token': token})}"

        self.client.post(url)
        order.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.assertEqual(order.refund_status, "none")

        refund_url = f"{reverse('orders:submit_refund_details', args=[order.pk])}?{urlencode({'token': token})}"
        response = self.client.post(refund_url, {
            "refund_bank_name": "Test Bank",
            "refund_account_number": "1234567890",
            "refund_account_name": "John Doe",
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.refund_status, "none")

    def test_admin_verify_payment_does_not_revive_cancelled_order(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        receipt = self.add_receipt(order, verified=False)
        self.client.login(username="staff", password="staffpass123")
        response = self.client.post(reverse("orders:admin_order_detail", args=[order.pk]), {
            "action": "verify_payment",
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        receipt.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.assertEqual(order.refund_status, "pending")
        self.assertTrue(receipt.is_verified)
        self.assertFalse(CreditNote.objects.filter(order=order).exists())

    def test_admin_reject_payment_does_not_revive_cancelled_order(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        receipt = self.add_receipt(order, verified=False)
        self.client.login(username="staff", password="staffpass123")
        response = self.client.post(reverse("orders:admin_order_detail", args=[order.pk]), {
            "action": "reject_payment",
            "admin_note": "Receipt not credible",
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        receipt.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.assertEqual(order.refund_status, "none")
        self.assertFalse(receipt.is_verified)

    def test_refund_rejects_non_numeric_account_number(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        token = make_order_token(order)
        url = f"{reverse('orders:submit_refund_details', args=[order.pk])}?{urlencode({'token': token})}"
        response = self.client.post(url, {
            "refund_bank_name": "Test Bank",
            "refund_account_number": "2058*86734",
            "refund_account_name": "John Doe",
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.refund_bank_name, "")
        self.assertEqual(order.refund_account_number, "")

    def test_refund_rejects_short_account_number(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        token = make_order_token(order)
        url = f"{reverse('orders:submit_refund_details', args=[order.pk])}?{urlencode({'token': token})}"
        response = self.client.post(url, {
            "refund_bank_name": "Test Bank",
            "refund_account_number": "200215055",
            "refund_account_name": "John Doe",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.refund_bank_name, "")
        self.assertEqual(order.refund_account_number, "")
        self.assertEqual(order.refund_account_name, "")
        self.assertContains(response, "10-digit")

    def test_refund_rejects_account_number_with_asterisk(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        token = make_order_token(order)
        url = f"{reverse('orders:submit_refund_details', args=[order.pk])}?{urlencode({'token': token})}"
        response = self.client.post(url, {
            "refund_bank_name": "Test Bank",
            "refund_account_number": "2002*15055",
            "refund_account_name": "John Doe",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.refund_bank_name, "")
        self.assertEqual(order.refund_account_number, "")
        self.assertEqual(order.refund_account_name, "")
        self.assertContains(response, "must not contain asterisks")

    def test_refund_rejects_asterisk_in_bank_name(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        token = make_order_token(order)
        url = f"{reverse('orders:submit_refund_details', args=[order.pk])}?{urlencode({'token': token})}"
        response = self.client.post(url, {
            "refund_bank_name": "Ste*ling",
            "refund_account_number": "2002815055",
            "refund_account_name": "John Doe",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.refund_bank_name, "")
        self.assertEqual(order.refund_account_number, "")
        self.assertEqual(order.refund_account_name, "")
        self.assertContains(response, "Bank Name must not contain asterisks")

    def test_refund_rejects_asterisk_in_account_holder_name(self):
        order = Order.objects.create(
            customer_name="Shamskay",
            customer_phone="08012345678",
            customer_email="",
            customer_address="123 Test St",
            status="cancelled",
            refund_status="pending",
            total=Decimal("3500.00"),
        )
        token = make_order_token(order)
        url = f"{reverse('orders:submit_refund_details', args=[order.pk])}?{urlencode({'token': token})}"
        response = self.client.post(url, {
            "refund_bank_name": "Sterling",
            "refund_account_number": "2002815055",
            "refund_account_name": "Shams*kay",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.refund_bank_name, "")
        self.assertEqual(order.refund_account_number, "")
        self.assertEqual(order.refund_account_name, "")
        self.assertContains(response, "Account Holder Name must not contain asterisks")

    def test_refund_rejects_account_name_not_matching_order(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        token = make_order_token(order)
        url = f"{reverse('orders:submit_refund_details', args=[order.pk])}?{urlencode({'token': token})}"
        response = self.client.post(url, {
            "refund_bank_name": "Test Bank",
            "refund_account_number": "1234567890",
            "refund_account_name": "Jane Smith",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.refund_bank_name, "")
        self.assertEqual(order.refund_account_number, "")
        self.assertEqual(order.refund_account_name, "")
        self.assertContains(response, "must match")

    def test_refund_whatsapp_validates_refund_details(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        token = make_order_token(order)
        response = self.client.get(
            f"{reverse('orders:order_status', args=[order.pk])}?{urlencode({'token': token})}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Cache-Control"],
            "no-store, no-cache, must-revalidate, max-age=0",
        )
        content = response.content.decode()
        self.assertIn('data-customer-name="John Doe"', content)
        self.assertIn("function namesMatch(orderName, accountName)", content)
        self.assertIn("if (!namesMatch(orderName, values.accountName))", content)
        self.assertIn("Account holder name must match the name used when placing the order", content)
        self.assertIn("Bank Name must not contain asterisks", content)
        self.assertIn("Account Holder Name must not contain asterisks", content)
        self.assertIn("Account Number must be exactly 10 digits", content)
        self.assertIn("Account Number must be exactly 10 digits. Please correct it before submitting.", content)
        self.assertIn('id="refund-error-modal"', content)
        self.assertIn("refund-error-modal-ok", content)
        self.assertIn("showRefundError", content)
        self.assertIn('addEventListener("submit"', content)
        self.assertNotIn("alert(", content)
        self.assertIn("novalidate", content)
        self.assertIn("function cleanRefundText", content)
        self.assertIn("function hasAsterisk", content)
        self.assertIn("function clearAsterisk", content)
        self.assertIn("function clearRefundForm", content)
        self.assertIn("Clear Form", content)
        self.assertIn("Saved bank details were incomplete", content)
        self.assertIn('addEventListener("beforeinput"', content)
        self.assertIn('addEventListener("paste"', content)
        self.assertIn("asterisks are never sent", content)
        self.assertIn('message.indexOf("*")', content)
        self.assertIn('addEventListener("change"', content)
        self.assertIn('addEventListener("blur"', content)
        self.assertIn("clearInvalidInputs", content)
        self.assertIn("pageshow", content)
        self.assertIn("accountValid", content)
        self.assertIn('autocomplete="off"', content)

    def test_admin_mark_refunded_records_details_and_ignores_second_mark(self):
        order = self.make_order(user=self.owner, status="cancelled", refund_status="pending")
        order.refund_bank_name = "Test Bank"
        order.refund_account_number = "1234567890"
        order.refund_account_name = "John Doe"
        order.save()
        self.client.login(username="staff", password="staffpass123")
        url = reverse("orders:admin_mark_refunded", args=[order.pk])

        response = self.client.post(url, {
            "refund_note": "Refunded via transfer",
            "refund_bank_name": "Test Bank",
            "refund_account_number": "1234567890",
            "refund_account_name": "John Doe",
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.refund_status, "refunded")
        self.assertEqual(order.refund_note, "Refunded via transfer")
        self.assertIsNotNone(order.refunded_at)

        self.client.post(url, {"refund_note": "Again"})
        order.refresh_from_db()
        self.assertEqual(order.refund_note, "Refunded via transfer")

    def test_admin_mark_refunded_rejects_asterisk_in_bank_name(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        order.refund_bank_name = "Old Bank"
        order.refund_account_number = "1234567890"
        order.refund_account_name = "John Doe"
        order.save()
        self.client.login(username="staff", password="staffpass123")
        url = reverse("orders:admin_mark_refunded", args=[order.pk])

        response = self.client.post(url, {
            "refund_bank_name": "Ste*ling",
            "refund_account_number": "1234567890",
            "refund_account_name": "John Doe",
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.refund_status, "pending")
        self.assertEqual(order.refund_bank_name, "Old Bank")

    def test_admin_mark_refunded_rejects_asterisk_in_account_holder_name(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        order.refund_bank_name = "Old Bank"
        order.refund_account_number = "1234567890"
        order.refund_account_name = "John Doe"
        order.save()
        self.client.login(username="staff", password="staffpass123")
        url = reverse("orders:admin_mark_refunded", args=[order.pk])

        response = self.client.post(url, {
            "refund_bank_name": "Old Bank",
            "refund_account_number": "1234567890",
            "refund_account_name": "Shams*kay",
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.refund_status, "pending")
        self.assertEqual(order.refund_account_name, "John Doe")

    def test_admin_mark_refunded_rejects_non_10_digit_account_number(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        order.refund_bank_name = "Old Bank"
        order.refund_account_number = "1234567890"
        order.refund_account_name = "John Doe"
        order.save()
        self.client.login(username="staff", password="staffpass123")
        url = reverse("orders:admin_mark_refunded", args=[order.pk])

        response = self.client.post(url, {
            "refund_bank_name": "Old Bank",
            "refund_account_number": "12345",
            "refund_account_name": "John Doe",
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.refund_status, "pending")
        self.assertEqual(order.refund_account_number, "1234567890")


class RefundDocumentTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="ownerpass123")
        self.staff = User.objects.create_user(username="staff", password="staffpass123", is_staff=True)
        self.category = Category.objects.create(name="Meals", slug="meals-docs")
        self.item = MenuItem.objects.create(
            category=self.category,
            name="Jollof Rice",
            slug="jollof-rice-docs",
            price=Decimal("2000.00"),
        )
        self.order = Order.objects.create(
            customer_name="John Doe",
            customer_phone="08012345678",
            customer_email="john@example.com",
            customer_address="123 Test St",
            user=self.owner,
            status="cancelled",
            refund_status="pending",
            total=Decimal("3500.00"),
        )
        OrderItem.objects.create(order=self.order, menu_item=self.item, quantity=1, price=self.item.price)
        PaymentReceipt.objects.create(
            order=self.order,
            file=SimpleUploadedFile("receipt.pdf", b"%PDF-1.4", content_type="application/pdf"),
            is_verified=True,
        )

    def mark_refunded(self, **overrides):
        data = {
            "refund_note": "Refunded via transfer",
            "refund_reference": "REF-123",
            "refund_method": "bank_transfer",
            "refund_bank_name": "Test Bank",
            "refund_account_number": "1234567890",
            "refund_account_name": "John Doe",
        }
        data.update(overrides)
        self.client.login(username="staff", password="staffpass123")
        return self.client.post(reverse("orders:admin_mark_refunded", args=[self.order.pk]), data)

    def test_admin_mark_refunded_issues_invoice_and_credit_note(self):
        response = self.mark_refunded()
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.refund_status, "refunded")
        self.assertIsNotNone(self.order.refunded_at)

        invoice = Invoice.objects.get(order=self.order)
        credit_note = CreditNote.objects.get(order=self.order)
        self.assertTrue(invoice.number.startswith("INV-"))
        self.assertEqual(credit_note.original_invoice, invoice)
        self.assertEqual(credit_note.original_invoice_number, invoice.number)
        self.assertEqual(credit_note.amount, self.order.total)
        self.assertEqual(credit_note.refund_reference, "REF-123")
        self.assertEqual(credit_note.refund_method, "bank_transfer")
        self.assertEqual(credit_note.processed_by, self.staff)
        self.assertEqual(credit_note.note, "Refunded via transfer")
        self.assertTrue(invoice.file.name)
        self.assertTrue(credit_note.file.name)

    def test_credit_note_download_requires_token_and_returns_pdf(self):
        self.mark_refunded()
        credit_note = CreditNote.objects.get(order=self.order)
        url = reverse("orders:download_credit_note", args=[self.order.pk])
        self.client.logout()

        self.assertEqual(self.client.get(url).status_code, 404)

        token = make_order_token(self.order)
        with patch("reportlab.pdfbase.ttfonts.TTFont", side_effect=AssertionError("TTFont used")):
            response = self.client.get(f"{url}?{urlencode({'token': token})}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(b"".join(response.streaming_content).startswith(b"%PDF"))
        self.assertIn(credit_note.number, response["Content-Disposition"])

    def test_original_invoice_remains_unchanged_after_refund(self):
        self.client.login(username="owner", password="ownerpass123")
        invoice_url = reverse("orders:download_invoice", args=[self.order.pk])
        response = self.client.get(invoice_url)
        self.assertEqual(response.status_code, 200)

        invoice = Invoice.objects.get(order=self.order)
        issued_at = invoice.issued_at
        before = invoice.file.open("rb").read()

        self.client.logout()
        self.mark_refunded()

        invoice.refresh_from_db()
        self.assertEqual(invoice.issued_at, issued_at)
        self.assertEqual(invoice.file.open("rb").read(), before)

    def test_credit_note_download_generates_pdf_for_legacy_metadata(self):
        legacy_order = Order.objects.create(
            customer_name="Legacy Customer",
            customer_phone="08098765432",
            customer_email="legacy@example.com",
            customer_address="456 Old St",
            status="cancelled",
            refund_status="refunded",
            total=Decimal("1500.00"),
            refund_note="Legacy refund",
        )
        credit_note = CreditNote.objects.create(
            order=legacy_order,
            number="CN-LEGACY-TEST",
            issued_at=timezone.now(),
            amount=legacy_order.total,
            refund_reference="LEGACY-REF-1",
            refund_method="legacy",
            processed_by=None,
            note="Legacy refund",
            original_invoice=None,
            original_invoice_number="LEGACY-INV-1",
            original_invoice_issued_at=None,
        )
        token = make_order_token(legacy_order)
        response = self.client.get(
            f"{reverse('orders:download_credit_note', args=[legacy_order.pk])}?{urlencode({'token': token})}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(b"".join(response.streaming_content).startswith(b"%PDF"))
        credit_note.refresh_from_db()
        self.assertTrue(credit_note.file.name)

    def test_non_staff_cannot_mark_refunded(self):
        self.client.login(username="owner", password="ownerpass123")
        response = self.client.post(reverse("orders:admin_mark_refunded", args=[self.order.pk]), {
            "refund_note": "Nope",
        })
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.refund_status, "pending")
        self.assertFalse(CreditNote.objects.filter(order=self.order).exists())

    def test_customer_order_status_shows_credit_note(self):
        self.mark_refunded()
        credit_note = CreditNote.objects.get(order=self.order)
        token = make_order_token(self.order)
        self.client.logout()
        response = self.client.get(
            f"{reverse('orders:order_status', args=[self.order.pk])}?{urlencode({'token': token})}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, credit_note.number)
        self.assertContains(response, "Download Credit Note")

    def test_admin_order_detail_shows_credit_note(self):
        self.mark_refunded()
        credit_note = CreditNote.objects.get(order=self.order)
        self.client.login(username="staff", password="staffpass123")
        response = self.client.get(reverse("orders:admin_order_detail", args=[self.order.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, credit_note.number)
        self.assertContains(response, "Download Credit Note")

    def test_admin_order_detail_shows_refund_form_fields(self):
        self.client.login(username="staff", password="staffpass123")
        response = self.client.get(reverse("orders:admin_order_detail", args=[self.order.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Refund Reference")
        self.assertContains(response, "Refund Method")

    def test_second_mark_refunded_does_not_duplicate_credit_note(self):
        self.mark_refunded()
        count_before = CreditNote.objects.filter(order=self.order).count()
        self.mark_refunded()
        self.assertEqual(CreditNote.objects.filter(order=self.order).count(), count_before)


class AdminOrderSearchTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(username="admin", password="adminpass123", is_staff=True)
        self.category = Category.objects.create(name="Meals", slug="meals-search")
        self.item = MenuItem.objects.create(
            category=self.category,
            name="Jollof Rice",
            slug="jollof-rice-search",
            price=Decimal("2000.00"),
        )

    def make_order(self, name, phone, status="pending", refund_status="none"):
        return Order.objects.create(
            customer_name=name,
            customer_phone=phone,
            customer_email="",
            customer_address="123 Test St",
            status=status,
            refund_status=refund_status,
            total=Decimal("2000.00"),
        )

    def test_search_by_order_number(self):
        order = self.make_order("John Doe", "08011112222")
        self.client.login(username="admin", password="adminpass123")
        response = self.client.get(reverse("orders:admin_orders"), {"q": f"#{order.pk}"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"#{order.pk}")
        self.assertContains(response, "John Doe")

    def test_search_by_name_and_phone(self):
        self.make_order("Jane Smith", "08033334444")
        self.make_order("John Doe", "08055556666")
        self.client.login(username="admin", password="adminpass123")

        response = self.client.get(reverse("orders:admin_orders"), {"q": "Jane"})
        self.assertContains(response, "Jane Smith")
        self.assertNotContains(response, "John Doe")

        response = self.client.get(reverse("orders:admin_orders"), {"q": "08033334444"})
        self.assertContains(response, "Jane Smith")
        self.assertNotContains(response, "John Doe")

    def test_filter_by_refund_pending(self):
        self.make_order("Pending Refund Customer", "08077778888", status="cancelled", refund_status="pending")
        self.make_order("Refunded Customer", "08099990000", status="cancelled", refund_status="refunded")
        self.client.login(username="admin", password="adminpass123")
        response = self.client.get(reverse("orders:admin_orders"), {"refund": "pending"})
        self.assertContains(response, "Pending Refund Customer")
        self.assertNotContains(response, "Refunded Customer")

    def test_filter_by_status(self):
        self.make_order("Cancelled Customer", "08012345678", status="cancelled")
        self.make_order("Delivered Customer", "08087654321", status="delivered")
        self.client.login(username="admin", password="adminpass123")
        response = self.client.get(reverse("orders:admin_orders"), {"status": "cancelled"})
        self.assertContains(response, "Cancelled Customer")
        self.assertNotContains(response, "Delivered Customer")


class OrderAccessTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="ownerpass123")
        self.other = User.objects.create_user(username="other", password="otherpass123")
        self.category = Category.objects.create(name="Meals", slug="meals")
        self.item = MenuItem.objects.create(
            category=self.category,
            name="Jollof Rice",
            slug="jollof-rice-access",
            price=Decimal("2000.00"),
            track_inventory=True,
            stock_quantity=10,
        )

    def make_order(self, user=None, status="pending", refund_status="none"):
        return Order.objects.create(
            customer_name="John Doe",
            customer_phone="08012345678",
            customer_email="john@example.com",
            customer_address="123 Test St",
            user=user,
            status=status,
            refund_status=refund_status,
            total=Decimal("2000.00"),
        )

    def test_order_status_requires_owner_or_token(self):
        order = self.make_order()
        url = reverse("orders:order_status", args=[order.pk])

        self.assertEqual(self.client.get(url).status_code, 404)

        token = make_order_token(order)
        self.assertEqual(
            self.client.get(f"{url}?{urlencode({'token': token})}").status_code,
            200,
        )
        self.assertEqual(
            self.client.get(f"{url}?{urlencode({'token': token + 'x'})}").status_code,
            404,
        )

    def test_order_status_owner_plain_and_non_owner_blocked(self):
        order = self.make_order(user=self.owner)
        url = reverse("orders:order_status", args=[order.pk])

        self.client.login(username="owner", password="ownerpass123")
        self.assertEqual(self.client.get(url).status_code, 200)

        self.client.logout()
        self.client.login(username="other", password="otherpass123")
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_guest_can_submit_refund_details_with_token(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        token = make_order_token(order)
        url = reverse("orders:submit_refund_details", args=[order.pk])

        self.assertEqual(self.client.post(url, {
            "refund_bank_name": "Test Bank",
            "refund_account_number": "1234567890",
            "refund_account_name": "John Doe",
        }).status_code, 404)

        response = self.client.post(f"{url}?{urlencode({'token': token})}", {
            "refund_bank_name": "Test Bank",
            "refund_account_number": "1234567890",
            "refund_account_name": "John Doe",
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.refund_bank_name, "Test Bank")
        self.assertEqual(order.refund_account_number, "1234567890")

    def test_guest_can_view_cancelled_refund_page_with_account_endings(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        order.refund_bank_name = "Test Bank"
        order.refund_account_number = "1234567890"
        order.refund_account_name = "John Doe"
        order.save()
        token = make_order_token(order)

        response = self.client.get(
            f"{reverse('orders:order_status', args=[order.pk])}?{urlencode({'token': token})}"
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Account ending 7890")
        self.assertNotContains(response, "******7890")
        self.assertContains(response, 'id="refund-bank-form"')
        self.assertContains(response, 'form.elements["refund_bank_name"]')
        self.assertContains(response, "Request Refund via WhatsApp")
        self.assertContains(response, "must be exactly 10 digits")

    def test_guest_refund_page_does_not_display_invalid_saved_details(self):
        order = self.make_order(status="cancelled", refund_status="pending")
        order.refund_bank_name = "Old*Bank"
        order.refund_account_number = "1234567890"
        order.refund_account_name = "John Doe"
        order.save()
        token = make_order_token(order)

        response = self.client.get(
            f"{reverse('orders:order_status', args=[order.pk])}?{urlencode({'token': token})}"
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Saved refund details need correction")
        self.assertNotContains(response, "Old*Bank")
        self.assertContains(response, 'name="refund_bank_name" value=""')
        self.assertContains(response, 'name="refund_account_number" value=""')
        self.assertContains(response, 'name="refund_account_name" value=""')

    def test_guest_can_cancel_with_token_and_restores_stock(self):
        order = self.make_order(status="pending")
        OrderItem.objects.create(order=order, menu_item=self.item, quantity=2, price=self.item.price)
        self.item.stock_quantity = 8
        self.item.save()
        token = make_order_token(order)
        url = reverse("orders:cancel_order", args=[order.pk])

        self.assertEqual(self.client.post(url).status_code, 404)

        response = self.client.post(f"{url}?{urlencode({'token': token})}")
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.item.refresh_from_db()
        self.assertEqual(self.item.stock_quantity, 10)

    def test_order_history_uses_tokens(self):
        order = self.make_order(user=self.owner)
        self.client.login(username="owner", password="ownerpass123")
        response = self.client.get(reverse("orders:order_history"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"?{urlencode({'token': make_order_token(order)})}")

    def test_non_owner_cannot_post_to_order_status(self):
        order = self.make_order(user=self.owner)
        self.client.login(username="other", password="otherpass123")
        response = self.client.post(
            reverse("orders:order_status", args=[order.pk]),
            {"action": "send_reply", "message": "hack"},
        )
        self.assertEqual(response.status_code, 404)

    def test_invoice_generation_does_not_use_system_fonts(self):
        order = self.make_order(user=self.owner, status="payment_received")
        PaymentReceipt.objects.create(
            order=order,
            file=SimpleUploadedFile("receipt.pdf", b"%PDF-1.4", content_type="application/pdf"),
            is_verified=True,
        )
        self.client.login(username="owner", password="ownerpass123")
        url = reverse("orders:download_invoice", args=[order.pk])

        with patch("reportlab.pdfbase.ttfonts.TTFont", side_effect=AssertionError("TTFont used")):
            response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(b"".join(response.streaming_content).startswith(b"%PDF"))

    def test_download_receipt_requires_token(self):
        order = self.make_order()
        PaymentReceipt.objects.create(
            order=order,
            file=SimpleUploadedFile("receipt.pdf", b"%PDF-1.4", content_type="application/pdf"),
        )
        url = reverse("orders:download_receipt", args=[order.pk])

        self.assertEqual(self.client.get(url).status_code, 404)

        token = make_order_token(order)
        response = self.client.get(f"{url}?{urlencode({'token': token})}")
        self.assertEqual(response.status_code, 200)


@override_settings(
    RATELIMIT_ENABLE=False,
    DEBUG=True,
    SMS_PROVIDER="console",
    ORDER_CONFIRMATION_CHANNELS="email,sms,whatsapp",
)
class GuestRecoveryTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.category = Category.objects.create(name="Recovery", slug="recovery")
        self.item = MenuItem.objects.create(
            category=self.category,
            name="Jollof Rice",
            slug="recovery-jollof",
            price=Decimal("2500.00"),
        )
        self.order = Order.objects.create(
            customer_name="John Doe",
            customer_phone="08012345678",
            customer_email="john@example.com",
            customer_address="123 Test St",
            total=Decimal("2500.00"),
        )

    def test_normalize_phone_formats_nigerian_numbers(self):
        self.assertEqual(normalize_phone("08012345678"), "+2348012345678")
        self.assertEqual(normalize_phone("2348012345678"), "+2348012345678")
        self.assertEqual(normalize_phone("+2348012345678"), "+2348012345678")

    def test_checkout_sends_confirmation_email_with_tokenized_link(self):
        self.client.post(reverse("orders:cart_add"), {"item_id": self.item.pk, "quantity": 1})
        with patch("orders.views.send_order_confirmation") as mock_send:
            response = self.client.post(reverse("orders:checkout"), {
                "customer_name": "John Doe",
                "customer_phone": "08012345678",
                "customer_email": "john@example.com",
                "customer_address": "123 Test St",
                "receipt": SimpleUploadedFile("receipt.pdf", b"%PDF-1.4", content_type="application/pdf"),
            })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(mock_send.called)
        order = Order.objects.filter(customer_email="john@example.com").order_by("-pk").first()
        link = mock_send.call_args.args[1]
        self.assertIn(str(order.pk), link)
        self.assertIn("token=", link)

    def test_order_status_has_copy_link_and_save_order_options(self):
        self.order.access_token = make_order_token(self.order)
        self.order.save()
        response = self.client.get(
            f"{reverse('orders:order_status', args=[self.order.pk])}?{urlencode({'token': make_order_token(self.order)})}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Copy Link")
        self.assertContains(response, "Save / Print Order")
        self.assertContains(response, 'data-order-link="')

    def test_recover_order_with_single_order_redirects_to_access(self):
        response = self.client.post(reverse("orders:recover_order"), {"phone": "08012345678"})
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("orders:recover_access", args=[self.order.pk]), response.url)

    def test_recover_order_with_multiple_orders_requires_selection(self):
        second = Order.objects.create(
            customer_name="Jane Roe",
            customer_phone="08012345678",
            customer_address="456 Test St",
            total=Decimal("1000.00"),
        )
        response = self.client.post(reverse("orders:recover_order"), {"phone": "08012345678"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"#{self.order.pk}")
        self.assertContains(response, f"#{second.pk}")

        response = self.client.post(
            reverse("orders:recover_order"),
            {"phone": "08012345678", "order_id": str(second.pk)},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("orders:recover_access", args=[second.pk]), response.url)

    def test_send_access_code_creates_challenge_and_sends_code(self):
        with patch("orders.views.generate_otp_code", return_value="123456"), \
             patch("orders.notifications.send_sms", return_value=True) as sms_mock, \
             patch("orders.notifications.send_email", return_value=True), \
             patch("orders.notifications.send_whatsapp", return_value=True):
            response = self.client.post(
                reverse("orders:recover_access", args=[self.order.pk]),
                {"action": "send_code", "phone": "08012345678"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(sms_mock.called)
        self.assertEqual(OrderAccessChallenge.objects.filter(order=self.order).count(), 1)
        self.assertContains(response, "Enter the access code")

    def test_verify_access_code_sets_session_and_opens_order(self):
        with patch("orders.views.generate_otp_code", return_value="123456"), \
             patch("orders.notifications.send_sms", return_value=True), \
             patch("orders.notifications.send_email", return_value=True), \
             patch("orders.notifications.send_whatsapp", return_value=True):
            self.client.post(
                reverse("orders:recover_access", args=[self.order.pk]),
                {"action": "send_code", "phone": "08012345678"},
            )
        response = self.client.post(
            reverse("orders:recover_access", args=[self.order.pk]),
            {"action": "verify_code", "phone": "08012345678", "code": "123456"},
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.get(response.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"Order #{self.order.pk}")

    def test_verify_wrong_access_code_increments_attempts(self):
        with patch("orders.views.generate_otp_code", return_value="123456"), \
             patch("orders.notifications.send_sms", return_value=True), \
             patch("orders.notifications.send_email", return_value=True), \
             patch("orders.notifications.send_whatsapp", return_value=True):
            self.client.post(
                reverse("orders:recover_access", args=[self.order.pk]),
                {"action": "send_code", "phone": "08012345678"},
            )
        response = self.client.post(
            reverse("orders:recover_access", args=[self.order.pk]),
            {"action": "verify_code", "phone": "08012345678", "code": "000000"},
        )
        self.assertEqual(response.status_code, 200)
        challenge = OrderAccessChallenge.objects.get(order=self.order)
        self.assertEqual(challenge.attempts, 1)
        self.assertContains(response, "incorrect")

    def test_expired_access_code_fails(self):
        with patch("orders.views.generate_otp_code", return_value="123456"), \
             patch("orders.notifications.send_sms", return_value=True), \
             patch("orders.notifications.send_email", return_value=True), \
             patch("orders.notifications.send_whatsapp", return_value=True):
            self.client.post(
                reverse("orders:recover_access", args=[self.order.pk]),
                {"action": "send_code", "phone": "08012345678"},
            )
        challenge = OrderAccessChallenge.objects.get(order=self.order)
        challenge.expires_at = timezone.now() - timedelta(minutes=1)
        challenge.save()
        response = self.client.post(
            reverse("orders:recover_access", args=[self.order.pk]),
            {"action": "verify_code", "phone": "08012345678", "code": "123456"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "expired")

    def test_phone_mismatch_does_not_send_access_code(self):
        response = self.client.post(
            reverse("orders:recover_access", args=[self.order.pk]),
            {"action": "send_code", "phone": "09099999999"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(OrderAccessChallenge.objects.filter(order=self.order).count(), 0)
        self.assertContains(response, "Enter the phone number used for this order")

    def test_recovery_session_does_not_grant_other_order(self):
        self.client.session[f"order_recovery_{self.order.pk}"] = (
            timezone.now() + timedelta(hours=1)
        ).timestamp()
        self.client.session.save()
        other = Order.objects.create(
            customer_name="Jane Roe",
            customer_phone="08099999999",
            customer_address="456 Test St",
            total=Decimal("1000.00"),
        )
        response = self.client.get(reverse("orders:order_status", args=[other.pk]))
        self.assertEqual(response.status_code, 404)

    def test_login_page_has_recovery_link(self):
        response = self.client.get(reverse("orders:login"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Recover an order")
