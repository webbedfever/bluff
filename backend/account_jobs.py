"""
Background account upkeep, safe to run any number of times:
- reminders to unverified accounts at 24 and 48 hours
- a final email and deletion at 72 hours
- removal of expired sessions and used/expired email tokens
"""

import asyncio
from datetime import timedelta

from sqlalchemy import delete, or_, select

import email_service
from db import SessionLocal
from models import AuthSession, EmailToken, Notification, User, utcnow

UNVERIFIED_LIFETIME = timedelta(hours=72)
REMINDER_HOURS = (48, 24)   # newest first: a server that slept past 48h sends one email
JOB_INTERVAL_SECONDS = 600


def _add_reminder(db, user, hours):
    hours_left = int((UNVERIFIED_LIFETIME - timedelta(hours=hours)).total_seconds() // 3600)
    notification = Notification(
        user_id=user.id,
        kind="deletion_warning",
        title=f"Account deletion in {hours_left} hours",
        body="Your email isn't verified yet. Verify it to keep your account, or it will be deleted 72 hours after sign-up.",
        dedupe_key=f"verify-reminder-{hours}:{user.id}",
    )
    exists = db.scalar(select(Notification.id).where(Notification.dedupe_key == notification.dedupe_key))
    if exists:
        return None
    db.add(notification)
    db.flush()
    return hours_left


def run_account_maintenance(now=None):
    """Returns a summary dict (used by tests and logs)."""

    now = now or utcnow()
    summary = {"reminders": 0, "deleted": 0, "emails": 0}
    outbox = []

    with SessionLocal() as db:
        unverified = db.scalars(
            select(User).where(User.email_verified_at.is_(None), User.created_at <= now - timedelta(hours=24))
        ).all()

        for user in unverified:
            age = now - user.created_at

            if age >= UNVERIFIED_LIFETIME:
                outbox.append(email_service.account_deleted_email(user.email, user.username))
                db.execute(delete(User).where(User.id == user.id, User.email_verified_at.is_(None)))
                summary["deleted"] += 1
                continue

            for hours in REMINDER_HOURS:
                if age < timedelta(hours=hours):
                    continue
                hours_left = _add_reminder(db, user, hours)
                if hours_left is not None:
                    summary["reminders"] += 1
                    outbox.append(email_service.deletion_reminder_email(user.email, user.username, hours_left))
                    # Mark the earlier reminder done without a second email.
                    for earlier in REMINDER_HOURS:
                        if earlier < hours:
                            _add_reminder(db, user, earlier)
                break

        db.execute(delete(AuthSession).where(AuthSession.expires_at <= now))
        db.execute(delete(EmailToken).where(or_(EmailToken.expires_at <= now, EmailToken.used_at.is_not(None))))
        db.commit()

    for message in outbox:
        if email_service.send_email(message):
            summary["emails"] += 1

    return summary


async def account_jobs_loop():
    import db_quiet
    gate = db_quiet.gate("account_jobs", JOB_INTERVAL_SECONDS - 5)
    while True:
        if not gate.due():                 # with no one around, hourly is plenty (reminders, deletions)
            await asyncio.sleep(60)
            continue
        gate.ran()
        try:
            summary = await asyncio.to_thread(run_account_maintenance)
            if summary["reminders"] or summary["deleted"]:
                print(f"Bluff account upkeep: {summary}")
        except Exception as error:  # noqa: BLE001
            print(f"Bluff account upkeep failed: {error}")
        await asyncio.sleep(60)