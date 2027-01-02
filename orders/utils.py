import re


def normalize_phone(phone):
    """Normalize a phone number to E.164-style format with a leading +."""
    raw = (phone or "").strip()
    digits = "".join(char for char in raw if char.isdigit() or char == "+")
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    if digits.startswith("+"):
        return "+" + digits[1:]
    if digits.startswith("234") and len(digits) >= 12:
        return "+" + digits
    if digits.startswith("0"):
        digits = "234" + digits[1:]
    elif len(digits) == 10:
        digits = "234" + digits
    return "+" + digits if digits.isdigit() else digits


def is_valid_phone(phone):
    normalized = normalize_phone(phone)
    digits = normalized[1:] if normalized.startswith("+") else normalized
    return normalized.startswith("+") and digits.isdigit() and 10 <= len(digits) <= 15


def phone_matches(order_phone, entered_phone):
    return normalize_phone(order_phone) == normalize_phone(entered_phone)


def contains_phone(text, phone):
    """Return True when text contains the normalized phone number."""
    if not text:
        return False
    normalized_phone = normalize_phone(phone)
    if not normalized_phone:
        return False
    return normalized_phone in re.sub(r"[^\d+]", "", text)