"""Sending email (account verification, password resets) through Resend.

Set RESEND_API_KEY on Render. Without it, emails aren't sent: they're
written to the log instead, which is handy when testing on your own PC.
MAIL_FROM can change the sender (it must be on a domain verified in
Resend).

To stay out of junk folders, every email goes out as both plain text and
simple HTML (same words, no images), from a real address people can reply
to, and with List-Unsubscribe headers when one is given (news emails).
"""

import html
import logging
import os
import re

import requests


API_URL = "https://api.resend.com/emails"
# A real, monitored address: "no-reply" senders look less trustworthy
DEFAULT_FROM = "Lineup Legends <hello@lineuplegendsgame.com>"
REPLY_TO = "hello@lineuplegendsgame.com"

log = logging.getLogger("lineup_legends.mail")

_LINK = re.compile(r"(https://[^\s<]+)")


def configured():

    return bool(os.getenv("RESEND_API_KEY"))


def text_to_html(text):
    """The plain text email as simple, readable HTML (paragraphs and links)."""

    paragraphs = []

    for block in text.strip().split("\n\n"):
        safe = html.escape(block)
        safe = _LINK.sub(r'<a href="\1" style="color:#2f6b00;font-weight:bold;">\1</a>', safe)
        paragraphs.append("<p style=\"margin:0 0 16px;\">" + safe.replace("\n", "<br>") + "</p>")

    return (
        "<!doctype html><html><body style=\"margin:0;padding:24px;background:#f4f6f3;\">"
        "<div style=\"max-width:520px;margin:0 auto;background:#ffffff;border-radius:12px;"
        "padding:28px;font-family:Arial,Helvetica,sans-serif;font-size:16px;line-height:1.5;color:#14201a;\">"
        + "".join(paragraphs)
        + "</div></body></html>"
    )


def send(to, subject, text, unsubscribe_url=None):
    """Send an email. Returns True if the provider accepted it."""

    key = os.getenv("RESEND_API_KEY")

    if not key:
        log.warning("Email not sent (RESEND_API_KEY not set). To: %s | %s\n%s", to, subject, text)
        return False

    message = {
        "from": os.getenv("MAIL_FROM") or DEFAULT_FROM,
        "to": [to],
        "reply_to": REPLY_TO,
        "subject": subject,
        "text": text,
        "html": text_to_html(text),
    }

    if unsubscribe_url:
        # Lets mail apps show their own "Unsubscribe" button (news emails)
        message["headers"] = {
            "List-Unsubscribe": f"<{unsubscribe_url}>, <mailto:{REPLY_TO}?subject=unsubscribe>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        }

    try:
        response = requests.post(
            API_URL,
            headers={"Authorization": f"Bearer {key}"},
            json=message,
            timeout=10,
        )
    except requests.RequestException:
        log.exception("Email to %s failed", to)
        return False

    if response.status_code >= 300:
        log.error("Email to %s refused: %s %s", to, response.status_code, response.text[:300])
        return False

    return True
