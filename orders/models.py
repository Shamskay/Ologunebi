from django.db import models
from django.conf import settings
from django.utils import timezone

from .utils import normalize_phone


class Category(models.Model):
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "Categories"

    def __str__(self):
        return self.name


class MenuItem(models.Model):
    category = models.ForeignKey(
        Category, on_delete=models.CASCADE, related_name="items"
    )
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True, blank=True)
    description = models.TextField(blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    image = models.ImageField(upload_to="menu_items/", blank=True, null=True)
    is_available = models.BooleanField(default=True)
    track_inventory = models.BooleanField(default=False, help_text="Enable stock tracking for this item")
    stock_quantity = models.PositiveIntegerField(null=True, blank=True, help_text="Current stock level (only if track_inventory is enabled)")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["category", "name"]

    def __str__(self):
        return self.name

    @property
    def is_in_stock(self):
        if not self.track_inventory:
            return True
        return (self.stock_quantity or 0) > 0


class Order(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending Payment"),
        ("payment_received", "Payment Received"),
        ("preparing", "Preparing"),
        ("out_for_delivery", "Out for Delivery"),
        ("delivered", "Delivered"),
        ("cancelled", "Cancelled"),
    ]

    REFUND_CHOICES = [
        ("none", "Not Eligible"),
        ("pending", "Refund Pending"),
        ("refunded", "Refunded"),
    ]

    # Guest customer details (required for all orders)
    customer_name = models.CharField(max_length=200)
    customer_phone = models.CharField(max_length=20)
    customer_phone_normalized = models.CharField(max_length=20, blank=True, default="")
    customer_email = models.EmailField(blank=True)
    customer_address = models.TextField()

    # Optional link to registered customer
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders",
    )

    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default="pending")
    total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    tax = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    scheduled_for = models.DateTimeField(null=True, blank=True, help_text="Scheduled delivery date/time (optional)")

    # Refund tracking
    refund_status = models.CharField(max_length=10, choices=REFUND_CHOICES, default="none")
    refund_note = models.TextField(blank=True, help_text="Admin note about the refund")
    refunded_at = models.DateTimeField(null=True, blank=True)

    # Refund bank details (provided by customer on cancellation)
    refund_bank_name = models.CharField(max_length=200, blank=True)
    refund_account_number = models.CharField(max_length=50, blank=True)
    refund_account_name = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        self.customer_phone_normalized = normalize_phone(self.customer_phone)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Order #{self.pk} - {self.customer_name}"

    @property
    def items_total(self):
        return self.total - self.delivery_fee - self.tax

    @property
    def refund_eligible(self):
        return self.status == "cancelled" and self.refund_status == "pending"

    @property
    def refund_account_masked(self):
        number = self.refund_account_number or ""
        if len(number) <= 4:
            return "*" * len(number)
        return "*" * (len(number) - 4) + number[-4:]

    @property
    def refund_account_last4(self):
        number = self.refund_account_number or ""
        if len(number) >= 4 and number.isdigit():
            return number[-4:]
        return ""

    @property
    def refund_details_are_safe(self):
        bank = self.refund_bank_name or ""
        account = self.refund_account_number or ""
        name = self.refund_account_name or ""
        if "*" in bank or "*" in account or "*" in name:
            return False
        if account and (not account.isdigit() or len(account) != 10):
            return False
        return True

    @property
    def refund_bank_name_form(self):
        return self.refund_bank_name if self.refund_details_are_safe else ""

    @property
    def refund_account_number_form(self):
        return self.refund_account_number if self.refund_details_are_safe else ""

    @property
    def refund_account_name_form(self):
        return self.refund_account_name if self.refund_details_are_safe else ""


class OrderAccessChallenge(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="access_challenges")
    phone = models.CharField(max_length=20)
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveIntegerField(default=0)
    channel = models.CharField(max_length=20, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["order", "phone", "expires_at"]),
        ]

    def __str__(self):
        return f"Access code for Order #{self.order_id} to {self.phone}"


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    menu_item = models.ForeignKey(MenuItem, on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField(default=1)
    price = models.DecimalField(max_digits=10, decimal_places=2)

    def __str__(self):
        return f"{self.quantity}x {self.menu_item.name} (Order #{self.order.pk})"

    @property
    def subtotal(self):
        return self.price * self.quantity


class PaymentReceipt(models.Model):
    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name="receipt")
    file = models.FileField(upload_to="receipts/")
    uploaded_at = models.DateTimeField(auto_now_add=True)
    is_verified = models.BooleanField(default=False)
    admin_note = models.TextField(blank=True)

    def __str__(self):
        return f"Receipt for Order #{self.order.pk}"


class Invoice(models.Model):
    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name="invoice")
    number = models.CharField(max_length=64, unique=True)
    issued_at = models.DateTimeField(default=timezone.now)
    file = models.FileField(upload_to="invoices/", blank=True)

    def save(self, *args, **kwargs):
        if not self.number:
            year = (self.issued_at or timezone.now()).year
            self.number = f"INV-{year}-{self.order_id:05d}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Invoice {self.number} for Order #{self.order_id}"


class CreditNote(models.Model):
    REFUND_METHOD_CHOICES = [
        ("bank_transfer", "Bank transfer"),
        ("cash", "Cash"),
        ("mobile_money", "Mobile money"),
        ("other", "Other"),
        ("legacy", "Legacy / unrecorded"),
    ]

    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name="credit_note")
    original_invoice = models.ForeignKey(
        Invoice,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="credit_notes",
    )
    original_invoice_number = models.CharField(max_length=64, blank=True)
    original_invoice_issued_at = models.DateTimeField(null=True, blank=True)
    number = models.CharField(max_length=64, unique=True)
    issued_at = models.DateTimeField(default=timezone.now)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    refund_reference = models.CharField(max_length=120, blank=True)
    refund_method = models.CharField(
        max_length=30,
        choices=REFUND_METHOD_CHOICES,
        default="bank_transfer",
    )
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="credit_notes",
    )
    note = models.TextField(blank=True)
    file = models.FileField(upload_to="credit_notes/", blank=True)

    def save(self, *args, **kwargs):
        if not self.number:
            year = (self.issued_at or timezone.now()).year
            self.number = f"CN-{year}-{self.order_id:05d}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Credit note {self.number} for Order #{self.order_id}"


class PaymentSettings(models.Model):
    account_number = models.CharField(max_length=50)
    bank_name = models.CharField(max_length=200)
    account_name = models.CharField(max_length=200)
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)  # percentage, e.g. 5.00 for 5%
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Payment Settings"
        verbose_name_plural = "Payment Settings"

    def save(self, *args, **kwargs):
        self.pk = 1  # enforce singleton
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        pass  # prevent deletion

    def __str__(self):
        return "Payment Settings"

    @classmethod
    def get_settings(cls):
        obj, created = cls.objects.get_or_create(pk=1)
        return obj


class OrderMessage(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="messages")
    sender = models.CharField(max_length=100)  # 'admin' or 'customer'
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Message on Order #{self.order.pk} by {self.sender}"


class Address(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="addresses")
    address_line = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=100)
    zip_code = models.CharField(max_length=20)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_default", "-created_at"]

    def __str__(self):
        return f"{self.address_line}, {self.city}, {self.state} {self.zip_code}"

    def save(self, *args, **kwargs):
        if self.is_default:
            Address.objects.filter(user=self.user, is_default=True).update(is_default=False)
        super().save(*args, **kwargs)

    @property
    def full_address(self):
        return f"{self.address_line}, {self.city}, {self.state} {self.zip_code}"


class Review(models.Model):
    menu_item = models.ForeignKey(MenuItem, on_delete=models.CASCADE, related_name="reviews")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reviews")
    rating = models.PositiveSmallIntegerField(choices=[(i, str(i)) for i in range(1, 6)])
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        unique_together = ["menu_item", "user"]

    def __str__(self):
        return f"{self.user.username} rated {self.menu_item.name} {self.rating}/5"
