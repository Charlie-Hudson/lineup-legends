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


def delete_game(code):

    with engine().begin() as conn:
        conn.execute(delete(games).where(games.c.code == code.upper()))
