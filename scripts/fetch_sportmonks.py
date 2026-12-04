"""
Download Premier League lineups for 2000/01 to 2007/08 from the
Sportmonks football API and write them as the CSV that
scripts/import_history.py reads.

    python scripts/fetch_sportmonks.py --probe       # quick check: 3 matches a season
    python scripts/fetch_sportmonks.py               # every match, all 8 seasons
    python scripts/fetch_sportmonks.py --seasons 2000 2001

Needs SPORTMONKS_API_TOKEN in .env (or the environment). A paid plan
with the historical-data add-on is needed for seasons this old, and
Sportmonks' terms only allow storing their data with their written
consent, so get that before committing the result.

Every match is saved as raw JSON under data/history/sportmonks/ (not
committed), so a run that stops can be started again and only fetches
what is missing. The CSV goes to data/history/lineups.csv.

Then:
    python scripts/import_history.py data/history/lineups.csv --dry-run
    python scripts/import_history.py data/history/lineups.csv
"""

import argparse
import csv
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import requests  # noqa: E402

from import_history import FIRST_SEASON, LAST_SEASON  # noqa: E402

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, ".env"))
except ImportError:
    pass

BASE_URL = "https://api.sportmonks.com/v3/football"
CORE_URL = "https://api.sportmonks.com/v3/core"
PREMIER_LEAGUE = 8
STARTER, BENCH = 11, 12

# Stay under Sportmonks' 3,000 calls per hour.
PAUSE = 1.3

OUT_DIR = os.path.join(ROOT, "data", "history")
CACHE_DIR = os.path.join(OUT_DIR, "sportmonks")
CSV_PATH = os.path.join(OUT_DIR, "lineups.csv")

FIXTURE_INCLUDES = ";".join([
    "participants",
    "scores",
    "formations",
    "venue",
    "lineups.player",
    "lineups.detailedposition",
    "lineups.position",
])

COLUMNS = [
    "match_ref", "season", "date", "home_team", "away_team", "home_goals",
    "away_goals", "home_formation", "away_formation", "venue", "side",
    "player_ref", "player", "nationality", "is_starter", "order",
    "shirt_number", "position",
]


class Api:

    def __init__(self, token):
        self.token = token
        self.session = requests.Session()

    def get(self, path, base=BASE_URL, **params):

        # The token goes in a header, so it never shows up in an error
        # message or log that prints the URL.
        headers = {"Authorization": self.token}

        for attempt in range(5):

            time.sleep(PAUSE)
            response = self.session.get(f"{base}{path}", params=params,
                                        headers=headers, timeout=60)

            if response.status_code == 429:
                print("  Sportmonks says slow down; waiting a minute...")
                time.sleep(60)
                continue

            if response.status_code >= 500:
                time.sleep(10 * (attempt + 1))
                continue

            body = response.json()

            if response.status_code != 200:
                message = body.get("message") if isinstance(body, dict) else body
                raise SystemExit(
                    f"Sportmonks refused {path} ({response.status_code}): {message}"
                )

            return body

        raise SystemExit(f"Sportmonks kept failing on {path}")

    def all_pages(self, path, **params):

        page = 1
        items = []

        while True:
            body = self.get(path, page=page, per_page=50, **params)
            data = body.get("data") or []
            items.extend(data if isinstance(data, list) else [data])

            if not (body.get("pagination") or {}).get("has_more"):
                return items

            page += 1


# ---------------------------------------------------------------------------
# Finding the seasons and their fixtures
# ---------------------------------------------------------------------------

def season_ids(api, wanted):
    """{2000: sportmonks season id, ...} for the starting years wanted."""

    body = api.get(f"/leagues/{PREMIER_LEAGUE}", include="seasons")
    found = {}

    for season in (body.get("data") or {}).get("seasons") or []:
        name = str(season.get("name") or "")
        try:
            start = int(name[:4])
        except ValueError:
            continue
        if start in wanted:
            found[start] = season["id"]

    return found


def fixture_ids(api, season_id):

    body = api.get(f"/seasons/{season_id}", include="fixtures")
    fixtures = (body.get("data") or {}).get("fixtures") or []

    return sorted(f["id"] for f in fixtures)


def fetch_fixture(api, fixture_id):

    path = os.path.join(CACHE_DIR, f"{fixture_id}.json")

    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)

    body = api.get(f"/fixtures/{fixture_id}", include=FIXTURE_INCLUDES)
    fixture = body.get("data") or {}

    with open(path, "w", encoding="utf-8") as handle:
        json.dump(fixture, handle)

    return fixture


def country_name(api, country_id, cache):

    if not country_id:
        return ""

    if country_id not in cache:
        body = api.get(f"/countries/{country_id}", base=CORE_URL)
        cache[country_id] = (body.get("data") or {}).get("name") or ""

    return cache[country_id]


# ---------------------------------------------------------------------------
# Turning one fixture into CSV rows
# ---------------------------------------------------------------------------

def sides(fixture):
    """{team id: "home"/"away"} plus {team id: name}."""

    where, names = {}, {}

    for team in fixture.get("participants") or []:
        names[team["id"]] = team.get("name") or ""
        location = (team.get("meta") or {}).get("location")
        if location in ("home", "away"):
            where[team["id"]] = location

    for formation in fixture.get("formations") or []:
        if formation.get("location") in ("home", "away"):
            where.setdefault(formation.get("participant_id"),
                             formation["location"])

    return where, names


def final_score(fixture):

    goals = {}

    for score in fixture.get("scores") or []:
        if score.get("description") == "CURRENT":
            detail = score.get("score") or {}
            goals[detail.get("participant")] = detail.get("goals")

    return goals.get("home"), goals.get("away")


def rows_for(fixture, season, nationality_of):

    where, names = sides(fixture)
    team_of = {side: team for team, side in where.items()}

    if set(team_of) != {"home", "away"}:
        return []

    formations = {
        f.get("location"): f.get("formation")
        for f in fixture.get("formations") or []
    }
    home_goals, away_goals = final_score(fixture)

    base = {
        "match_ref": fixture["id"],
        "season": season,
        "date": (fixture.get("starting_at") or "")[:10],
        "home_team": names.get(team_of["home"], ""),
        "away_team": names.get(team_of["away"], ""),
        "home_goals": "" if home_goals is None else home_goals,
        "away_goals": "" if away_goals is None else away_goals,
        "home_formation": formations.get("home") or "",
        "away_formation": formations.get("away") or "",
        "venue": (fixture.get("venue") or {}).get("name") or "",
    }

    rows = []
    lineups = sorted(
        fixture.get("lineups") or [],
        key=lambda l: (l.get("type_id") != STARTER,
                       l.get("formation_position") or 99,
                       l.get("id") or 0)
    )

    for order, entry in enumerate(lineups):

        side = where.get(entry.get("team_id"))

        if side is None or entry.get("type_id") not in (STARTER, BENCH):
            continue

        player = entry.get("player") or {}
        detailed = entry.get("detailedposition") or entry.get("detailedPosition") or {}
        broad = entry.get("position") or {}

        rows.append(dict(
            base,
            side=side,
            player_ref=entry.get("player_id") or "",
            player=(player.get("display_name") or player.get("common_name")
                    or entry.get("player_name") or player.get("name") or ""),
            nationality=nationality_of(player.get("nationality_id")),
            is_starter=1 if entry.get("type_id") == STARTER else 0,
            order=order,
            shirt_number=entry.get("jersey_number") or "",
            position=detailed.get("name") or broad.get("name") or broad.get("code") or "",
        ))

    return rows


# ---------------------------------------------------------------------------

def main():

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--seasons", type=int, nargs="*",
                        default=list(range(FIRST_SEASON, LAST_SEASON + 1)),
                        help="starting years, e.g. 2000 2001")
    parser.add_argument("--probe", action="store_true",
                        help="fetch only 3 matches from each season and "
                             "show what they contain")
    parser.add_argument("--out", default=CSV_PATH)
    args = parser.parse_args()

    token = os.getenv("SPORTMONKS_API_TOKEN")

    if not token:
        raise SystemExit("Add SPORTMONKS_API_TOKEN=... to the .env file first.")

    os.makedirs(CACHE_DIR, exist_ok=True)
    api = Api(token)
    countries = {}

    def nationality_of(country_id):
        return country_name(api, country_id, countries)

    seasons = season_ids(api, set(args.seasons))
    missing = sorted(set(args.seasons) - set(seasons))

    if missing:
        print("Sportmonks has no Premier League season for: "
              + ", ".join(f"{s}/{str(s + 1)[2:]}" for s in missing))

    all_rows = []

    for season in sorted(seasons):

        ids = fixture_ids(api, seasons[season])

        if args.probe:
            ids = ids[:3]

        print(f"{season}/{str(season + 1)[2:]}: {len(ids)} matches")

        for count, fixture_id in enumerate(ids, start=1):

            fixture = fetch_fixture(api, fixture_id)
            rows = rows_for(fixture, season, nationality_of)
            all_rows.extend(rows)

            if args.probe:
                starters = [r for r in rows if r["is_starter"]]
                print(f"  {rows[0]['home_team'] if rows else fixture.get('name')}"
                      f" v {rows[0]['away_team'] if rows else ''}: "
                      f"{len(starters)} starters, "
                      f"{sum(1 for r in starters if r['shirt_number'])} with numbers, "
                      f"{sum(1 for r in starters if r['position'])} with positions")
                for r in starters[:3]:
                    print(f"    {r['player']} #{r['shirt_number']} {r['position']} "
                          f"({r['nationality']})")
            elif count % 50 == 0:
                print(f"  {count}/{len(ids)}")

    os.makedirs(os.path.dirname(args.out), exist_ok=True)

    with open(args.out, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(all_rows)

    print(f"\nWrote {len(all_rows)} rows to {args.out}")
    print("Next: python scripts/import_history.py "
          f"{os.path.relpath(args.out, ROOT)} --dry-run")


if __name__ == "__main__":
    main()
