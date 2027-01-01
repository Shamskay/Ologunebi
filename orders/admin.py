from django.contrib import admin
from .models import Category, MenuItem, Order, OrderItem, PaymentReceipt, PaymentSettings, OrderMessage, Address, Review, Invoice, CreditNote


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active", "slug")
    list_editable = ("is_active",)
    prepopulated_fields = {"slug": ("name",)}


@admin.register(MenuItem)
class MenuItemAdmin(admin.ModelAdmin):
    list_display = (
        "name", "category", "price", "is_available",
        "track_inventory", "stock_quantity", "is_in_stock",
    )
    list_editable = ("is_available", "track_inventory", "stock_quantity")
    list_filter = ("category", "is_available", "track_inventory")
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}
    fieldsets = (
        (None, {
            "fields": ("category", "name", "slug", "description", "price", "image", "is_available"),
        }),
        ("Inventory", {
            "fields": ("track_inventory", "stock_quantity"),
            "description": "Check 'Track inventory' and set 'Stock quantity' to enable stock checking/deduction for this item.",
        }),
    )


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("pk", "customer_name", "status", "total", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("customer_name", "customer_phone")


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    list_display = ("order", "menu_item", "quantity", "subtotal")
    raw_id_fields = ("order", "menu_item")


@admin.register(PaymentReceipt)
class PaymentReceiptAdmin(admin.ModelAdmin):
    list_display = ("order", "uploaded_at", "is_verified")
    list_filter = ("is_verified",)


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = ("order", "number", "issued_at")
    readonly_fields = ("number", "issued_at", "file")
    search_fields = ("number", "order__customer_name")


@admin.register(CreditNote)
class CreditNoteAdmin(admin.ModelAdmin):
    list_display = ("order", "number", "amount", "refund_reference", "refund_method", "issued_at")
    list_filter = ("refund_method",)
    search_fields = ("number", "refund_reference", "order__customer_name")
    readonly_fields = (
        "number",
        "issued_at",
        "amount",
        "original_invoice",
        "original_invoice_number",
        "original_invoice_issued_at",
        "processed_by",
        "file",
    )


@admin.register(PaymentSettings)
class PaymentSettingsAdmin(admin.ModelAdmin):
    list_display = ("bank_name", "account_name", "account_number", "delivery_fee", "tax_rate")


@admin.register(OrderMessage)
class OrderMessageAdmin(admin.ModelAdmin):
    list_display = ("order", "sender", "created_at")


@admin.register(Address)
class AddressAdmin(admin.ModelAdmin):
    list_display = ("user", "address_line", "city", "is_default")
    list_filter = ("is_default", "city")
    raw_id_fields = ("user",)


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ("menu_item", "user", "rating", "created_at")
    list_filter = ("rating",)
