from __future__ import annotations

import os
from typing import Any

from .db import MarketDB
from .models import EvaluatedOffer


def send_extreme_notifications(
    evaluated: dict[str, list[EvaluatedOffer]],
    db: MarketDB,
    http_client: Any,
) -> dict[str, Any]:
    """
    Send push alerts for NEW or >=5% cheaper Extreme deals via ntfy.sh JSON API
    and/or optional Telegram Bot API. Never logs or returns secret topics/tokens.
    """
    ntfy_topic = (os.environ.get("NTFY_TOPIC") or "").strip()
    tg_token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    tg_chat = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    app_url = (os.environ.get("PUBLIC_APP_URL") or "").strip()

    has_tg = bool(tg_token and tg_chat)
    if not ntfy_topic and not has_tg:
        return {"sent": 0, "skipped": "no_config", "errors": 0}

    extreme = evaluated.get("extreme", [])
    prev_map = db.load_notified_deals()
    new_deals: list[tuple[str, EvaluatedOffer]] = []
    for ev in extreme:
        key = f"{ev.offer.market}|{ev.offer.normalized_key}"
        prev_price = prev_map.get(key)
        if prev_price is None or ev.offer.effective_unit_price <= prev_price * 0.95:
            new_deals.append((key, ev))

    if not new_deals:
        return {"sent": 0, "skipped": "no_new_deals", "errors": 0}

    lines: list[str] = []
    for _, ev in new_deals[:6]:
        o = ev.offer
        diff_str = f" ({ev.diff_pct:+.0f}%)" if ev.diff_pct is not None else ""
        cond_str = f" [{o.condition_text}]" if o.condition_text else ""
        lines.append(f"• {o.market}: {o.product_name} — {o.effective_unit_price:.2f} TL{diff_str}{cond_str}")
    if len(new_deals) > 6:
        lines.append(f"+{len(new_deals) - 6} yeni Extreme fırsat daha")
    body = "\n".join(lines)
    title = f"Yeni Extreme Fırsat ({len(new_deals)})"

    errors = 0
    delivered_any = False

    if ntfy_topic:
        payload: dict[str, Any] = {
            "topic": ntfy_topic,
            "title": title,
            "message": body,
            "priority": 4,
            "tags": ["shopping_cart", "fire"],
        }
        if app_url:
            payload["click"] = app_url
        try:
            resp = http_client._client.post("https://ntfy.sh/", json=payload, timeout=10.0)
            if resp.status_code < 400:
                delivered_any = True
            else:
                errors += 1
        except Exception:
            errors += 1

    if has_tg:
        tg_msg = f"*{title}*\n{body}" + (f"\n\n{app_url}" if app_url else "")
        try:
            resp = http_client._client.post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                json={"chat_id": tg_chat, "text": tg_msg},
                timeout=10.0,
            )
            if resp.status_code < 400:
                delivered_any = True
            else:
                errors += 1
        except Exception:
            errors += 1

    if delivered_any:
        db.save_notified_deals([(k, ev.offer.effective_unit_price) for k, ev in new_deals])

    return {"sent": len(new_deals) if delivered_any else 0, "errors": errors}
