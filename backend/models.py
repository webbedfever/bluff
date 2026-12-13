"""
Database tables for Bluff: accounts, credits, groups, drafts and bets.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import false
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Mapped, mapped_column

from db import Base


def utcnow():
    """Current UTC time, stored without a timezone so SQLite and Postgres agree."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_user_id():
    return uuid.uuid4().hex


MAX_USERNAME_CHANGES = 3


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_user_id)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    username: Mapped[str] = mapped_column(String(20))
    # Lowercase copy so "Carlos" and "carlos" can't both exist.
    username_key: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    username_changes: Mapped[int] = mapped_column(Integer, default=0)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    balance: Mapped[int] = mapped_column(BigInteger, default=0)
    last_daily_reward_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Admin Analytics (activity.py). Recorded from Dec 2026 on; older logins weren't kept.
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    login_count: Mapped[int] = mapped_column(Integer, default=0, server_default=sa_text("0"))

    __table_args__ = (
        CheckConstraint("balance >= 0", name="ck_users_balance_nonnegative"),
        CheckConstraint(
            f"username_changes >= 0 AND username_changes <= {MAX_USERNAME_CHANGES}",
            name="ck_users_username_changes",
        ),
    )


class AuthSession(Base):
    """A signed-in browser. Only a SHA-256 hash of the token is stored."""

    __tablename__ = "auth_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)   # this device's latest heartbeat


class EmailToken(Base):
    """Single-use email verification token. Only its hash is stored."""

    __tablename__ = "email_tokens"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(20), default="verify")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Prevents the same reminder from being created twice.
    dedupe_key: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    # Added for the inbox (nullable, so older rows stay valid):
    category: Mapped[str | None] = mapped_column(String(30), nullable=True)
    link: Mapped[str | None] = mapped_column(String(200), nullable=True)        # where tapping it goes (#hash)
    actor_id: Mapped[str | None] = mapped_column(String(32), nullable=True)      # who it's from
    action_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)   # friend_request · group_invite
    action_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action_status: Mapped[str | None] = mapped_column(String(12), nullable=True) # pending · accepted · declined · expired · canceled
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # What to show instead of the generic icon: "team:LAL", "player:<espn id>" or an https image URL.
    image: Mapped[str | None] = mapped_column(String(300), nullable=True)


class CreditTransaction(Base):
    """
    Append-only record of every balance change.
    idempotency_key makes each reward, wager and payout happen at most once.
    """

    __tablename__ = "credit_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE")
    )
    amount: Mapped[int] = mapped_column(BigInteger)
    balance_after: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(30))
    description: Mapped[str] = mapped_column(String(200), default="")
    idempotency_key: Mapped[str] = mapped_column(String(120), unique=True)
    actor_user_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (
        CheckConstraint("amount <> 0", name="ck_credit_tx_nonzero"),
        Index("ix_credit_tx_user_created", "user_id", "id"),
    )

# =========================================================
# Groups, drafts and bets
# =========================================================

MAX_GROUP_MEMBERS = 5


def new_group_id():
    return uuid.uuid4().hex[:12]


class Group(Base):
    __tablename__ = "groups"

    id: Mapped[str] = mapped_column(String(12), primary_key=True, default=new_group_id)
    name: Mapped[str] = mapped_column(String(40))
    # XXXX-XXXX, uppercase hex. Unique, generated with the secrets module.
    code: Mapped[str] = mapped_column(String(9), unique=True, index=True)
    owner_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Set while a draft is running; the conditional UPDATE on it means only
    # one draft can start at a time.
    active_draft_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class GroupMember(Base):
    __tablename__ = "group_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[str] = mapped_column(
        String(12), ForeignKey("groups.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("group_id", "user_id", name="uq_group_member"),)


class Draft(Base):
    __tablename__ = "drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[str] = mapped_column(
        String(12), ForeignKey("groups.id", ondelete="CASCADE"), index=True
    )
    espn_game_id: Mapped[str] = mapped_column(String(20), index=True)
    home_abbr: Mapped[str] = mapped_column(String(5))
    away_abbr: Mapped[str] = mapped_column(String(5))
    home_name: Mapped[str] = mapped_column(String(60))
    away_name: Mapped[str] = mapped_column(String(60))
    game_start: Mapped[datetime] = mapped_column(DateTime)
    rounds: Mapped[int] = mapped_column(Integer)
    # JSON list of user IDs, generated on the server with secrets.SystemRandom.
    order_json: Mapped[str] = mapped_column(Text)
    # 1-based number of the pick on the clock. Greater than the total when done.
    current_pick: Mapped[int] = mapped_column(Integer, default=1)
    turn_deadline: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="active", index=True)
    ended_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    started_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        CheckConstraint("rounds >= 1 AND rounds <= 5", name="ck_drafts_rounds"),
    )


class DraftPreselect(Base):
    """
    A pick chosen ahead of your turn (private to you). When your turn comes the server
    submits it through the normal pick rules if it's still available at the same line and
    at least the same odds; otherwise it's cleared and you pick as usual.
    """

    __tablename__ = "draft_preselects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    draft_id: Mapped[int] = mapped_column(Integer, ForeignKey("drafts.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(12))
    player_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    market: Mapped[str | None] = mapped_column(String(30), nullable=True)
    side: Mapped[str | None] = mapped_column(String(10), nullable=True)
    team_abbr: Mapped[str | None] = mapped_column(String(5), nullable=True)
    outcome_key: Mapped[str] = mapped_column(String(120))
    label: Mapped[str] = mapped_column(String(160))
    line: Mapped[str | None] = mapped_column(String(12), nullable=True)
    odds: Mapped[int] = mapped_column(Integer)
    wager: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("draft_id", "user_id", name="uq_draft_preselect_user"),)


class DraftPick(Base):
    """
    One turn of a draft. A bet when kind is "prop" or "moneyline";
    kind "skip" records a turn that was passed or ran out of time.
    """

    __tablename__ = "draft_picks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    draft_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("drafts.id", ondelete="CASCADE"), index=True
    )
    group_id: Mapped[str] = mapped_column(String(12), index=True)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    pick_number: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(12))
    espn_game_id: Mapped[str] = mapped_column(String(20), index=True)
    # Exclusive outcome within a group and game: "prop:<player>:<market>:<side>"
    # or "ml:<team>". NULL for skipped turns (NULLs never collide).
    outcome_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    player_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    player_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    espn_athlete_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    team_abbr: Mapped[str | None] = mapped_column(String(5), nullable=True)
    market: Mapped[str | None] = mapped_column(String(30), nullable=True)
    side: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # Lines are kept as text ("24.5") so settlement compares exact decimals.
    line: Mapped[str | None] = mapped_column(String(12), nullable=True)
    odds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wager: Mapped[int] = mapped_column(BigInteger, default=0)
    # pending · won · lost · push · void · skipped
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    skip_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)
    payout: Mapped[int] = mapped_column(BigInteger, default=0)
    actual_value: Mapped[str | None] = mapped_column(String(20), nullable=True)
    game_start: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        # One action per turn: a second pick for the same turn is rejected.
        UniqueConstraint("draft_id", "pick_number", name="uq_draft_pick_turn"),
        # One member per outcome within a group and game.
        UniqueConstraint("group_id", "espn_game_id", "outcome_key", name="uq_group_outcome"),
        CheckConstraint("wager >= 0", name="ck_draft_picks_wager"),
        CheckConstraint("payout >= 0", name="ck_draft_picks_payout"),
    )


class GroupEvent(Base):
    """The group's activity feed."""

    __tablename__ = "group_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[str] = mapped_column(
        String(12), ForeignKey("groups.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    kind: Mapped[str] = mapped_column(String(30))
    text: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class GroupSchedule(Base):
    """The game a group's leader has scheduled for the next draft (one per group)."""

    __tablename__ = "group_schedules"

    group_id: Mapped[str] = mapped_column(
        String(12), ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True
    )
    espn_game_id: Mapped[str] = mapped_column(String(20))
    home_abbr: Mapped[str] = mapped_column(String(5))
    away_abbr: Mapped[str] = mapped_column(String(5))
    home_name: Mapped[str] = mapped_column(String(60))
    away_name: Mapped[str] = mapped_column(String(60))
    game_start: Mapped[datetime] = mapped_column(DateTime)
    scheduled_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# =========================================================
# Solo predictions (Predictions tab: no group, no draft, no turns)
# =========================================================

class SoloBet(Base):
    """
    A bet one person places on their own. Same lines, limits and settlement
    as a draft pick; no draft order and no limit on how many.
    """

    __tablename__ = "solo_bets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(12))              # prop · moneyline
    espn_game_id: Mapped[str] = mapped_column(String(20), index=True)
    home_abbr: Mapped[str] = mapped_column(String(5), default="")
    away_abbr: Mapped[str] = mapped_column(String(5), default="")
    home_name: Mapped[str] = mapped_column(String(60), default="")
    away_name: Mapped[str] = mapped_column(String(60), default="")
    outcome_key: Mapped[str] = mapped_column(String(120))
    player_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    player_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    espn_athlete_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    team_abbr: Mapped[str | None] = mapped_column(String(5), nullable=True)
    market: Mapped[str | None] = mapped_column(String(30), nullable=True)
    side: Mapped[str | None] = mapped_column(String(10), nullable=True)
    line: Mapped[str | None] = mapped_column(String(12), nullable=True)
    odds: Mapped[int] = mapped_column(Integer)
    wager: Mapped[int] = mapped_column(BigInteger)
    # pending · won · lost · push · void
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    payout: Mapped[int] = mapped_column(BigInteger, default=0)
    actual_value: Mapped[str | None] = mapped_column(String(20), nullable=True)
    game_start: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        # The same outcome can't be bet twice on one game (double-clicks,
        # two tabs): a second identical bet is refused by the database.
        UniqueConstraint("user_id", "espn_game_id", "outcome_key", name="uq_solo_outcome"),
    )


# =========================================================
# Game updates ("Receive Updates" bell on a game card)
# =========================================================

class GameSubscription(Base):
    """A person asked for updates on one game."""

    __tablename__ = "game_subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    espn_game_id: Mapped[str] = mapped_column(String(20), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "espn_game_id", name="uq_game_subscription"),
    )


class GameUpdateEvent(Base):
    """
    Something that happened in a game (end of a quarter, overtime, final).
    Recorded once per game and event, whatever the refresh rate, restarts or
    number of server processes: the unique key is the guarantee.
    """

    __tablename__ = "game_update_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    espn_game_id: Mapped[str] = mapped_column(String(20), index=True)
    # end_q1 · end_q2 · end_q3 · ot1_start · ot2_start … · final
    event_key: Mapped[str] = mapped_column(String(20))
    home_abbr: Mapped[str] = mapped_column(String(5), default="")
    away_abbr: Mapped[str] = mapped_column(String(5), default="")
    home_name: Mapped[str] = mapped_column(String(60), default="")
    away_name: Mapped[str] = mapped_column(String(60), default="")
    home_score: Mapped[int] = mapped_column(Integer, default=0)
    away_score: Mapped[int] = mapped_column(Integer, default=0)
    # False when the moment had already passed by the time it was noticed
    # (for example the server was asleep): recorded, but nobody is emailed.
    deliver: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (
        UniqueConstraint("espn_game_id", "event_key", name="uq_game_update_event"),
    )


class GameUpdateDelivery(Base):
    """One message about one event to one person on one channel (email now; push later)."""

    __tablename__ = "game_update_deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("game_update_events.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    channel: Mapped[str] = mapped_column(String(12))
    # pending · sending · sent · failed · skipped
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("event_id", "user_id", "channel", name="uq_game_update_delivery"),
    )


class DraftOptOut(Base):
    """
    A member sitting out the group's next (scheduled) draft. Only that draft:
    they stay in the group, keep their history, and are back in for the next
    one. Tied to the scheduled game, so changing the game resets it.
    """

    __tablename__ = "draft_opt_outs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[str] = mapped_column(
        String(12), ForeignKey("groups.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    espn_game_id: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (
        UniqueConstraint("group_id", "user_id", "espn_game_id", name="uq_draft_opt_out"),
    )


# =========================================================
# NBA reference data (teams, players, stats) and personalization
# =========================================================

class NbaCacheEntry(Base):
    """
    Slow-changing NBA data fetched in the background (rosters, schedules,
    league stats, player histories). Kept in the database so a restart
    doesn't mean fetching everything again.
    """

    __tablename__ = "nba_cache"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    data: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Follow(Base):
    """A person following a team or a player (one table for both)."""

    __tablename__ = "follows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(10))          # team · player
    target_id: Mapped[str] = mapped_column(String(20))     # team abbreviation or ESPN athlete id
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Following never turns alerts on by itself: alerts is a JSON list of the
    # updates this person chose for this team or player (null = none).
    alerts: Mapped[str | None] = mapped_column(Text, nullable=True)
    visits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_visit_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "kind", "target_id", name="uq_follow"),
    )


class PlayerNickname(Base):
    """A nickname one person gave a player. Only that person ever sees it."""

    __tablename__ = "player_nicknames"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    player_id: Mapped[str] = mapped_column(String(20))
    nickname: Mapped[str] = mapped_column(String(40))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "player_id", name="uq_player_nickname"),
    )


class SearchClick(Base):
    """How often a search result was chosen, per day (drives 'popular players')."""

    __tablename__ = "search_clicks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(10))
    target_id: Mapped[str] = mapped_column(String(20))
    day: Mapped[str] = mapped_column(String(10))
    count: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (
        UniqueConstraint("kind", "target_id", "day", name="uq_search_click_day"),
    )


class StandoutPerformance(Base):
    """A big night found in a final box score. One row per player per game."""

    __tablename__ = "standout_performances"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    espn_game_id: Mapped[str] = mapped_column(String(20))
    athlete_id: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(80))
    team: Mapped[str] = mapped_column(String(5))
    opponent: Mapped[str] = mapped_column(String(5))
    game_date: Mapped[str] = mapped_column(String(10))
    headline: Mapped[str] = mapped_column(String(120))
    statline: Mapped[str] = mapped_column(String(160))
    score: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (
        UniqueConstraint("espn_game_id", "athlete_id", name="uq_standout"),
    )


class CustomHeadshot(Base):
    """
    A picture one person chose for a player they follow. Only that person
    ever sees it; it's re-encoded by the server (never stored as uploaded)
    and served only to its owner.
    """

    __tablename__ = "custom_headshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    player_id: Mapped[str] = mapped_column(String(20))
    image: Mapped[bytes] = mapped_column(LargeBinary)
    content_type: Mapped[str] = mapped_column(String(30), default="image/webp")
    sha256: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "player_id", name="uq_custom_headshot"),
    )


class UserSetting(Base):
    """Per-account display settings (measurement units for now)."""

    __tablename__ = "user_settings"

    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    units: Mapped[str] = mapped_column(String(10), default="imperial")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Refuse every incoming friend request and group invitation.
    block_requests: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # JSON {category: {"inbox": bool, "email": bool, "push": bool, "sms": bool}}; missing = defaults.
    notify_prefs: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Random key in each announcement email's unsubscribe link (no sign-in needed to unsubscribe).
    unsubscribe_key: Mapped[str | None] = mapped_column(String(40), nullable=True)


# =========================================================
# Profiles, friends and invitations
# =========================================================

class UserProfile(Base):
    """What a person chose to show others: a display name and a picture. Plus when they were last here."""

    __tablename__ = "user_profiles"

    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    display_name: Mapped[str | None] = mapped_column(String(24), nullable=True)
    avatar: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    avatar_version: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PersonNickname(Base):
    """A name one person gave another (a friend, a group member). Only the person who wrote it sees it."""

    __tablename__ = "person_nicknames"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    target_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"))
    nickname: Mapped[str] = mapped_column(String(24))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("owner_id", "target_id", name="uq_person_nickname"),)


class FriendRequest(Base):
    """
    One friend request. pending_key is "<lower id>:<higher id>" while it's
    pending and NULL afterwards, so the database itself refuses a second
    pending request between the same two people (in either direction).
    """

    __tablename__ = "friend_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sender_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    recipient_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(12), default="pending")   # pending · accepted · declined · canceled
    pending_key: Mapped[str | None] = mapped_column(String(70), unique=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Friendship(Base):
    """Two friends, stored once with the lower id first."""

    __tablename__ = "friendships"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_a: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    user_b: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("user_a", "user_b", name="uq_friendship"),)


class GroupInvite(Base):
    """An invitation to join a group. Joining happens only when the invitee accepts."""

    __tablename__ = "group_invites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[str] = mapped_column(String(32), ForeignKey("groups.id", ondelete="CASCADE"), index=True)
    inviter_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"))
    invitee_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(12), default="pending")   # pending · accepted · declined · expired · canceled
    pending_key: Mapped[str | None] = mapped_column(String(70), unique=True, nullable=True)   # "<group>:<invitee>"
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# =========================================================
# Promo codes
# =========================================================

class PromoCode(Base):
    """
    A code like XMAS-2026, made by a developer. Only this exact code works.
    reward_kind says what it gives ("credits", "premium_days", ...); new kinds
    plug into promos.REWARDS without changing redemption.
    """

    __tablename__ = "promo_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(9), unique=True, index=True)   # stored uppercase, exactly XXXX-0000
    reward_kind: Mapped[str] = mapped_column(String(30))
    reward_value: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(120), default="")
    # once_per_account (standard) · unlimited (developer testing code)
    policy: Mapped[str] = mapped_column(String(20), default="once_per_account")
    max_redemptions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    redemptions: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    rotating: Mapped[bool] = mapped_column(Boolean, default=False)            # the 3-day developer testing code
    created_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class PromoRedemption(Base):
    """One use of a code by one account. (code, user, n) is unique, so a code can't be used twice by accident."""

    __tablename__ = "promo_redemptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code_id: Mapped[int] = mapped_column(Integer, ForeignKey("promo_codes.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    n: Mapped[int] = mapped_column(Integer, default=1)                       # always 1 for once-per-account codes
    redeemed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("code_id", "user_id", "n", name="uq_promo_redemption"),)


class PremiumGrant(Base):
    """Bluff Premium time given to an account (by a promo code for now). Nothing is gated on it yet."""

    __tablename__ = "premium_grants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(60))
    starts_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ends_at: Mapped[datetime] = mapped_column(DateTime)


# =========================================================
# Slips (predictions placed from the Predictions tab)
# =========================================================

class Slip(Base):
    """
    One confirmed slip: a stake and 1–8 legs that all have to hit. The stake is
    taken when it's confirmed and is never refunded on request. After every leg
    is graded from final, verified box scores, the slip waits for its owner to
    Cash Out (won) or Dismiss (lost); after 48 hours that happens by itself.
    """

    __tablename__ = "slips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    stake: Mapped[int] = mapped_column(Integer)
    legs_count: Mapped[int] = mapped_column(Integer)
    # pending · won · lost · void (every leg voided: the stake comes back when claimed)
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    payout: Mapped[int] = mapped_column(Integer, default=0)                   # credited on Cash Out
    calc_json: Mapped[str | None] = mapped_column(Text, nullable=True)        # how the payout was worked out
    client_key: Mapped[str | None] = mapped_column(String(40), nullable=True)  # stops a double-submitted confirm
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    claim_deadline: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    claim_kind: Mapped[str | None] = mapped_column(String(10), nullable=True)  # cashout · dismiss · auto
    notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("user_id", "client_key", name="uq_slip_client_key"),)


class SlipLeg(Base):
    """One prediction on a slip, with the line and odds exactly as confirmed."""

    __tablename__ = "slip_legs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slip_id: Mapped[int] = mapped_column(Integer, ForeignKey("slips.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(12))                             # prop · moneyline
    espn_game_id: Mapped[str] = mapped_column(String(20), index=True)
    home_abbr: Mapped[str] = mapped_column(String(5))
    away_abbr: Mapped[str] = mapped_column(String(5))
    outcome_key: Mapped[str] = mapped_column(String(120))
    player_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    player_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    espn_athlete_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    team_abbr: Mapped[str | None] = mapped_column(String(5), nullable=True)
    market: Mapped[str | None] = mapped_column(String(30), nullable=True)
    side: Mapped[str | None] = mapped_column(String(10), nullable=True)
    line: Mapped[str | None] = mapped_column(String(10), nullable=True)
    odds: Mapped[int] = mapped_column(Integer)
    sportsbook: Mapped[str] = mapped_column(String(30), default="DraftKings")
    game_start: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="pending")        # pending · won · lost · push · void
    actual_value: Mapped[str | None] = mapped_column(String(20), nullable=True)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        # One prediction per outcome per person, across all slips, so the same
        # pick can't be stacked to inflate a reward.
        UniqueConstraint("user_id", "espn_game_id", "outcome_key", name="uq_slip_leg_outcome"),
    )


class GameFinal(Base):
    """When Bluff first saw a game's final box score. Slips settle 90 seconds after that, re-checked."""

    __tablename__ = "game_finals"

    espn_game_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    first_final_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# =========================================================
# Sportsroom: detected NBA events, stories (drafts → published),
# X publishing attempts, and the editorial log.
# =========================================================

class StoryEvent(Base):
    """Something noteworthy the detector found in Bluff's NBA caches. One row per event, ever."""

    __tablename__ = "story_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dedupe_key: Mapped[str] = mapped_column(String(160), unique=True)       # e.g. perf:401910081:3945274
    kind: Mapped[str] = mapped_column(String(30))
    score: Mapped[int] = mapped_column(Integer, default=0)                  # priority, higher = more interesting
    game_id: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    player_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    team_abbr: Mapped[str | None] = mapped_column(String(5), nullable=True)
    facts_json: Mapped[str] = mapped_column(Text)                           # the verified numbers and names
    status: Mapped[str] = mapped_column(String(12), default="new")          # new · drafted · skipped · stale
    reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    story_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Story(Base):
    """A Sportsroom story: draft → approved → published (or rejected / failed / archived)."""

    __tablename__ = "stories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(90), unique=True)
    kind: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)
    data_state: Mapped[str] = mapped_column(String(10), default="final")    # final · live · historical
    headline: Mapped[str] = mapped_column(String(140))
    description: Mapped[str] = mapped_column(Text, default="")
    caption: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[str] = mapped_column(String(200), default="")
    facts_json: Mapped[str] = mapped_column(Text, default="{}")
    refs_json: Mapped[str] = mapped_column(Text, default="{}")              # players, teams, game (Bluff ids)
    event_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    writer: Mapped[str] = mapped_column(String(60), default="template")
    # Legacy image columns (posts are text-only since Dec 2026): kept so older published stories keep their poster.
    poster: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    poster_version: Mapped[str | None] = mapped_column(String(16), nullable=True)
    poster_template: Mapped[str | None] = mapped_column(String(30), nullable=True)
    poster_style: Mapped[str] = mapped_column(String(30), default="")       # background seed / variant
    poster_title: Mapped[str | None] = mapped_column(String(60), nullable=True)   # the poster's banner line (editable)
    poster_bg: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)   # an AI background, reused on re-render
    photo: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)  # licensed photo an admin uploaded
    photo_credit: Mapped[str | None] = mapped_column(String(160), nullable=True)
    photo_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    photo_note: Mapped[str | None] = mapped_column(String(240), nullable=True)
    poster_format: Mapped[str] = mapped_column(String(12), default="landscape", server_default=sa_text("'landscape'"))
    sources_json: Mapped[str] = mapped_column(Text, default="[]", server_default=sa_text("'[]'"))               # news reports this story is built on
    review_json: Mapped[str] = mapped_column(Text, default="[]", server_default=sa_text("'[]'"))                # flags an admin must look at
    follow_up_of: Mapped[int | None] = mapped_column(Integer, nullable=True)     # earlier published story this updates
    x_thread_mode: Mapped[str] = mapped_column(String(12), default="reply", server_default=sa_text("'reply'"))  # reply · standalone
    featured_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)   # the pinned Top Story (one at a time)
    # When a published story leaves the site: 72h after publishing by default, later for upcoming games
    # (until they've been played). Expired stories are kept (status "expired") but never shown publicly.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_by: Mapped[str | None] = mapped_column(String(32), nullable=True)   # None = the Sportsroom
    approved_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    published_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reject_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    x_post_id: Mapped[str | None] = mapped_column(String(30), nullable=True)
    x_url: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class StoryPublish(Base):
    """One attempt to post a story to a platform. A unique attempt key per story keeps retries from doubling up."""

    __tablename__ = "story_publishes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    story_id: Mapped[int] = mapped_column(Integer, index=True)
    platform: Mapped[str] = mapped_column(String(12), default="x")
    attempt_key: Mapped[str] = mapped_column(String(60), unique=True)       # story:<id>:<n>
    status: Mapped[str] = mapped_column(String(12), default="sending")      # sending · sent · failed · unknown
    media_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    post_id: Mapped[str | None] = mapped_column(String(30), nullable=True)
    post_url: Mapped[str | None] = mapped_column(String(200), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class StoryRevision(Base):
    """Every editorial action and edit, kept so Bluff can learn house preferences later."""

    __tablename__ = "story_revisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    story_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    action: Mapped[str] = mapped_column(String(20))       # create · edit · regen_text · approve · reject … (regen_poster: older stories)
    field: Mapped[str | None] = mapped_column(String(20), nullable=True)
    before: Mapped[str | None] = mapped_column(Text, nullable=True)
    after: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SportsroomSetting(Base):
    """Small key → JSON settings: detection thresholds, the rotated X OAuth 2 refresh token."""

    __tablename__ = "sportsroom_settings"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class NewsSource(Base):
    """A reporter or outlet the Sportsroom follows through a legitimate API (X API to start)."""

    __tablename__ = "news_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(12), default="x")
    handle: Mapped[str] = mapped_column(String(40))                             # without @
    name: Mapped[str] = mapped_column(String(80))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    poll_minutes: Mapped[int] = mapped_column(Integer, default=10)
    since_id: Mapped[str | None] = mapped_column(String(30), nullable=True)
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    reads_this_month: Mapped[int] = mapped_column(Integer, default=0)            # posts X billed us for
    reads_month: Mapped[str | None] = mapped_column(String(7), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("platform", "handle", name="uq_news_source"),)


class NewsItem(Base):
    """One post from a news source and what the Sportsroom decided about it."""

    __tablename__ = "news_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("news_sources.id", ondelete="CASCADE"), index=True)
    external_id: Mapped[str] = mapped_column(String(40))                        # the post id on the platform
    url: Mapped[str] = mapped_column(String(240))
    reporter: Mapped[str] = mapped_column(String(80))
    handle: Mapped[str] = mapped_column(String(40))
    text: Mapped[str] = mapped_column(Text)                                     # kept for admin review only
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    category: Mapped[str] = mapped_column(String(20), default="other")          # injury · return · transaction · signing · promo · commentary · speculation · other
    stage: Mapped[str | None] = mapped_column(String(20), nullable=True)        # completed · agreed · finalizing · expected · status
    relevance: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(12), default="new")              # drafted · merged · filtered · skipped · error
    reason: Mapped[str | None] = mapped_column(String(240), nullable=True)
    facts_json: Mapped[str] = mapped_column(Text, default="{}")
    event_key: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    story_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (UniqueConstraint("source_id", "external_id", name="uq_news_item"),)



# =========================================================
# Referrals (referrals.py)
# =========================================================

class ReferralCode(Base):
    """Each account's one permanent referral code."""

    __tablename__ = "referral_codes"

    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    code: Mapped[str] = mapped_column(String(12), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Referral(Base):
    """
    Who invited whom. Written once, at sign-up, and never changed (the referred
    account is unique, so it can only ever have one). status: pending (waiting for
    email verification) · rewarded · not_rewarded (reason says why).
    """

    __tablename__ = "referrals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    referrer_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    referred_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    code: Mapped[str] = mapped_column(String(12))
    # The email with Gmail dots and "+tags" removed: the same inbox can't earn a reward twice.
    email_key: Mapped[str] = mapped_column(String(254), index=True)
    status: Mapped[str] = mapped_column(String(14), default="pending")
    reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    rewarded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (CheckConstraint("referrer_id <> referred_id", name="ck_referral_not_self"),)


class ReferralEmailUse(Base):
    """An inbox that already earned a referral reward. Kept when accounts are deleted, so it can't earn another."""

    __tablename__ = "referral_email_uses"

    email_key: Mapped[str] = mapped_column(String(254), primary_key=True)
    rewarded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ReferralInvite(Base):
    """One "Text a friend" tap. Bluff can't know whether the text was actually sent, only that one was opened."""

    __tablename__ = "referral_invites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    n: Mapped[int] = mapped_column(Integer)                                      # 1..5
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("user_id", "n", name="uq_referral_invite_slot"),
                      CheckConstraint("n >= 1 AND n <= 5", name="ck_referral_invite_slot"))


# =========================================================
# Announcements, push subscriptions and SMS consent (announcements.py)
# =========================================================

class Announcement(Base):
    __tablename__ = "announcements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(String(300), nullable=True)
    audience: Mapped[str] = mapped_column(String(10), default="all")             # all · users
    user_ids_json: Mapped[str] = mapped_column(Text, default="[]")              # for audience "users"
    include_admins: Mapped[bool] = mapped_column(Boolean, default=False)
    channels: Mapped[str] = mapped_column(String(40))                            # "inbox,email,sms,push"
    # The editor's one-time key: a double click or a resent request can't create a second announcement.
    send_key: Mapped[str] = mapped_column(String(40), unique=True)
    created_by: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AnnouncementDelivery(Base):
    """One person on one channel for one announcement. Unique, so nobody gets the same announcement twice on a channel."""

    __tablename__ = "announcement_deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    announcement_id: Mapped[int] = mapped_column(Integer, ForeignKey("announcements.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"))
    channel: Mapped[str] = mapped_column(String(8))                              # inbox · email · sms · push
    status: Mapped[str] = mapped_column(String(10), default="pending")          # pending · sending · sent · failed · skipped
    detail: Mapped[str | None] = mapped_column(String(160), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("announcement_id", "user_id", "channel", name="uq_announcement_delivery"),)


class PushSubscription(Base):
    """One browser or installed app that accepted push notifications. A person can have several."""

    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(String(600), unique=True)
    p256dh: Mapped[str] = mapped_column(String(200))
    auth: Mapped[str] = mapped_column(String(60))
    device: Mapped[str | None] = mapped_column(String(60), nullable=True)       # "iPhone · Home Screen app", for the settings list
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SmsConsent(Base):
    """
    Text message opt-in for one account. A number only becomes "active" after the
    person typed the code Bluff texted to it (so nobody can sign someone else up).
    STOP, from the phone or in Settings, sets opted_out.
    """

    __tablename__ = "sms_consents"

    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    phone: Mapped[str] = mapped_column(String(16), index=True)                    # E.164, e.g. +19015550123
    status: Mapped[str] = mapped_column(String(10), default="pending")          # pending · active · opted_out
    consent_text: Mapped[str] = mapped_column(String(400))                       # exactly what they agreed to
    code_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    code_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    code_attempts: Mapped[int] = mapped_column(Integer, default=0)
    consented_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    opted_out_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)



# =========================================================
# Feature unlocks (entitlements.py)
# =========================================================

class UserEntitlement(Base):
    """A feature unlocked for one account, for good (e.g. "2k_matchups" from its unlock code)."""

    __tablename__ = "user_entitlements"

    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    feature: Mapped[str] = mapped_column(String(32), primary_key=True)
    source: Mapped[str] = mapped_column(String(40), default="unlock_code")
    granted_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# =========================================================
# Account activity for admin Analytics (activity.py)
# =========================================================

class UserActivityDay(Base):
    """Minutes an account had Bluff open and visible, per UTC day (one heartbeat a minute while visible)."""

    __tablename__ = "user_activity_days"

    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)          # "2026-12-12" (UTC)
    minutes: Mapped[int] = mapped_column(Integer, default=0)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class AppMarker(Base):
    """A moment worth remembering about the app itself, e.g. when activity tracking started."""

    __tablename__ = "app_markers"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ResourceUsage(Base):
    """Bluff's own usage counts (resource_usage.py): one row per hour ("h:2026-12-13T04") for 35 days, then
    one per day ("d:2026-12-13"). `data` is JSON; each server process writes its own part, so restarts
    within an hour add up instead of overwriting. Saved only while the database is awake anyway."""

    __tablename__ = "resource_usage"

    period: Mapped[str] = mapped_column(String(16), primary_key=True)
    data: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# =========================================================
# Bluff Premium billing (billing.py). Stripe test mode only for now; nothing is purchasable yet.
# No card numbers or card details are ever stored here: Stripe holds them.
# =========================================================

class BillingCustomer(Base):
    """A Bluff account's Stripe customer (one per account)."""

    __tablename__ = "billing_customers"

    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    stripe_customer_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    livemode: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class BillingSubscription(Base):
    """A Stripe subscription as Stripe last reported it (only webhooks change this row)."""

    __tablename__ = "billing_subscriptions"

    stripe_subscription_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(24))           # Stripe's: active, trialing, past_due, unpaid, canceled, incomplete…
    price_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False)
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    payment_failed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)   # latest failed invoice, cleared when paid
    disputed: Mapped[bool] = mapped_column(Boolean, default=False)                        # open chargeback: Premium paused
    refunded_period_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # a refunded period gives no access
    livemode: Mapped[bool] = mapped_column(Boolean, default=False)
    stripe_event_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)     # the newest event applied (older ones ignored)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class BillingEvent(Base):
    """Every Stripe webhook event handled once (Stripe retries; the id makes it idempotent)."""

    __tablename__ = "billing_events"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    type: Mapped[str] = mapped_column(String(64))
    livemode: Mapped[bool] = mapped_column(Boolean, default=False)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    outcome: Mapped[str] = mapped_column(String(120), default="")
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
