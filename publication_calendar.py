"""Read publication queues without contacting the platforms."""
from datetime import datetime, timedelta

import article
import manual_publication_plan
import network_plan
import threads_plan
import vk_plan


def _time(value, tz):
    try:
        stamp = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=tz)).astimezone(tz)


def _row(platform, did, draft, status, *, due=None, sent=None):
    return {
        "platform": platform,
        "draft_id": did,
        "title": " ".join(article.plain(draft.get("title") or "").split()),
        "status": status,
        "scheduled_at": due.isoformat() if due else None,
        "published_at": sent.isoformat() if sent else None,
    }


def snapshot(bot, now=None):
    """Return active jobs and the last seven days of confirmed publications."""
    now = (now or datetime.now(bot.MSK)).astimezone(bot.MSK)
    since = now - timedelta(days=7)
    drafts = {draft["id"]: draft for draft in bot.load_drafts()}
    active, recent = [], []
    for did, draft in drafts.items():
        if draft.get("deleted"):
            continue
        published = draft.get("published") or {}
        if published:
            if published.get("chat_id") == bot.CHANNEL_ID and published.get("message_ids"):
                stamp = published.get("at")
                sent = _time(stamp, bot.MSK) or bot._published_at(stamp, now)
                if sent and since <= sent <= now:
                    recent.append(_row("telegram", did, draft, "published", sent=sent))
            continue
        due = bot.scheduled_at(draft)
        if due:
            due = due.astimezone(bot.MSK)
            state = "sending" if draft.get("publishing") else "late" if due < now else "queued"
            active.append(_row("telegram", did, draft, state, due=due))

    with vk_plan.database(bot) as db:
        enabled, _, _ = vk_plan.config(db)
        queue = db.execute("SELECT did,due,state FROM queue").fetchall()
    # A confirmed VK receipt can exist even if the process stopped before
    # it marked the queue row sent. Treat the receipt as definitive.
    sent_times = dict(vk_plan.sent_rows(bot))
    for job in queue:
        did, state = job["did"], job["state"]
        if did in sent_times or state in ("sent", "cancelled"):
            continue
        due = _time(job["due"], bot.MSK)
        if not due:
            continue
        if state == "queued" and not enabled:
            state = "paused"
        elif state not in ("queued", "sending", "waiting_telegram", "review", "uncertain"):
            state = "review"
        active.append(_row("vk", did, drafts.get(did, {}), state, due=due))
    for did, stamp in sent_times.items():
        sent = _time(stamp, bot.MSK)
        if sent and since <= sent <= now:
            recent.append(_row("vk", did, drafts.get(did, {}), "published", sent=sent))

    social_rows = ({**job, "platform": "threads"} for job in threads_plan.calendar_rows(bot))
    for job in (*social_rows, *network_plan.calendar_rows(bot), *manual_publication_plan.calendar_rows(bot)):
        did = job["did"]
        draft = drafts.get(did, {})
        due, sent = _time(job["due"], bot.MSK), _time(job["sent_at"], bot.MSK)
        state = job["state"]
        if state in ("sent", "manual_done"):
            if sent and since <= sent <= now:
                recent.append(_row(job["platform"], did, draft,
                                   "published" if state == "sent" else state, sent=sent))
        elif state != "cancelled":
            active.append(_row(job["platform"], did, draft, state, due=due))

    active.sort(key=lambda row: row["scheduled_at"] or "9999")
    recent.sort(key=lambda row: row["published_at"], reverse=True)
    return {"timezone": "Europe/Moscow", "rows": active + recent}
