"""WhatsApp URL normalization, validation, and working-hours helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import parse_qs, quote, urlparse

_PHONE_CLEAN_RE = re.compile(r"[\s\-\(\)\+]+")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


@dataclass(frozen=True)
class ParsedWhatsAppLink:
    phone: str
    text: str
    original_url: str
    web_url: str


def _clean_phone(raw_phone: str) -> str:
    cleaned = _PHONE_CLEAN_RE.sub("", raw_phone or "").strip()
    if cleaned.startswith("00"):
        cleaned = cleaned[2:]
    return cleaned


def parse_whatsapp_url(url: str) -> ParsedWhatsAppLink | None:
    """Validate and convert api.whatsapp.com / wa.me / web.whatsapp.com links."""
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if not raw:
        return None

    try:
        parsed = urlparse(raw)
    except Exception:
        return None

    if parsed.scheme.lower() != "https":
        return None

    host = parsed.netloc.lower()
    path = parsed.path.rstrip("/")
    qs = parse_qs(parsed.query, keep_blank_values=True)

    phone = ""
    if host in ("api.whatsapp.com", "web.whatsapp.com"):
        if path != "/send":
            return None
        phone_vals = qs.get("phone")
        if not phone_vals:
            return None
        phone = _clean_phone(phone_vals[0])
    elif host == "wa.me":
        seg = path.lstrip("/")
        if not seg or "/" in seg:
            return None
        phone = _clean_phone(seg)
    else:
        return None

    if not phone.isdigit() or not (10 <= len(phone) <= 15):
        return None

    text_vals = qs.get("text")
    text = text_vals[0] if text_vals else ""

    if text:
        web_url = (
            f"https://web.whatsapp.com/send?phone={phone}"
            f"&text={quote(text, safe='')}&app_absent=0"
        )
    else:
        web_url = f"https://web.whatsapp.com/send?phone={phone}&app_absent=0"

    return ParsedWhatsAppLink(
        phone=phone,
        text=text,
        original_url=raw,
        web_url=web_url,
    )


def parse_hhmm(value: str) -> int | None:
    """Convert HH:MM into minutes since midnight, or None if invalid."""
    if not isinstance(value, str):
        return None
    match = _TIME_RE.match(value.strip())
    if not match:
        return None
    hours = int(match.group(1))
    minutes = int(match.group(2))
    return hours * 60 + minutes


def is_within_working_hours(
    now_dt: datetime, start_str: str, end_str: str
) -> bool:
    """Return True if now_dt falls inside [start_str, end_str], including overnight windows."""
    start_min = parse_hhmm(start_str)
    end_min = parse_hhmm(end_str)
    if start_min is None or end_min is None:
        return True

    current_min = now_dt.hour * 60 + now_dt.minute
    if start_min == end_min:
        return True
    if start_min < end_min:
        return start_min <= current_min < end_min
    return current_min >= start_min or current_min < end_min
