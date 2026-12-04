"""
Build match databases for leagues other than the Premier League, ready
for later. The game doesn't use them yet.

    python scripts/build_other_leagues.py --kaggle path/to/database.sqlite
    python scripts/build_other_leagues.py --kaggle ... --data-dir dl
        # reuse Transfermarkt files already downloaded to dl/

Each league gets its own file in data/other-leagues/ (for example
la-liga.db) with the same tables as data/lineup_legends.db:

  - 2012/13 onward from transfermarkt-datasets (CC0), with named
    positions, substitutes and shirt numbers.
  - 2008/09 to 2012/13 from the Kaggle European Soccer Database (ODbL),
    added only if its left/right positions agree with Transfermarkt's for
    that league (see scripts/import_kaggle.py). If they don't, the league
    keeps its Transfermarkt seasons only and the reason is printed.

The files are large and stay on this computer: data/other-leagues/ is
not committed. The live game's database is never touched.
"""

import argparse
import os
import shutil
import sys
import tempfile

sys.path.insert(
    0,
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import database  # noqa: E402
import import_kaggle  # noqa: E402
import import_transfermarkt  # noqa: E402

OUT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "other-leagues"
)

# (file name, name shown, Transfermarkt competition id, Kaggle league)
LEAGUES = [
    ("la-liga", "La Liga", "ES1", "Spain LIGA BBVA"),
    ("serie-a", "Serie A", "IT1", "Italy Serie A"),
    ("bundesliga", "Bundesliga", "L1", "Germany 1. Bundesliga"),
    ("ligue-1", "Ligue 1", "FR1", "France Ligue 1"),
    ("eredivisie", "Eredivisie", "NL1", "Netherlands Eredivisie"),
    ("primeira-liga", "Primeira Liga", "PO1", "Portugal Liga ZON Sagres"),
    ("scottish-premiership", "Scottish Premiership", "SC1",
     "Scotland Premier League"),
    ("belgian-pro-league", "Belgian Pro League", "BE1",
     "Belgium Jupiler League"),
]


def build_league(slug, name, competition_id, kaggle_league, data_dir,
                 kaggle_path):
    """Build one league's file. Returns a line for the summary."""

    path = os.path.join(OUT_DIR, f"{slug}.db")
    building = path + ".building"

    if os.path.exists(building):
        os.remove(building)

    conn = database.connect(building)
    database.init_db(conn)

    print(f"\n=== {name} ===")

    total, _ = import_transfermarkt.build(
        conn, data_dir, competition_id, name, team_names={}
    )

    if total == 0:
        conn.close()
        os.remove(building)
        return f"{name}: no Transfermarkt matches found, skipped"

    note = "Transfermarkt only (no Kaggle file given)"

    if kaggle_path:
        try:
            import_kaggle.run(
                conn, kaggle_path, league=kaggle_league, competition=name
            )
            note = "Transfermarkt + Kaggle"
        except import_kaggle.CheckFailed as error:
            note = f"Transfermarkt only. Kaggle not added: {error}"

    import_kaggle.fill_missing_nationalities(conn, data_dir, kaggle_path)

    seasons = conn.execute(
        "SELECT MIN(season), MAX(season), COUNT(*), "
        "SUM(lineup_status = 'complete') FROM matches"
    ).fetchone()

    conn.execute("VACUUM")
    conn.close()
    os.replace(building, path)

    first, last, games, playable = seasons

    return (
        f"{name}: {first}/{str(first + 1)[-2:]} to {last}/{str(last + 1)[-2:]}, "
        f"{playable} of {games} matches with lineups. {note}"
    )


def main():

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--kaggle",
        help="Kaggle European Soccer Database file (database.sqlite)"
    )
    parser.add_argument(
        "--data-dir",
        help="folder for the Transfermarkt files (default: a temp folder)"
    )
    parser.add_argument(
        "--only",
        nargs="+",
        metavar="LEAGUE",
        help="build only these, e.g. la-liga serie-a"
    )
    args = parser.parse_args()

    if args.kaggle and not os.path.exists(args.kaggle):
        raise SystemExit(f"Can't find {args.kaggle}")

    data_dir = args.data_dir or tempfile.mkdtemp(prefix="transfermarkt-")
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(OUT_DIR, exist_ok=True)

    import_transfermarkt.download(data_dir)

    summary = []

    for slug, name, competition_id, kaggle_league in LEAGUES:
        if args.only and slug not in args.only:
            continue
        summary.append(build_league(
            slug, name, competition_id, kaggle_league, data_dir, args.kaggle
        ))

    print("\nSummary")

    for line in summary:
        print(" - " + line)

    print(f"\nSaved in {OUT_DIR}")

    if not args.data_dir:
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
