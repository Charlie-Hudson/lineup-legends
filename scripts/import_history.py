"""
Add older Premier League seasons (2000/01 to 2007/08) to the Lineup
Legends match database from a licensed data provider.

    python scripts/import_history.py data/history/lineups.csv
    python scripts/import_history.py data/history/lineups.csv --dry-run

The input is one simple CSV, one row per player per match, so any paid
provider can be plugged in: scripts/fetch_sportmonks.py writes this file
from the Sportmonks API, and a file delivered by another provider (for
example Opta) only needs converting to the same columns.

Columns (a blank cell means "the provider didn't say"):

    match_ref       the provider's id for the match
    season          starting year: 2000 = 2000/01
    date            YYYY-MM-DD (or a full ISO kickoff time)
    home_team       club names; mapped to the game's short names below
    away_team
    home_goals      full-time score
    away_goals
    home_formation  e.g. 4-4-2
    away_formation
    venue
    side            home / away
    player_ref      the provider's id for the player
    player          player name as it should appear in the game
    nationality     the country the player REPRESENTS internationally
    is_starter      1 starter, 0 substitute
    order           order the provider listed them
    shirt_number
    position        position that day: GK, LB, CB, RB, DM, CM, LM, RM,
                    AM, LW, RW, SS, CF (or the long names, e.g.
                    "Left Back"); G / D / M / F when that is all there is

Only matches with exactly 11 starters on both sides are made playable.
Running the script again replaces what it added before, and it never
touches seasons from other sources. Commit data/lineup_legends.db
afterwards so the live site gets the new matches.

scripts/import_transfermarkt.py rebuilds the database from scratch, so
run this script again after any rebuild.
"""

import argparse
import csv
import os
import shutil
import sys
import unicodedata

from collections import OrderedDict, defaultdict
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import database  # noqa: E402
from import_transfermarkt import DEPTH, SHORT, layout, letter  # noqa: E402

SOURCE = "history"
FIRST_SEASON = 2000
LAST_SEASON = 2007

# Club names as providers spell them, mapped to the names the game uses
# (team colours and Big Six mode are keyed on these). Anything ending in
# " FC" / starting with "AFC " has that dropped first.
TEAM_NAMES = {
    "Birmingham City": "Birmingham",
    "Blackburn Rovers": "Blackburn",
    "Bolton Wanderers": "Bolton",
    "Bradford City": "Bradford",
    "Brighton & Hove Albion": "Brighton",
    "Charlton Athletic": "Charlton",
    "Coventry City": "Coventry",
    "Derby County": "Derby",
    "Ipswich Town": "Ipswich",
    "Leeds United": "Leeds",
    "Leicester City": "Leicester",
    "Man City": "Manchester City",
    "Man United": "Manchester United",
    "Man Utd": "Manchester United",
    "Newcastle United": "Newcastle",
    "Norwich City": "Norwich",
    "Nottm Forest": "Nottingham Forest",
    "Queens Park Rangers": "QPR",
    "Spurs": "Tottenham",
    "Sunderland AFC": "Sunderland",
    "Tottenham Hotspur": "Tottenham",
    "West Bromwich Albion": "West Brom",
    "West Ham United": "West Ham",
    "Wigan Athletic": "Wigan",
    "Wolverhampton Wanderers": "Wolves",
}

# Every way a provider might write a position, mapped to the
# Transfermarkt names the layout code understands.
POSITIONS = {
    "gk": "Goalkeeper", "goalkeeper": "Goalkeeper", "g": "Goalkeeper",
    "cb": "Centre-Back", "centre back": "Centre-Back",
    "center back": "Centre-Back", "centre-back": "Centre-Back",
    "lb": "Left-Back", "left back": "Left-Back", "left-back": "Left-Back",
    "lwb": "Left-Back", "left wing back": "Left-Back",
    "rb": "Right-Back", "right back": "Right-Back", "right-back": "Right-Back",
    "rwb": "Right-Back", "right wing back": "Right-Back",
    "dm": "Defensive Midfield", "cdm": "Defensive Midfield",
    "defensive midfield": "Defensive Midfield",
    "cm": "Central Midfield", "central midfield": "Central Midfield",
    "centre midfield": "Central Midfield", "midfield": "Central Midfield",
    "lm": "Left Midfield", "left midfield": "Left Midfield",
    "rm": "Right Midfield", "right midfield": "Right Midfield",
    "am": "Attacking Midfield", "cam": "Attacking Midfield",
    "attacking midfield": "Attacking Midfield",
    "lw": "Left Winger", "left wing": "Left Winger",
    "left winger": "Left Winger",
    "rw": "Right Winger", "right wing": "Right Winger",
    "right winger": "Right Winger",
    "ss": "Second Striker", "second striker": "Second Striker",
    "cf": "Centre-Forward", "st": "Centre-Forward",
    "centre forward": "Centre-Forward", "center forward": "Centre-Forward",
    "centre-forward": "Centre-Forward", "striker": "Centre-Forward",
}

# Only a broad line is known: put them centrally in that line, and don't
# claim a detailed position.
BROAD = {
    "d": "Centre-Back", "defender": "Centre-Back",
    "m": "Central Midfield", "midfielder": "Central Midfield",
    "f": "Centre-Forward", "a": "Centre-Forward",
    "forward": "Centre-Forward", "attacker": "Centre-Forward",
}


def team_name(name):

    name = " ".join((name or "").split())

    if name in TEAM_NAMES:
        return TEAM_NAMES[name]

    if name.endswith(" FC"):
        name = name[:-3]
    if name.startswith("AFC "):
        name = name[4:]

    return TEAM_NAMES.get(name, name)


def plain(name):
    """Lower case, no accents or punctuation: "Mesut Özil" -> "mesut ozil"."""

    name = unicodedata.normalize("NFKD", name or "")
    name = "".join(c for c in name if not unicodedata.combining(c))
    name = "".join(c if c.isalnum() else " " for c in name.lower())

    return " ".join(name.split())


def number(value):

    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def read_position(value):
    """
    Returns (layout name, detailed?) for a position cell.
    Unknown or blank positions count as a broad midfielder.
    """

    key = " ".join((value or "").strip().lower().replace("_", " ").split())

    if key in POSITIONS:
        return POSITIONS[key], True

    return BROAD.get(key, "Central Midfield"), False


def kickoff(value):

    value = (value or "").strip()

    if len(value) == 10:
        return f"{value}T15:00:00+00:00"

    return value


# ---------------------------------------------------------------------------
# Reading the CSV
# ---------------------------------------------------------------------------

def read_matches(path):
    """Group the CSV rows into matches, in date order."""

    if not os.path.exists(path):
        raise SystemExit(f"Can't find {path}")

    matches = OrderedDict()

    with open(path, newline="", encoding="utf-8-sig") as handle:

        for row in csv.DictReader(handle):

            ref = (row.get("match_ref") or "").strip()

            if not ref:
                continue

            match = matches.get(ref)

            if match is None:
                match = matches[ref] = {
                    "ref": ref,
                    "season": number(row.get("season")),
                    "kickoff": kickoff(row.get("date")),
                    "home": team_name(row.get("home_team")),
                    "away": team_name(row.get("away_team")),
                    "home_goals": number(row.get("home_goals")),
                    "away_goals": number(row.get("away_goals")),
                    "home_formation": (row.get("home_formation") or "").strip() or None,
                    "away_formation": (row.get("away_formation") or "").strip() or None,
                    "venue": (row.get("venue") or "").strip() or None,
                    "players": {"home": [], "away": []},
                }

            side = (row.get("side") or "").strip().lower()

            if side not in ("home", "away") or not (row.get("player") or "").strip():
                continue

            position, detailed = read_position(row.get("position"))

            match["players"][side].append({
                "ref": (row.get("player_ref") or "").strip(),
                "name": row["player"].strip(),
                "nationality": (row.get("nationality") or "").strip() or None,
                "is_starter": number(row.get("is_starter")) == 1,
                "order": number(row.get("order")) or 0,
                "number": number(row.get("shirt_number")),
                "position": position,
                "detailed": detailed,
            })

    result = list(matches.values())

    for match in result:
        for side in ("home", "away"):
            match["players"][side].sort(
                key=lambda p: (not p["is_starter"], p["order"])
            )

    result.sort(key=lambda m: (m["kickoff"], m["home"]))

    return result


def playable(match):

    for side in ("home", "away"):
        starters = [p for p in match["players"][side] if p["is_starter"]]
        if len(starters) != 11:
            return False
        if sum(p["position"] == "Goalkeeper" for p in starters) != 1:
            return False

    return True


# ---------------------------------------------------------------------------
# Writing to the database
# ---------------------------------------------------------------------------

def remove_previous(conn):

    ids = [
        row["entity_id"]
        for row in conn.execute(
            "SELECT entity_id FROM external_ids "
            "WHERE entity_type = 'match' AND source = ?",
            (SOURCE,)
        )
    ]

    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ",".join("?" * len(chunk))
        conn.execute(f"DELETE FROM lineups WHERE match_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM matches WHERE id IN ({marks})", chunk)

    conn.execute(
        "DELETE FROM external_ids WHERE entity_type = 'match' AND source = ?",
        (SOURCE,)
    )
    conn.execute("DELETE FROM seasons_loaded WHERE source = ?", (SOURCE,))


def player_finder(conn):
    """
    The same provider id always maps to the same player. A new provider
    id reuses a player we already have when exactly one has the same
    name (so someone like Frank Lampard is one player across 2000 and
    2013), otherwise a new player is created.
    """

    by_name = defaultdict(set)

    for row in conn.execute("SELECT id, name FROM players"):
        by_name[plain(row["name"])].add(row["id"])

    def find(player):

        ref = player["ref"] or f"name:{plain(player['name'])}"

        row = conn.execute(
            "SELECT entity_id FROM external_ids "
            "WHERE entity_type = 'player' AND source = ? AND external_id = ?",
            (SOURCE, ref)
        ).fetchone()

        if row:
            player_id = row["entity_id"]
        else:
            same = by_name.get(plain(player["name"]), set())

            if len(same) == 1:
                player_id = next(iter(same))
            else:
                player_id = conn.execute(
                    "INSERT INTO players (name) VALUES (?)",
                    (player["name"],)
                ).lastrowid
                by_name[plain(player["name"])].add(player_id)

            conn.execute(
                "INSERT INTO external_ids VALUES ('player', ?, ?, ?)",
                (SOURCE, ref, player_id)
            )

        if player["nationality"]:
            conn.execute(
                "UPDATE players SET nationality = ? "
                "WHERE id = ? AND (nationality IS NULL OR nationality = '')",
                (player["nationality"], player_id)
            )

        return player_id

    return find


def team_id_for(conn, name):

    row = conn.execute("SELECT id FROM teams WHERE name = ?", (name,)).fetchone()

    if row:
        return row["id"]

    return conn.execute("INSERT INTO teams (name) VALUES (?)", (name,)).lastrowid


def add_matches(conn, matches):

    database.add_nationality_column(conn)
    remove_previous(conn)

    find_player = player_finder(conn)
    loaded = set()

    for match in matches:

        if not (FIRST_SEASON <= (match["season"] or 0) <= LAST_SEASON):
            continue

        ok = playable(match)

        home_id = team_id_for(conn, match["home"])
        away_id = team_id_for(conn, match["away"])

        match_id = conn.execute(
            "INSERT INTO matches (season, round, kickoff, venue, home_team_id, "
            "away_team_id, home_goals, away_goals, home_formation, "
            "away_formation, status, source, lineup_status) "
            "VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, 'FT', ?, ?)",
            (
                match["season"], match["kickoff"], match["venue"],
                home_id, away_id, match["home_goals"], match["away_goals"],
                match["home_formation"], match["away_formation"], SOURCE,
                "complete" if ok else "missing",
            )
        ).lastrowid

        conn.execute(
            "INSERT INTO external_ids VALUES ('match', ?, ?, ?)",
            (SOURCE, match["ref"], match_id)
        )

        loaded.add(match["season"])

        if not ok:
            continue

        for side, team_id in (("home", home_id), ("away", away_id)):

            players = match["players"][side]
            starters = [p for p in players if p["is_starter"]]
            grids = layout(starters, match[f"{side}_formation"])
            grid_of = {id(p): g for p, g in zip(starters, grids)}

            for order, player in enumerate(players):

                player_id = find_player(player)

                conn.execute(
                    "INSERT OR IGNORE INTO lineups (match_id, team_id, "
                    "player_id, is_starter, sort_order, grid, position, "
                    "detail, shirt_number) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        match_id, team_id, player_id,
                        1 if player["is_starter"] else 0, order,
                        grid_of.get(id(player)),
                        letter(player["position"]),
                        SHORT[player["position"]] if player["detailed"] else None,
                        player["number"],
                    )
                )

    now = datetime.now(timezone.utc).isoformat()

    for season in sorted(loaded):
        conn.execute(
            "INSERT OR REPLACE INTO seasons_loaded VALUES (?, ?, ?)",
            (SOURCE, season, now)
        )


# ---------------------------------------------------------------------------
# Coverage report
# ---------------------------------------------------------------------------

def coverage(matches):
    """Per season: matches, playable, with shirt numbers, with sides."""

    report = OrderedDict()

    for season in range(FIRST_SEASON, LAST_SEASON + 1):
        report[season] = defaultdict(int)

    for match in matches:

        season = match["season"]

        if season not in report:
            continue

        stats = report[season]
        stats["matches"] += 1

        if not playable(match):
            continue

        stats["playable"] += 1

        starters = [
            p for side in ("home", "away")
            for p in match["players"][side] if p["is_starter"]
        ]

        if all(p["number"] is not None for p in starters):
            stats["numbers"] += 1

        if all(p["detailed"] for p in starters):
            stats["positions"] += 1

        if any(not p["is_starter"] for side in ("home", "away")
               for p in match["players"][side]):
            stats["bench"] += 1

        if match["home_formation"] and match["away_formation"]:
            stats["formations"] += 1

    return report


def print_coverage(report):

    print("Season    Matches  Playable  Shirt nos  Positions  Bench  Formations")

    for season, stats in report.items():
        print(
            f"{season}/{str(season + 1)[2:]}   "
            f"{stats['matches']:>7}  {stats['playable']:>8}  "
            f"{stats['numbers']:>9}  {stats['positions']:>9}  "
            f"{stats['bench']:>5}  {stats['formations']:>10}"
        )

    print(
        "\nA full season is 380 matches. Playable = both XIs complete. "
        "Positions = every starter has a detailed position (LB, RW...), "
        "so the pitch knows left from right."
    )


def main():

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("csv", help="lineups CSV (see the columns above)")
    parser.add_argument("--db", default=database.DB_PATH)
    parser.add_argument(
        "--dry-run", action="store_true",
        help="only report what the file covers; change nothing"
    )
    args = parser.parse_args()

    matches = read_matches(args.csv)
    print_coverage(coverage(matches))

    if args.dry_run:
        return

    if os.path.exists(args.db):
        backup = args.db + ".before-history"
        shutil.copyfile(args.db, backup)
        print(f"\nBacked up the database to {backup}")

    conn = database.connect(args.db)
    database.init_db(conn)

    try:
        add_matches(conn, matches)
        conn.commit()
    finally:
        conn.close()

    print(f"Added {FIRST_SEASON}/{FIRST_SEASON + 1 - 2000:02d} to "
          f"{LAST_SEASON}/{LAST_SEASON + 1 - 2000:02d} to {args.db}")


if __name__ == "__main__":
    main()
