"""
Builds data/racing.json, the driver lineups for the hidden racing game.

The data comes from F1DB (https://github.com/f1db/f1db), which is shared
under the Creative Commons Attribution 4.0 licence: free to use, including
commercially, as long as F1DB is credited (the racing page footer does).

Run from the project folder:

    python scripts/build_racing.py            downloads the latest release
    python scripts/build_racing.py <folder>   uses CSV files already unzipped

For each season it writes every team (constructor), its engine, and its
drivers. The race seats are the drivers who did the most rounds for the
team (two cars each). Anyone else who raced for the
team that season is a stand-in, the racing version of the bench.
"""

import collections
import csv
import io
import json
import os
import sys
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(ROOT, "data", "racing.json")
RELEASE_URL = "https://github.com/f1db/f1db/releases/latest/download/f1db-csv.zip"

FIRST_YEAR = 2000

# Every team has run two cars since 2000
SEATS = 2


def load_tables(folder=None):

    names = [
        "constructors", "countries", "drivers", "engine-manufacturers",
        "races-race-results",
        "seasons-constructor-standings",
    ]

    if folder:
        def read(name):
            with open(os.path.join(folder, f"f1db-{name}.csv"), encoding="utf-8") as f:
                return list(csv.DictReader(f))
        return {name: read(name) for name in names}

    request = urllib.request.Request(RELEASE_URL, headers={"User-Agent": "curl/8"})

    with urllib.request.urlopen(request) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))

    def read(name):
        with archive.open(f"f1db-{name}.csv") as f:
            return list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8")))

    return {name: read(name) for name in names}


def flag(alpha2):

    if not alpha2 or len(alpha2) != 2:
        return ""

    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in alpha2.upper())


def build(tables):

    constructors = {row["id"]: row["name"] for row in tables["constructors"]}
    engines = {row["id"]: row["name"] for row in tables["engine-manufacturers"]}
    countries = {row["id"]: row for row in tables["countries"]}
    drivers = {row["id"]: row for row in tables["drivers"]}

    # Car number: the one each driver used in their first race of the year
    # for that team
    numbers = {}
    for row in sorted(tables["races-race-results"], key=lambda r: (int(r["year"]), int(r["round"]))):
        key = (row["year"], row["constructorId"], row["driverId"])
        if row["driverNumber"] and key not in numbers:
            numbers[key] = row["driverNumber"]

    standings = {}
    for row in tables["seasons-constructor-standings"]:
        standings[(row["year"], row["constructorId"])] = int(row["positionDisplayOrder"] or 99)

    # year -> constructor -> driver -> set of rounds raced. Taken from the
    # race results, because F1DB's season entry list marks some race
    # drivers as test drivers (e.g. Klien at Red Bull in 2005).
    seasons = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(set)))
    team_engines = collections.defaultdict(collections.Counter)

    for row in tables["races-race-results"]:
        if int(row["year"]) < FIRST_YEAR:
            continue
        seasons[row["year"]][row["constructorId"]][row["driverId"]].add(int(row["round"]))
        team_engines[(row["year"], row["constructorId"])][row["engineManufacturerId"]] += 1

    out = []

    for year in sorted(seasons, key=int):

        teams = []

        for constructor_id, team_drivers in seasons[year].items():

            ranked = sorted(team_drivers.items(), key=lambda item: (-len(item[1]), min(item[1])))

            entries = []
            for index, (driver_id, rounds) in enumerate(ranked):
                driver = drivers[driver_id]
                country = countries.get(driver["nationalityCountryId"], {})
                entries.append({
                    "id": driver_id,
                    "name": driver["name"],
                    "nationality": country.get("demonym") or country.get("name", ""),
                    "flag": flag(country.get("alpha2Code")),
                    "number": numbers.get((year, constructor_id, driver_id), ""),
                    "races": len(rounds),
                    "seat": index < SEATS,
                })

            engine_id = team_engines[(year, constructor_id)].most_common(1)[0][0]
            name = constructors[constructor_id]
            engine = engines.get(engine_id, "")

            teams.append({
                "id": constructor_id,
                "name": name,
                "engine": "" if engine.lower() == name.lower() else engine,
                "position": standings.get((year, constructor_id), 99),
                "drivers": entries,
            })

        teams.sort(key=lambda t: (t["position"], t["name"]))
        out.append({"year": int(year), "teams": teams})

    return {
        "source": "F1DB (github.com/f1db/f1db), CC BY 4.0",
        "seasons": out,
    }


def main():

    folder = sys.argv[1] if len(sys.argv) > 1 else None
    data = build(load_tables(folder))

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))

    for season in data["seasons"]:
        seats = sum(d["seat"] for t in season["teams"] for d in t["drivers"])
        extra = sum(not d["seat"] for t in season["teams"] for d in t["drivers"])
        print(season["year"], len(season["teams"]), "teams", seats, "seats", extra, "stand-ins")


if __name__ == "__main__":
    main()
