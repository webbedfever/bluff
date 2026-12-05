"""
Bet settlement from ESPN's final box score.

- Winning bets return wager + profit at the drafted American odds.
- Losing bets return nothing (the wager was taken when the pick was made).
- Pushes (stat exactly on the line), players who didn't play, and
  postponed or canceled games return the wager.

Each bet is settled with a conditional UPDATE (status must still be
"pending") and its payout uses a unique idempotency key, both in one
transaction, so running settlement twice, or after a crash, never pays twice.
"""

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import select, update

import credits
import game_data
from espn_provider import extract_espn_player_stats, normalize_abbreviation
from models import DraftPick, GroupEvent, utcnow

# How long after tipoff before checking for a final score.
SETTLE_AFTER = timedelta(minutes=100)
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

def _apply(db, pick, status, actual):
    """Settle one pick and pay it, exactly once. The caller commits."""

    if status == "won":
        payout = total_return(pick.wager, pick.odds)
    elif status in ("push", "void"):
        payout = int(pick.wager)
    else:
        payout = 0

    result = db.execute(
        update(DraftPick)
        .where(DraftPick.id == pick.id, DraftPick.status == "pending")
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
                f"settle:{pick.id}", reference=str(pick.id),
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

    picks = db.scalars(
        select(DraftPick).where(
            DraftPick.espn_game_id == str(espn_game_id),
            DraftPick.status == "pending",
            DraftPick.kind.in_(("prop", "moneyline")),
        )
    ).all()

    if not picks:
        return 0

    stats = player_stats(summary) if outcome == "final" else {}
    scores = final_scores(summary) if outcome == "final" else {}
    settled = 0
    groups = {}

    for pick in picks:
        if outcome == "canceled":
            status, actual = "void", None
        else:
            status, actual = grade(pick, stats, scores)

        if _apply(db, pick, status, actual):
            settled += 1
            groups.setdefault(pick.group_id, 0)
            groups[pick.group_id] += 1

    for group_id, count in groups.items():
        db.add(GroupEvent(
            group_id=group_id, kind="settled",
            text=f"{count} bet{'s' if count != 1 else ''} settled from the final box score",
        ))

    db.commit()
    return settled


def due_games(db, now=None):
    """Games with pending bets whose tipoff was long enough ago to check."""

    now = now or utcnow()
    rows = db.execute(
        select(DraftPick.espn_game_id)
        .where(
            DraftPick.status == "pending",
            DraftPick.kind.in_(("prop", "moneyline")),
            DraftPick.game_start <= now - SETTLE_AFTER,
        )
        .distinct()
    ).all()
    return [row[0] for row in rows][:MAX_GAMES_PER_RUN]


def settle_due(session_factory, notify=None):
    """One settlement pass. Each game uses its own session and transaction."""

    total = 0
    with session_factory() as db:
        game_ids = due_games(db)

    for game_id in game_ids:
        summary = game_data.game_summary(game_id)
        if not summary:
            continue
        with session_factory() as db:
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
    return total
