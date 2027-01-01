from django.urls import path

from . import views

app_name = "orders"

urlpatterns = [
    path("", views.menu_list, name="home"),
    path("menu/", views.menu_list, name="menu_list"),
    path("menu/<slug:slug>/", views.menu_detail, name="menu_detail"),
    path("menu/<slug:slug>/review/", views.add_review, name="add_review"),
    path("cart/add/", views.cart_add, name="cart_add"),
    path("cart/update/", views.cart_update, name="cart_update"),
    path("cart/remove/", views.cart_remove, name="cart_remove"),
    path("cart/clear/", views.cart_clear, name="cart_clear"),
    path("cart/", views.cart_view, name="cart_view"),
    path("checkout/", views.checkout, name="checkout"),
    path("register/", views.register_view, name="register"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("order-history/", views.order_history, name="order_history"),
    path("order/<int:order_id>/", views.order_status, name="order_status"),
    path("order/<int:order_id>/cancel/", views.cancel_order, name="cancel_order"),
    path("order/<int:order_id>/submit-refund-details/", views.submit_refund_details, name="submit_refund_details"),
    path("order/<int:order_id>/download-receipt/", views.download_receipt, name="download_receipt"),
    path("order/<int:order_id>/download-invoice/", views.download_invoice, name="download_invoice"),
    path("order/<int:order_id>/download-credit-note/", views.download_credit_note, name="download_credit_note"),
    path("addresses/", views.manage_addresses, name="manage_addresses"),
    path("admin-dashboard/", views.admin_dashboard, name="admin_dashboard"),
    path("admin-orders/", views.admin_orders, name="admin_orders"),
    path("admin-orders/<int:order_id>/", views.admin_order_detail, name="admin_order_detail"),
    path("admin-orders/<int:order_id>/cancel/", views.admin_cancel_order, name="admin_cancel_order"),
    path("admin-orders/<int:order_id>/mark-refunded/", views.admin_mark_refunded, name="admin_mark_refunded"),
    path("admin-payment-settings/", views.admin_payment_settings, name="admin_payment_settings"),
    path("admin-categories/", views.admin_categories, name="admin_categories"),
    path("admin-categories/add/", views.admin_category_add, name="admin_category_add"),
    path("admin-categories/<int:category_id>/edit/", views.admin_category_edit, name="admin_category_edit"),
    path("admin-categories/<int:category_id>/delete/", views.admin_category_delete, name="admin_category_delete"),
    path("admin-menu-items/", views.admin_menu_items, name="admin_menu_items"),
    path("admin-menu-items/add/", views.admin_menu_item_add, name="admin_menu_item_add"),
    path("admin-menu-items/<int:item_id>/edit/", views.admin_menu_item_edit, name="admin_menu_item_edit"),
    path("admin-menu-items/<int:item_id>/delete/", views.admin_menu_item_delete, name="admin_menu_item_delete"),
]
