import base64
import json
import logging
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


def _http_post(url, payload, headers=None, timeout=10):
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST")
    request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read()
        return True
    except Exception:
        logger.exception("Notification request failed: %s", url)
        return False


def _send_twilio(phone, message):
    account_sid = getattr(settings, "TWILIO_ACCOUNT_SID", "")
    auth_token = getattr(settings, "TWILIO_AUTH_TOKEN", "")
    from_number = getattr(settings, "TWILIO_FROM_NUMBER", "")
    if not account_sid or not auth_token or not from_number:
        return False
    url = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json"
    body = urllib.parse.urlencode(
        {"To": phone, "From": from_number, "Body": message}
    ).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    token = base64.b64encode(f"{account_sid}:{auth_token}".encode()).decode("ascii")
    request.add_header("Authorization", f"Basic {token}")
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            response.read()
        return True
    except Exception:
        logger.exception("Twilio SMS failed")
        return False


def _send_webhook(phone, message):
    url = getattr(settings, "SMS_WEBHOOK_URL", "")
    if not url:
        return False
    headers = {}
    token = getattr(settings, "SMS_WEBHOOK_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return _http_post(url, {"to": phone, "message": message}, headers)


def send_sms(phone, message):
    provider = getattr(settings, "SMS_PROVIDER", "none")
    if provider == "console":
        logger.info("SMS to %s: %s", phone, message)
        return True
    if provider == "twilio":
        return _send_twilio(phone, message)
    if provider == "webhook":
        return _send_webhook(phone, message)
    logger.warning("SMS provider not configured; would send to %s: %s", phone, message)
    return False


def send_email(subject, message, recipient):
    if not recipient:
        return False
    try:
        send_mail(
            subject=subject,
            message=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient],
            fail_silently=False,
        )
        return True
    except Exception:
        logger.exception("Email failed to %s", recipient)
        return False


def send_whatsapp(phone, message):
    token = getattr(settings, "WHATSAPP_ACCESS_TOKEN", "")
    phone_number_id = getattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "")
    if not token or not phone_number_id:
        logger.warning("WhatsApp Cloud API not configured; would message %s", phone)
        return False
    from .utils import normalize_phone

    url = f"https://graph.facebook.com/v21.0/{phone_number_id}/messages"
    payload = {
        "messaging_product": "whatsapp",
        "to": normalize_phone(phone),
        "type": "text",
        "text": {"body": message},
    }
    return _http_post(
        url,
        payload,
        {"Authorization": f"Bearer {token}"},
    )


def build_order_confirmation_message(order, link):
    return (
        f"Ologunebi Signature Kitchen: Order #{order.pk} is placed. "
        f"Total: NGN{order.total:,.2f}. "
        f"Track your order and upload your receipt here: {link}"
    )


def send_order_confirmation(order, link):
    channels = getattr(
        settings,
        "ORDER_CONFIRMATION_CHANNELS",
        "email,sms,whatsapp",
    )
    message = build_order_confirmation_message(order, link)
    results = {}
    for channel in [part.strip().lower() for part in channels.split(",") if part.strip()]:
        if channel == "email" and order.customer_email:
            results["email"] = send_email(
                f"Order #{order.pk} confirmed - Ologunebi Signature Kitchen",
                (
                    f"Dear {order.customer_name},\n\n"
                    f"Your order #{order.pk} has been placed.\n"
                    f"Total: NGN{order.total:,.2f}\n"
                    f"Delivery address: {order.customer_address}\n\n"
                    f"Track your order, upload your receipt, or request a refund here:\n{link}\n\n"
                    f"If you did not place this order, contact the kitchen immediately.\n"
                ),
                order.customer_email,
            )
        elif channel == "sms":
            results["sms"] = send_sms(order.customer_phone, message)
        elif channel == "whatsapp":
            results["whatsapp"] = send_whatsapp(order.customer_phone, message)
    return results


def send_order_access_code(order, code):
    minutes = getattr(settings, "ORDER_RECOVERY_OTP_EXPIRES_MINUTES", 10)
    message = (
        f"Your Ologunebi order access code is {code}. "
        f"It expires in {minutes} minutes. Do not share this code."
    )
    if send_sms(order.customer_phone, message):
        return "sms"
    if order.customer_email and send_email(
        "Your order access code - Ologunebi Signature Kitchen",
        message,
        order.customer_email,
    ):
        return "email"
    if send_whatsapp(order.customer_phone, message):
        return "whatsapp"
    logger.warning("Could not send order access code for order %s", order.pk)
    return ""