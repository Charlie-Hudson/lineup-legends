"""Storage for player accounts and online head to head games.

Kept separate from database.py (the match database) on purpose: match data
is read-only and ships with the app, while accounts and online games must
survive deploys, so they live in a hosted Postgres database.

Set DATABASE_URL on Render to the database's connection link. Without it
(for example on your own PC) a local SQLite file, online.db, is used
instead, which is fine for testing but is wiped on every Render deploy.
"""

import json
import os
import secrets
import time

from sqlalchemy import Column
from sqlalchemy import Float
from sqlalchemy import ForeignKey
from sqlalchemy import Integer
from sqlalchemy import MetaData
from sqlalchemy import String
from sqlalchemy import Table
from sqlalchemy import Text
from sqlalchemy import UniqueConstraint
from sqlalchemy import create_engine
from sqlalchemy import delete
from sqlalchemy import func
from sqlalchemy import insert
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import update


metadata = MetaData()

users = Table(
    "users",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("username", String(20), nullable=False),
    # Lowercase copy so "Charlie" and "charlie" can't both sign up
    Column("username_key", String(20), nullable=False, unique=True),
    Column("password_hash", String(255), nullable=False),
    Column("created_at", Float, nullable=False),
)

games = Table(
    "online_games",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("code", String(8), nullable=False, unique=True),
    Column("host_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("guest_id", Integer, ForeignKey("users.id", ondelete="CASCADE")),
    # waiting -> playing -> finished
    Column("status", String(10), nullable=False),
    # The whole head to head state (same shape as pass-and-play), as JSON
    Column("state", Text, nullable=False),
    # Bumped on every change, so two players can't overwrite each other
    # and browsers can tell when something happened
    Column("version", Integer, nullable=False, default=1),
    Column("updated_at", Float, nullable=False),
)

_engine = None


def _database_url():

    url = os.getenv("DATABASE_URL", "").strip()

    if not url:
        here = os.path.dirname(os.path.abspath(__file__))
        return "sqlite:///" + os.path.join(here, "online.db")

    # Hosts hand out postgres:// links; SQLAlchemy wants the driver named
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]

    return url


def engine():

    global _engine

    if _engine is None:
        url = _database_url()
        options = {"future": True}
        if url.startswith("postgresql"):
            # Free databases sleep when idle; check connections before use
            options.update(pool_pre_ping=True, pool_size=3, max_overflow=2, pool_recycle=300)
        _engine = create_engine(url, **options)
        metadata.create_all(_engine)

    return _engine


def using_local_file():

    return _database_url().startswith("sqlite")


# ---------- accounts ----------

def get_user(user_id):

    with engine().connect() as conn:
        row = conn.execute(select(users).where(users.c.id == user_id)).mappings().first()

    return dict(row) if row else None


def get_user_by_name(username):

    with engine().connect() as conn:
        row = conn.execute(
            select(users).where(users.c.username_key == username.lower())
        ).mappings().first()

    return dict(row) if row else None


def create_user(username, password_hash):
    """Returns the new user's id, or None if the name is taken."""

    if get_user_by_name(username):
        return None

    try:
        with engine().begin() as conn:
            result = conn.execute(insert(users).values(
                username=username,
                username_key=username.lower(),
                password_hash=password_hash,
                created_at=time.time(),
            ))
            return result.inserted_primary_key[0]
    except Exception:
        # Someone took the name a moment ago
        if get_user_by_name(username):
            return None
        raise


def delete_user(user_id):
    """Delete an account and every online game it played in."""

    with engine().begin() as conn:
        conn.execute(delete(games).where(
            or_(games.c.host_id == user_id, games.c.guest_id == user_id)
        ))
        conn.execute(delete(challenges).where(
            or_(challenges.c.from_id == user_id, challenges.c.to_id == user_id)
        ))
        conn.execute(delete(friendships).where(
            or_(friendships.c.user_low == user_id, friendships.c.user_high == user_id)
        ))
        conn.execute(delete(user_emails).where(user_emails.c.user_id == user_id))
        conn.execute(delete(daily_results).where(daily_results.c.user_id == user_id))
        conn.execute(delete(daily_progress).where(daily_progress.c.user_id == user_id))
        conn.execute(delete(user_tips).where(user_tips.c.user_id == user_id))
        conn.execute(delete(users).where(users.c.id == user_id))


def count_finished_games(user_id):

    with engine().connect() as conn:
        return conn.execute(
            select(func.count()).select_from(games).where(
                games.c.status == "finished",
                or_(games.c.host_id == user_id, games.c.guest_id == user_id),
            )
        ).scalar_one()


# ---------- online games ----------

# No 0/O or 1/I/L, so codes are easy to read out loud
CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 5


def _new_code():

    return "".join(secrets.choice(CODE_LETTERS) for _ in range(CODE_LENGTH))


def _row_to_game(row):

    if not row:
        return None

    game = dict(row)
    game["state"] = json.loads(game["state"])

    return game


def create_game(host_id, state):
    """Store a new game waiting for an opponent. Returns its code."""

    for _ in range(20):
        code = _new_code()
        try:
            with engine().begin() as conn:
                conn.execute(insert(games).values(
                    code=code,
                    host_id=host_id,
                    guest_id=None,
                    status="waiting",
                    state=json.dumps(state),
                    version=1,
                    updated_at=time.time(),
                ))
            return code
        except Exception:
            if not get_game(code):
                raise
            # Code already used; try another

    raise RuntimeError("Couldn't make a game code")


def get_game(code):

    with engine().connect() as conn:
        row = conn.execute(
            select(games).where(games.c.code == code.upper())
        ).mappings().first()

    return _row_to_game(row)


def save_game(game, **changes):
    """Save a changed game, but only if nobody else saved it first.

    Returns True if saved. False means the other player changed the game
    in the meantime: load it again and retry.
    """

    values = {
        "state": json.dumps(game["state"]),
        "version": game["version"] + 1,
        "updated_at": time.time(),
    }
    values.update(changes)

    with engine().begin() as conn:
        result = conn.execute(
            update(games)
            .where(games.c.id == game["id"], games.c.version == game["version"])
            .values(**values)
        )

    if result.rowcount != 1:
        return False

    game.update(values)
    game["state"] = json.loads(values["state"])

    return True


def recent_games(user_id, limit=5):
    """The player's latest games that are waiting or in play."""

    with engine().connect() as conn:
        rows = conn.execute(
            select(games)
            .where(
                games.c.status != "finished",
                or_(games.c.host_id == user_id, games.c.guest_id == user_id),
            )
            .order_by(games.c.updated_at.desc())
            .limit(limit)
        ).mappings().all()

    return [_row_to_game(row) for row in rows]


def delete_stale_games(max_age_seconds=7 * 24 * 3600):
    """Tidy up games nobody has touched for a week."""

    cutoff = time.time() - max_age_seconds

    with engine().begin() as conn:
        conn.execute(delete(games).where(games.c.updated_at < cutoff))
        conn.execute(delete(challenges).where(challenges.c.created_at < cutoff))


def delete_game(code):

    with engine().begin() as conn:
        conn.execute(delete(games).where(games.c.code == code.upper()))


# ---------- friends and challenges ----------
#
# One friendships row per pair of players, stored with the smaller user id
# first. status: "pending" (requested_by is waiting for the other to
# accept), "accepted", or "blocked" (blocked_by blocked the other).

friendships = Table(
    "friendships",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("user_low", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("user_high", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("status", String(10), nullable=False),
    Column("requested_by", Integer, nullable=False),
    Column("blocked_by", Integer),
    Column("updated_at", Float, nullable=False),
    UniqueConstraint("user_low", "user_high", name="one_row_per_pair"),
)

# A game started from the friends page for one particular friend
challenges = Table(
    "challenges",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("game_code", String(8), nullable=False, unique=True),
    Column("from_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("to_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("created_at", Float, nullable=False),
)


def _pair(a, b):

    return (a, b) if a < b else (b, a)


def get_friendship(a, b):

    low, high = _pair(a, b)

    with engine().connect() as conn:
        row = conn.execute(select(friendships).where(
            friendships.c.user_low == low, friendships.c.user_high == high
        )).mappings().first()

    return dict(row) if row else None


def set_friendship(a, b, status, requested_by, blocked_by=None):
    """Create or replace the friendship row between two players."""

    low, high = _pair(a, b)
    values = {
        "status": status,
        "requested_by": requested_by,
        "blocked_by": blocked_by,
        "updated_at": time.time(),
    }

    with engine().begin() as conn:
        result = conn.execute(update(friendships).where(
            friendships.c.user_low == low, friendships.c.user_high == high
        ).values(**values))
        if result.rowcount == 0:
            conn.execute(insert(friendships).values(user_low=low, user_high=high, **values))


def delete_friendship(a, b):

    low, high = _pair(a, b)

    with engine().begin() as conn:
        conn.execute(delete(friendships).where(
            friendships.c.user_low == low, friendships.c.user_high == high
        ))


def friend_rows(user_id):
    """Everything on a player's friends page, with the other player's name."""

    rows = []

    with engine().connect() as conn:
        found = conn.execute(select(friendships).where(
            or_(friendships.c.user_low == user_id, friendships.c.user_high == user_id)
        ).order_by(friendships.c.updated_at.desc())).mappings().all()

        for row in found:
            row = dict(row)
            other_id = row["user_high"] if row["user_low"] == user_id else row["user_low"]
            other = conn.execute(
                select(users.c.username).where(users.c.id == other_id)
            ).scalar()
            if other is None:
                continue
            row["other_id"] = other_id
            row["other_name"] = other
            rows.append(row)

    return rows


def create_challenge(code, from_id, to_id):

    with engine().begin() as conn:
        conn.execute(insert(challenges).values(
            game_code=code, from_id=from_id, to_id=to_id, created_at=time.time()
        ))


def get_challenge(code):

    with engine().connect() as conn:
        row = conn.execute(
            select(challenges).where(challenges.c.game_code == code.upper())
        ).mappings().first()

    return dict(row) if row else None


def delete_challenge(code):

    with engine().begin() as conn:
        conn.execute(delete(challenges).where(challenges.c.game_code == code.upper()))


def open_challenges(user_id):
    """Challenges sent to or by this player whose game is still waiting."""

    with engine().connect() as conn:
        rows = conn.execute(
            select(challenges, games.c.state)
            .join(games, games.c.code == challenges.c.game_code)
            .where(
                games.c.status == "waiting",
                or_(challenges.c.to_id == user_id, challenges.c.from_id == user_id),
            )
            .order_by(challenges.c.created_at.desc())
        ).mappings().all()

    result = []

    for row in rows:
        row = dict(row)
        state = json.loads(row.pop("state"))
        row["mode"] = state["mode"]
        row["kind"] = state.get("kind", "h2h")
        row["from_name"] = state["players"][0]["name"]
        result.append(row)

    return result


def count_incoming(user_id):
    """Challenges and friend requests waiting for this player to answer."""

    with engine().connect() as conn:
        challenge_count = conn.execute(
            select(func.count()).select_from(
                challenges.join(games, games.c.code == challenges.c.game_code)
            ).where(challenges.c.to_id == user_id, games.c.status == "waiting")
        ).scalar_one()
        request_count = conn.execute(
            select(func.count()).select_from(friendships).where(
                friendships.c.status == "pending",
                friendships.c.requested_by != user_id,
                or_(friendships.c.user_low == user_id, friendships.c.user_high == user_id),
            )
        ).scalar_one()

    return challenge_count, request_count


# ---------- email addresses ----------
#
# Kept in their own table so the users table never needs changing.
# marketing_opt_in is only ever set by the player ticking the box, and
# marketing_changed_at records when, as proof of consent.

user_emails = Table(
    "user_emails",
    metadata,
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("email", String(254), nullable=False),
    Column("email_key", String(254), nullable=False, unique=True),
    Column("verified_at", Float),
    Column("marketing_opt_in", Integer, nullable=False, default=0),
    Column("marketing_changed_at", Float),
    Column("updated_at", Float, nullable=False),
)


def get_email(user_id):

    with engine().connect() as conn:
        row = conn.execute(
            select(user_emails).where(user_emails.c.user_id == user_id)
        ).mappings().first()

    return dict(row) if row else None


def get_user_by_email(email):

    with engine().connect() as conn:
        row = conn.execute(
            select(users).join(user_emails, user_emails.c.user_id == users.c.id)
            .where(user_emails.c.email_key == email.strip().lower())
        ).mappings().first()

    return dict(row) if row else None


def set_email(user_id, email, marketing=None):
    """Add or change a player's email. Returns False if another account has it.

    A new address always needs verifying again. marketing=None keeps the
    current choice.
    """

    key = email.strip().lower()
    owner = get_user_by_email(key)

    if owner and owner["id"] != user_id:
        return False

    now = time.time()
    current = get_email(user_id)

    values = {"email": email.strip(), "email_key": key, "updated_at": now}

    if not current or current["email_key"] != key:
        values["verified_at"] = None

    if marketing is not None and (not current or bool(current["marketing_opt_in"]) != marketing):
        values["marketing_opt_in"] = int(marketing)
        values["marketing_changed_at"] = now

    try:
        with engine().begin() as conn:
            if current:
                conn.execute(update(user_emails).where(user_emails.c.user_id == user_id).values(**values))
            else:
                values.setdefault("marketing_opt_in", 0)
                conn.execute(insert(user_emails).values(user_id=user_id, **values))
    except Exception:
        # Another account took the address a moment ago
        owner = get_user_by_email(key)
        if owner and owner["id"] != user_id:
            return False
        raise

    return True


def mark_email_verified(user_id, email):
    """Verify only if the address is still the one the link was sent to."""

    with engine().begin() as conn:
        result = conn.execute(
            update(user_emails)
            .where(user_emails.c.user_id == user_id, user_emails.c.email_key == email.lower())
            .values(verified_at=time.time())
        )

    return result.rowcount == 1


def set_marketing(user_id, opted_in):

    with engine().begin() as conn:
        conn.execute(
            update(user_emails).where(user_emails.c.user_id == user_id)
            .values(marketing_opt_in=int(opted_in), marketing_changed_at=time.time())
        )


def set_password(user_id, password_hash):

    with engine().begin() as conn:
        conn.execute(update(users).where(users.c.id == user_id).values(password_hash=password_hash))


# ---------- daily challenge results (streaks, stats, leaderboards) ----------
#
# One row per player per daily challenge: their first finish only, so
# replays never change a score. on_the_day is 1 when they finished the
# challenge on its own day (UK time). Only those count for streaks and
# leaderboards, so nobody can climb a board by replaying an old day.

daily_results = Table(
    "daily_results",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("day", String(10), nullable=False),  # 2026-12-04
    Column("number", Integer, nullable=False),
    Column("found", Integer, nullable=False),
    Column("guesses", Integer, nullable=False),
    Column("misses", Integer, nullable=False),
    Column("gave_up", Integer, nullable=False, default=0),
    Column("on_the_day", Integer, nullable=False, default=0),
    Column("finished_at", Float, nullable=False),
    UniqueConstraint("user_id", "day", name="one_result_per_day"),
)


def save_daily_result(user_id, day, number, found, guesses, misses, gave_up, on_the_day):
    """Store a finished daily challenge. The first finish counts, so a
    result that is already there is left as it is. Returns True if saved."""

    with engine().connect() as conn:
        exists = conn.execute(select(daily_results.c.id).where(
            daily_results.c.user_id == user_id, daily_results.c.day == day
        )).first()

    if exists:
        return False

    try:
        with engine().begin() as conn:
            conn.execute(insert(daily_results).values(
                user_id=user_id, day=day, number=number, found=found,
                guesses=guesses, misses=misses, gave_up=int(bool(gave_up)),
                on_the_day=int(bool(on_the_day)), finished_at=time.time(),
            ))
    except Exception:
        # Saved a moment ago from another tab or phone
        return False

    return True


def daily_results_for(user_id):
    """All of a player's daily results, newest day first."""

    with engine().connect() as conn:
        rows = conn.execute(
            select(daily_results).where(daily_results.c.user_id == user_id)
            .order_by(daily_results.c.day.desc())
        ).mappings().all()

    return [dict(row) for row in rows]


def friend_ids(user_id):
    """Ids of a player's accepted friends."""

    with engine().connect() as conn:
        rows = conn.execute(select(friendships.c.user_low, friendships.c.user_high).where(
            friendships.c.status == "accepted",
            or_(friendships.c.user_low == user_id, friendships.c.user_high == user_id),
        )).all()

    return [high if low == user_id else low for low, high in rows]


def daily_leaderboard(day, only_user_ids=None):
    """Everyone who finished this day's challenge on the day, best first:
    most starters found, then fewest guesses, then whoever finished first.
    Only usernames are returned, never emails."""

    query = (
        select(
            daily_results.c.user_id, users.c.username, daily_results.c.found,
            daily_results.c.guesses, daily_results.c.gave_up,
        )
        .join(users, users.c.id == daily_results.c.user_id)
        .where(daily_results.c.day == day, daily_results.c.on_the_day == 1)
        .order_by(
            daily_results.c.found.desc(),
            daily_results.c.guesses.asc(),
            daily_results.c.finished_at.asc(),
        )
    )

    if only_user_ids is not None:
        query = query.where(daily_results.c.user_id.in_(list(only_user_ids)))

    with engine().connect() as conn:
        return [dict(row) for row in conn.execute(query).mappings().all()]


# ---------- one-time tips ----------
#
# Tips a player has already seen (for example "hints", the bubble that
# points at a ? shirt), so a logged in player sees each one only once,
# on any device.

user_tips = Table(
    "user_tips",
    metadata,
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("tip", String(30), primary_key=True),
    Column("seen_at", Float, nullable=False),
)


def has_seen_tip(user_id, tip):

    with engine().connect() as conn:
        return conn.execute(
            select(user_tips.c.tip).where(user_tips.c.user_id == user_id, user_tips.c.tip == tip)
        ).first() is not None


def mark_tip_seen(user_id, tip):

    if has_seen_tip(user_id, tip):
        return

    try:
        with engine().begin() as conn:
            conn.execute(insert(user_tips).values(user_id=user_id, tip=tip, seen_at=time.time()))
    except Exception:
        # Marked a moment ago from another tab
        if not has_seen_tip(user_id, tip):
            raise


# ---------- daily progress on the account ----------
#
# The whole state of a player's daily challenge (guesses, starters found,
# hints), so it follows them to any device they log in on. One row per
# player per day. A finished state is never overwritten, so a second
# device can't replay a daily and change the result.

daily_progress = Table(
    "daily_progress",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("day", String(10), nullable=False),
    Column("state", Text, nullable=False),
    Column("finished", Integer, nullable=False, default=0),
    Column("updated_at", Float, nullable=False),
    UniqueConstraint("user_id", "day", name="one_progress_per_day"),
)


def get_daily_state(user_id, day):
    """The saved daily state for this player and day, or None."""

    with engine().connect() as conn:
        row = conn.execute(select(daily_progress.c.state).where(
            daily_progress.c.user_id == user_id, daily_progress.c.day == day
        )).first()

    return json.loads(row[0]) if row else None


def save_daily_state(user_id, day, state):
    """Store a player's daily state, unless a finished one is already saved."""

    values = {
        "state": json.dumps(state),
        "finished": int(bool(state.get("finished"))),
        "updated_at": time.time(),
    }

    with engine().begin() as conn:
        result = conn.execute(update(daily_progress).where(
            daily_progress.c.user_id == user_id,
            daily_progress.c.day == day,
            daily_progress.c.finished == 0,
        ).values(**values))

        if result.rowcount:
            return

        exists = conn.execute(select(daily_progress.c.id).where(
            daily_progress.c.user_id == user_id, daily_progress.c.day == day
        )).first()

    if exists:
        return

    try:
        with engine().begin() as conn:
            conn.execute(insert(daily_progress).values(user_id=user_id, day=day, **values))
    except Exception:
        # Saved a moment ago from another tab or phone
        pass
