"""
Add Premier League seasons 2008/09 to 2012/13 from the Kaggle "European
Soccer Database" to the Lineup Legends match database.

    python scripts/import_kaggle.py path/to/database.sqlite
    python scripts/import_kaggle.py path/to/database.sqlite --check-only

The Kaggle file (https://www.kaggle.com/datasets/hugomathien/soccer) is
licensed ODbL 1.0: free to use, including commercially, as long as the
game credits it. It has starting lineups (no substitutes) for 2008/09 to
2015/16. Instead of position names it gives each player an X/Y spot on a
grid: Y runs from the goalkeeper (1) up to the strikers, X runs across
the pitch.

Before anything is written, the script compares Kaggle's spots with the
positions Transfermarkt gives for the seasons both sources cover
(2013/14 to 2015/16): which way X runs (is a left back on the low or high
side?) and how often both sources agree. If they don't agree well enough
it stops and changes nothing, so the old left/right bug can't come back.

Run it after scripts/import_transfermarkt.py (or pass --kaggle to that
script, which runs this step at the end of every rebuild). Running it
again replaces what it added before. Commit data/lineup_legends.db
afterwards so the live site gets the new matches.
"""

import argparse
import os
import shutil
import sqlite3
import sys
import unicodedata

from datetime import date, datetime, timezone

sys.path.insert(
    0,
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)

import database  # noqa: E402

SOURCE = "kaggle"
LEAGUE_NAME = "England Premier League"

# Seasons taken from Kaggle. 2013/14 onward comes from Transfermarkt,
# which has substitutes, shirt numbers and named positions.
FIRST_SEASON = 2008
LAST_SEASON = 2012

# Seasons used to check Kaggle's positions against Transfermarkt's
CHECK_SEASONS = (2013, 2014, 2015)

# Stop unless at least this share of left/right pairs agree with
# Transfermarkt once the direction of X is known.
MIN_SIDE_AGREEMENT = 0.85

# Kaggle's club names, mapped to the short names the game uses. Names
# not listed are used as they are.
TEAM_NAMES = {
    "Birmingham City": "Birmingham",
    "Blackburn Rovers": "Blackburn",
    "Bolton Wanderers": "Bolton",
    "Brighton & Hove Albion": "Brighton",
    "Cardiff City": "Cardiff",
    "Leicester City": "Leicester",
    "Newcastle United": "Newcastle",
    "Norwich City": "Norwich",
    "Queens Park Rangers": "QPR",
    "Swansea City": "Swansea",
    "Tottenham Hotspur": "Tottenham",
    "West Bromwich Albion": "West Brom",
    "West Ham United": "West Ham",
    "Wigan Athletic": "Wigan",
    "Wolverhampton Wanderers": "Wolves",
}


class CheckFailed(Exception):
    pass


def team_name(name):

    name = (name or "").strip()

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


# ---------------------------------------------------------------------------
# Reading the Kaggle file
# ---------------------------------------------------------------------------

def read_kaggle(path, seasons, league=LEAGUE_NAME):
    """
    Premier League matches from the Kaggle file for the given seasons
    (starting years). Each match has both teams' starters as
    {"id", "name", "x", "y"}, or None for a side with gaps.
    """

    if not os.path.exists(path):
        raise SystemExit(f"Can't find {path}")

    source = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row

    league_row = source.execute(
        "SELECT id FROM League WHERE name = ?", (league,)
    ).fetchone()

    if not league_row:
        raise SystemExit(f"No '{league}' in {path}. Is it the right file?")

    teams = {
        row["team_api_id"]: row["team_long_name"]
        for row in source.execute("SELECT team_api_id, team_long_name FROM Team")
    }

    players = {
        row["player_api_id"]: row["player_name"]
        for row in source.execute("SELECT player_api_id, player_name FROM Player")
    }

    labels = [f"{s}/{s + 1}" for s in seasons]
    marks = ",".join("?" * len(labels))

    rows = source.execute(
        f"SELECT * FROM Match WHERE league_id = ? AND season IN ({marks}) "
        "ORDER BY date, match_api_id",
        [league_row["id"]] + labels
    ).fetchall()

    source.close()

    matches = []

    for row in rows:

        sides = []

        for prefix in ("home", "away"):

            starters = []

            for slot in range(1, 12):
                player_id = number(row[f"{prefix}_player_{slot}"])
                x = number(row[f"{prefix}_player_X{slot}"])
                y = number(row[f"{prefix}_player_Y{slot}"])

                if player_id is None or x is None or y is None:
                    starters = None
                    break

                starters.append({
                    "id": player_id,
                    "name": players.get(player_id, ""),
                    "x": x,
                    "y": y,
                })

            if starters and len({p["id"] for p in starters}) != 11:
                starters = None

            sides.append(starters)

        matches.append({
            "api_id": row["match_api_id"],
            "season": int(row["season"][:4]),
            "stage": row["stage"],
            "date": row["date"][:10],
            "home": team_name(teams.get(row["home_team_api_id"])),
            "away": team_name(teams.get(row["away_team_api_id"])),
            "home_goals": number(row["home_team_goal"]),
            "away_goals": number(row["away_team_goal"]),
            "home_starters": sides[0],
            "away_starters": sides[1],
        })

    return matches


# ---------------------------------------------------------------------------
# Turning X/Y spots into rows, columns and positions
# ---------------------------------------------------------------------------

def shape(starters, left_is_low_x=True):
    """
    Work out each starter's grid ("row:col", row 1 = goalkeeper, column 1
    = the team's left), position letter (G/D/M/F) and position that day
    (GK, LB, CB...), plus the formation. Returns (players, formation),
    where players is a list of (starter, grid, letter, detail) in pitch
    order, back to front and left to right.
    """

    keeper = min(range(len(starters)), key=lambda i: (starters[i]["y"], i))

    outfield_ys = sorted({
        p["y"] for i, p in enumerate(starters) if i != keeper
    })

    rows = [[keeper]] + [
        [
            i for i, p in enumerate(starters)
            if i != keeper and p["y"] == y
        ]
        for y in outfield_ys
    ]

    for row in rows:
        row.sort(
            key=lambda i: (
                starters[i]["x"] if left_is_low_x else -starters[i]["x"],
                i
            )
        )

    lines = row_letters(len(rows))
    formation = "-".join(str(len(row)) for row in rows[1:])

    placed = []

    for row_number, (row, line) in enumerate(zip(rows, lines), start=1):

        details = row_details(line, len(row), lines, row_number - 1)

        for col, (i, detail) in enumerate(zip(row, details), start=1):
            placed.append((starters[i], f"{row_number}:{col}", line, detail))

    return placed, formation


def row_letters(count):
    """Goalkeeper, defenders at the back, forwards up top, midfield between."""

    if count == 1:
        return ["G"]

    if count == 2:
        return ["G", "D"]

    if count == 3:
        return ["G", "D", "M"]

    return ["G", "D"] + ["M"] * (count - 3) + ["F"]


def row_details(line, size, lines, index):

    def wide(left, middle, right):
        if size >= 3:
            return [left] + [middle] * (size - 2) + [right]
        return [middle] * size

    if line == "G":
        return ["GK"] * size

    if line == "D":
        if size >= 4:
            return wide("LB", "CB", "RB")
        return ["CB"] * size

    if line == "F":
        if size == 3:
            return ["LW", "CF", "RW"]
        return ["CF"] * size

    midfield = [i for i, l in enumerate(lines) if l == "M"]

    if len(midfield) == 1:
        return wide("LM", "CM", "RM") if size >= 4 else ["CM"] * size

    if index == midfield[0]:
        return ["DM"] * size if size <= 2 else wide("LM", "CM", "RM")

    if index == midfield[-1]:
        return wide("LW", "AM", "RW")

    return wide("LM", "CM", "RM")


# ---------------------------------------------------------------------------
# Checking Kaggle against Transfermarkt
# ---------------------------------------------------------------------------

def find_match(conn, day, home, away):
    """Our match id for a date and teams (dates can be a day apart)."""

    rows = conn.execute(
        "SELECT m.id, m.kickoff FROM matches m "
        "JOIN teams h ON h.id = m.home_team_id "
        "JOIN teams a ON a.id = m.away_team_id "
        "WHERE h.name = ? AND a.name = ?",
        (home, away)
    ).fetchall()

    day = date.fromisoformat(day)

    for row in rows:
        if abs((date.fromisoformat(row["kickoff"][:10]) - day).days) <= 1:
            return row["id"]

    return None


def pair_players(theirs, ours):
    """
    Match Kaggle starters to our starters by name: full name first, then
    surname when only one player in the lineup has it.
    """

    by_name = {}
    by_surname = {}

    for row in ours:
        key = plain(row["name"])
        by_name.setdefault(key, []).append(row)
        if key:
            by_surname.setdefault(key.split()[-1], []).append(row)

    pairs = []

    for player in theirs:
        key = plain(player["name"])
        found = by_name.get(key) or []

        if len(found) != 1 and key:
            found = by_surname.get(key.split()[-1]) or []

        if len(found) == 1:
            pairs.append((player, found[0]))

    return pairs


def learn_team_names(conn, matches):
    """
    Kaggle and Transfermarkt spell clubs differently ("Real Madrid CF" v
    "Real Madrid"). For the seasons both have, line up fixtures played on
    the same day and see which of our names each Kaggle name keeps
    meeting. Returns {kaggle name: our name}.
    """

    by_day = {}

    for row in conn.execute(
        "SELECT m.kickoff, h.name AS home, a.name AS away FROM matches m "
        "JOIN teams h ON h.id = m.home_team_id "
        "JOIN teams a ON a.id = m.away_team_id"
    ):
        by_day.setdefault(row["kickoff"][:10], []).append(
            (row["home"], row["away"])
        )

    votes = {}

    for match in matches:

        day = date.fromisoformat(match["date"])

        for shift in (-1, 0, 1):
            other = (day.toordinal() + shift)
            for home, away in by_day.get(
                date.fromordinal(other).isoformat(), []
            ):
                for theirs, ours in (
                    (match["home"], home), (match["away"], away)
                ):
                    key = (theirs, ours)
                    votes[key] = votes.get(key, 0) + 1

    best = {}

    for (theirs, ours), count in votes.items():
        if count > best.get(theirs, (None, 0))[1]:
            best[theirs] = (ours, count)

    # A real pairing meets dozens of times a season; chance pairings
    # on a busy day only a few times.
    return {
        theirs: ours
        for theirs, (ours, count) in best.items()
        if count >= 10
    }


def rename(matches, names):

    for match in matches:
        match["home"] = names.get(match["home"], match["home"])
        match["away"] = names.get(match["away"], match["away"])

    return matches


def check_positions(conn, kaggle_path, league=LEAGUE_NAME):
    """
    Compare Kaggle's X/Y spots with Transfermarkt's named positions for
    the seasons both have. Returns which way Kaggle's X runs and the
    club names learned from shared fixtures, and prints how well they
    agree. Raises CheckFailed if they don't agree enough.
    """

    # The last Kaggle season also helps learn names: Transfermarkt has
    # its fixtures, just not its lineups.
    matches = read_kaggle(
        kaggle_path, (LAST_SEASON,) + CHECK_SEASONS, league
    )
    names = learn_team_names(conn, matches)
    rename(matches, names)

    low_x_left = 0      # left player has the lower X
    low_x_right = 0     # right player has the lower X
    lines_same = 0
    lines_total = 0
    compared = 0

    for match in matches:

        match_id = find_match(conn, match["date"], match["home"], match["away"])

        if match_id is None:
            continue

        for side in ("home", "away"):

            starters = match[f"{side}_starters"]

            if not starters:
                continue

            ours = conn.execute(
                "SELECT p.name, l.position, l.detail FROM lineups l "
                "JOIN players p ON p.id = l.player_id "
                "JOIN matches m ON m.id = l.match_id "
                "JOIN teams t ON t.id = l.team_id "
                "WHERE l.match_id = ? AND l.is_starter = 1 AND t.name = ?",
                (match_id, match[side])
            ).fetchall()

            if len(ours) != 11:
                continue

            pairs = pair_players(starters, ours)

            if len(pairs) < 9:
                continue

            compared += 1

            letters = {
                id(player): letter
                for player, _, letter, _ in shape(starters)[0]
            }

            for player, row in pairs:
                lines_total += 1
                lines_same += letters[id(player)] == row["position"]

            # Every left-sided player against every right-sided player
            # in the same line (LB v RB, LM v RM, LW v RW)
            for left, left_row in pairs:
                for right, right_row in pairs:
                    l_detail = left_row["detail"] or ""
                    r_detail = right_row["detail"] or ""
                    if (
                        l_detail.startswith("L") and
                        r_detail == "R" + l_detail[1:] and
                        left["x"] != right["x"]
                    ):
                        if left["x"] < right["x"]:
                            low_x_left += 1
                        else:
                            low_x_right += 1

    pairs_total = low_x_left + low_x_right

    print(f"Checked {compared} team lineups from 2013/14 to 2015/16 "
          "against Transfermarkt.")

    if compared < 100 or pairs_total < 100:
        raise CheckFailed(
            "Too few lineups matched Transfermarkt to check positions. "
            "Run scripts/import_transfermarkt.py first."
        )

    left_is_low_x = low_x_left >= low_x_right
    agreement = max(low_x_left, low_x_right) / pairs_total
    line_agreement = lines_same / lines_total if lines_total else 0

    print(f"Left/right: {agreement:.0%} of {pairs_total} left/right pairs "
          f"agree (left is the {'low' if left_is_low_x else 'high'} X side).")
    print(f"Defence/midfield/attack: {line_agreement:.0%} of "
          f"{lines_total} players agree.")

    if agreement < MIN_SIDE_AGREEMENT:
        raise CheckFailed(
            f"Only {agreement:.0%} of left/right pairs agree (need "
            f"{MIN_SIDE_AGREEMENT:.0%}), so Kaggle's sides can't be trusted. "
            "Nothing was changed."
        )

    return left_is_low_x, names


# ---------------------------------------------------------------------------
# Writing to our database
# ---------------------------------------------------------------------------

def remove_previous(conn):
    """Undo an earlier run of this script, so it can run again cleanly."""

    filled = [
        row["entity_id"]
        for row in conn.execute(
            "SELECT entity_id FROM external_ids "
            "WHERE entity_type = 'match' AND source = ?",
            (SOURCE,)
        )
    ]

    for match_id in filled:
        conn.execute("DELETE FROM lineups WHERE match_id = ?", (match_id,))

    conn.execute(
        "UPDATE matches SET lineup_status = 'missing', "
        "home_formation = NULL, away_formation = NULL "
        "WHERE source != ? AND id IN (SELECT entity_id FROM external_ids "
        "WHERE entity_type = 'match' AND source = ?)",
        (SOURCE, SOURCE)
    )
    conn.execute("DELETE FROM matches WHERE source = ?", (SOURCE,))
    conn.execute(
        "DELETE FROM external_ids WHERE entity_type = 'match' AND source = ?",
        (SOURCE,)
    )
    conn.execute("DELETE FROM seasons_loaded WHERE source = ?", (SOURCE,))


def player_finder(conn):
    """
    Reuse a player we already have (from Transfermarkt) when exactly one
    has the same name, so they keep their nationality for hints.
    """

    by_name = {}

    for row in conn.execute("SELECT id, name FROM players"):
        by_name.setdefault(plain(row["name"]), set()).add(row["id"])

    def find(player):

        row = conn.execute(
            "SELECT entity_id FROM external_ids "
            "WHERE entity_type = 'player' AND source = ? AND external_id = ?",
            (SOURCE, str(player["id"]))
        ).fetchone()

        if row:
            return row["entity_id"]

        same = by_name.get(plain(player["name"]), set())

        if len(same) == 1:
            player_id = next(iter(same))
        else:
            player_id = conn.execute(
                "INSERT INTO players (name) VALUES (?)",
                (player["name"],)
            ).lastrowid
            by_name.setdefault(plain(player["name"]), set()).add(player_id)

        conn.execute(
            "INSERT INTO external_ids VALUES ('player', ?, ?, ?)",
            (SOURCE, str(player["id"]), player_id)
        )

        return player_id

    return find


def team_id_for(conn, name):

    row = conn.execute("SELECT id FROM teams WHERE name = ?", (name,)).fetchone()

    if row:
        return row["id"]

    return conn.execute("INSERT INTO teams (name) VALUES (?)", (name,)).lastrowid


def add_seasons(conn, kaggle_path, left_is_low_x, names=None,
                league=LEAGUE_NAME, competition="Premier League"):
    """
    Add 2008/09 to 2011/12 as new matches, and fill in the missing
    lineups of 2012/13 (Transfermarkt has those matches but no lineups).
    Returns {season: (matches, playable)}.
    """

    remove_previous(conn)

    find_player = player_finder(conn)
    known_teams = {row["name"] for row in conn.execute("SELECT name FROM teams")}
    new_teams = set()
    summary = {}
    unmatched = 0

    matches = rename(
        read_kaggle(kaggle_path, range(FIRST_SEASON, LAST_SEASON + 1), league),
        names or {}
    )

    for match in matches:

        for name in (match["home"], match["away"]):
            if name not in known_teams:
                new_teams.add(name)

        complete = bool(match["home_starters"] and match["away_starters"])

        home_id = team_id_for(conn, match["home"])
        away_id = team_id_for(conn, match["away"])

        shaped = [
            shape(match[f"{side}_starters"], left_is_low_x) if complete
            else (None, None)
            for side in ("home", "away")
        ]

        existing = find_match(conn, match["date"], match["home"], match["away"])

        if existing is not None:

            status = conn.execute(
                "SELECT lineup_status FROM matches WHERE id = ?", (existing,)
            ).fetchone()["lineup_status"]

            if status == "complete":
                # Already has better lineups from Transfermarkt
                continue

            match_id = existing

            if complete:
                conn.execute(
                    "UPDATE matches SET lineup_status = 'complete', "
                    "home_formation = ?, away_formation = ? WHERE id = ?",
                    (shaped[0][1], shaped[1][1], match_id)
                )

        else:

            if match["season"] == LAST_SEASON:
                # Transfermarkt should have every 2012/13 match
                unmatched += 1

            match_id = conn.execute(
                "INSERT INTO matches (competition, season, round, kickoff, "
                "venue, home_team_id, away_team_id, home_goals, away_goals, "
                "home_formation, away_formation, status, source, "
                "lineup_status) "
                "VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, 'FT', ?, ?)",
                (
                    competition,
                    match["season"],
                    f"{match['stage']}. Matchday",
                    match["date"],
                    home_id,
                    away_id,
                    match["home_goals"],
                    match["away_goals"],
                    shaped[0][1],
                    shaped[1][1],
                    SOURCE,
                    "complete" if complete else "missing",
                )
            ).lastrowid

        conn.execute(
            "INSERT INTO external_ids VALUES ('match', ?, ?, ?)",
            (SOURCE, str(match["api_id"]), match_id)
        )

        games, playable = summary.get(match["season"], (0, 0))
        summary[match["season"]] = (games + 1, playable + complete)

        if not complete:
            continue

        for team_id, (placed, _) in zip((home_id, away_id), shaped):
            for order, (player, grid, letter, detail) in enumerate(placed):
                conn.execute(
                    "INSERT OR IGNORE INTO lineups (match_id, team_id, "
                    "player_id, is_starter, sort_order, grid, position, "
                    "detail, shirt_number) "
                    "VALUES (?, ?, ?, 1, ?, ?, ?, ?, NULL)",
                    (
                        match_id, team_id, find_player(player), order,
                        grid, letter, detail
                    )
                )

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    conn.executemany(
        "INSERT INTO seasons_loaded VALUES (?, ?, ?)",
        [(SOURCE, season, now) for season in sorted(summary)]
    )

    conn.commit()

    if new_teams and competition == "Premier League":
        print("New clubs (add their colours to TEAM_COLOURS in app.py if "
              "missing): " + ", ".join(sorted(new_teams)))

    if unmatched:
        print(f"{unmatched} matches from {LAST_SEASON}/{str(LAST_SEASON + 1)[-2:]} weren't found in "
              "Transfermarkt's fixture list and were added separately.")

    return summary


def kaggle_birthdays(kaggle_path):
    """{Kaggle player id: "YYYY-MM-DD"} from the Kaggle file."""

    source = sqlite3.connect(f"file:{kaggle_path}?mode=ro", uri=True)

    try:
        return {
            str(player_id): (birthday or "")[:10]
            for player_id, birthday in source.execute(
                "SELECT player_api_id, birthday FROM Player"
            )
        }
    finally:
        source.close()


def fill_missing_nationalities(conn, data_dir, kaggle_path=None):
    """
    Give a nationality to players who still have none, using
    Transfermarkt's players.csv.gz in data_dir:

      1. Kaggle players: a Transfermarkt player born on the same day
         with the same surname (or full name).
      2. Anyone else: the only Transfermarkt player with exactly that
         name.

    Each uses citizenship, or country of birth if that's missing.
    Players who retired before 2012/13 often aren't in Transfermarkt's
    list at all, so some stay without one. Returns (found, missing).
    """

    import import_transfermarkt

    database.add_nationality_column(conn)

    missing = conn.execute(
        "SELECT id, name FROM players WHERE nationality IS NULL "
        "OR nationality = ''"
    ).fetchall()

    if not missing:
        return 0, 0

    kaggle_ids = {}
    for row in conn.execute(
        "SELECT external_id, entity_id FROM external_ids "
        "WHERE entity_type = 'player' AND source = ?",
        (SOURCE,)
    ):
        kaggle_ids.setdefault(row["entity_id"], row["external_id"])

    birthdays = kaggle_birthdays(kaggle_path) if kaggle_path else {}

    by_birthday = {}
    by_name = {}

    for row in import_transfermarkt.read_csv(
        os.path.join(data_dir, "players.csv.gz")
    ):
        country = (
            (row.get("country_of_citizenship") or "").strip() or
            (row.get("country_of_birth") or "").strip()
        )

        if not country:
            continue

        name = plain(row.get("name") or "")
        born = (row.get("date_of_birth") or "")[:10]

        if born:
            by_birthday.setdefault(born, []).append((name, country))
        by_name.setdefault(name, set()).add(country)

    updates = []

    for player in missing:

        name = plain(player["name"])
        country = None

        born = birthdays.get(kaggle_ids.get(player["id"], ""), "")

        if born and name:
            same_day = by_birthday.get(born, [])
            found = [c for n, c in same_day if n == name]
            if not found:
                surname = name.split()[-1]
                found = [
                    c for n, c in same_day
                    if n and n.split()[-1] == surname
                ]
            if len(set(found)) == 1:
                country = found[0]

        if country is None and len(by_name.get(name, ())) == 1:
            country = next(iter(by_name[name]))

        if country:
            updates.append((country, player["id"]))

    conn.executemany(
        "UPDATE players SET nationality = ? WHERE id = ?",
        updates
    )
    conn.commit()

    return len(updates), len(missing) - len(updates)


def run(conn, kaggle_path, check_only=False, league=LEAGUE_NAME,
        competition="Premier League"):
    """
    Check, then add. Used by this script, import_transfermarkt and
    build_other_leagues.
    """

    left_is_low_x, names = check_positions(conn, kaggle_path, league)

    if check_only:
        return None

    summary = add_seasons(
        conn, kaggle_path, left_is_low_x, names, league, competition
    )

    print(f"\n{'Season':<9}{'Matches':>8}{'Lineups':>9}   (from Kaggle)")

    for season, (games, playable) in sorted(summary.items()):
        label = f"{season}/{str(season + 1)[-2:]}"
        print(f"{label:<9}{games:>8}{playable:>9}")

    return summary


def main():

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("kaggle", help="the Kaggle database.sqlite file")
    parser.add_argument("--db", default=database.DB_PATH)
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="only compare positions with Transfermarkt; change nothing"
    )
    parser.add_argument(
        "--data-dir",
        help="folder with Transfermarkt's players.csv.gz, used to give "
             "nationalities (for hints) to players who have none"
    )
    parser.add_argument(
        "--nationalities-only",
        action="store_true",
        help="only fill in missing nationalities (needs --data-dir); "
             "matches are left as they are"
    )
    args = parser.parse_args()

    if args.nationalities_only and not args.data_dir:
        raise SystemExit("--nationalities-only needs --data-dir")

    if not os.path.exists(args.db):
        raise SystemExit(
            f"Can't find {args.db}. Run scripts/import_transfermarkt.py first."
        )

    # Work on a copy, then swap it in, so a failed run never leaves a
    # half-changed database behind.
    building = args.db + ".building"
    shutil.copyfile(args.db, building)

    conn = database.connect(building)
    database.init_db(conn)

    if args.nationalities_only:
        report_nationalities(conn, args.data_dir, args.kaggle)
        conn.execute("VACUUM")
        conn.close()
        os.replace(building, args.db)
        print(f"Saved to {args.db}")
        return

    try:
        summary = run(conn, args.kaggle, args.check_only)
    except CheckFailed as error:
        conn.close()
        os.remove(building)
        raise SystemExit(f"\n{error}")

    if summary is None:
        conn.close()
        os.remove(building)
        print("\nCheck only: nothing was changed.")
        return

    if args.data_dir:
        report_nationalities(conn, args.data_dir, args.kaggle)

    conn.execute("VACUUM")
    conn.close()

    os.replace(building, args.db)

    print(f"Saved to {args.db}")


def report_nationalities(conn, data_dir, kaggle_path):

    found, still = fill_missing_nationalities(conn, data_dir, kaggle_path)
    total = conn.execute("SELECT COUNT(*) FROM players").fetchone()[0]

    print(f"Nationalities: filled in {found} more. {still} of {total} "
          "players still have none (mostly players who retired before "
          "2012/13, whom Transfermarkt's list doesn't include).")


if __name__ == "__main__":
    main()
