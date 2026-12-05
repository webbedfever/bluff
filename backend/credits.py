"""
Credit balances. Every change goes through apply_credit(), which updates the
balance and writes the transaction record in the same database transaction.
"""

from datetime import timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from models import CreditTransaction, User, utcnow

STARTING_CREDITS = 300
DAILY_REWARD = 50
DAILY_REWARD_COOLDOWN = timedelta(hours=20)
MIN_BET = 50
MAX_BET = 10_000
MAX_ADMIN_ADJUSTMENT = 1_000_000


class InsufficientCredits(Exception):
    pass


class DuplicateTransaction(Exception):
    def __init__(self, transaction):
        super().__init__("This credit change was already applied.")
        self.transaction = transaction


class RewardNotReady(Exception):
    def __init__(self, available_at):
        super().__init__("Daily reward already claimed.")
        self.available_at = available_at


def apply_credit(db, user_id, amount, kind, description, idempotency_key,
                 actor_user_id=None, reference=None):
    """
    Add (positive) or remove (negative) credits. The caller commits.
    Raises InsufficientCredits if the balance would go below zero and
    DuplicateTransaction if idempotency_key was already used.
    """

    amount = int(amount)

    if amount == 0:
        raise ValueError("amount must not be zero")

    existing = db.scalar(
        select(CreditTransaction).where(CreditTransaction.idempotency_key == idempotency_key)
    )
    if existing is not None:
        raise DuplicateTransaction(existing)

    # One atomic UPDATE: safe when two requests hit the same balance at once.
    result = db.execute(
        update(User)
        .where(User.id == user_id, User.balance + amount >= 0)
        .values(balance=User.balance + amount)
    )

    if result.rowcount != 1:
        raise InsufficientCredits("Not enough credits.")

    balance_after = db.scalar(select(User.balance).where(User.id == user_id))

    transaction = CreditTransaction(
        user_id=user_id,
        amount=amount,
        balance_after=balance_after,
        kind=kind,
        description=description[:200],
        idempotency_key=idempotency_key,
        actor_user_id=actor_user_id,
        reference=reference,
    )
    db.add(transaction)

    try:
        db.flush()
    except IntegrityError as error:
        # Another request used the same key at the same moment.
        db.rollback()
        existing = db.scalar(
            select(CreditTransaction).where(CreditTransaction.idempotency_key == idempotency_key)
        )
        if existing is not None:
            raise DuplicateTransaction(existing) from error
        raise

    return transaction


def grant_starting_credits(db, user):
    return apply_credit(
        db, user.id, STARTING_CREDITS, "initial",
        "Welcome credits", f"initial:{user.id}",
    )


def daily_reward_available_at(user):
    if user.last_daily_reward_at is None:
        return None
    return user.last_daily_reward_at + DAILY_REWARD_COOLDOWN


def claim_daily_reward(db, user):
    """Claim the 50-credit reward. Commits. Raises RewardNotReady inside the cooldown."""

    now = utcnow()
    cutoff = now - DAILY_REWARD_COOLDOWN

    # Atomic check-and-set: only one request can move the timestamp forward.
    result = db.execute(
        update(User)
        .where(
            User.id == user.id,
            or_(User.last_daily_reward_at.is_(None), User.last_daily_reward_at <= cutoff),
        )
        .values(last_daily_reward_at=now)
    )

    if result.rowcount != 1:
        db.rollback()
        db.refresh(user)
        raise RewardNotReady(daily_reward_available_at(user))

    transaction = apply_credit(
        db, user.id, DAILY_REWARD, "daily_reward", "Daily login reward",
        f"daily:{user.id}:{now.isoformat()}",
    )
    db.commit()
    db.refresh(user)
    return transaction