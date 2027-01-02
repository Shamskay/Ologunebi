import secrets
import logging
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.shortcuts import render, get_object_or_404, redirect
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.contrib.auth import login as auth_login, logout as auth_logout
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.paginator import Paginator
from django.contrib.admin.views.decorators import staff_member_required
from django.db import transaction
from django.db.models import Count, Sum, Q, Avg
from django.http import Http404
from django.utils import timezone
from django.urls import reverse
from datetime import timedelta
from io import BytesIO
from urllib.parse import quote, urlencode
from django_ratelimit.decorators import ratelimit

from django.core.files.base import ContentFile
from django.http import FileResponse, Http404

from .models import (Category, MenuItem, Order, OrderItem, PaymentReceipt, PaymentSettings, OrderMessage, Address, Review, Invoice, CreditNote, OrderAccessChallenge)
from .notifications import send_order_access_code, send_order_confirmation
from .utils import is_valid_phone, normalize_phone, phone_matches


# Image validation constants
ALLOWED_IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp", "image/jpg"]
ALLOWED_RECEIPT_TYPES = ["image/jpeg", "image/png", "image/webp", "image/jpg", "application/pdf"]
MAX_IMAGE_SIZE = 5 * 1024 * 1024  # 5MB
MAX_RECEIPT_SIZE = 10 * 1024 * 1024  # 10MB

logger = logging.getLogger(__name__)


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


def generate_otp_code():
    return f"{secrets.randbelow(1000000):06d}"


def _order_recovery_session_key(order_id):
    return f"order_recovery_{order_id}"


def _mark_order_recovered(request, order_id):
    hours = getattr(settings, "ORDER_RECOVERY_SESSION_HOURS", 24)
    request.session[_order_recovery_session_key(order_id)] = (
        timezone.now().timestamp() + hours * 3600
    )


def _has_order_recovery(request, order_id):
    expires = request.session.get(_order_recovery_session_key(order_id))
    try:
        return float(expires) > timezone.now().timestamp()
    except (TypeError, ValueError):
        return False


def _recover_access_context(order, phone, code_sent, channel=""):
    return {
        "order": order,
        "phone": phone,
        "code_sent": code_sent,
        "channel": channel,
        "otp_minutes": getattr(settings, "ORDER_RECOVERY_OTP_EXPIRES_MINUTES", 10),
    }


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
    try:
        item = MenuItem.objects.get(id=item_id)
    except MenuItem.DoesNotExist:
        messages.error(request, "Item not found.")
        return redirect("orders:menu_list")
    if quantity > 0:
        cart[str(item_id)] = cart.get(str(item_id), 0) + quantity
        messages.success(request, "Item added to cart.")
    else:
        cart.pop(str(item_id), None)
        messages.success(request, "Item removed from cart.")
    request.session["cart"] = cart
    return redirect("orders:menu_list")


@require_POST
def cart_update(request):
    cart = request.session.get("cart", {})
    item_ids = request.POST.getlist("item_id")
    if not item_ids:
        return redirect("orders:cart_view")
    # Apply updates (no stock cap; any positive amount allowed)
    updated = False
    for item_id in item_ids:
        qty_raw = request.POST.get(f"quantity-{item_id}", "1")
        try:
            quantity = int(qty_raw)
        except ValueError:
            quantity = 1
        if quantity <= 0:
            cart.pop(str(item_id), None)
            updated = True
        else:
            cart[str(item_id)] = quantity
            updated = True
    request.session["cart"] = cart
    if updated:
        messages.success(request, "Cart updated.")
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

        receipt_file = request.FILES.get("receipt")
        receipt_error = (
            validate_uploaded_file(receipt_file, ALLOWED_RECEIPT_TYPES, MAX_RECEIPT_SIZE)
            if receipt_file
            else None
        )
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

        scheduled_for = None
        scheduled_for_str = request.POST.get("scheduled_for", "").strip()
        if scheduled_for_str:
            from datetime import datetime
            try:
                scheduled_for = datetime.strptime(scheduled_for_str, "%Y-%m-%dT%H:%M")
            except ValueError:
                pass

        try:
            with transaction.atomic():
                locked_entries = []
                total = 0
                for item_id, qty in cart.items():
                    item = MenuItem.objects.select_for_update().get(
                        id=item_id, is_available=True
                    )
                    if item.track_inventory and qty > (item.stock_quantity or 0):
                        raise ValueError(item.name)
                    locked_entries.append((item, qty))
                    total += item.price * qty

                delivery_fee = payment_settings.delivery_fee
                tax = total * payment_settings.tax_rate / 100
                grand_total = total + delivery_fee + tax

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

                for item, qty in locked_entries:
                    OrderItem.objects.create(
                        order=order,
                        menu_item=item,
                        quantity=qty,
                        price=item.price,
                    )
                    # Deduct stock for items that track inventory
                    if item.track_inventory and item.stock_quantity is not None:
                        item.stock_quantity -= qty
                        item.save(update_fields=["stock_quantity"])

                if receipt_file:
                    PaymentReceipt.objects.create(order=order, file=receipt_file)
        except (MenuItem.DoesNotExist, ValueError):
            messages.error(
                request,
                "Some items are no longer available or there is not enough stock. "
                "Please review your cart.",
            )
            return redirect("orders:cart_view")
        except Exception:
            messages.error(request, "We could not place your order. Please try again.")
            return redirect("orders:cart_view")

        if not receipt_file:
            messages.warning(request, "No receipt uploaded. Your order is pending payment proof.")

        request.session["cart"] = {}
        messages.success(request, f"Order #{order.pk} placed successfully. Please upload your payment receipt if you haven't already.")
        order.access_token = make_order_token(order)
        order_link = order_status_url(order)
        try:
            send_order_confirmation(order, order_link)
        except Exception:
            logger.exception("Could not send order confirmation for order %s", order.pk)
        return redirect(order_link)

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
    for order in page_obj:
        order.access_token = make_order_token(order)
    return render(request, "orders/order_history.html", {"orders": page_obj})


@ratelimit(key="ip", rate="5/m", block=True)
def recover_order(request):
    phone = request.POST.get("phone", "") if request.method == "POST" else ""
    if request.method != "POST":
        return render(request, "orders/recover_order.html", {"phone": phone})

    normalized = normalize_phone(phone)
    if not is_valid_phone(normalized):
        messages.error(request, "Enter a valid phone number.")
        return render(request, "orders/recover_order.html", {"phone": phone})

    orders = list(
        Order.objects.filter(customer_phone_normalized=normalized).order_by("-created_at")
    )
    if not orders:
        messages.info(
            request,
            "If that number is on an order, we can send an access code.",
        )
        return render(request, "orders/recover_order.html", {"phone": phone})

    selected_order_id = request.POST.get("order_id", "")
    if selected_order_id:
        try:
            selected_order = next(
                order for order in orders if order.pk == int(selected_order_id)
            )
        except (ValueError, StopIteration):
            messages.error(request, "Choose an order for this phone number.")
            return render(
                request,
                "orders/recover_order.html",
                {"phone": phone, "orders": orders},
            )
        request.session["recovery_phone"] = normalized
        return redirect("orders:recover_access", order_id=selected_order.pk)

    if len(orders) == 1:
        request.session["recovery_phone"] = normalized
        return redirect("orders:recover_access", order_id=orders[0].pk)

    return render(
        request,
        "orders/recover_order.html",
        {"phone": phone, "orders": orders},
    )


@ratelimit(key="ip", rate="10/m", block=True)
@ratelimit(key="post:phone", rate="5/h", block=True)
def recover_access(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    phone = request.POST.get("phone", "") or request.session.get("recovery_phone", "")
    normalized = normalize_phone(phone)

    if request.method == "GET":
        return render(
            request,
            "orders/recover_access.html",
            _recover_access_context(order, phone, False),
        )

    if not is_valid_phone(normalized) or not phone_matches(order.customer_phone, normalized):
        messages.error(request, "Enter the phone number used for this order.")
        return render(
            request,
            "orders/recover_access.html",
            _recover_access_context(order, phone, False),
        )

    request.session["recovery_phone"] = normalized
    action = request.POST.get("action")

    if action == "send_code":
        order.access_challenges.filter(phone=normalized).delete()
        code = generate_otp_code()
        expires_at = timezone.now() + timedelta(
            minutes=getattr(settings, "ORDER_RECOVERY_OTP_EXPIRES_MINUTES", 10)
        )
        challenge = OrderAccessChallenge.objects.create(
            order=order,
            phone=normalized,
            code_hash=make_password(code),
            expires_at=expires_at,
        )
        channel = send_order_access_code(order, code)
        challenge.channel = channel
        challenge.save(update_fields=["channel"])
        if channel:
            messages.success(request, "Enter the access code we sent.")
        elif settings.DEBUG:
            messages.warning(request, f"Development mode: your access code is {code}.")
        else:
            messages.error(
                request,
                "We could not send the access code. Please contact the kitchen.",
            )
        return render(
            request,
            "orders/recover_access.html",
            _recover_access_context(order, phone, True, channel),
        )

    if action == "verify_code":
        code = request.POST.get("code", "").strip()
        challenge = (
            order.access_challenges.filter(
                phone=normalized,
                expires_at__gt=timezone.now(),
            )
            .order_by("-created_at")
            .first()
        )
        if not challenge:
            messages.error(request, "That code has expired. Request a new one.")
            return render(
                request,
                "orders/recover_access.html",
                _recover_access_context(order, phone, True),
            )

        challenge.attempts += 1
        challenge.save(update_fields=["attempts"])
        if challenge.attempts >= 5 or not check_password(code, challenge.code_hash):
            messages.error(
                request,
                "That code is incorrect or has expired. Please try again.",
            )
            return render(
                request,
                "orders/recover_access.html",
                _recover_access_context(order, phone, True),
            )

        order.access_challenges.filter(phone=normalized).delete()
        _mark_order_recovered(request, order.id)
        order.access_token = make_order_token(order)
        return redirect(order_status_url(order))

    return redirect("orders:recover_access", order_id=order.pk)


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


def make_order_token(order):
    return signing.dumps(order.pk, salt="orders.order_access")


def valid_order_token(order, token):
    if not token:
        return False
    try:
        token_order_id = signing.loads(token, salt="orders.order_access")
    except Exception:
        return False
    return token_order_id == order.pk


def get_accessible_order(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    token = request.POST.get("token") or request.GET.get("token")
    is_owner = request.user.is_authenticated and order.user_id == request.user.id
    token_valid = valid_order_token(order, token)
    has_recovery = _has_order_recovery(request, order.id)
    if request.user.is_staff or is_owner or token_valid or has_recovery:
        order.access_token = make_order_token(order)
        return order
    raise Http404


def has_payment_receipt(order):
    try:
        order.receipt
    except PaymentReceipt.DoesNotExist:
        return False
    return True


def order_status_url(order):
    return f"{reverse('orders:order_status', args=[order.pk])}?{urlencode({'token': order.access_token})}"


def order_status(request, order_id):
    order = get_accessible_order(request, order_id)
    receipt = None
    try:
        receipt = order.receipt
    except PaymentReceipt.DoesNotExist:
        receipt = None

    order_messages = order.messages.all()
    credit_note = CreditNote.objects.filter(order=order).first()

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
            return redirect(order_status_url(order))
        elif action == "reupload_receipt":
            if order.status not in ("pending", "payment_received"):
                messages.error(request, "Receipt uploads are no longer available for this order.")
                return redirect(order_status_url(order))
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
            return redirect(order_status_url(order))

    token = request.POST.get("token") or request.GET.get("token")
    can_cancel = (request.user.is_authenticated and order.user_id == request.user.id) or valid_order_token(order, token)
    if can_cancel and order.status not in ("pending", "payment_received"):
        can_cancel = False

    context = {
        "order": order,
        "receipt": receipt,
        "order_messages": order_messages,
        "credit_note": credit_note,
        "can_cancel": can_cancel,
        "order_link": request.build_absolute_uri(order_status_url(order)),
    }
    response = render(request, "orders/order_status.html", context)
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@require_POST
def cancel_order(request, order_id):
    order = get_accessible_order(request, order_id)
    access_token = order.access_token
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        order.access_token = access_token
        if order.status in ["pending", "payment_received"]:
            # Restore stock for items that track inventory
            for item in order.items.all():
                mi = item.menu_item
                if mi.track_inventory and mi.stock_quantity is not None:
                    mi.stock_quantity = mi.stock_quantity + item.quantity
                    mi.save(update_fields=["stock_quantity"])
            was_payment_received = order.status == "payment_received"
            if was_payment_received or has_payment_receipt(order):
                order.refund_status = "pending"
            else:
                order.refund_status = "none"
            order.status = "cancelled"
            order.save()
            messages.success(request, f"Order #{order.pk} has been cancelled.")
            # Send cancellation email if customer has email
            if order.customer_email:
                try:
                    from django.core.mail import send_mail
                    if order.refund_status == "pending":
                        refund_msg = (
                            "Your payment will be refunded to your bank account within 3-5 business days."
                            if was_payment_received
                            else "We received your cancellation. If payment was made, we are reviewing your receipt and will refund you once it is confirmed."
                        )
                    else:
                        refund_msg = "No payment was charged, so no refund is due."
                    send_mail(
                        subject=f"Order #{order.pk} Cancelled - Ologunebi Signature Kitchen",
                        message=(
                            f"Dear {order.customer_name},\n\n"
                            f"Your order #{order.pk} has been cancelled.\n\n"
                            f"{refund_msg}\n\n"
                            f"If you have any questions, please contact us.\n\n"
                            f"Thank you,\nOlogunebi Signature Kitchen"
                        ),
                        from_email=None,
                        recipient_list=[order.customer_email],
                        fail_silently=True,
                    )
                except Exception:
                    pass
        else:
            messages.error(request, f"Order #{order.pk} cannot be cancelled at this stage.")
    return redirect(order_status_url(order))


def _normalized_refund_details(bank_name, account_number, account_name):
    bank_name = " ".join((bank_name or "").split())
    account_number = "".join((account_number or "").split())
    account_name = " ".join((account_name or "").split())

    if "*" in bank_name:
        return None, "Bank Name must not contain asterisks. Please correct it and try again."
    if "*" in account_name:
        return None, "Account Holder Name must not contain asterisks. Please correct it and try again."
    if "*" in account_number:
        return None, "Account Number must not contain asterisks. Please enter the full 10-digit number."
    if not bank_name or not account_number or not account_name:
        return None, "All bank details are required."
    if not account_number.isdigit() or len(account_number) != 10:
        return None, "Account Number must be a 10-digit number."
    return (bank_name, account_number, account_name), None


@require_POST
def submit_refund_details(request, order_id):
    order = get_accessible_order(request, order_id)
    if not (order.status == "cancelled" and order.refund_status == "pending"):
        messages.error(request, "This order is not eligible for a refund submission.")
        return redirect(order_status_url(order))

    details, error = _normalized_refund_details(
        request.POST.get("refund_bank_name", ""),
        request.POST.get("refund_account_number", ""),
        request.POST.get("refund_account_name", ""),
    )
    if error:
        messages.error(request, error)
        return redirect(order_status_url(order))
    bank_name, account_number, account_name = details

    # Name matching: account holder name must partially match customer name (case-insensitive)
    customer_name = (order.customer_name or "").lower()
    provided_name = account_name.lower()
    if not (provided_name in customer_name or customer_name in provided_name):
        messages.error(
            request,
            f"Account holder name must match the name used when placing the order ('{order.customer_name}'). "
            f"Please correct the account holder name and try again."
        )
        return redirect(order_status_url(order))
    order.refund_bank_name = bank_name
    order.refund_account_number = account_number
    order.refund_account_name = account_name
    order.save(update_fields=["refund_bank_name", "refund_account_number", "refund_account_name"])
    messages.success(request, "Bank details submitted. Your refund will be processed within 3-5 business days.")
    # Send confirmation email with bank details
    if order.customer_email:
        try:
            from django.core.mail import send_mail
            send_mail(
                subject=f"Refund Details Received - Order #{order.pk}",
                message=(
                    f"Dear {order.customer_name},\n\n"
                    f"We received your bank details for the refund of Order #{order.pk}.\n\n"
                    f"Bank: {bank_name}\n"
                    f"Account Number: {account_number}\n"
                    f"Account Name: {account_name}\n\n"
                    f"Refund Amount: ₦{order.total:,.2f}\n\n"
                    f"Your refund will be processed within 3-5 business days.\n\n"
                    f"Thank you,\nOlogunebi Signature Kitchen"
                ),
                from_email=None,
                recipient_list=[order.customer_email],
                fail_silently=True,
            )
        except Exception:
            pass
    return redirect(order_status_url(order))


@staff_member_required
def admin_cancel_order(request, order_id):
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order_id)
        if order.status != "delivered" and order.status != "cancelled":
            # Restore stock for items that track inventory
            for item in order.items.all():
                mi = item.menu_item
                if mi.track_inventory and mi.stock_quantity is not None:
                    mi.stock_quantity = mi.stock_quantity + item.quantity
                    mi.save(update_fields=["stock_quantity"])
            was_payment_received = order.status == "payment_received"
            if was_payment_received or has_payment_receipt(order):
                order.refund_status = "pending"
            else:
                order.refund_status = "none"
            order.status = "cancelled"
            order.save()
            messages.success(request, f"Order #{order.pk} has been cancelled.")
        else:
            messages.error(request, f"Order #{order.pk} cannot be cancelled.")
    return redirect("orders:admin_order_detail", order_id=order.pk)


@staff_member_required
@require_POST
def admin_mark_refunded(request, order_id):
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order_id)
        if not (order.status == "cancelled" and order.refund_status == "pending"):
            messages.error(request, f"Order #{order.pk} is not eligible for a refund.")
            return redirect("orders:admin_order_detail", order_id=order_id)

        # Allow admin to override bank details
        bn = " ".join(request.POST.get("refund_bank_name", "").split())
        an = "".join(request.POST.get("refund_account_number", "").split())
        aname = " ".join(request.POST.get("refund_account_name", "").split())
        if "*" in bn:
            messages.error(request, "Bank Name must not contain asterisks. Please correct it and try again.")
            return redirect("orders:admin_order_detail", order_id=order_id)
        if "*" in aname:
            messages.error(request, "Account Holder Name must not contain asterisks. Please correct it and try again.")
            return redirect("orders:admin_order_detail", order_id=order_id)
        if "*" in an:
            messages.error(request, "Account Number must not contain asterisks. Please enter the full 10-digit number.")
            return redirect("orders:admin_order_detail", order_id=order_id)

        final_bank_name = bn or order.refund_bank_name
        final_account_number = an or order.refund_account_number
        final_account_name = aname or order.refund_account_name
        if "*" in final_bank_name or "*" in final_account_name or "*" in final_account_number:
            messages.error(request, "The saved refund details contain invalid characters. Please correct them before marking this order as refunded.")
            return redirect("orders:admin_order_detail", order_id=order_id)
        if final_account_number and (not final_account_number.isdigit() or len(final_account_number) != 10):
            messages.error(request, "Account Number must be a 10-digit number.")
            return redirect("orders:admin_order_detail", order_id=order_id)
        if bn:
            order.refund_bank_name = bn
        if an:
            order.refund_account_number = an
        if aname:
            order.refund_account_name = aname

        refund_note = request.POST.get("refund_note", "").strip()
        order.refund_status = "refunded"
        order.refund_note = refund_note
        order.refunded_at = timezone.now()
        order.save()

        invoice = Invoice.objects.filter(order=order).first()
        if invoice is None:
            credit_note = CreditNote.objects.filter(order=order).first()
            if credit_note and credit_note.original_invoice_number:
                number = credit_note.original_invoice_number
                issued_at = credit_note.original_invoice_issued_at or order.refunded_at
                if Invoice.objects.filter(number=number).exists():
                    invoice = Invoice.objects.get(number=number)
                else:
                    invoice = Invoice(order=order, number=number, issued_at=issued_at)
                    invoice.save()
            else:
                invoice = Invoice.objects.create(order=order)
        _ensure_invoice_pdf(invoice)

        reference = request.POST.get("refund_reference", "").strip() or f"REF-{order.pk}-{order.refunded_at:%Y%m%d%H%M%S}"
        method = request.POST.get("refund_method", "").strip() or "bank_transfer"
        credit_note, _ = CreditNote.objects.get_or_create(
            order=order,
            defaults={
                "amount": order.total,
                "refund_reference": reference,
                "refund_method": method,
                "processed_by": request.user,
                "note": refund_note,
                "original_invoice": invoice,
                "original_invoice_number": invoice.number,
                "original_invoice_issued_at": invoice.issued_at,
            },
        )
        if not credit_note.file:
            try:
                pdf = _credit_note_pdf_bytes(credit_note)
                credit_note.file.save(
                    f"credit_notes/order_{order.pk}_credit_note.pdf",
                    ContentFile(pdf),
                    save=True,
                )
            except Exception:
                pass
        messages.success(request, f"Order #{order.pk} marked as refunded and credit note {credit_note.number} issued.")
    return redirect("orders:admin_order_detail", order_id=order_id)


def download_receipt(request, order_id):
    order = get_accessible_order(request, order_id)
    try:
        receipt = order.receipt
    except PaymentReceipt.DoesNotExist:
        messages.error(request, "No receipt found for this order.")
        return redirect(order_status_url(order))
    return FileResponse(receipt.file, as_attachment=True, filename=f"receipt_order_{order.pk}")


def _invoice_pdf_bytes(order, invoice_number, issued_at):
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=72, leftMargin=72, topMargin=72, bottomMargin=72)
    styles = getSampleStyleSheet()
    elements = []

    title_style = ParagraphStyle("CustomTitle", parent=styles["Title"], fontSize=24, textColor=colors.HexColor("#8B0000"), spaceAfter=20)
    elements.append(Paragraph("Ologunebi Signature Kitchen", title_style))
    elements.append(Paragraph("INVOICE", styles["Heading1"]))
    elements.append(Paragraph(f"Invoice {invoice_number}", styles["Heading2"]))
    elements.append(Spacer(1, 20))

    info_data = [
        ["Customer Name:", order.customer_name],
        ["Customer Phone:", order.customer_phone],
        ["Customer Email:", order.customer_email or "N/A"],
        ["Delivery Address:", order.customer_address],
        ["Order Date:", order.created_at.strftime("%B %d, %Y %I:%M %p")],
        ["Invoice Number:", invoice_number],
        ["Invoice Date:", issued_at.strftime("%B %d, %Y %I:%M %p")],
        ["Payment Status:", "PAID"],
    ]
    info_table = Table(info_data, colWidths=[2*inch, 4.5*inch])
    info_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (1, 0), (1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("TEXTCOLOR", (0, 7), (1, 7), colors.HexColor("#155724")),
        ("FONTNAME", (0, 7), (1, 7), "Helvetica-Bold"),
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 30))

    elements.append(Paragraph("Order Items", styles["Heading2"]))
    elements.append(Spacer(1, 10))

    item_data = [["Item", "Qty", "Price (NGN)", "Subtotal (NGN)"]]
    for item in order.items.all():
        item_data.append([item.menu_item.name, str(item.quantity), f"{item.price:,.2f}", f"{item.subtotal:,.2f}"])

    items_table = Table(item_data, colWidths=[3*inch, 1*inch, 1.5*inch, 1.5*inch])
    items_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#8B0000")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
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

    subtotal = order.total - order.delivery_fee - order.tax
    totals_data = [
        ["Subtotal:", f"NGN{subtotal:,.2f}"],
    ]
    if order.delivery_fee > 0:
        totals_data.append(["Delivery Fee:", f"NGN{order.delivery_fee:,.2f}"])
    if order.tax > 0:
        totals_data.append(["Tax:", f"NGN{order.tax:,.2f}"])
    totals_data.append(["Grand Total:", f"NGN{order.total:,.2f}"])

    totals_table = Table(totals_data, colWidths=[4.5*inch, 2*inch])
    totals_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Helvetica"),
        ("FONTNAME", (1, 0), (1, -1), "Helvetica-Bold"),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("LINEABOVE", (0, -2), (-1, -2), 1, colors.HexColor("#8B0000")),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("TEXTCOLOR", (0, -1), (-1, -1), colors.HexColor("#155724")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e7f3ff")),
    ]))
    elements.append(totals_table)
    elements.append(Spacer(1, 40))

    footer_style = ParagraphStyle("Footer", parent=styles["Normal"], fontSize=9, textColor=colors.grey, alignment=1)
    elements.append(Paragraph("Thank you for your order with Ologunebi Signature Kitchen!", footer_style))
    elements.append(Paragraph("This invoice confirms that your payment has been received.", footer_style))

    doc.build(elements)
    return buffer.getvalue()


def _ensure_invoice_pdf(invoice):
    if invoice.file:
        return
    pdf = _invoice_pdf_bytes(invoice.order, invoice.number, invoice.issued_at)
    invoice.file.save(f"invoices/order_{invoice.order_id}_invoice.pdf", ContentFile(pdf), save=True)


def _ensure_invoice(order):
    invoice = Invoice.objects.filter(order=order).first()
    if invoice is not None:
        _ensure_invoice_pdf(invoice)
        return invoice

    credit_note = CreditNote.objects.filter(order=order).first()
    if credit_note and credit_note.original_invoice_number:
        number = credit_note.original_invoice_number
        issued_at = credit_note.original_invoice_issued_at or order.refunded_at or order.created_at
        existing = Invoice.objects.filter(number=number).first()
        if existing is not None:
            invoice = existing
        else:
            invoice = Invoice(order=order, number=number, issued_at=issued_at)
            invoice.save()
    else:
        invoice = Invoice.objects.create(order=order)

    _ensure_invoice_pdf(invoice)
    return invoice


def _credit_note_pdf_bytes(credit_note):
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    order = credit_note.order
    original = credit_note.original_invoice
    original_number = credit_note.original_invoice_number or (original.number if original else "Not archived")
    original_issued_at = credit_note.original_invoice_issued_at or (original.issued_at if original else None)
    processed_by = credit_note.processed_by
    processed_by_name = (processed_by.get_full_name() or processed_by.username) if processed_by else "Staff"

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=72, leftMargin=72, topMargin=72, bottomMargin=72)
    styles = getSampleStyleSheet()
    elements = []

    title_style = ParagraphStyle("CustomTitle", parent=styles["Title"], fontSize=24, textColor=colors.HexColor("#8B0000"), spaceAfter=20)
    elements.append(Paragraph("Ologunebi Signature Kitchen", title_style))
    elements.append(Paragraph("CREDIT NOTE", styles["Heading1"]))
    elements.append(Paragraph(f"Credit Note {credit_note.number}", styles["Heading2"]))
    elements.append(Spacer(1, 20))

    normal_style = ParagraphStyle("NormalSmall", parent=styles["Normal"], fontSize=9)
    info_data = [
        ["Credit Note Number:", credit_note.number],
        ["Issue Date:", credit_note.issued_at.strftime("%B %d, %Y %I:%M %p")],
        ["Original Invoice:", original_number],
        ["Original Invoice Date:", original_issued_at.strftime("%B %d, %Y %I:%M %p") if original_issued_at else "Not archived"],
        ["Order:", f"#{order.pk}"],
        ["Order Date:", order.created_at.strftime("%B %d, %Y %I:%M %p")],
        ["Customer Name:", order.customer_name],
        ["Customer Phone:", order.customer_phone],
        ["Customer Email:", order.customer_email or "N/A"],
        ["Delivery Address:", Paragraph(order.customer_address, normal_style)],
        ["Refund Reference:", credit_note.refund_reference or "N/A"],
        ["Refund Method:", credit_note.get_refund_method_display()],
        ["Refund Processed By:", processed_by_name],
        ["Credit Note Amount:", f"NGN{credit_note.amount:,.2f}"],
        ["Refund Bank:", order.refund_bank_name or "Not provided"],
        ["Account Name:", order.refund_account_name or "Not provided"],
        ["Account Number:", order.refund_account_masked or "Not provided"],
    ]
    info_table = Table(info_data, colWidths=[2.2*inch, 4.3*inch])
    info_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (1, 0), (1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 20))

    if credit_note.note:
        elements.append(Paragraph(f"<strong>Refund Note:</strong> {credit_note.note}", styles["Normal"]))
        elements.append(Spacer(1, 10))

    elements.append(Paragraph("Order Items", styles["Heading2"]))
    elements.append(Spacer(1, 10))

    item_data = [["Item", "Qty", "Price (NGN)", "Subtotal (NGN)"]]
    for item in order.items.all():
        item_data.append([item.menu_item.name, str(item.quantity), f"{item.price:,.2f}", f"{item.subtotal:,.2f}"])

    items_table = Table(item_data, colWidths=[3*inch, 1*inch, 1.5*inch, 1.5*inch])
    items_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#8B0000")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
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

    balance = order.total - credit_note.amount
    if balance < 0:
        balance = order.total - order.total
    totals_data = [
        ["Order Total:", f"NGN{order.total:,.2f}"],
        ["Credit Note Amount:", f"-NGN{credit_note.amount:,.2f}"],
        ["Balance After Refund:", f"NGN{balance:,.2f}"],
    ]
    totals_table = Table(totals_data, colWidths=[4.5*inch, 2*inch])
    totals_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Helvetica"),
        ("FONTNAME", (1, 0), (1, -1), "Helvetica-Bold"),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#8B0000")),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("TEXTCOLOR", (0, -1), (-1, -1), colors.HexColor("#155724")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e7f3ff")),
    ]))
    elements.append(totals_table)
    elements.append(Spacer(1, 40))

    footer_style = ParagraphStyle("Footer", parent=styles["Normal"], fontSize=9, textColor=colors.grey, alignment=1)
    elements.append(Paragraph("Thank you for your order with Ologunebi Signature Kitchen!", footer_style))
    elements.append(Paragraph("This credit note reduces the amount payable on the original invoice. It is not an invoice.", footer_style))

    doc.build(elements)
    return buffer.getvalue()


def download_invoice(request, order_id):
    order = get_accessible_order(request, order_id)
    try:
        receipt = order.receipt
    except PaymentReceipt.DoesNotExist:
        receipt = None
    if receipt is None or not receipt.is_verified:
        messages.error(request, "Invoice is only available after payment is confirmed.")
        return redirect(order_status_url(order))

    invoice = _ensure_invoice(order)
    return FileResponse(invoice.file.open("rb"), as_attachment=True, filename=f"{invoice.number}.pdf")


def download_credit_note(request, order_id):
    order = get_accessible_order(request, order_id)
    credit_note = CreditNote.objects.filter(order=order).first()
    if credit_note is None:
        messages.error(request, "No credit note has been issued for this order.")
        return redirect(order_status_url(order))
    if not credit_note.file:
        pdf = _credit_note_pdf_bytes(credit_note)
        credit_note.file.save(f"credit_notes/order_{order.pk}_credit_note.pdf", ContentFile(pdf), save=True)
    return FileResponse(credit_note.file.open("rb"), as_attachment=True, filename=f"{credit_note.number}.pdf")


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
    query = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "").strip()
    refund_filter = request.GET.get("refund", "").strip()

    if query:
        normalized_query = query.removeprefix("#").strip()
        is_order_query = query.startswith("#") or normalized_query.lower().startswith("order ")
        if normalized_query.lower().startswith("order "):
            normalized_query = normalized_query[6:].strip()
        if normalized_query.isdigit():
            if is_order_query:
                orders = orders.filter(pk=int(normalized_query))
            else:
                orders = orders.filter(
                    Q(pk=int(normalized_query)) | Q(customer_phone__icontains=query)
                )
        else:
            orders = orders.filter(
                Q(customer_name__icontains=query) | Q(customer_phone__icontains=query)
            )

    if status_filter in dict(Order.STATUS_CHOICES):
        orders = orders.filter(status=status_filter)

    if refund_filter in dict(Order.REFUND_CHOICES):
        orders = orders.filter(refund_status=refund_filter)

    paginator = Paginator(orders, 20)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    params = request.GET.copy()
    params.pop("page", None)
    query_string = params.urlencode()

    return render(request, "orders/admin_orders.html", {
        "orders": page_obj,
        "query": query,
        "status_filter": status_filter,
        "refund_filter": refund_filter,
        "status_choices": Order.STATUS_CHOICES,
        "refund_choices": Order.REFUND_CHOICES,
        "query_string": query_string,
    })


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
            if order.status == "cancelled":
                if receipt:
                    receipt.is_verified = True
                    receipt.save()
                    if order.refund_status == "pending":
                        messages.warning(request, "Order is cancelled. Receipt verified; status unchanged. Use the refund flow to process the refund.")
                    else:
                        messages.warning(request, "Order is cancelled. Receipt verified, but no refund is due.")
                else:
                    messages.error(request, "Cannot verify payment for a cancelled order without a receipt.")
                return redirect("orders:admin_order_detail", order_id=order.pk)
            if order.status in ("pending", "payment_received"):
                order.status = "payment_received"
                order.save()
                if receipt:
                    receipt.is_verified = True
                    receipt.save()
                messages.success(request, f"Payment for Order #{order.pk} has been verified.")
                return redirect("orders:admin_order_detail", order_id=order.pk)
            messages.error(request, f"Order #{order.pk} cannot be verified at this stage.")
            return redirect("orders:admin_order_detail", order_id=order.pk)
        elif action == "reject_payment":
            admin_note = request.POST.get("admin_note", "").strip()
            if order.status == "cancelled":
                if receipt:
                    receipt.is_verified = False
                    if admin_note:
                        receipt.admin_note = admin_note
                    receipt.save()
                    if order.refund_status == "pending":
                        order.refund_status = "none"
                        order.save()
                    messages.warning(request, "Order remains cancelled. Receipt marked unverified.")
                else:
                    messages.error(request, "Cannot reject payment for a cancelled order without a receipt.")
                return redirect("orders:admin_order_detail", order_id=order.pk)
            if order.status in ("pending", "payment_received"):
                order.status = "pending"
                order.save()
                if receipt:
                    receipt.is_verified = False
                    if admin_note:
                        receipt.admin_note = admin_note
                    receipt.save()
                messages.warning(request, f"Payment for Order #{order.pk} was rejected.")
                return redirect("orders:admin_order_detail", order_id=order.pk)
            messages.error(request, f"Order #{order.pk} cannot be rejected at this stage.")
            return redirect("orders:admin_order_detail", order_id=order.pk)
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
                return redirect("orders:admin_order_detail", order_id=order.pk)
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
    credit_note = CreditNote.objects.filter(order=order).first()

    context = {
        "order": order,
        "receipt": receipt,
        "status_choices": Order.STATUS_CHOICES,
        "order_messages": order_messages,
        "credit_note": credit_note,
        "refund_method_choices": CreditNote.REFUND_METHOD_CHOICES,
        "selected_refund_method": credit_note.refund_method if credit_note else "bank_transfer",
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
                    track_inventory=request.POST.get("track_inventory") == "on",
                    stock_quantity=int(request.POST.get("stock_quantity") or 0) if request.POST.get("track_inventory") == "on" else None,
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
                item.track_inventory = request.POST.get("track_inventory") == "on"
                if image:
                    item.image = image
                stock_raw = request.POST.get("stock_quantity", "").strip()
                if stock_raw and item.track_inventory:
                    try:
                        add_qty = int(stock_raw)
                    except ValueError:
                        add_qty = 0
                    item.stock_quantity = (item.stock_quantity or 0) + add_qty
                elif not item.track_inventory:
                    item.stock_quantity = None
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
