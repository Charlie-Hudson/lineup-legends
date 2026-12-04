"""
Build the Lineup Legends match database from transfermarkt-datasets.

    python scripts/import_transfermarkt.py                  # download and build
    python scripts/import_transfermarkt.py --data-dir dl    # reuse files already in dl/
    python scripts/import_transfermarkt.py --db other.db    # write somewhere else
    python scripts/import_transfermarkt.py --kaggle database.sqlite
        # also add 2008/09 to 2012/13 from the Kaggle European Soccer
        # Database (see scripts/import_kaggle.py)
    python scripts/import_transfermarkt.py --nationalities-only
        # only add players' nationalities (for hints) to the existing
        # database; matches and lineups are left exactly as they are

transfermarkt-datasets (https://github.com/dcaribou/transfermarkt-datasets)
is a free, CC0-licensed dataset of Transfermarkt data. Every lineup there
records the position each player had in that match (Left-Back, Right
Winger, Centre-Forward...), so the pitch can put players on the right side
for every season.

Each run rebuilds the database from scratch, so it is safe to run again
whenever the dataset is updated. Commit data/lineup_legends.db afterwards
so the live site gets the new matches.
"""

import argparse
import csv
import gzip
import os
import re
import shutil
import sys
import tempfile
import urllib.request

from datetime import datetime, timezone

sys.path.insert(
    0,
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import database  # noqa: E402
import import_kaggle  # noqa: E402

# Some antivirus tools (e.g. Norton) re-sign HTTPS traffic with their own
# certificate. truststore makes Python trust the Windows/macOS certificate
# store, which includes it. Optional: pip install truststore
try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

SOURCE = "transfermarkt"
BASE_URL = "https://pub-e682421888d945d684bcae8890b0ec20.r2.dev/data"
FILES = ["games.csv.gz", "game_lineups.csv.gz", "players.csv.gz"]
PREMIER_LEAGUE = "GB1"

# Transfermarkt's club names, mapped to the short names the game uses
# (team colours and Big Six mode are keyed on these).
TEAM_NAMES = {
    "AFC Bournemouth": "Bournemouth",
    "Arsenal FC": "Arsenal",
    "Brentford FC": "Brentford",
    "Brighton & Hove Albion": "Brighton",
    "Burnley FC": "Burnley",
    "Cardiff City": "Cardiff",
    "Chelsea FC": "Chelsea",
    "Everton FC": "Everton",
    "Fulham FC": "Fulham",
    "Huddersfield Town": "Huddersfield",
    "Ipswich Town": "Ipswich",
    "Leeds United": "Leeds",
    "Leicester City": "Leicester",
    "Liverpool FC": "Liverpool",
    "Luton Town": "Luton",
    "Middlesbrough FC": "Middlesbrough",
    "Newcastle United": "Newcastle",
    "Norwich City": "Norwich",
    "Queens Park Rangers": "QPR",
    "Reading FC": "Reading",
    "Southampton FC": "Southampton",
    "Sunderland AFC": "Sunderland",
    "Swansea City": "Swansea",
    "Tottenham Hotspur": "Tottenham",
    "Watford FC": "Watford",
    "West Bromwich Albion": "West Brom",
    "West Ham United": "West Ham",
    "Wigan Athletic": "Wigan",
    "Wolverhampton Wanderers": "Wolves",
}

# How far up the pitch each position plays (0 = goalkeeper) and which
# side it is on (-1 left, 0 centre, 1 right).
DEPTH = {
    "Goalkeeper": 0,
    "Centre-Back": 1,
    "Left-Back": 1,
    "Right-Back": 1,
    "Defensive Midfield": 2,
    "Central Midfield": 3,
    "Left Midfield": 3,
    "Right Midfield": 3,
    "Attacking Midfield": 4,
    "Left Winger": 4.5,
    "Right Winger": 4.5,
    "Second Striker": 5,
    "Centre-Forward": 6,
}

# Short labels stored with each player
SHORT = {
    "Goalkeeper": "GK",
    "Centre-Back": "CB",
    "Left-Back": "LB",
    "Right-Back": "RB",
    "Defensive Midfield": "DM",
    "Central Midfield": "CM",
    "Left Midfield": "LM",
    "Right Midfield": "RM",
    "Attacking Midfield": "AM",
    "Left Winger": "LW",
    "Right Winger": "RW",
    "Second Striker": "SS",
    "Centre-Forward": "CF",
}


def clean_position(position):

    position = (position or "").strip()

    if position.lower() == "midfield":
        return "Central Midfield"

    return position if position in DEPTH else "Central Midfield"


def side(position):

    if position.startswith("Left"):
        return -1

    if position.startswith("Right"):
        return 1

    return 0


def letter(position):

    depth = DEPTH[position]

    if depth == 0:
        return "G"
    if depth == 1:
        return "D"
    if depth <= 4:
        return "M"
    return "F"


def clean_formation(formation):
    """
    "4-3-3 Attacking" -> "4-3-3", "4-4-2 Diamond" -> "4-1-2-1-2".
    Returns None if there is no usable formation.
    """

    if not formation:
        return None

    numbers = re.findall(r"\d+", formation.split(" ")[0])

    if not numbers:
        return None

    if "diamond" in formation.lower():
        # The 4 in midfield is really holding, two wide, one at the tip
        for index in range(1, len(numbers)):
            if numbers[index] == "4":
                numbers[index:index + 1] = ["1", "2", "1"]
                break

    return "-".join(numbers)


def layout(starters, formation):
    """
    Give each starter a grid "row:col". Row 1 is the goalkeeper; columns
    run from the team's left (1) to its right.

    Players are sorted from the back to the front by their position that
    day, with central players before wide ones at the same depth (so in a
    back three the wing-backs move up into midfield), then the sorted list
    is cut into the formation's rows. Within a row, left comes before right.
    """

    order = sorted(
        range(len(starters)),
        key=lambda i: (
            DEPTH[starters[i]["position"]],
            abs(side(starters[i]["position"])),
            i
        )
    )

    sizes = None

    if formation:
        sizes = [1] + [int(n) for n in formation.split("-")]
        if sum(sizes) != len(starters) or 0 in sizes:
            sizes = None

    if sizes is None:
        # Fall back to goalkeeper / defenders / midfielders / forwards
        counts = {}
        for i in order:
            band = "GDMF".index(letter(starters[i]["position"]))
            counts[band] = counts.get(band, 0) + 1
        sizes = [counts[band] for band in sorted(counts)]

    grids = [None] * len(starters)
    position = 0

    for row, size in enumerate(sizes, start=1):

        in_row = order[position:position + size]
        position += size

        in_row.sort(key=lambda i: (side(starters[i]["position"]), i))

        for col, i in enumerate(in_row, start=1):
            grids[i] = f"{row}:{col}"

    return grids


def download(data_dir, files=FILES):

    for name in files:

        target = os.path.join(data_dir, name)

        if os.path.exists(target):
            print(f"Using {target}")
            continue

        print(f"Downloading {name}...")

        with urllib.request.urlopen(f"{BASE_URL}/{name}", timeout=120) as response:
            with open(target + ".part", "wb") as out:
                shutil.copyfileobj(response, out)

        os.replace(target + ".part", target)


def read_csv(path):

    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        yield from csv.DictReader(handle)


def build(conn, data_dir, competition_id=PREMIER_LEAGUE,
          competition="Premier League", team_names=TEAM_NAMES):

    games = [
        row for row in read_csv(os.path.join(data_dir, "games.csv.gz"))
        if row["competition_id"] == competition_id
    ]

    def team_name(name):
        return team_names.get(name, name)

    # Stable order, so ids come out the same on every rebuild
    games.sort(key=lambda g: (g["date"], team_name(g["home_club_name"])))

    game_ids = {g["game_id"] for g in games}

    lineups = {}

    for row in read_csv(os.path.join(data_dir, "game_lineups.csv.gz")):
        if row["game_id"] in game_ids:
            lineups.setdefault(
                (row["game_id"], row["club_id"]), []
            ).append(row)

    complete = 0

    for game in games:

        home_formation = clean_formation(game["home_club_formation"])
        away_formation = clean_formation(game["away_club_formation"])

        home_id = database.get_or_create(
            conn, "team", SOURCE, game["home_club_id"],
            team_name(game["home_club_name"])
        )
        away_id = database.get_or_create(
            conn, "team", SOURCE, game["away_club_id"],
            team_name(game["away_club_name"])
        )

        sides = []

        for club_id, team_id, formation in (
            (game["home_club_id"], home_id, home_formation),
            (game["away_club_id"], away_id, away_formation),
        ):
            rows = lineups.get((game["game_id"], club_id), [])
            starters = [
                {**r, "position": clean_position(r["position"])}
                for r in rows if r["type"] == "starting_lineup"
            ]
            subs = [r for r in rows if r["type"] == "substitutes"]
            sides.append((team_id, formation, starters, subs))

        has_lineups = all(len(s[2]) == 11 for s in sides)

        match_id = conn.execute(
            "INSERT INTO matches (competition, season, round, kickoff, "
            "venue, home_team_id, away_team_id, home_goals, away_goals, "
            "home_formation, away_formation, status, source, lineup_status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'FT', ?, ?)",
            (
                competition,
                int(game["season"]),
                game["round"],
                game["date"],
                game["stadium"] or None,
                home_id,
                away_id,
                int(game["home_club_goals"]),
                int(game["away_club_goals"]),
                home_formation,
                away_formation,
                SOURCE,
                "complete" if has_lineups else "missing"
            )
        ).lastrowid

        conn.execute(
            "INSERT INTO external_ids VALUES ('match', ?, ?, ?)",
            (SOURCE, game["game_id"], match_id)
        )

        if not has_lineups:
            continue

        complete += 1

        for team_id, formation, starters, subs in sides:

            grids = layout(starters, formation)

            for order, (player, grid) in enumerate(zip(starters, grids)):
                add_player(conn, match_id, team_id, player, 1, order, grid)

            for order, player in enumerate(subs):
                add_player(conn, match_id, team_id, player, 0, order, None)

    fill_nationalities(conn, data_dir)

    seasons = sorted({int(g["season"]) for g in games})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    conn.executemany(
        "INSERT INTO seasons_loaded VALUES (?, ?, ?)",
        [(SOURCE, season, now) for season in seasons]
    )

    conn.commit()

    return len(games), complete


def fill_nationalities(conn, data_dir):
    """
    Store each player's nationality (their first citizenship on
    Transfermarkt), used for the nationality hint. Returns how many
    players got one.
    """

    database.add_nationality_column(conn)

    ours = {
        row["external_id"]: row["entity_id"]
        for row in conn.execute(
            "SELECT external_id, entity_id FROM external_ids "
            "WHERE entity_type = 'player' AND source = ?",
            (SOURCE,)
        )
    }

    updates = []

    for row in read_csv(os.path.join(data_dir, "players.csv.gz")):

        player_id = ours.get(row["player_id"])
        # A few players have no citizenship on record: fall back to
        # the country they were born in.
        country = (
            (row.get("country_of_citizenship") or "").strip() or
            (row.get("country_of_birth") or "").strip()
        )

        if player_id is not None and country:
            updates.append((country, player_id))

    conn.executemany(
        "UPDATE players SET nationality = ? WHERE id = ?",
        updates
    )

    conn.commit()

    return len(updates), len(ours)


def add_player(conn, match_id, team_id, row, is_starter, order, grid):

    player_id = database.get_or_create(
        conn, "player", SOURCE, row["player_id"], row["player_name"]
    )

    position = clean_position(row["position"])

    try:
        number = int(row["number"])
    except (TypeError, ValueError):
        number = None

    conn.execute(
        "INSERT OR IGNORE INTO lineups (match_id, team_id, player_id, "
        "is_starter, sort_order, grid, position, detail, shirt_number) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            match_id, team_id, player_id, is_starter, order, grid,
            letter(position), SHORT[position], number
        )
    )


def print_summary(conn):

    rows = conn.execute(
        "SELECT season, COUNT(*) AS games, "
        "SUM(lineup_status = 'complete') AS playable "
        "FROM matches GROUP BY season ORDER BY season"
    ).fetchall()

    print(f"\n{'Season':<9}{'Matches':>8}{'Lineups':>9}")

    for row in rows:
        label = f"{row['season']}/{str(row['season'] + 1)[-2:]}"
        print(f"{label:<9}{row['games']:>8}{row['playable']:>9}")


def main():

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", default=database.DB_PATH)
    parser.add_argument(
        "--data-dir",
        help="folder for the downloaded CSV files (default: a temp folder)"
    )
    parser.add_argument(
        "--kaggle",
        help="Kaggle European Soccer Database file (database.sqlite), "
             "to add 2008/09 to 2012/13"
    )
    parser.add_argument(
        "--nationalities-only",
        action="store_true",
        help="only add nationalities to the existing database"
    )
    args = parser.parse_args()

    data_dir = args.data_dir or tempfile.mkdtemp(prefix="transfermarkt-")
    os.makedirs(data_dir, exist_ok=True)

    if args.nationalities_only:
        download(data_dir, ["players.csv.gz"])
        conn = database.connect(args.db)
        found, total = fill_nationalities(conn, data_dir)
        conn.execute("VACUUM")
        conn.close()
        print(f"{found} of {total} players have a nationality.")
        print(f"Saved to {args.db}")
        if not args.data_dir:
            shutil.rmtree(data_dir, ignore_errors=True)
        return

    download(data_dir)

    # Build into a new file, then swap it in, so a failed run never
    # leaves a half-built database behind.
    building = args.db + ".building"

    if os.path.exists(building):
        os.remove(building)

    conn = database.connect(building)
    database.init_db(conn)

    total, complete = build(conn, data_dir)

    if args.kaggle:
        try:
            import_kaggle.run(conn, args.kaggle)
        except import_kaggle.CheckFailed as error:
            conn.close()
            os.remove(building)
            raise SystemExit(f"\n{error}")
        total, complete = conn.execute(
            "SELECT COUNT(*), SUM(lineup_status = 'complete') FROM matches"
        ).fetchone()

    import_kaggle.report_nationalities(conn, data_dir, args.kaggle)

    print_summary(conn)
    conn.execute("VACUUM")
    conn.close()

    os.replace(building, args.db)

    print(f"\n{complete} of {total} matches have full lineups.")
    print(f"Saved to {args.db}")

    if not args.data_dir:
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
