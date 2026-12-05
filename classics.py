"""
Classic mode: hand-picked famous Premier League matches from seasons the
match database doesn't cover (2000/01 to 2007/08).

The matches live in data/classics.json, written by hand so they are easy
to read, check and add to. Nothing here touches the SQLite database, so
Classic matches never turn up in Random, Big Six, the season picker or
the daily challenge.

Each player has the position they played that day (GK, RB, CB, LB, DM,
CM, RM, LM, AM, RW, LW, SS, CF), their shirt number and the country they
represent internationally. Players are listed from the back, and from
right to left within each line, as on a team sheet.
"""

import functools
import json
import os
import random

CLASSICS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "data",
    "classics.json"
)

# Match ids in the game are prefixed so they can't clash with database ids
ID_PREFIX = "classic-"

# How far up the pitch each position plays (0 = goalkeeper)
DEPTH = {
    "GK": 0,
    "RB": 1, "CB": 1, "LB": 1,
    "DM": 2,
    "RM": 3, "CM": 3, "LM": 3,
    "AM": 4,
    "RW": 4.5, "LW": 4.5,
    "SS": 5,
    "CF": 6,
}

# Which side each position is on (-1 left, 0 centre, 1 right)
SIDE = {"LB": -1, "LM": -1, "LW": -1, "RB": 1, "RM": 1, "RW": 1}


def letter(position):

    depth = DEPTH[position]

    if depth == 0:
        return "G"
    if depth == 1:
        return "D"
    if depth <= 4:
        return "M"
    return "F"


def layout(players, formation):
    """
    Give each starter a grid "row:col" (row 1 is the goalkeeper, column 1
    the team's left). Players are sorted from the back by position, central
    before wide at the same depth, then cut into the formation's rows.
    Within a row, left comes first. Two players in the same position keep
    the team sheet's right-to-left order, so they come out reversed.
    """

    order = sorted(
        range(len(players)),
        key=lambda i: (
            DEPTH[players[i]["pos"]],
            abs(SIDE.get(players[i]["pos"], 0)),
            i
        )
    )

    sizes = [1] + [int(n) for n in formation.split("-")]

    grids = [None] * len(players)
    start = 0

    for row, size in enumerate(sizes, start=1):

        in_row = order[start:start + size]
        start += size

        in_row.sort(key=lambda i: (SIDE.get(players[i]["pos"], 0), -i))

        for col, i in enumerate(in_row, start=1):
            grids[i] = f"{row}:{col}"

    return grids


def validate(match):
    """Raise ValueError if a match in the file can't be played."""

    for team in match["teams"]:

        players = team["players"]
        sizes = [int(n) for n in team["formation"].split("-")]

        if len(players) != 11:
            raise ValueError(f"{match['id']}: {team['name']} has {len(players)} starters")

        if sum(sizes) != 10:
            raise ValueError(f"{match['id']}: bad formation {team['formation']}")

        for player in players:
            if player["pos"] not in DEPTH:
                raise ValueError(f"{match['id']}: unknown position {player['pos']}")

        if sum(1 for p in players if p["pos"] == "GK") != 1:
            raise ValueError(f"{match['id']}: {team['name']} needs one goalkeeper")


@functools.lru_cache(maxsize=1)
def all_matches():
    """
    Every playable classic match, oldest first, leaving out ones marked
    "held". Read once per server start.
    """

    if not os.path.exists(CLASSICS_PATH):
        return ()

    with open(CLASSICS_PATH, encoding="utf-8") as handle:
        matches = json.load(handle)["matches"]

    for match in matches:
        validate(match)

    # Held matches have a best guess Charlie hasn't checked yet
    playable = [m for m in matches if not m.get("held")]

    return tuple(sorted(playable, key=lambda m: m["date"]))


def count():

    return len(all_matches())


def find(match_id):

    key = str(match_id or "")

    if key.startswith(ID_PREFIX):
        key = key[len(ID_PREFIX):]

    for match in all_matches():
        if match["id"] == key:
            return match

    return None


def to_game_match(match):
    """A classic in the same shape as database.load_match returns."""

    teams = []

    for team in match["teams"]:

        grids = layout(team["players"], team["formation"])

        teams.append({
            "name": team["name"],
            "formation": team["formation"],
            "players": [
                {
                    "name": player["name"],
                    "grid": grid,
                    "pos": letter(player["pos"]),
                    "detail": player["pos"]
                }
                for player, grid in zip(team["players"], grids)
            ],
            "substitutes": list(team.get("substitutes", []))
        })

    return {
        "id": ID_PREFIX + match["id"],
        "source": "classic",
        "title": match.get("title"),
        "season": match["season"],
        "kickoff": match["date"] + "T15:00:00Z",
        "venue": match["venue"],
        "home_team": match["home_team"],
        "away_team": match["away_team"],
        "home_goals": match["home_goals"],
        "away_goals": match["away_goals"],
        "teams": teams
    }


def random_match(seen=()):
    """
    A random classic, avoiding the ones in seen (ids) until every classic
    has been played. Returns None if there are none.
    """

    matches = all_matches()

    if not matches:
        return None

    fresh = [m for m in matches if ID_PREFIX + m["id"] not in set(seen)]

    return to_game_match(random.choice(fresh or matches))


def hint_facts(match_id, names):
    """Nationality and shirt number of named starters, like database.hint_facts."""

    match = find(match_id)

    if not match:
        return {}

    wanted = set(names)

    return {
        player["name"]: {
            "nationality": player.get("nationality"),
            "number": player.get("number")
        }
        for team in match["teams"]
        for player in team["players"]
        if player["name"] in wanted
    }


def player_names():

    names = set()

    for match in all_matches():
        for team in match["teams"]:
            names.update(p["name"] for p in team["players"])
            names.update(team.get("substitutes", []))

    return names
