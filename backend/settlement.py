"""
Bet settlement from ESPN's final box score.

- Winning bets return wager + profit at the drafted American odds.
- Losing bets return nothing (the wager was taken when the pick was made).
- Pushes (stat exactly on the line), players who didn't play, and
  postponed or canceled games return the wager.

Each bet is settled with a conditional UPDATE (status must still be
"pending") and its payout uses a unique idempotency key, both in one
transaction, so running settlement twice, or after a crash, never pays twice.

Nothing settles the moment a game looks over: Bluff first records when it saw
the final box score (GameFinal) and settles only on a pass at least
FINAL_DELAY (90 seconds) later, with the box score checked again, so late
stat corrections from ESPN are picked up.

Slip legs (slips.py) are graded here too, but pay nothing at this point: the
slip's payout is credited when its owner presses Cash Out (or after 48 hours).
"""

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import select, update

import credits
import game_data
from espn_provider import extract_espn_player_stats, normalize_abbreviation
from models import DraftPick, GameFinal, GroupEvent, Notification, SlipLeg, SoloBet, utcnow

# How long after tipoff before checking for a final score.
SETTLE_AFTER = timedelta(minutes=100)
# How long a final box score has to have been seen before anything settles on it.
FINAL_DELAY = timedelta(seconds=90)
MAX_GAMES_PER_RUN = 6


# =========================================================
# Payout math (integers only)
# =========================================================

def profit_for(wager, odds):
    """Profit on a winning bet, rounded down to a whole credit."""

    wager = int(wager)
    odds = int(odds)

    if wager <= 0:
        raise ValueError("wager must be positive")
    if odds >= 100:
        return wager * odds // 100
    if odds <= -100:
        return wager * 100 // -odds
    raise ValueError(f"invalid American odds: {odds}")


def total_return(wager, odds):
    """What a winning bet pays back: the wager plus the profit."""
    return int(wager) + profit_for(wager, odds)


# =========================================================
# Reading the final box score
# =========================================================

def final_status(summary):
    """Return "final", "canceled" or None (not over yet) from an ESPN summary."""

    try:
        status = summary["header"]["competitions"][0]["status"]["type"]
    except (KeyError, IndexError, TypeError):
        return None

    name = str(status.get("name") or "").upper()
    if "POSTPONED" in name or "CANCELED" in name or "CANCELLED" in name or "FORFEIT" in name:
        return "canceled"
    if status.get("completed") and status.get("state") == "post":
        return "final"
    return None


def final_scores(summary):
    """{team_abbr: score} from the summary header."""

    scores = {}
    try:
        competitors = summary["header"]["competitions"][0]["competitors"]
    except (KeyError, IndexError, TypeError):
        return scores

    for competitor in competitors:
        team = competitor.get("team") or {}
        abbr = normalize_abbreviation(str(team.get("abbreviation") or "").upper())
        try:
            scores[abbr] = int(competitor.get("score"))
        except (TypeError, ValueError):
            continue
    return scores


def player_stats(summary):
    """{espn_athlete_id: {"PTS": "24", ...}} for players who played."""

    stats = {}
    for team in extract_espn_player_stats(summary):
        for player in team.get("players", []):
            values = player.get("stats") or {}
            if values:
                stats[str(player.get("player_id"))] = values
    return stats


def _to_decimal(value):
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None


def grade(pick, summary_stats, scores):
    """Return (status, actual_value) for one pending pick."""

    if pick.kind == "moneyline":
        team = pick.team_abbr
        if team not in scores or len(scores) != 2:
            return "void", None
        other = [score for abbr, score in scores.items() if abbr != team][0]
        mine = scores[team]
        if mine == other:
            return "push", f"{mine}-{other}"
        return ("won" if mine > other else "lost"), f"{mine}-{other}"

    stat_name = game_data.MARKET_STATS.get(pick.market)
    values = summary_stats.get(str(pick.espn_athlete_id))
    if not stat_name or not values or stat_name not in values:
        return "void", None   # didn't play: wager returned

    actual = _to_decimal(values.get(stat_name))
    line = _to_decimal(pick.line)
    if actual is None or line is None:
        return "void", None

    if actual == line:
        return "push", str(actual)

    over_hit = actual > line
    won = over_hit if pick.side == "over" else not over_hit
    return ("won" if won else "lost"), str(actual)


# =========================================================
# Applying results
# =========================================================

# Draft picks and solo predictions settle the same way; only the table and
# the ledger key differ ("settle:<id>" for picks, "settle-solo:<id>" for solo).
BET_TABLES = (
    (DraftPick, "settle"),
    (SoloBet, "settle-solo"),
)


def _apply(db, pick, status, actual, model=DraftPick, key_prefix="settle"):
    """Settle one bet and pay it, exactly once. The caller commits."""

    payout = _payout(pick.wager, pick.odds, status)

    result = db.execute(
        update(model)
        .where(model.id == pick.id, model.status == "pending")
        .values(status=status, payout=payout, actual_value=actual, settled_at=utcnow())
    )
    if result.rowcount != 1:
        return False   # already settled by another run

    if payout > 0:
        kind = "winnings" if status == "won" else "refund"
        what = describe(pick)
        description = (
            f"Won: {what}" if status == "won"
            else f"Refund ({'push' if status == 'push' else 'no action'}): {what}"
        )
        try:
            credits.apply_credit(
                db, pick.user_id, payout, kind, description,
                f"{key_prefix}:{pick.id}",
                reference=str(pick.id) if model is DraftPick else f"solo:{pick.id}",
            )
        except credits.DuplicateTransaction:
            pass
    return True


def describe(pick):
    if pick.kind == "moneyline":
        return f"{pick.team_abbr} moneyline"
    label = game_data.MARKET_LABELS.get(pick.market, pick.market)
    return f"{pick.player_name} {str(pick.side).title()} {pick.line} {label}"


def settle_game(db, espn_game_id, summary):
    """
    Settle every pending bet on one game from its ESPN summary.
    Returns the number of bets settled (0 if the game isn't over).
    """

    outcome = final_status(summary) if summary else None
    if outcome is None:
        return 0

    pending = []
    for model, key_prefix in BET_TABLES:
        rows = db.scalars(
            select(model).where(
                model.espn_game_id == str(espn_game_id),
                model.status == "pending",
                model.kind.in_(("prop", "moneyline")),
            )
        ).all()
        pending.extend((row, model, key_prefix) for row in rows)

    legs = db.scalars(select(SlipLeg).where(SlipLeg.espn_game_id == str(espn_game_id), SlipLeg.status == "pending")).all()

    if not pending and not legs:
        return 0

    stats = player_stats(summary) if outcome == "final" else {}
    scores = final_scores(summary) if outcome == "final" else {}
    settled = 0
    groups = {}
    solo = {}

    for pick, model, key_prefix in pending:
        if outcome == "canceled":
            status, actual = "void", None
        else:
            status, actual = grade(pick, stats, scores)

        if _apply(db, pick, status, actual, model, key_prefix):
            settled += 1
            if model is DraftPick:
                groups[pick.group_id] = groups.get(pick.group_id, 0) + 1
            else:
                tally = solo.setdefault(pick.user_id, {"count": 0, "returned": 0, "game": f"{pick.away_abbr} @ {pick.home_abbr}"})
                tally["count"] += 1
                tally["returned"] += _payout(pick.wager, pick.odds, status)

    # Slip legs: graded now, paid when the slip is cashed out.
    touched = set()
    for leg in legs:
        status, actual = ("void", None) if outcome == "canceled" else grade(leg, stats, scores)
        changed = db.execute(
            update(SlipLeg).where(SlipLeg.id == leg.id, SlipLeg.status == "pending")
            .values(status=status, actual_value=actual, settled_at=utcnow())
        ).rowcount
        if changed == 1:
            settled += 1
            touched.add(leg.slip_id)
    if touched:
        import slips
        slips.resolve_slips(db, touched)

    for group_id, count in groups.items():
        db.add(GroupEvent(
            group_id=group_id, kind="settled",
            text=f"{count} bet{'s' if count != 1 else ''} settled from the final box score",
        ))

    # One notice per person per game for their solo predictions.
    for user_id, tally in solo.items():
        key = f"solo-settled:{espn_game_id}:{user_id}"
        if db.scalar(select(Notification.id).where(Notification.dedupe_key == key)):
            continue
        count = tally["count"]
        db.add(Notification(
            user_id=user_id, kind="predictions_settled",
            title=f"Predictions settled: {tally['game']}",
            body=f"{count} prediction{'s' if count != 1 else ''} settled. {tally['returned']:,} credits returned to your balance.",
            dedupe_key=key,
        ))

    db.commit()
    return settled


def _payout(wager, odds, status):
    if status == "won":
        return total_return(wager, odds)
    if status in ("push", "void"):
        return int(wager)
    return 0


def due_games(db, now=None):
    """Games with pending bets whose tipoff was long enough ago to check."""

    now = now or utcnow()
    game_ids = []
    for model, _prefix in BET_TABLES + ((SlipLeg, "slip"),):
        rows = db.execute(
            select(model.espn_game_id)
            .where(
                model.status == "pending",
                model.kind.in_(("prop", "moneyline")),
                model.game_start <= now - SETTLE_AFTER,
            )
            .distinct()
        ).all()
        for row in rows:
            if row[0] not in game_ids:
                game_ids.append(row[0])
    return game_ids[:MAX_GAMES_PER_RUN]


def final_seen_long_enough(db, game_id, now=None):
    """Record the first time a game's final box score was seen; True once FINAL_DELAY has passed since."""

    now = now or utcnow()
    row = db.get(GameFinal, str(game_id))
    if row is None:
        db.add(GameFinal(espn_game_id=str(game_id), first_final_at=now))
        try:
            db.commit()
        except Exception:  # noqa: BLE001  another pass recorded it first
            db.rollback()
        return False
    return now - row.first_final_at >= FINAL_DELAY


def slip_jobs(session_factory):
    """Auto-claim slips 48 hours after they're ready, and send outcome notifications."""

    import slips
    with session_factory() as db:
        claimed = slips.auto_claim_due(db)
    with session_factory() as db:
        slips.notify_ready(db)
    return claimed


def settle_due(session_factory, notify=None):
    """One settlement pass. Each game uses its own session and transaction."""

    total = 0
    with session_factory() as db:
        game_ids = due_games(db)

    for game_id in game_ids:
        summary = game_data.game_summary(game_id)
        if not summary or final_status(summary) is None:
            continue
        with session_factory() as db:
            if not final_seen_long_enough(db, game_id):
                continue   # checked again on the next pass
            try:
                count = settle_game(db, game_id, summary)
            except Exception as error:  # noqa: BLE001  retried next pass
                db.rollback()
                print(f"Bluff: settlement failed for game {game_id}: {error}")
                continue
            if count and notify:
                group_ids = db.scalars(
                    select(DraftPick.group_id).where(DraftPick.espn_game_id == str(game_id)).distinct()
                ).all()
                for group_id in group_ids:
                    notify(group_id, "settled")
        total += count
    try:
        slip_jobs(session_factory)
    except Exception as error:  # noqa: BLE001  retried next pass
        print(f"Bluff: slip jobs failed: {error}")
    return total
