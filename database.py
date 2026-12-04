"""
SQLite match database for Lineup Legends.

The database file lives at data/lineup_legends.db and is committed to the
repo, so Render gets it on every deploy and the game needs no API calls.

Tables
------
teams         one row per club (canonical name, e.g. "Manchester United")
players       one row per player, with their nationality (used for hints)
matches       one row per Premier League match, with score, venue, date,
              formations and the state of its lineup download
lineups       one row per player per match: starter or substitute,
              grid position ("row:col"), position letter, the position
              they played that day (LB, RW, CF...), shirt number
external_ids  maps our ids to ids in outside sources (transfermarkt-datasets,
              earlier API-Football), so the same club or player from two
              sources can share one row

The database is built by scripts/import_transfermarkt.py.

Seasons are stored as the starting year (2016 = 2016/17).
"""

import os
import random
import sqlite3

DB_PATH = os.getenv(
    "LINEUP_DB_PATH",
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "data",
        "lineup_legends.db"
    )
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS teams (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS players (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    nationality TEXT                    -- e.g. "England", NULL if unknown
);

CREATE TABLE IF NOT EXISTS matches (
    id              INTEGER PRIMARY KEY,
    competition     TEXT NOT NULL DEFAULT 'Premier League',
    season          INTEGER NOT NULL,
    round           TEXT,
    kickoff         TEXT NOT NULL,          -- ISO 8601, UTC
    venue           TEXT,
    home_team_id    INTEGER NOT NULL REFERENCES teams(id),
    away_team_id    INTEGER NOT NULL REFERENCES teams(id),
    home_goals      INTEGER,
    away_goals      INTEGER,
    home_formation  TEXT,
    away_formation  TEXT,
    status          TEXT,                   -- FT, AET, PST, ...
    source          TEXT NOT NULL,          -- where the row came from
    -- pending: lineups not fetched yet
    -- complete: both lineups stored
    -- missing: source has no lineups for this match
    lineup_status   TEXT NOT NULL DEFAULT 'pending'
);

CREATE INDEX IF NOT EXISTS idx_matches_season ON matches(season);
CREATE INDEX IF NOT EXISTS idx_matches_lineup_status ON matches(lineup_status);

CREATE TABLE IF NOT EXISTS lineups (
    match_id        INTEGER NOT NULL REFERENCES matches(id),
    team_id         INTEGER NOT NULL REFERENCES teams(id),
    player_id       INTEGER NOT NULL REFERENCES players(id),
    is_starter      INTEGER NOT NULL,       -- 1 starter, 0 substitute
    sort_order      INTEGER NOT NULL,       -- order the source listed them
    grid            TEXT,                   -- "row:col", NULL if unknown
    position        TEXT,                   -- G / D / M / F
    detail          TEXT,                   -- position that day: GK, LB, CB, RW...
    shirt_number    INTEGER,
    PRIMARY KEY (match_id, team_id, player_id)
);

CREATE INDEX IF NOT EXISTS idx_lineups_player ON lineups(player_id);

CREATE TABLE IF NOT EXISTS external_ids (
    entity_type     TEXT NOT NULL,          -- team / player / match
    source          TEXT NOT NULL,          -- e.g. api-football
    external_id     TEXT NOT NULL,
    entity_id       INTEGER NOT NULL,
    PRIMARY KEY (entity_type, source, external_id)
);

-- Seasons whose fixture list has been downloaded, per source.
CREATE TABLE IF NOT EXISTS seasons_loaded (
    source          TEXT NOT NULL,
    season          INTEGER NOT NULL,
    loaded_at       TEXT NOT NULL,
    PRIMARY KEY (source, season)
);
"""


def connect(path=DB_PATH):

    os.makedirs(
        os.path.dirname(path),
        exist_ok=True
    )

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    return conn


def init_db(conn):

    conn.executescript(SCHEMA)
    add_nationality_column(conn)
    conn.commit()


def has_nationality(conn):

    columns = conn.execute("PRAGMA table_info(players)").fetchall()

    return any(column["name"] == "nationality" for column in columns)


def add_nationality_column(conn):
    """Databases built before hints existed have no nationality column."""

    if not has_nationality(conn):
        conn.execute("ALTER TABLE players ADD COLUMN nationality TEXT")


# ---------------------------------------------------------------------------
# Lookups used by importers
# ---------------------------------------------------------------------------

def get_or_create(conn, entity_type, source, external_id, name):
    """Return our id for a team or player, creating it if new."""

    row = conn.execute(
        "SELECT entity_id FROM external_ids "
        "WHERE entity_type = ? AND source = ? AND external_id = ?",
        (entity_type, source, str(external_id))
    ).fetchone()

    if row:
        return row["entity_id"]

    table = "teams" if entity_type == "team" else "players"

    entity_id = None

    if entity_type == "team":
        # Clubs are unique by name, so a second source reuses the row.
        existing = conn.execute(
            "SELECT id FROM teams WHERE name = ?",
            (name,)
        ).fetchone()

        if existing:
            entity_id = existing["id"]

    if entity_id is None:
        entity_id = conn.execute(
            f"INSERT INTO {table} (name) VALUES (?)",
            (name,)
        ).lastrowid

    conn.execute(
        "INSERT INTO external_ids "
        "(entity_type, source, external_id, entity_id) VALUES (?, ?, ?, ?)",
        (entity_type, source, str(external_id), entity_id)
    )

    return entity_id


def match_id_for(conn, source, external_id):

    row = conn.execute(
        "SELECT entity_id FROM external_ids "
        "WHERE entity_type = 'match' AND source = ? AND external_id = ?",
        (source, str(external_id))
    ).fetchone()

    return row["entity_id"] if row else None


# ---------------------------------------------------------------------------
# Reads used by the game
# ---------------------------------------------------------------------------

def count_playable(conn, team_names=None, season=None):

    sql, params = _playable_query("COUNT(*)", team_names, season)

    return conn.execute(sql, params).fetchone()[0]


def playable_seasons(conn):
    """
    Every season (start year, e.g. 2019 for 2019/20) that has at least
    one match with full lineups, oldest first. Built from the data, so
    seasons added later show up on their own.
    """

    rows = conn.execute(
        "SELECT DISTINCT season FROM matches "
        "WHERE lineup_status = 'complete' ORDER BY season"
    ).fetchall()

    return [row[0] for row in rows]


def _playable_query(select, team_names, season=None):

    sql = (
        f"SELECT {select} FROM matches m "
        "JOIN teams h ON h.id = m.home_team_id "
        "JOIN teams a ON a.id = m.away_team_id "
        "WHERE m.lineup_status = 'complete'"
    )

    params = []

    if team_names:
        marks = ",".join("?" * len(team_names))
        sql += f" AND h.name IN ({marks}) AND a.name IN ({marks})"
        params = list(team_names) + list(team_names)

    if season is not None:
        # One season (start year) or a list of them
        years = [season] if isinstance(season, int) else list(season)
        sql += f" AND m.season IN ({','.join('?' * len(years))})"
        params += years

    return sql, params


def random_match(conn, team_names=None, season=None):
    """
    Pick a random match with full lineups.

    team_names limits it to matches where both sides are in the list
    (Big Six mode). season (a start year, or a list of them) limits it
    to those seasons.
    Returns None if nothing qualifies.
    """

    total = count_playable(conn, team_names, season)

    if total == 0:
        return None

    sql, params = _playable_query(
        "m.*, h.name AS home_team, a.name AS away_team",
        team_names,
        season
    )

    sql += " ORDER BY m.id LIMIT 1 OFFSET ?"

    match = conn.execute(
        sql,
        params + [random.randrange(total)]
    ).fetchone()

    return load_match(conn, match)


def load_match(conn, match):

    rows = conn.execute(
        "SELECT l.team_id, l.is_starter, l.grid, l.position, l.detail, p.name "
        "FROM lineups l JOIN players p ON p.id = l.player_id "
        "WHERE l.match_id = ? "
        "ORDER BY l.is_starter DESC, l.sort_order",
        (match["id"],)
    ).fetchall()

    sides = [
        (match["home_team_id"], match["home_team"], match["home_formation"]),
        (match["away_team_id"], match["away_team"], match["away_formation"])
    ]

    teams = []

    for team_id, name, formation in sides:

        team_rows = [r for r in rows if r["team_id"] == team_id]

        teams.append({
            "name": name,
            "formation": formation,
            "players": [
                {
                    "name": r["name"],
                    "grid": r["grid"],
                    "pos": r["position"],
                    "detail": r["detail"]
                }
                for r in team_rows if r["is_starter"]
            ],
            "substitutes": [
                r["name"] for r in team_rows if not r["is_starter"]
            ]
        })

    return {
        "id": match["id"],
        "source": match["source"],
        "season": match["season"],
        "kickoff": match["kickoff"],
        "venue": match["venue"],
        "home_team": match["home_team"],
        "away_team": match["away_team"],
        "home_goals": match["home_goals"],
        "away_goals": match["away_goals"],
        "teams": teams
    }


def hint_facts(conn, match_id, names):
    """
    Nationality and shirt number of the named starters in a match, for
    hints: {name: {"nationality": "Spain", "number": 7}}. Either can be
    None when the source didn't have it.
    """

    if not names:
        return {}

    nationality = (
        "p.nationality" if has_nationality(conn) else "NULL"
    )

    marks = ",".join("?" * len(names))

    rows = conn.execute(
        f"SELECT p.name, {nationality} AS nationality, l.shirt_number "
        "FROM lineups l JOIN players p ON p.id = l.player_id "
        f"WHERE l.match_id = ? AND l.is_starter = 1 AND p.name IN ({marks})",
        [match_id] + list(names)
    ).fetchall()

    return {
        row["name"]: {
            "nationality": row["nationality"],
            "number": row["shirt_number"]
        }
        for row in rows
    }
