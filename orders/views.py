from django.shortcuts import render, get_object_or_404, redirect
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.contrib.auth import login as auth_login, logout as auth_logout
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, Sum, Q, Avg
from django.utils import timezone
from django.urls import reverse
from datetime import timedelta
from urllib.parse import quote
from django_ratelimit.decorators import ratelimit

from .models import Category, MenuItem, Order, OrderItem, PaymentReceipt, PaymentSettings, OrderMessage, Address, Review


# Image validation constants
ALLOWED_IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp", "image/jpg"]
ALLOWED_RECEIPT_TYPES = ["image/jpeg", "image/png", "image/webp", "image/jpg", "application/pdf"]
MAX_IMAGE_SIZE = 5 * 1024 * 1024  # 5MB
MAX_RECEIPT_SIZE = 10 * 1024 * 1024  # 10MB


def validate_uploaded_file(uploaded_file, allowed_types, max_size):
    """Validate an uploaded file's type and size. Returns an error message or None."""
    if not uploaded_file:
        return None
    content_type = uploaded_file.content_type
    if content_type not in allowed_types:
        return "Invalid file type. Please upload a valid image or document."
    if uploaded_file.size > max_size:
        max_mb = max_size / (1024 * 1024)
        return f"File too large. Maximum size is {int(max_mb)}MB."
    return None


def get_whatsapp_notification_url(order, message):
    """Generate a WhatsApp deep link with a pre-filled notification message."""
    phone = order.customer_phone
    # Clean phone number: remove spaces, dashes, parentheses
    phone = "".join(c for c in phone if c.isdigit() or c == "+")
    if not phone.startswith("+"):
        phone = "234" + phone.lstrip("0")
    encoded_message = quote(message)
    return f"https://wa.me/{phone}?text={encoded_message}"


def menu_list(request):
    categories = Category.objects.filter(is_active=True).prefetch_related("items")
    items = MenuItem.objects.filter(is_available=True, category__is_active=True)

    # Exclude items that track inventory and are out of stock
    items = items.exclude(track_inventory=True, stock_quantity__lte=0)

    category_slug = request.GET.get("category")
    search_query = request.GET.get("search", "").strip()

    if category_slug:
        category = get_object_or_404(Category, slug=category_slug, is_active=True)
        items = items.filter(category=category)
    else:
        category = None

    if search_query:
        items = items.filter(name__icontains=search_query)

    paginator = Paginator(items, 12)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    context = {
        "categories": categories,
        "items": page_obj,
        "current_category": category,
        "search_query": search_query,
    }
    return render(request, "orders/menu_list.html", context)


def menu_detail(request, slug):
    item = get_object_or_404(MenuItem, slug=slug, is_available=True, category__is_active=True)
    reviews = item.reviews.select_related("user").all()
    user_review = None
    if request.user.is_authenticated:
        user_review = reviews.filter(user=request.user).first()
    avg_rating = reviews.aggregate(Avg("rating"))["rating__avg"]
    return render(request, "orders/menu_detail.html", {
        "item": item,
        "reviews": reviews,
        "user_review": user_review,
        "avg_rating": avg_rating,
    })


@require_POST
def add_review(request, slug):
    if not request.user.is_authenticated:
        messages.error(request, "Please log in to leave a review.")
        return redirect("orders:login")

    item = get_object_or_404(MenuItem, slug=slug, is_available=True, category__is_active=True)
    rating = request.POST.get("rating")
    comment = request.POST.get("comment", "").strip()

    if not rating or not rating.isdigit() or int(rating) < 1 or int(rating) > 5:
        messages.error(request, "Please select a valid rating (1-5).")
        return redirect("orders:menu_detail", slug=slug)

    review, created = Review.objects.update_or_create(
        menu_item=item,
        user=request.user,
        defaults={"rating": int(rating), "comment": comment},
    )
    if created:
        messages.success(request, "Thank you for your review!")
    else:
        messages.success(request, "Your review has been updated.")
    return redirect("orders:menu_detail", slug=slug)


@require_POST
@ratelimit(key="ip", rate="10/m", block=True)
def cart_add(request):
    item_id = request.POST.get("item_id")
    quantity = int(request.POST.get("quantity", 1))
    cart = request.session.get("cart", {})
    cart[str(item_id)] = cart.get(str(item_id), 0) + quantity
    request.session["cart"] = cart
    messages.success(request, "Item added to cart.")
    return redirect("orders:menu_list")


@require_POST
def cart_update(request):
    item_id = request.POST.get("item_id")
    quantity = int(request.POST.get("quantity", 1))
    cart = request.session.get("cart", {})
    if quantity > 0:
        cart[str(item_id)] = quantity
        messages.success(request, "Cart updated.")
    else:
        cart.pop(str(item_id), None)
        messages.success(request, "Item removed from cart.")
    request.session["cart"] = cart
    return redirect("orders:cart_view")


@require_POST
def cart_remove(request):
    item_id = request.POST.get("item_id")
    cart = request.session.get("cart", {})
    cart.pop(str(item_id), None)
    request.session["cart"] = cart
    messages.success(request, "Item removed from cart.")
    return redirect("orders:cart_view")


@require_POST
def cart_clear(request):
    request.session["cart"] = {}
    messages.success(request, "Cart cleared.")
    return redirect("orders:cart_view")


def cart_view(request):
    cart = request.session.get("cart", {})
    items = []
    total = 0
    all_in_stock = True
    out_of_stock_items = []
    for item_id, qty in cart.items():
        try:
            item = MenuItem.objects.get(id=item_id, is_available=True)
            items.append({
                "item": item,
                "quantity": qty,
                "subtotal": item.price * qty,
                "is_in_stock": item.is_in_stock,
                "stock_quantity": item.stock_quantity,
            })
            total += item.price * qty
            if item.track_inventory and not item.is_in_stock:
                all_in_stock = False
                out_of_stock_items.append(item.name)
        except MenuItem.DoesNotExist:
            pass

    payment_settings = PaymentSettings.get_settings()
    delivery_fee = payment_settings.delivery_fee
    tax = (total * payment_settings.tax_rate / 100)
    grand_total = total + delivery_fee + tax

    return render(request, "orders/cart_view.html", {
        "cart_items": items,
        "cart_total": total,
        "delivery_fee": delivery_fee,
        "tax": tax,
        "grand_total": grand_total,
        "all_in_stock": all_in_stock,
        "out_of_stock_items": ", ".join(out_of_stock_items),
    })


@ratelimit(key="ip", rate="5/m", block=True)
def checkout(request):
    cart = request.session.get("cart", {})
    if not cart:
        messages.warning(request, "Your cart is empty.")
        return redirect("orders:cart_view")

    cart_items = []
    total = 0
    all_in_stock = True
    out_of_stock_items = []
    for item_id, qty in cart.items():
        try:
            item = MenuItem.objects.get(id=item_id, is_available=True)
            cart_items.append({
                "item": item,
                "quantity": qty,
                "subtotal": item.price * qty,
                "is_in_stock": item.is_in_stock,
                "stock_quantity": item.stock_quantity,
            })
            total += item.price * qty
            if item.track_inventory and not item.is_in_stock:
                all_in_stock = False
                out_of_stock_items.append(item.name)
        except MenuItem.DoesNotExist:
            pass

    if not cart_items:
        messages.warning(request, "Your cart is empty.")
        return redirect("orders:cart_view")

    payment_settings = PaymentSettings.get_settings()

    # Calculate delivery fee and tax
    delivery_fee = payment_settings.delivery_fee
    tax = (total * payment_settings.tax_rate / 100)
    grand_total = total + delivery_fee + tax

    # Pre-fill from user's default address if logged in
    default_address = None
    if request.user.is_authenticated:
        default_address = Address.objects.filter(user=request.user, is_default=True).first()

    if request.method == "POST":
        customer_name = request.POST.get("customer_name", "").strip()
        customer_phone = request.POST.get("customer_phone", "").strip()
        customer_email = request.POST.get("customer_email", "").strip()
        customer_address = request.POST.get("customer_address", "").strip()

        if not customer_name or not customer_phone or not customer_address:
            messages.error(request, "Name, phone, and address are required.")
            return render(request, "orders/checkout.html", {
                "cart_items": cart_items,
                "cart_total": total,
                "delivery_fee": delivery_fee,
                "tax": tax,
                "grand_total": grand_total,
                "payment_settings": payment_settings,
                "default_address": default_address,
            })

        # Validate stock for items that track inventory
        out_of_stock = []
        for entry in cart_items:
            item = entry["item"]
            if item.track_inventory and entry["quantity"] > (item.stock_quantity or 0):
                out_of_stock.append(item.name)
        if out_of_stock:
            messages.error(
                request,
                "Not enough stock for: " + ", ".join(out_of_stock) + ". Please reduce quantities or remove these items."
            )
            return render(request, "orders/checkout.html", {
                "cart_items": cart_items,
                "cart_total": total,
                "delivery_fee": delivery_fee,
                "tax": tax,
                "grand_total": grand_total,
                "payment_settings": payment_settings,
                "default_address": default_address,
            })

        scheduled_for_str = request.POST.get("scheduled_for", "").strip()
        scheduled_for = None
        if scheduled_for_str:
            from datetime import datetime
            try:
                scheduled_for = datetime.strptime(scheduled_for_str, "%Y-%m-%dT%H:%M")
            except ValueError:
                pass

        order = Order.objects.create(
            customer_name=customer_name,
            customer_phone=customer_phone,
            customer_email=customer_email,
            customer_address=customer_address,
            user=request.user if request.user.is_authenticated else None,
            status="pending",
            total=grand_total,
            delivery_fee=delivery_fee,
            tax=tax,
            scheduled_for=scheduled_for,
        )

        for entry in cart_items:
            OrderItem.objects.create(
                order=order,
                menu_item=entry["item"],
                quantity=entry["quantity"],
                price=entry["item"].price,
            )
            # Deduct stock for items that track inventory
            item = entry["item"]
            if item.track_inventory and item.stock_quantity is not None:
                item.stock_quantity = max(0, item.stock_quantity - entry["quantity"])
                item.save(update_fields=["stock_quantity"])

        receipt_file = request.FILES.get("receipt")
        if receipt_file:
            receipt_error = validate_uploaded_file(receipt_file, ALLOWED_RECEIPT_TYPES, MAX_RECEIPT_SIZE)
            if receipt_error:
                messages.error(request, receipt_error)
                return render(request, "orders/checkout.html", {
                    "cart_items": cart_items,
                    "cart_total": total,
                    "delivery_fee": delivery_fee,
                    "tax": tax,
                    "grand_total": grand_total,
                    "payment_settings": payment_settings,
                    "default_address": default_address,
                    "all_in_stock": all_in_stock,
                    "out_of_stock_items": ", ".join(out_of_stock_items),
                })
            PaymentReceipt.objects.create(order=order, file=receipt_file)
        else:
            messages.warning(request, "No receipt uploaded. Your order is pending payment proof.")

        request.session["cart"] = {}
        messages.success(request, f"Order #{order.pk} placed successfully. Please upload your payment receipt if you haven't already.")
        return redirect("orders:order_status", order_id=order.pk)

    return render(request, "orders/checkout.html", {
        "cart_items": cart_items,
        "cart_total": total,
        "delivery_fee": delivery_fee,
        "tax": tax,
        "grand_total": grand_total,
        "payment_settings": payment_settings,
        "default_address": default_address,
        "all_in_stock": all_in_stock,
        "out_of_stock_items": ", ".join(out_of_stock_items),
    })


@ratelimit(key="ip", rate="3/m", block=True)
def register_view(request):
    if request.user.is_authenticated:
        return redirect("orders:menu_list")
    if request.method == "POST":
        form = UserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            auth_login(request, user)
            messages.success(request, "Account created successfully.")
            return redirect("orders:menu_list")
    else:
        form = UserCreationForm()
    for field in form.fields.values():
        field.widget.attrs.update({"class": "form-control"})
    return render(request, "orders/register.html", {"form": form})


@ratelimit(key="ip", rate="5/m", block=True)
def login_view(request):
    if request.user.is_authenticated:
        return redirect("orders:menu_list")
    if request.method == "POST":
        form = AuthenticationForm(data=request.POST)
        if form.is_valid():
            user = form.get_user()
            auth_login(request, user)
            messages.success(request, f"Welcome back, {user.username}!")
            next_url = request.POST.get("next") or "orders:menu_list"
            return redirect(next_url)
    else:
        form = AuthenticationForm()
    for field in form.fields.values():
        field.widget.attrs.update({"class": "form-control"})
    return render(request, "orders/login.html", {"form": form})


def logout_view(request):
    auth_logout(request)
    messages.info(request, "You have been logged out.")
    return redirect("orders:menu_list")


@login_required
def order_history(request):
    orders = Order.objects.filter(user=request.user).order_by("-created_at")
    paginator = Paginator(orders, 10)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)
    return render(request, "orders/order_history.html", {"orders": page_obj})


@login_required
def manage_addresses(request):
    addresses = Address.objects.filter(user=request.user)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add":
            address_line = request.POST.get("address_line", "").strip()
            city = request.POST.get("city", "").strip()
            state = request.POST.get("state", "").strip()
            zip_code = request.POST.get("zip_code", "").strip()
            is_default = request.POST.get("is_default") == "on"
            if address_line and city and state and zip_code:
                Address.objects.create(
                    user=request.user,
                    address_line=address_line,
                    city=city,
                    state=state,
                    zip_code=zip_code,
                    is_default=is_default,
                )
                messages.success(request, "Address saved.")
            else:
                messages.error(request, "All fields are required.")
        elif action == "set_default":
            addr_id = request.POST.get("address_id")
            try:
                addr = Address.objects.get(id=addr_id, user=request.user)
                addr.is_default = True
                addr.save()
                messages.success(request, "Default address updated.")
            except Address.DoesNotExist:
                messages.error(request, "Address not found.")
        elif action == "delete":
            addr_id = request.POST.get("address_id")
            try:
                addr = Address.objects.get(id=addr_id, user=request.user)
                addr.delete()
                messages.success(request, "Address deleted.")
            except Address.DoesNotExist:
                messages.error(request, "Address not found.")
        return redirect("orders:manage_addresses")
    default_address = addresses.filter(is_default=True).first()
    return render(request, "orders/manage_addresses.html", {
        "addresses": addresses,
        "default_address": default_address,
    })


def order_status(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    receipt = None
    try:
        receipt = order.receipt
    except PaymentReceipt.DoesNotExist:
        receipt = None

    order_messages = order.messages.all()

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "send_reply":
            message_text = request.POST.get("message", "").strip()
            if message_text:
                OrderMessage.objects.create(
                    order=order,
                    sender="customer",
                    message=message_text,
                )
                messages.success(request, "Your message has been sent to admin.")
            else:
                messages.error(request, "Message cannot be empty.")
            return redirect("orders:order_status", order_id=order.pk)
        elif action == "reupload_receipt":
            receipt_file = request.FILES.get("receipt")
            if receipt_file:
                if receipt:
                    receipt.file = receipt_file
                    receipt.is_verified = False
                    receipt.admin_note = ""
                    receipt.save()
                else:
                    PaymentReceipt.objects.create(order=order, file=receipt_file)
                messages.success(request, "New receipt uploaded. Admin will verify it.")
            else:
                messages.error(request, "Please select a file to upload.")
            return redirect("orders:order_status", order_id=order.pk)

    context = {
        "order": order,
        "receipt": receipt,
        "order_messages": order_messages,
    }
    return render(request, "orders/order_status.html", context)


@login_required
def cancel_order(request, order_id):
    order = get_object_or_404(Order, pk=order_id, user=request.user)
    if order.status in ["pending", "payment_received"]:
        order.status = "cancelled"
        order.save()
        messages.success(request, f"Order #{order.pk} has been cancelled.")
    else:
        messages.error(request, f"Order #{order.pk} cannot be cancelled at this stage.")
    return redirect("orders:order_history")


@staff_member_required
def admin_cancel_order(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    if order.status != "delivered" and order.status != "cancelled":
        order.status = "cancelled"
        order.save()
        messages.success(request, f"Order #{order.pk} has been cancelled.")
    else:
        messages.error(request, f"Order #{order.pk} cannot be cancelled.")
    return redirect("orders:admin_order_detail", order_id=order.pk)


@login_required
def download_receipt(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    if request.user.is_authenticated and order.user and order.user != request.user:
        messages.error(request, "You do not have access to this receipt.")
        return redirect("orders:order_history")
    try:
        receipt = order.receipt
    except PaymentReceipt.DoesNotExist:
        messages.error(request, "No receipt found for this order.")
        return redirect("orders:order_status", order_id=order.pk)
    from django.http import FileResponse
    return FileResponse(receipt.file, as_attachment=True, filename=f"receipt_order_{order.pk}")


@login_required
def download_invoice(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    if request.user.is_authenticated and order.user and order.user != request.user:
        messages.error(request, "You do not have access to this invoice.")
        return redirect("orders:order_history")
    if order.receipt and not order.receipt.is_verified:
        messages.error(request, "Invoice is only available after payment is confirmed.")
        return redirect("orders:order_status", order_id=order.pk)

    from django.http import HttpResponse
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    pdfmetrics.registerFont(TTFont("Arial", "C:/Windows/Fonts/arial.ttf"))
    pdfmetrics.registerFont(TTFont("Arial-Bold", "C:/Windows/Fonts/arialbd.ttf"))

    response = HttpResponse(content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="invoice_order_{order.pk}.pdf"'

    doc = SimpleDocTemplate(response, pagesize=letter, rightMargin=72, leftMargin=72, topMargin=72, bottomMargin=72)
    styles = getSampleStyleSheet()
    elements = []

    # Header
    title_style = ParagraphStyle("CustomTitle", parent=styles["Title"], fontSize=24, textColor=colors.HexColor("#8B0000"), spaceAfter=30)
    elements.append(Paragraph("Ologunebi Signature Kitchen", title_style))
    elements.append(Paragraph("INVOICE", styles["Heading1"]))
    elements.append(Spacer(1, 20))

    # Order info
    info_data = [
        ["Customer Name:", order.customer_name],
        ["Customer Phone:", order.customer_phone],
        ["Customer Email:", order.customer_email or "N/A"],
        ["Delivery Address:", order.customer_address],
        ["Order Date:", order.created_at.strftime("%B %d, %Y %I:%M %p")],
        ["Payment Status:", "PAID"],
    ]
    info_table = Table(info_data, colWidths=[2*inch, 4.5*inch])
    info_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Arial-Bold"),
        ("FONTNAME", (1, 0), (1, -1), "Arial"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("TEXTCOLOR", (0, 5), (1, 5), colors.HexColor("#155724")),
        ("FONTNAME", (0, 5), (1, 5), "Arial-Bold"),
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 30))

    # Items table
    elements.append(Paragraph("Order Items", styles["Heading2"]))
    elements.append(Spacer(1, 10))

    item_data = [["Item", "Qty", "Price (₦)", "Subtotal (₦)"]]
    for item in order.items.all():
        item_data.append([item.menu_item.name, str(item.quantity), f"{item.price:,.2f}", f"{item.subtotal:,.2f}"])

    items_table = Table(item_data, colWidths=[3*inch, 1*inch, 1.5*inch, 1.5*inch])
    items_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#8B0000")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
        ("FONTNAME", (0, 0), (-1, 0), "Arial-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8f9fa")]),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#ddd")),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
    ]))
    elements.append(items_table)
    elements.append(Spacer(1, 30))

    # Totals
    subtotal = order.total - order.delivery_fee - order.tax
    totals_data = [
        ["Subtotal:", f"₦{subtotal:,.2f}"],
    ]
    if order.delivery_fee > 0:
        totals_data.append(["Delivery Fee:", f"₦{order.delivery_fee:,.2f}"])
    if order.tax > 0:
        totals_data.append(["Tax:", f"₦{order.tax:,.2f}"])
    totals_data.append(["Grand Total:", f"₦{order.total:,.2f}"])

    totals_table = Table(totals_data, colWidths=[4.5*inch, 2*inch])
    totals_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Arial"),
        ("FONTNAME", (1, 0), (1, -1), "Arial-Bold"),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("LINEABOVE", (0, -2), (-1, -2), 1, colors.HexColor("#8B0000")),
        ("FONTNAME", (0, -1), (-1, -1), "Arial-Bold"),
        ("TEXTCOLOR", (0, -1), (-1, -1), colors.HexColor("#155724")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e7f3ff")),
    ]))
    elements.append(totals_table)
    elements.append(Spacer(1, 40))

    # Footer
    footer_style = ParagraphStyle("Footer", parent=styles["Normal"], fontSize=9, textColor=colors.grey, alignment=1)
    elements.append(Paragraph("Thank you for your order with Ologunebi Signature Kitchen!", footer_style))
    elements.append(Paragraph("This invoice confirms that your payment has been received.", footer_style))

    doc.build(elements)
    return response


# ==================== ADMIN VIEWS ====================

@staff_member_required
def admin_dashboard(request):
    total_orders = Order.objects.count()
    total_revenue = Order.objects.filter(status__in=["payment_received", "preparing", "out_for_delivery", "delivered"]).aggregate(total=Sum("total"))["total"] or 0
    pending_orders = Order.objects.filter(status="pending").count()
    delivered_orders = Order.objects.filter(status="delivered").count()

    orders_by_status = Order.objects.values("status").annotate(count=Count("id")).order_by("status")

    # Revenue by day for last 7 days
    seven_days_ago = timezone.now() - timedelta(days=7)
    recent_orders = Order.objects.filter(created_at__gte=seven_days_ago).order_by("-created_at")[:10]

    context = {
        "total_orders": total_orders,
        "total_revenue": total_revenue,
        "pending_orders": pending_orders,
        "delivered_orders": delivered_orders,
        "orders_by_status": orders_by_status,
        "recent_orders": recent_orders,
    }
    return render(request, "orders/admin_dashboard.html", context)


@staff_member_required
def admin_orders(request):
    orders = Order.objects.all().order_by("-created_at")
    paginator = Paginator(orders, 20)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)
    return render(request, "orders/admin_orders.html", {"orders": page_obj})


@staff_member_required
def admin_order_detail(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    receipt = None
    try:
        receipt = order.receipt
    except PaymentReceipt.DoesNotExist:
        receipt = None

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "verify_payment":
            order.status = "payment_received"
            order.save()
            if receipt:
                receipt.is_verified = True
                receipt.save()
            messages.success(request, f"Payment for Order #{order.pk} has been verified.")
            wa_url = get_whatsapp_notification_url(
                order,
                f"🍽️ *Ologunebi Signature Kitchen - Payment Verified*%0A%0A"
                f"Order #{order.pk} payment has been verified.%0A"
                f"Status: Payment Received ✅%0A%0A"
                f"Thank you for your order!"
            )
            return redirect(wa_url)
        elif action == "reject_payment":
            order.status = "pending"
            order.save()
            if receipt:
                receipt.is_verified = False
                receipt.save()
            admin_note = request.POST.get("admin_note", "").strip()
            if admin_note and receipt:
                receipt.admin_note = admin_note
                receipt.save()
            messages.warning(request, f"Payment for Order #{order.pk} was rejected.")
            wa_url = get_whatsapp_notification_url(
                order,
                f"🍽️ *Ologunebi Signature Kitchen - Payment Rejected*%0A%0A"
                f"Order #{order.pk} payment could not be verified.%0A"
                f"Status: Pending Payment ⚠️%0A%0A"
                f"Please re-upload your payment receipt or contact us."
            )
            return redirect(wa_url)
        elif action == "update_status":
            new_status = request.POST.get("status")
            if new_status in dict(Order.STATUS_CHOICES):
                order.status = new_status
                order.save()
                status_messages = {
                    "preparing": f"👨‍🍳 Your order #{order.pk} is now being prepared!",
                    "out_for_delivery": f"🚚 Your order #{order.pk} is out for delivery!",
                    "delivered": f"✅ Your order #{order.pk} has been delivered. Enjoy your meal!",
                    "cancelled": f"❌ Your order #{order.pk} has been cancelled.",
                }
                status_msg = status_messages.get(new_status, f"Your order #{order.pk} status has been updated to {order.get_status_display()}.")
                messages.success(request, f"Order #{order.pk} status updated to {order.get_status_display()}.")
                wa_url = get_whatsapp_notification_url(
                    order,
                    f"🍽️ *Ologunebi Signature Kitchen - Order Update*%0A%0A"
                    f"{status_msg}%0A%0A"
                    f"Order #{order.pk} - {order.get_status_display()}%0A%0A"
                    f"Thank you for choosing us!"
                )
                return redirect(wa_url)
        elif action == "send_message":
            message_text = request.POST.get("message", "").strip()
            if message_text:
                OrderMessage.objects.create(
                    order=order,
                    sender="admin",
                    message=message_text,
                )
                messages.success(request, "Message sent to customer.")
            else:
                messages.error(request, "Message cannot be empty.")
        return redirect("orders:admin_order_detail", order_id=order.pk)

    order_messages = order.messages.all()

    context = {
        "order": order,
        "receipt": receipt,
        "status_choices": Order.STATUS_CHOICES,
        "order_messages": order_messages,
    }
    return render(request, "orders/admin_order_detail.html", context)


@staff_member_required
def admin_payment_settings(request):
    settings = PaymentSettings.get_settings()

    if request.method == "POST":
        settings.account_number = request.POST.get("account_number", "").strip()
        settings.bank_name = request.POST.get("bank_name", "").strip()
        settings.account_name = request.POST.get("account_name", "").strip()
        settings.save()
        messages.success(request, "Payment settings updated successfully.")
        return redirect("orders:admin_payment_settings")

    return render(request, "orders/admin_payment_settings.html", {"settings": settings})


# ==================== ADMIN CATEGORY MANAGEMENT ====================

@staff_member_required
def admin_categories(request):
    categories = Category.objects.all().order_by("name")
    paginator = Paginator(categories, 20)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)
    return render(request, "orders/admin_categories.html", {"categories": page_obj})


@staff_member_required
def admin_category_add(request):
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        description = request.POST.get("description", "").strip()
        is_active = request.POST.get("is_active") == "on"
        slug = request.POST.get("slug", "").strip()
        if name:
            if not slug:
                from django.utils.text import slugify
                slug = slugify(name)
            Category.objects.create(name=name, slug=slug, description=description, is_active=is_active)
            messages.success(request, f"Category '{name}' created.")
            return redirect("orders:admin_categories")
        else:
            messages.error(request, "Category name is required.")
    return render(request, "orders/admin_category_form.html", {"action": "Add", "category": None})


@staff_member_required
def admin_category_edit(request, category_id):
    category = get_object_or_404(Category, pk=category_id)
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        description = request.POST.get("description", "").strip()
        is_active = request.POST.get("is_active") == "on"
        slug = request.POST.get("slug", "").strip()
        if name:
            if not slug:
                from django.utils.text import slugify
                slug = slugify(name)
            category.name = name
            category.slug = slug
            category.description = description
            category.is_active = is_active
            category.save()
            messages.success(request, f"Category '{name}' updated.")
            return redirect("orders:admin_categories")
        else:
            messages.error(request, "Category name is required.")
    return render(request, "orders/admin_category_form.html", {"action": "Edit", "category": category})


@staff_member_required
def admin_category_delete(request, category_id):
    category = get_object_or_404(Category, pk=category_id)
    if request.method == "POST":
        category_name = category.name
        category.delete()
        messages.success(request, f"Category '{category_name}' deleted.")
        return redirect("orders:admin_categories")
    return render(request, "orders/admin_category_confirm_delete.html", {"category": category})


# ==================== ADMIN MENU ITEM MANAGEMENT ====================

@staff_member_required
def admin_menu_items(request):
    items = MenuItem.objects.all().select_related("category").order_by("-created_at")
    paginator = Paginator(items, 20)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)
    return render(request, "orders/admin_menu_items.html", {"items": page_obj})


@staff_member_required
def admin_menu_item_add(request):
    categories = Category.objects.filter(is_active=True)
    if request.method == "POST":
        category_id = request.POST.get("category")
        name = request.POST.get("name", "").strip()
        description = request.POST.get("description", "").strip()
        price = request.POST.get("price", "").strip()
        is_available = request.POST.get("is_available") == "on"
        slug = request.POST.get("slug", "").strip()
        image = request.FILES.get("image")

        if not category_id or not name or not price:
            messages.error(request, "Category, name, and price are required.")
        else:
            image_error = validate_uploaded_file(image, ALLOWED_IMAGE_TYPES, MAX_IMAGE_SIZE)
            if image_error:
                messages.error(request, image_error)
                return render(request, "orders/admin_menu_item_form.html", {"action": "Add", "item": None, "categories": categories})
            try:
                category = Category.objects.get(pk=category_id)
            except Category.DoesNotExist:
                category = None
                messages.error(request, "Invalid category.")
            if category:
                if not slug:
                    from django.utils.text import slugify
                    slug = slugify(name)
                MenuItem.objects.create(
                    category=category,
                    name=name,
                    slug=slug,
                    description=description,
                    price=price,
                    image=image,
                    is_available=is_available,
                )
                messages.success(request, f"Menu item '{name}' created.")
                return redirect("orders:admin_menu_items")
    return render(request, "orders/admin_menu_item_form.html", {"action": "Add", "item": None, "categories": categories})


@staff_member_required
def admin_menu_item_edit(request, item_id):
    item = get_object_or_404(MenuItem, pk=item_id)
    categories = Category.objects.filter(is_active=True)
    if request.method == "POST":
        category_id = request.POST.get("category")
        name = request.POST.get("name", "").strip()
        description = request.POST.get("description", "").strip()
        price = request.POST.get("price", "").strip()
        is_available = request.POST.get("is_available") == "on"
        slug = request.POST.get("slug", "").strip()
        image = request.FILES.get("image")

        if not category_id or not name or not price:
            messages.error(request, "Category, name, and price are required.")
        else:
            image_error = validate_uploaded_file(image, ALLOWED_IMAGE_TYPES, MAX_IMAGE_SIZE)
            if image_error:
                messages.error(request, image_error)
                return render(request, "orders/admin_menu_item_form.html", {"action": "Edit", "item": item, "categories": categories})
            try:
                category = Category.objects.get(pk=category_id)
            except Category.DoesNotExist:
                category = None
                messages.error(request, "Invalid category.")
            if category:
                if not slug:
                    from django.utils.text import slugify
                    slug = slugify(name)
                item.category = category
                item.name = name
                item.slug = slug
                item.description = description
                item.price = price
                item.is_available = is_available
                if image:
                    item.image = image
                item.save()
                messages.success(request, f"Menu item '{name}' updated.")
                return redirect("orders:admin_menu_items")
    return render(request, "orders/admin_menu_item_form.html", {"action": "Edit", "item": item, "categories": categories})


@staff_member_required
def admin_menu_item_delete(request, item_id):
    item = get_object_or_404(MenuItem, pk=item_id)
    if request.method == "POST":
        item_name = item.name
        item.delete()
        messages.success(request, f"Menu item '{item_name}' deleted.")
        return redirect("orders:admin_menu_items")
    return render(request, "orders/admin_menu_item_confirm_delete.html", {"item": item})
