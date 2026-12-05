"""
American football (NFL) version of the game. HIDDEN: nothing links to it
yet, it's only reachable at /nfl, and search engines are told to skip it.

A round is one game: name both teams' 11 offensive starters (22 in all).
The rest of the game (guessing, hints, the end card) is the same /game
page as football; a match from here carries "sport": "nfl" so the page
draws a gridiron and lays players out by offensive position.

Data: data/nfl.db, built by scripts/build_nfl_database.py from nflverse
(CC-BY-4.0, credit required). Seasons 2016 to 2025.

Trademarks: never show "NFL", "Super Bowl", team logos or team colours.
Plain team names (to say which game it is) are fine. Both teams wear
neutral kits.
"""

import functools
import os
import random
import sqlite3
from datetime import date

DB_PATH = os.getenv(
    "NFL_DB_PATH",
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "data",
        "nfl.db"
    )
)

ID_PREFIX = "nfl:"

# Session modes and what each one picks from
MODES = {
    "nfl": "Random game",
    "nfl_playoffs": "Playoff game",
}

PLAYOFF_TYPES = ("WC", "DIV", "CON", "SB")

# Neutral kits: no team colours (trade dress)
HOME_KIT = {"shirt": "#c8f53c", "text": "#0b1f14"}
AWAY_KIT = {"shirt": "#f4f4f5", "text": "#0b1f14"}

CREDIT = "Game data: nflverse (CC-BY-4.0)"


def available():

    return os.path.exists(DB_PATH)


def connect():

    # Read only: the file is part of the deploy
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def is_nfl_match(match):

    return bool(match) and match.get("sport") == "nfl"


def random_game_id(conn, mode):

    where = ""
    args = ()

    if mode == "nfl_playoffs":
        where = f"WHERE game_type IN ({','.join('?' * len(PLAYOFF_TYPES))})"
        args = PLAYOFF_TYPES

    ids = [row[0] for row in conn.execute(f"SELECT id FROM games {where}", args)]

    return random.choice(ids) if ids else None


def load_match(mode="nfl", game_id=None):
    """A game ready for the session, in the same shape as a football match."""

    if not available():
        return None

    conn = connect()

    try:
        game_id = game_id or random_game_id(conn, mode)

        if not game_id:
            return None

        game = conn.execute(
            "SELECT * FROM games WHERE id = ?", (game_id,)
        ).fetchone()

        if game is None:
            return None

        rows = conn.execute(
            "SELECT team_code, name, position, starter, slot FROM lineups "
            "WHERE game_id = ? ORDER BY starter DESC, slot",
            (game_id,)
        ).fetchall()

    finally:
        conn.close()

    teams = []

    for code, name, kit in (
        (game["home_code"], game["home_team"], HOME_KIT),
        (game["away_code"], game["away_team"], AWAY_KIT),
    ):
        starters = [
            {"name": row["name"], "pos": row["position"] or ""}
            for row in rows
            if row["team_code"] == code and row["starter"]
        ]

        teams.append({
            "name": name,
            "sport": "nfl",
            "formation": personnel(starters),
            "shirt_colour": kit["shirt"],
            "text_colour": kit["text"],
            "players": starters,
            "substitutes": [
                row["name"]
                for row in rows
                if row["team_code"] == code and not row["starter"]
            ],
            "grid_reliable": False,
        })

    played = date.fromisoformat(game["gameday"])

    return {
        "id": ID_PREFIX + game["id"],
        "sport": "nfl",
        "title": game["round"],
        "home_team": game["home_team"],
        "away_team": game["away_team"],
        "score": f"{game['home_score']} - {game['away_score']}",
        "stadium": game["stadium"] or "",
        "date": played.strftime("%d %B %Y").lstrip("0"),
        # Seasons run Sept to Feb: show "2023 season" style
        "season": str(game["season"]),
        "round": game["round"],
        "teams": teams,
    }


def personnel(players):
    """A short summary of the formation, e.g. "3 WR · 1 TE · 1 RB"."""

    counts = {"WR": 0, "TE": 0, "RB": 0}

    for player in players:
        group = position_group(player.get("pos"))
        if group == "receivers":
            key = "TE" if player["pos"] == "TE" else "WR"
            counts[key] += 1
        elif group == "backfield":
            counts["RB"] += 1

    return " · ".join(f"{n} {key}" for key, n in counts.items() if n)


# ---------------------------------------------------------------
# Field layout. The offense faces up the screen:
#   receivers (wide receivers either side of the tight ends)
#   offensive line (tackle, guard, centre, guard, tackle)
#   quarterback
#   running backs
# ---------------------------------------------------------------

LINE = {"T": 0, "G": 1, "C": 2, "OL": 1}
RECEIVERS = {"WR", "TE"}
BACKFIELD = {"RB", "FB"}

MAX_ROW = 6


def position_group(position):

    position = (position or "").upper()

    if position == "QB":
        return "qb"
    if position in BACKFIELD:
        return "backfield"
    if position in RECEIVERS:
        return "receivers"
    if position in LINE:
        return "line"

    # A defender or kicker used on offense, usually as an extra blocker
    return "line"


def outside_in(players, rank):
    """
    Order players so the highest rank sits in the middle: for the line,
    tackles outside, then guards, centre in the middle.
    """

    ordered = sorted(players, key=rank)
    left, right = [], []

    for index, player in enumerate(ordered):
        (left if index % 2 == 0 else right).append(player)

    return left + right[::-1]


def build_rows(team):
    """Rows from the top of the screen down."""

    groups = {"receivers": [], "line": [], "qb": [], "backfield": []}

    for player in team["players"]:
        groups[position_group(player.get("pos"))].append(player)

    wide = [p for p in groups["receivers"] if p["pos"] != "TE"]
    tight = [p for p in groups["receivers"] if p["pos"] == "TE"]
    half = (len(wide) + 1) // 2
    receivers = wide[:half] + tight + wide[half:]

    line = outside_in(
        groups["line"],
        lambda p: LINE.get((p.get("pos") or "").upper(), 1)
    )

    rows = []

    for row in (receivers, line, groups["qb"], groups["backfield"]):

        # Very rare jumbo looks: split an over-full row so shirts fit
        while len(row) > MAX_ROW:
            rows.append(row[:MAX_ROW])
            row = row[MAX_ROW:]

        if row:
            rows.append(row)

    return rows


# ---------------------------------------------------------------
# Hints: college first, then shirt number
# ---------------------------------------------------------------

def hint_facts(match_id, names):
    """{name: {"nationality": college, "number": n}} (same keys as football)."""

    if not names or not available() or not str(match_id).startswith(ID_PREFIX):
        return {}

    game_id = str(match_id)[len(ID_PREFIX):]

    conn = connect()

    try:
        rows = conn.execute(
            "SELECT name, college, number FROM lineups "
            f"WHERE game_id = ? AND name IN ({','.join('?' * len(names))})",
            (game_id, *names)
        ).fetchall()
    finally:
        conn.close()

    return {
        row["name"]: {"nationality": row["college"], "number": row["number"]}
        for row in rows
    }


@functools.lru_cache(maxsize=1)
def known_player_names(normalise_text):
    """Every NFL name and surname, so a typo never lands on the wrong player."""

    names = set()

    if not available():
        return frozenset()

    conn = connect()

    try:
        rows = conn.execute("SELECT DISTINCT name FROM lineups").fetchall()
    finally:
        conn.close()

    for (name,) in rows:

        parts = normalise_text(name).split()

        if not parts:
            continue

        names.add(" ".join(parts))

        if len(parts) >= 2:
            names.add(" ".join(parts[1:]))
            names.add(parts[-1])

    return frozenset(names)
