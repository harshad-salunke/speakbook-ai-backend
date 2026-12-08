"""Push notifications (Firebase Cloud Messaging), optional.

Every notification is stored in the `notifications` table first; the app shows them, and the
phone's daily check (BriefingReceiver) raises a local notification for unread ones. When
FCM_SERVER_KEY is set and the app registered a device token (profile_json.push_tokens), the
notification is also pushed. Nothing here sends a message to a customer.
"""

import logging

import httpx
from sqlalchemy import select

from app.core.config import get_settings
from app.models import Business

log = logging.getLogger("speakbook")
settings = get_settings()
FCM_URL = "https://fcm.googleapis.com/fcm/send"


async def send(db, biz_id: str, n) -> bool:
    if not settings.fcm_server_key:
        return False
    biz = (await db.execute(select(Business).where(Business.id == biz_id))).scalar_one_or_none()
    tokens = list(((biz.profile_json or {}) if biz else {}).get("push_tokens") or [])[:5]
    if not tokens:
        return False
    body = {"registration_ids": tokens, "priority": "high",
            "notification": {"title": n.title, "body": n.body},
            "data": {"link": n.link or "", "kind": n.kind, "id": n.id}}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(FCM_URL, json=body, headers={"Authorization": f"key={settings.fcm_server_key}"})
        return r.status_code < 300
    except httpx.HTTPError:
        log.warning("fcm push failed")
        return False
