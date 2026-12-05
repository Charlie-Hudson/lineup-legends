"""
Build data/nfl.db: the starting offenses of every NFL game from 2016 on.

Source: nflverse (github.com/nflverse/nflverse-data), released under
CC-BY-4.0, so the game must credit nflverse wherever the NFL section shows.

How a starter is worked out
---------------------------
nflverse's play-by-play "participation" files list the 11 offensive
players on the field for every play. A team's starters are the 11 on its
first real offensive snap (a play with a formation, so not a kickoff,
punt or field goal). Every other player who took an offensive snap for
that team in the game is stored as a "bench" player: guessing one of
them is a near miss rather than a wrong guess.

Names, positions, shirt numbers and colleges come from nflverse's weekly
rosters (the roster for that team and week), falling back to the season
roster and then the all-time players list.

Run it from the repo folder:

    python scripts/build_nfl_database.py

Downloads are cached in data/nfl-source/ (not committed). The cloud and
a normal PC can both reach github.com.
"""

import csv
import os
import sqlite3
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DIR = os.path.join(ROOT, "data", "nfl-source")
DB_PATH = os.path.join(ROOT, "data", "nfl.db")

RELEASES = "https://github.com/nflverse/nflverse-data/releases/download"

FIRST_SEASON = 2016
LAST_SEASON = 2025

# Plays with one of these formations are offensive snaps. A blank
# formation is a kick, a penalty with no snap or a play NGS didn't chart.
NOT_SNAPS = {"", "PUNT", "FIELD_GOAL", "KICKOFF"}

csv.field_size_limit(10 ** 8)


def download(url, name):

    os.makedirs(SOURCE_DIR, exist_ok=True)
    path = os.path.join(SOURCE_DIR, name)

    if os.path.exists(path):
        return path

    print("Downloading", url)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "lineup-legends-data-builder"}
    )

    with urllib.request.urlopen(request, timeout=300) as response:
        data = response.read()

    with open(path + ".part", "wb") as handle:
        handle.write(data)

    os.replace(path + ".part", path)
    return path


def read_csv(path):

    with open(path, newline="", encoding="utf-8") as handle:
        yield from csv.DictReader(handle)


# ---------------------------------------------------------------
# Team names. nflverse uses each club's code at the time (OAK, SD...).
# Only plain city + nickname: no logos or colours (trademarks).
# ---------------------------------------------------------------

TEAM_NAMES = {
    "ARI": "Arizona Cardinals",
    "ATL": "Atlanta Falcons",
    "BAL": "Baltimore Ravens",
    "BUF": "Buffalo Bills",
    "CAR": "Carolina Panthers",
    "CHI": "Chicago Bears",
    "CIN": "Cincinnati Bengals",
    "CLE": "Cleveland Browns",
    "DAL": "Dallas Cowboys",
    "DEN": "Denver Broncos",
    "DET": "Detroit Lions",
    "GB": "Green Bay Packers",
    "HOU": "Houston Texans",
    "IND": "Indianapolis Colts",
    "JAX": "Jacksonville Jaguars",
    "KC": "Kansas City Chiefs",
    "LA": "Los Angeles Rams",
    "LAC": "Los Angeles Chargers",
    "LV": "Las Vegas Raiders",
    "MIA": "Miami Dolphins",
    "MIN": "Minnesota Vikings",
    "NE": "New England Patriots",
    "NO": "New Orleans Saints",
    "NYG": "New York Giants",
    "NYJ": "New York Jets",
    "OAK": "Oakland Raiders",
    "PHI": "Philadelphia Eagles",
    "PIT": "Pittsburgh Steelers",
    "SD": "San Diego Chargers",
    "SEA": "Seattle Seahawks",
    "SF": "San Francisco 49ers",
    "STL": "St. Louis Rams",
    "TB": "Tampa Bay Buccaneers",
    "TEN": "Tennessee Titans",
    "WAS": "Washington Commanders",
}


def team_name(code, season):

    if code == "WAS" and season <= 2021:
        # Washington Football Team in 2020-21; the earlier name is left out
        return "Washington"

    return TEAM_NAMES.get(code, code)


# Round names. "Super Bowl" is a trademark, so the final is "Championship".
ROUNDS = {
    "WC": "Wild Card round",
    "DIV": "Divisional round",
    "CON": "Conference final",
    "SB": "Championship game",
}


# ---------------------------------------------------------------

SCHEMA = """
CREATE TABLE games (
    id          TEXT PRIMARY KEY,       -- nflverse game id, 2023_22_SF_KC
    season      INTEGER NOT NULL,       -- year the season started
    week        INTEGER NOT NULL,
    game_type   TEXT NOT NULL,          -- REG, WC, DIV, CON, SB
    round       TEXT,                   -- "Week 5", "Divisional round"...
    gameday     TEXT NOT NULL,          -- YYYY-MM-DD
    home_code   TEXT NOT NULL,
    away_code   TEXT NOT NULL,
    home_team   TEXT NOT NULL,
    away_team   TEXT NOT NULL,
    home_score  INTEGER,
    away_score  INTEGER,
    neutral     INTEGER NOT NULL DEFAULT 0,
    stadium     TEXT
);

CREATE TABLE lineups (
    game_id     TEXT NOT NULL REFERENCES games(id),
    team_code   TEXT NOT NULL,
    gsis_id     TEXT NOT NULL,
    name        TEXT NOT NULL,
    position    TEXT,                   -- QB, RB, FB, WR, TE, T, G, C...
    number      INTEGER,
    college     TEXT,
    starter     INTEGER NOT NULL,       -- 1 = on the first offensive snap
    slot        INTEGER NOT NULL,       -- order within starters / bench
    PRIMARY KEY (game_id, team_code, gsis_id)
);

CREATE INDEX lineups_game ON lineups(game_id);
"""


def clean_position(position):

    position = (position or "").upper()

    return {
        "OT": "T", "LT": "T", "RT": "T",
        "OG": "G", "LG": "G", "RG": "G",
        "HB": "RB",
    }.get(position, position)


def number_or_none(value):

    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


class People:
    """Who a gsis id is: name, position, number and college."""

    def __init__(self):

        self.all_time = {}

        path = download(f"{RELEASES}/players/players.csv", "players.csv")

        for row in read_csv(path):
            self.all_time[row["gsis_id"]] = {
                "name": row["display_name"],
                "position": clean_position(row["position"]),
                "number": number_or_none(row["jersey_number"]),
                "college": row["college_name"] or None,
            }

        self.weekly = {}
        self.season = {}

    def load_season(self, season):

        path = download(
            f"{RELEASES}/weekly_rosters/roster_weekly_{season}.csv",
            f"roster_weekly_{season}.csv"
        )

        for row in read_csv(path):

            person = {
                "position": clean_position(
                    row["depth_chart_position"] or row["position"]
                ),
                "number": number_or_none(row["jersey_number"]),
                "college": row["college"] or None,
            }

            gsis = row["gsis_id"]

            if not gsis:
                continue

            week = number_or_none(row["week"])
            self.weekly[(season, row["team"], week, gsis)] = person
            self.season[(season, row["team"], gsis)] = person

    def lookup(self, season, team, week, gsis):

        base = self.all_time.get(gsis, {})

        found = (
            self.weekly.get((season, team, week, gsis)) or
            self.season.get((season, team, gsis)) or
            {}
        )

        return {
            "name": base.get("name"),
            "position": found.get("position") or base.get("position"),
            "number": found.get("number") if found.get("number") is not None else base.get("number"),
            "college": found.get("college") or base.get("college"),
        }


def load_schedule():

    path = download(f"{RELEASES}/schedules/games.csv", "games.csv")

    return {row["game_id"]: row for row in read_csv(path)}


def game_offenses(path):
    """
    {game_id: {team: {"starters": [ids], "numbers": {id: n},
    "positions": {id: pos}, "bench": [ids]}}} for one season's
    participation file.
    """

    plays = {}

    for row in read_csv(path):

        formation = (row.get("offense_formation") or "").upper()

        if formation in NOT_SNAPS:
            continue

        ids = [x for x in (row.get("offense_players") or "").split(";") if x]

        if not ids or not row.get("possession_team"):
            continue

        plays.setdefault(row["nflverse_game_id"], []).append((
            float(row["play_id"]),
            row["possession_team"],
            ids,
            (row.get("offense_numbers") or "").split(";"),
            (row.get("offense_positions") or "").split(";"),
        ))

    games = {}

    for game_id, rows in plays.items():

        rows.sort(key=lambda item: item[0])
        teams = {}

        for _, team, ids, numbers, positions in rows:

            entry = teams.setdefault(team, {
                "starters": None, "numbers": {}, "positions": {}, "bench": []
            })

            if entry["starters"] is None:

                if len(ids) != 11:
                    continue

                entry["starters"] = ids

                if len(numbers) == 11:
                    entry["numbers"] = dict(zip(ids, numbers))
                if len(positions) == 11:
                    entry["positions"] = dict(zip(ids, positions))

                continue

            for gsis in ids:
                if gsis not in entry["starters"] and gsis not in entry["bench"]:
                    entry["bench"].append(gsis)

        games[game_id] = teams

    return games


def main():

    schedule = load_schedule()
    people = People()

    if os.path.exists(DB_PATH + ".building"):
        os.remove(DB_PATH + ".building")

    conn = sqlite3.connect(DB_PATH + ".building")
    conn.executescript(SCHEMA)

    kept = skipped = 0

    for season in range(FIRST_SEASON, LAST_SEASON + 1):

        people.load_season(season)

        path = download(
            f"{RELEASES}/pbp_participation/pbp_participation_{season}.csv",
            f"pbp_participation_{season}.csv"
        )

        for game_id, teams in game_offenses(path).items():

            game = schedule.get(game_id)

            if not game or game["home_score"] == "":
                skipped += 1
                continue

            home, away = game["home_team"], game["away_team"]

            if not all(
                teams.get(code) and teams[code]["starters"]
                for code in (home, away)
            ):
                skipped += 1
                continue

            week = int(game["week"])
            rows = []
            complete = True

            for code in (home, away):

                entry = teams[code]

                for starter, ids in ((1, entry["starters"]), (0, entry["bench"])):
                    for slot, gsis in enumerate(ids):

                        person = people.lookup(season, code, week, gsis)

                        if not person["name"]:
                            if starter:
                                complete = False
                            continue

                        number = number_or_none(entry["numbers"].get(gsis))
                        if number is None:
                            number = person["number"]

                        rows.append((
                            game_id, code, gsis, person["name"],
                            clean_position(person["position"] or entry["positions"].get(gsis)),
                            number, person["college"], starter, slot
                        ))

            if not complete:
                skipped += 1
                continue

            game_type = game["game_type"]

            conn.execute(
                "INSERT INTO games VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    game_id, season, week, game_type,
                    ROUNDS.get(game_type, f"Week {week}"),
                    game["gameday"], home, away,
                    team_name(home, season), team_name(away, season),
                    int(game["home_score"]), int(game["away_score"]),
                    1 if game["location"] == "Neutral" else 0,
                    game["stadium"] or None,
                )
            )

            conn.executemany(
                "INSERT INTO lineups VALUES (?,?,?,?,?,?,?,?,?)",
                rows
            )

            kept += 1

        conn.commit()
        print(season, "done:", kept, "games kept,", skipped, "skipped so far")

    conn.execute("VACUUM")
    conn.close()

    os.replace(DB_PATH + ".building", DB_PATH)
    print("Wrote", DB_PATH)


if __name__ == "__main__":
    sys.exit(main())
