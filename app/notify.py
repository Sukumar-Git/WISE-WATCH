"""Sends messages to your phone.

WhatsApp: CallMeBot (free for personal use, texts only YOUR own number).
Backup:   a Telegram bot (free, can also send the photo).

If no key is set, nothing is sent: the alert still shows on the dashboard,
marked "not sent: WhatsApp not set up".
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx

log = logging.getLogger("wisewatch.notify")

CALLMEBOT_URL = "https://api.callmebot.com/whatsapp.php"


@dataclass
class SendResult:
    status: str   # "sent", "failed" or "not_configured"
    channel: str
    detail: str


class Notifier:
    def __init__(self, settings, http_client: httpx.Client | None = None):
        self.s = settings
        self.client = http_client or httpx.Client(timeout=15)

    # --- what is set up -----------------------------------------------------
    @property
    def whatsapp_ready(self) -> bool:
        return bool(self.s.secret("CALLMEBOT_PHONE") and self.s.secret("CALLMEBOT_APIKEY"))

    @property
    def telegram_ready(self) -> bool:
        return bool(self.s.secret("TELEGRAM_BOT_TOKEN") and self.s.secret("TELEGRAM_CHAT_ID"))

    def channels(self) -> dict:
        return {"whatsapp": self.whatsapp_ready, "telegram": self.telegram_ready}

    # --- sending --------------------------------------------------------------
    def send(self, text: str, photo: Path | None = None) -> SendResult:
        if self.whatsapp_ready:
            res = self._whatsapp(text)
            if res.status == "sent" or not self.telegram_ready:
                return res
            log.warning("WhatsApp failed (%s), trying Telegram", res.detail)
        if self.telegram_ready:
            return self._telegram(text, photo)
        return SendResult("not_configured", "dashboard",
                          "WhatsApp is not set up yet, so this alert is shown on the dashboard only.")

    def _hide(self, text: str) -> str:
        """The answer of a service can repeat our own number or key. This text is saved and shown on the dashboard."""
        for name in ("CALLMEBOT_APIKEY", "CALLMEBOT_PHONE", "TELEGRAM_BOT_TOKEN"):
            value = self.s.secret(name).replace(" ", "")
            for form in {value, value.lstrip("+"), quote(value, safe="")} - {""}:
                text = text.replace(form, "***")
        return text

    def _whatsapp(self, text: str) -> SendResult:
        phone = self.s.secret("CALLMEBOT_PHONE").replace(" ", "")
        params = {"phone": phone, "text": text, "apikey": self.s.secret("CALLMEBOT_APIKEY")}
        try:
            r = self.client.get(CALLMEBOT_URL, params=params)
            body = r.text[:300]
            # CallMeBot answers 200 even for some errors, so read the words too
            low = body.lower()
            if r.status_code == 200 and "error" not in low and "invalid" not in low:
                return SendResult("sent", "whatsapp", "Sent to WhatsApp")
            return SendResult("failed", "whatsapp", f"CallMeBot said: HTTP {r.status_code} {strip_html(self._hide(r.text))}")
        except httpx.HTTPError as exc:
            return SendResult("failed", "whatsapp", self._hide(f"Could not reach CallMeBot: {exc}"))

    def _telegram(self, text: str, photo: Path | None) -> SendResult:
        token = self.s.secret("TELEGRAM_BOT_TOKEN")
        chat = self.s.secret("TELEGRAM_CHAT_ID")
        base = f"https://api.telegram.org/bot{token}"
        try:
            if photo and Path(photo).exists():
                with open(photo, "rb") as fh:
                    r = self.client.post(f"{base}/sendPhoto", data={"chat_id": chat, "caption": text[:1000]},
                                         files={"photo": fh})
            else:
                r = self.client.post(f"{base}/sendMessage", data={"chat_id": chat, "text": text})
            if r.status_code == 200 and r.json().get("ok"):
                return SendResult("sent", "telegram", "Sent to Telegram")
            return SendResult("failed", "telegram", f"Telegram said: HTTP {r.status_code}")
        except (httpx.HTTPError, ValueError) as exc:
            return SendResult("failed", "telegram", self._hide(f"Could not reach Telegram: {exc}"))


def strip_html(s: str) -> str:
    import re
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip()[:200]
