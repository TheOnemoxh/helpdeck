"""Two-way e-mail with requesters.

Replies from the team are e-mailed to the requester with a Reply-To address that carries a
signed token naming the ticket. When the requester answers, the e-mail provider's inbound
webhook posts the message to Helpdeck, which turns it into a comment on that ticket. Each
workspace also gets a signed "new ticket" address that opens tickets from incoming e-mail.

Tokens are base32 (mail systems may change the case of an address) and short enough for the
64-character limit of an address's local part.
"""

import base64
import hashlib
import hmac
import re
import uuid
from dataclasses import dataclass

from app.core.config import get_settings

_SIG_BYTES = 8


def _b32(raw: bytes) -> str:
    return base64.b32encode(raw).decode().rstrip("=").lower()


def _unb32(text: str) -> bytes:
    text = text.upper()
    return base64.b32decode(text + "=" * (-len(text) % 8))


def _sig(raw: bytes) -> str:
    key = get_settings().inbound_email_secret.get_secret_value().encode()
    return _b32(hmac.new(key, b"helpdeck-reply:" + raw, hashlib.sha256).digest()[:_SIG_BYTES])


def _address(kind: str, raw: bytes) -> str:
    return f"reply+{kind}{_b32(raw)}.{_sig(raw)}@{get_settings().inbound_email_domain}"


def ticket_reply_address(tenant_id: uuid.UUID, number: int) -> str | None:
    if not get_settings().inbound_email_enabled:
        return None
    return _address("t", tenant_id.bytes + number.to_bytes(4, "big"))


def tenant_inbound_address(tenant_id: uuid.UUID) -> str | None:
    if not get_settings().inbound_email_enabled:
        return None
    return _address("n", tenant_id.bytes)


@dataclass(frozen=True, slots=True)
class Destination:
    tenant_id: uuid.UUID
    ticket_number: int | None  # None: open a new ticket


_ADDRESS = re.compile(r"reply\+([tn])([a-z2-7]+)\.([a-z2-7]+)@(.+)", re.IGNORECASE)


def parse(address: str) -> Destination | None:
    """The ticket or workspace an inbound address points to, or None if it is not ours."""
    match = _ADDRESS.fullmatch(address.strip().strip("<>").lower())
    if match is None or match.group(4) != get_settings().inbound_email_domain.lower():
        return None
    kind, payload, signature = match.group(1), match.group(2), match.group(3)
    try:
        raw = _unb32(payload)
    except ValueError:
        return None
    if not hmac.compare_digest(_sig(raw), signature):
        return None
    if kind == "t" and len(raw) == 20:
        return Destination(uuid.UUID(bytes=raw[:16]), int.from_bytes(raw[16:], "big"))
    if kind == "n" and len(raw) == 16:
        return Destination(uuid.UUID(bytes=raw), None)
    return None


_QUOTE_START = re.compile(r"^(>|On .+wrote:$|El .+escribió:$|-----Original Message-----)")


def strip_quoted_reply(text: str) -> str:
    """Keeps what the requester wrote, dropping the quoted thread most clients append."""
    kept = []
    for line in text.splitlines():
        if _QUOTE_START.match(line.strip()):
            break
        kept.append(line)
    return "\n".join(kept).strip() or text.strip()
