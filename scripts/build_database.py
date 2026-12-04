"""
Build (or keep building) the Lineup Legends match database from API-Football.

    python scripts/build_database.py                 # all seasons, as far as today's quota allows
    python scripts/build_database.py --seasons 2022 2023
    python scripts/build_database.py --max-calls 50  # stop after 50 API calls
    python scripts/build_database.py --status        # show progress, no API calls

It is safe to stop and re-run at any time. Each run:
  1. downloads the fixture list for any season not loaded yet (1 call per season)
  2. downloads lineups for matches that don't have them yet (1 call per match)
and stops when the daily quota runs out. Run it again tomorrow to carry on.

Commit data/lineup_legends.db afterwards so the live site gets the new matches.
"""

import argparse
import os
import sys
import time

from datetime import datetime, timezone

import requests

from dotenv import load_dotenv

sys.path.insert(
    0,
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)

import database  # noqa: E402

load_dotenv()

SOURCE = "api-football"
BASE_URL = "https://v3.football.api-sports.io"
PREMIER_LEAGUE = 39
DEFAULT_SEASONS = list(range(2016, 2025))

# Matches that were actually played. Postponed/abandoned games are skipped.
PLAYED = {"FT", "AET", "PEN"}

# Leave a few calls spare so the live game (or a test) still works today.
RESERVE_CALLS = 3


class QuotaExhausted(Exception):
    pass


class PlanRestricted(Exception):
    pass


class ApiClient:

    def __init__(self, key, max_calls, delay):

        self.headers = {"x-apisports-key": key}
        self.max_calls = max_calls
        self.delay = delay
        self.calls = 0
        self.remaining_today = None

    def get(self, path, params):

        if self.max_calls is not None and self.calls >= self.max_calls:
            raise QuotaExhausted(f"reached --max-calls {self.max_calls}")

        if (
            self.remaining_today is not None
            and self.remaining_today <= RESERVE_CALLS
        ):
            raise QuotaExhausted(
                f"only {self.remaining_today} calls left today"
            )

        for attempt in range(4):

            if self.calls:
                time.sleep(self.delay)

            response = requests.get(
                f"{BASE_URL}/{path}",
                headers=self.headers,
                params=params,
                timeout=30
            )

            self.calls += 1

            remaining = response.headers.get(
                "x-ratelimit-requests-remaining"
            )

            if remaining is not None and remaining.lstrip("-").isdigit():
                self.remaining_today = int(remaining)

            if response.status_code == 429:
                time.sleep(60)
                continue

            response.raise_for_status()

            data = response.json()
            errors = data.get("errors") or {}

            if isinstance(errors, list):
                errors = {str(i): e for i, e in enumerate(errors)}

            if "rateLimit" in errors:
                # Per-minute limit: wait and try again.
                time.sleep(60)
                continue

            if "requests" in errors:
                raise QuotaExhausted(errors["requests"])

            if "plan" in errors:
                raise PlanRestricted(errors["plan"])

            if errors:
                raise RuntimeError(f"API error for {path} {params}: {errors}")

            return data["response"]

        raise RuntimeError(f"Gave up on {path} {params} after retries")


def now_iso():

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_season(conn, api, season):

    fixtures = api.get(
        "fixtures",
        {"league": PREMIER_LEAGUE, "season": season}
    )

    added = 0

    for item in fixtures:

        fixture = item["fixture"]

        if fixture["status"]["short"] not in PLAYED:
            continue

        if database.match_id_for(conn, SOURCE, fixture["id"]):
            continue

        home = item["teams"]["home"]
        away = item["teams"]["away"]

        home_id = database.get_or_create(
            conn, "team", SOURCE, home["id"], home["name"]
        )
        away_id = database.get_or_create(
            conn, "team", SOURCE, away["id"], away["name"]
        )

        match_id = conn.execute(
            "INSERT INTO matches (season, round, kickoff, venue, "
            "home_team_id, away_team_id, home_goals, away_goals, "
            "status, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item["league"]["season"],
                item["league"].get("round"),
                fixture["date"],
                (fixture.get("venue") or {}).get("name"),
                home_id,
                away_id,
                item["goals"]["home"],
                item["goals"]["away"],
                fixture["status"]["short"],
                SOURCE
            )
        ).lastrowid

        conn.execute(
            "INSERT INTO external_ids "
            "(entity_type, source, external_id, entity_id) "
            "VALUES ('match', ?, ?, ?)",
            (SOURCE, str(fixture["id"]), match_id)
        )

        added += 1

    conn.execute(
        "INSERT OR REPLACE INTO seasons_loaded (source, season, loaded_at) "
        "VALUES (?, ?, ?)",
        (SOURCE, season, now_iso())
    )

    conn.commit()

    return added


def player_key(player):

    # A handful of old lineups have players with no id; key them by name.
    if player.get("id"):
        return player["id"]

    return f"name:{player['name']}"


def load_lineups(conn, api, match):

    external_id = conn.execute(
        "SELECT external_id FROM external_ids "
        "WHERE entity_type = 'match' AND source = ? AND entity_id = ?",
        (SOURCE, match["id"])
    ).fetchone()["external_id"]

    lineups = api.get("fixtures/lineups", {"fixture": external_id})

    if len(lineups) != 2 or not all(t.get("startXI") for t in lineups):
        conn.execute(
            "UPDATE matches SET lineup_status = 'missing' WHERE id = ?",
            (match["id"],)
        )
        conn.commit()
        return False

    conn.execute("DELETE FROM lineups WHERE match_id = ?", (match["id"],))

    for team in lineups:

        team_id = database.get_or_create(
            conn, "team", SOURCE, team["team"]["id"], team["team"]["name"]
        )

        side = "home" if team_id == match["home_team_id"] else "away"

        conn.execute(
            f"UPDATE matches SET {side}_formation = ? WHERE id = ?",
            (team.get("formation"), match["id"])
        )

        groups = [
            (1, team.get("startXI") or []),
            (0, team.get("substitutes") or [])
        ]

        for is_starter, players in groups:

            for order, entry in enumerate(players):

                player = entry["player"]

                player_id = database.get_or_create(
                    conn, "player", SOURCE, player_key(player), player["name"]
                )

                conn.execute(
                    "INSERT OR IGNORE INTO lineups (match_id, team_id, "
                    "player_id, is_starter, sort_order, grid, position, "
                    "shirt_number) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        match["id"],
                        team_id,
                        player_id,
                        is_starter,
                        order,
                        player.get("grid"),
                        player.get("pos"),
                        player.get("number")
                    )
                )

    conn.execute(
        "UPDATE matches SET lineup_status = 'complete' WHERE id = ?",
        (match["id"],)
    )

    conn.commit()

    return True


def print_status(conn):

    rows = conn.execute(
        "SELECT season, COUNT(*) AS total, "
        "SUM(lineup_status = 'complete') AS complete, "
        "SUM(lineup_status = 'missing') AS missing, "
        "SUM(lineup_status = 'pending') AS pending "
        "FROM matches GROUP BY season ORDER BY season"
    ).fetchall()

    if not rows:
        print("Database is empty.")
        return

    print(f"{'Season':<9}{'Matches':>8}{'Lineups':>9}{'Missing':>9}{'To do':>7}")

    for r in rows:
        label = f"{r['season']}/{str(r['season'] + 1)[-2:]}"
        print(
            f"{label:<9}{r['total']:>8}{r['complete']:>9}"
            f"{r['missing']:>9}{r['pending']:>7}"
        )

    pending = sum(r["pending"] for r in rows)
    print(f"\n{pending} lineup downloads left (1 API call each).")


def main():

    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--seasons", type=int, nargs="+", default=DEFAULT_SEASONS)
    parser.add_argument("--max-calls", type=int, default=None)
    parser.add_argument(
        "--delay", type=float, default=6.5,
        help="seconds between calls (free plan allows 10 a minute)"
    )
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--db", default=database.DB_PATH)
    args = parser.parse_args()

    conn = database.connect(args.db)
    database.init_db(conn)

    if args.status:
        print_status(conn)
        return

    key = os.getenv("API_FOOTBALL_KEY")

    if not key:
        sys.exit("Set API_FOOTBALL_KEY in .env first.")

    api = ApiClient(key, args.max_calls, args.delay)

    loaded = {
        r["season"] for r in conn.execute(
            "SELECT season FROM seasons_loaded WHERE source = ?", (SOURCE,)
        )
    }

    try:

        for season in args.seasons:

            if season in loaded:
                continue

            try:
                added = load_season(conn, api, season)
                print(f"Season {season}: {added} matches added")
            except PlanRestricted as error:
                print(f"Season {season}: skipped, {error}")

        marks = ",".join("?" * len(args.seasons))

        pending = conn.execute(
            f"SELECT id, home_team_id FROM matches "
            f"WHERE lineup_status = 'pending' AND source = ? "
            f"AND season IN ({marks}) ORDER BY kickoff",
            [SOURCE] + args.seasons
        ).fetchall()

        print(f"{len(pending)} matches need lineups")

        for done, match in enumerate(pending, start=1):

            try:
                load_lineups(conn, api, match)
            except PlanRestricted as error:
                print(f"Lineups blocked by plan: {error}")
                break

            if done % 25 == 0:
                print(
                    f"  {done}/{len(pending)} lineups "
                    f"({api.remaining_today} calls left today)"
                )

    except QuotaExhausted as reason:
        print(f"\nStopping for today: {reason}")

    print(f"\nUsed {api.calls} API calls this run.\n")
    print_status(conn)


if __name__ == "__main__":
    main()
