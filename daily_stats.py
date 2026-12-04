"""Daily challenge streaks, stats and leaderboards for logged in players.

When a logged in player finishes a daily challenge, their result is saved
to their account (online_store.daily_results), so their streak and stats
follow them to any device. A challenge finished while logged out is saved
too as soon as they log in or sign up on that browser.

Logged out players still get stats, kept in their browser as before.

Leaderboards only show usernames, and only count a player's first finish
on the challenge's own day (UK time).
"""

from datetime import date
from datetime import timedelta

from flask import Blueprint
from flask import current_app
from flask import g
from flask import render_template
from flask import request
from flask import session

import online_store


bp = Blueprint("daily_stats", __name__)

LEADERBOARD_SHOWN = 50

# Set by init_daily_stats, from app.py
_today = None
_daily_number = None


def init_daily_stats(app, today_for_daily, daily_number):

    global _today, _daily_number

    _today = today_for_daily
    _daily_number = daily_number

    app.register_blueprint(bp)

    @app.before_request
    def save_finished_dailies():
        # Runs after accounts.load_user, which is registered first
        if g.get("user") and request.method == "GET":
            sync_session_results()


# ---------- saving ----------

def result_from_progress(entry):
    """The numbers to save for one finished daily from the session."""

    guesses = entry.get("guesses") or []

    return {
        "day": entry["date"],
        "number": entry["number"],
        "found": entry.get("found", 0),
        "guesses": len(guesses),
        "misses": sum(1 for guess in guesses if guess == "w"),
        "gave_up": bool(entry.get("gave_up")),
        "on_the_day": entry.get("finished_on") == entry["date"],
    }


def sync_session_results():
    """Save any finished daily challenge in this browser's session to the
    logged in player's account. Each one is only tried once."""

    user = g.get("user")
    progress = session.get("daily_progress")

    if not user or not isinstance(progress, dict):
        return

    saved = session.get("daily_saved") or {}

    # A different player logged in on this browser: start the list afresh
    if saved.get("user") != user["id"]:
        saved = {"user": user["id"], "days": []}

    changed = False

    for day, entry in progress.items():

        if not isinstance(entry, dict) or not entry.get("finished"):
            continue
        if day in saved["days"]:
            continue
        # Finished while someone else was logged in on this browser
        if entry.get("player") not in (None, user["id"]):
            continue
        if "found" not in entry:
            continue

        try:
            online_store.save_daily_result(user["id"], **result_from_progress(entry))
        except Exception:
            current_app.logger.exception("Couldn't save a daily result")
            return

        saved["days"] = (saved["days"] + [day])[-10:]
        changed = True

    # Also keep the whole finished game on the account (which starters were
    # found), so other devices can show it. Results saved before this was
    # added are uploaded the next time this browser visits.
    for day, entry in progress.items():

        if not isinstance(entry, dict) or not entry.get("finished"):
            continue
        if day in saved.get("states", []) or entry.get("restored"):
            continue
        if entry.get("player") not in (None, user["id"]):
            continue

        try:
            online_store.save_daily_state(user["id"], day, entry)
        except Exception:
            current_app.logger.exception("Couldn't save a finished daily")
            return

        saved["states"] = (saved.get("states", []) + [day])[-10:]
        changed = True

    if changed or session.get("daily_saved") != saved:
        session["daily_saved"] = saved


# ---------- stats ----------

def _streaks(days_on_the_day, today):
    """(current streak, best streak) from the days a player finished the
    challenge on the day. The current streak still counts if today isn't
    played yet, so it doesn't vanish at midnight."""

    days = sorted({date.fromisoformat(day) for day in days_on_the_day})

    best = 0
    run = 0
    previous = None

    for day in days:
        run = run + 1 if previous and day - previous == timedelta(days=1) else 1
        best = max(best, run)
        previous = day

    current = 0
    played = set(days)
    check = today if today in played else today - timedelta(days=1)

    while check in played:
        current += 1
        check -= timedelta(days=1)

    return current, best


def player_stats(user_id):
    """Stats for the history page, end screen and home page."""

    results = online_store.daily_results_for(user_id)

    played = len(results)
    wins = sum(1 for row in results if row["found"] == 22)
    total_found = sum(row["found"] for row in results)

    current, best = _streaks(
        [row["day"] for row in results if row["on_the_day"]],
        _today()
    )

    return {
        "played": played,
        "wins": wins,
        "win_rate": round(100 * wins / played) if played else 0,
        "average": round(total_found / played, 1) if played else None,
        "streak": current,
        "best_streak": best,
        "results": {
            row["day"]: {
                "found": row["found"],
                "guesses": row["guesses"],
                "gaveUp": bool(row["gave_up"]),
            }
            for row in results
        },
    }


def safe_player_stats():
    """Stats for the logged in player, or None (logged out or no database)."""

    user = g.get("user")

    if not user:
        return None

    try:
        return player_stats(user["id"])
    except Exception:
        current_app.logger.exception("Couldn't load daily stats")
        return None


# ---------- leaderboard ----------

def ranked(rows):
    """Add a rank to each row; equal scores share a rank."""

    rank = 0
    last = None

    for position, row in enumerate(rows, start=1):
        key = (row["found"], row["guesses"])
        if key != last:
            rank = position
            last = key
        row["rank"] = rank

    return rows


def my_rank(day, user_id, friends_only=False):
    """(rank, how many on the board) for a player, or (None, count)."""

    only = None

    if friends_only:
        only = online_store.friend_ids(user_id) + [user_id]

    rows = ranked(online_store.daily_leaderboard(day, only))

    for row in rows:
        if row["user_id"] == user_id:
            return row["rank"], len(rows)

    return None, len(rows)


@bp.route("/leaderboard")
def leaderboard():

    today = _today()

    which = request.args.get("day", "today")
    day = today - timedelta(days=1) if which == "yesterday" else today
    which = "yesterday" if day != today else "today"

    scope = "friends" if request.args.get("scope") == "friends" else "everyone"

    user = g.get("user")
    rows = []
    me = None
    error = False

    if scope == "everyone" or user:
        try:
            only = None
            if scope == "friends":
                only = online_store.friend_ids(user["id"]) + [user["id"]]
            rows = ranked(online_store.daily_leaderboard(day.isoformat(), only))
        except Exception:
            current_app.logger.exception("Couldn't load the leaderboard")
            error = True

    if user:
        me = next((row for row in rows if row["user_id"] == user["id"]), None)

    return render_template(
        "leaderboard.html",
        rows=rows[:LEADERBOARD_SHOWN],
        total=len(rows),
        me=me,
        me_shown=bool(me and me in rows[:LEADERBOARD_SHOWN]),
        scope=scope,
        which=which,
        day=day,
        number=_daily_number(day),
        error=error,
    )
