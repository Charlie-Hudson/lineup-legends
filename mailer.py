"""Sending email (account verification, password resets) through Resend.

Set RESEND_API_KEY on Render. Without it, emails aren't sent: they're
written to the log instead, which is handy when testing on your own PC.
MAIL_FROM can change the sender (it must be on a domain verified in
Resend).
"""

import logging
import os

import requests


API_URL = "https://api.resend.com/emails"
DEFAULT_FROM = "Lineup Legends <no-reply@lineuplegendsgame.com>"
REPLY_TO = "hello@lineuplegendsgame.com"

log = logging.getLogger("lineup_legends.mail")


def configured():

    return bool(os.getenv("RESEND_API_KEY"))


def send(to, subject, text):
    """Send a plain text email. Returns True if the provider accepted it."""

    key = os.getenv("RESEND_API_KEY")

    if not key:
        log.warning("Email not sent (RESEND_API_KEY not set). To: %s | %s\n%s", to, subject, text)
        return False

    try:
        response = requests.post(
            API_URL,
            headers={"Authorization": f"Bearer {key}"},
            json={
                "from": os.getenv("MAIL_FROM") or DEFAULT_FROM,
                "to": [to],
                "reply_to": REPLY_TO,
                "subject": subject,
                "text": text,
            },
            timeout=10,
        )
    except requests.RequestException:
        log.exception("Email to %s failed", to)
        return False

    if response.status_code >= 300:
        log.error("Email to %s refused: %s %s", to, response.status_code, response.text[:300])
        return False

    return True
