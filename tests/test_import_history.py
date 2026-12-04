"""
Checks the importer for older seasons (scripts/import_history.py) and the
Sportmonks converter (scripts/fetch_sportmonks.py) on made-up data.

Run from the project folder with:  python -m unittest discover tests
"""

import csv
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import database  # noqa: E402
import import_history  # noqa: E402

HOME = [
    ("GK", "Dean Kiely", 1), ("RB", "Radostin Kishishev", 2),
    ("CB", "Richard Rufus", 5), ("CB", "Carl Tiler", 6),
    ("LB", "Chris Powell", 3), ("RM", "John Robinson", 7),
    ("CM", "Mark Kinsella", 8), ("CM", "Claus Jensen", 10),
    ("LM", "Graham Stuart", 11), ("CF", "Andy Hunt", 9),
    ("CF", "Kevin Lisbie", 14),
]
AWAY = [("G", "Nicky Weaver", 1)] + [
    (pos, f"City Player {i}", i + 1)
    for i, pos in enumerate("DDDDMMMMFF")
]


def write_csv(path, away=AWAY, season=2000):

    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "match_ref", "season", "date", "home_team", "away_team",
            "home_goals", "away_goals", "home_formation", "away_formation",
            "venue", "side", "player_ref", "player", "nationality",
            "is_starter", "order", "shirt_number", "position",
        ])
        writer.writeheader()

        base = {
            "match_ref": "m1", "season": season, "date": "2000-08-19",
            "home_team": "Charlton Athletic", "away_team": "Manchester City FC",
            "home_goals": 4, "away_goals": 0, "home_formation": "4-4-2",
            "away_formation": "", "venue": "The Valley",
        }

        for side, players in (("home", HOME), ("away", away)):
            for order, (pos, name, shirt) in enumerate(players):
                writer.writerow(dict(
                    base, side=side, player_ref=f"{side}{order}", player=name,
                    nationality="England", is_starter=1, order=order,
                    shirt_number=shirt, position=pos,
                ))

        writer.writerow(dict(
            base, side="home", player_ref="sub1", player="Shaun Newton",
            nationality="", is_starter=0, order=20, shirt_number=16,
            position="",
        ))


class ImportHistory(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.csv = os.path.join(self.dir.name, "lineups.csv")
        self.conn = database.connect(os.path.join(self.dir.name, "t.db"))
        database.init_db(self.conn)

    def tearDown(self):
        self.conn.close()
        self.dir.cleanup()

    def load(self):
        import_history.add_matches(
            self.conn, import_history.read_matches(self.csv)
        )
        self.conn.commit()

    def test_match_is_playable_with_sides_and_numbers(self):

        write_csv(self.csv)
        self.load()

        match = self.conn.execute(
            "SELECT m.*, h.name AS home_team, a.name AS away_team "
            "FROM matches m JOIN teams h ON h.id = m.home_team_id "
            "JOIN teams a ON a.id = m.away_team_id"
        ).fetchone()

        self.assertEqual(match["lineup_status"], "complete")
        self.assertEqual(match["home_team"], "Charlton")
        self.assertEqual(match["away_team"], "Manchester City")
        self.assertEqual(match["season"], 2000)

        loaded = database.load_match(self.conn, match)
        home = {p["name"]: p for p in loaded["teams"][0]["players"]}

        self.assertEqual(len(home), 11)
        self.assertEqual(home["Dean Kiely"]["grid"], "1:1")
        # Column 1 is the team's left, so the left back comes first
        self.assertEqual(home["Chris Powell"]["grid"], "2:1")
        self.assertEqual(home["Radostin Kishishev"]["grid"], "2:4")
        self.assertEqual(home["Chris Powell"]["detail"], "LB")
        self.assertEqual(loaded["teams"][0]["substitutes"], ["Shaun Newton"])

        facts = database.hint_facts(self.conn, match["id"], ["Andy Hunt"])
        self.assertEqual(facts["Andy Hunt"], {"nationality": "England",
                                              "number": 9})

        # Only broad lines known for City: no detailed position claimed
        away = loaded["teams"][1]["players"]
        self.assertTrue(all(p["detail"] is None for p in away[1:]))
        self.assertEqual(sorted(p["grid"] for p in away)[0], "1:1")

    def test_incomplete_lineup_is_stored_but_not_playable(self):

        write_csv(self.csv, away=AWAY[:10])
        self.load()

        status = self.conn.execute(
            "SELECT lineup_status FROM matches"
        ).fetchone()[0]
        self.assertEqual(status, "missing")
        self.assertEqual(database.count_playable(self.conn), 0)

    def test_running_again_replaces_and_reuses_players(self):

        self.conn.execute("INSERT INTO players (name, nationality) "
                          "VALUES ('Mark Kinsella', 'Ireland')")
        write_csv(self.csv)
        self.load()
        self.load()

        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0], 1
        )
        rows = self.conn.execute(
            "SELECT nationality FROM players WHERE name = 'Mark Kinsella'"
        ).fetchall()
        # One player, and an existing nationality isn't overwritten
        self.assertEqual([r[0] for r in rows], ["Ireland"])

    def test_seasons_outside_the_range_are_ignored(self):

        write_csv(self.csv, season=2013)
        self.load()

        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0], 0
        )

    def test_coverage_report(self):

        write_csv(self.csv)
        report = import_history.coverage(
            import_history.read_matches(self.csv)
        )

        self.assertEqual(report[2000]["matches"], 1)
        self.assertEqual(report[2000]["playable"], 1)
        self.assertEqual(report[2000]["numbers"], 1)
        self.assertEqual(report[2000]["positions"], 0)
        self.assertEqual(report[2001]["matches"], 0)


class SportmonksConverter(unittest.TestCase):

    def test_fixture_to_rows(self):

        try:
            import fetch_sportmonks
        except ImportError:
            self.skipTest("requests not installed")

        fixture = {
            "id": 77,
            "starting_at": "2000-08-19 14:00:00",
            "venue": {"name": "The Valley"},
            "participants": [
                {"id": 1, "name": "Charlton Athletic",
                 "meta": {"location": "home"}},
                {"id": 2, "name": "Manchester City"},
            ],
            "formations": [
                {"participant_id": 2, "formation": "5-3-2",
                 "location": "away"},
            ],
            "scores": [
                {"description": "CURRENT",
                 "score": {"goals": 4, "participant": "home"}},
                {"description": "CURRENT",
                 "score": {"goals": 0, "participant": "away"}},
            ],
            "lineups": [
                {"id": 2, "team_id": 2, "player_id": 20, "type_id": 11,
                 "formation_position": 1, "jersey_number": 1,
                 "player_name": "Nicky Weaver",
                 "player": {"display_name": "Nicky Weaver",
                            "nationality_id": 462},
                 "detailedposition": {"name": "Goalkeeper"}},
                {"id": 1, "team_id": 1, "player_id": 10, "type_id": 12,
                 "jersey_number": 16, "player_name": "Shaun Newton",
                 "position": {"code": "M"}},
            ],
        }

        rows = fetch_sportmonks.rows_for(
            fixture, 2000, lambda cid: "England" if cid == 462 else ""
        )

        self.assertEqual(len(rows), 2)
        weaver = rows[0]
        self.assertEqual(weaver["side"], "away")
        self.assertEqual(weaver["is_starter"], 1)
        self.assertEqual(weaver["position"], "Goalkeeper")
        self.assertEqual(weaver["nationality"], "England")
        self.assertEqual(weaver["home_goals"], 4)
        self.assertEqual(weaver["away_formation"], "5-3-2")
        self.assertEqual(weaver["date"], "2000-08-19")
        self.assertEqual(rows[1]["side"], "home")
        self.assertEqual(rows[1]["is_starter"], 0)


if __name__ == "__main__":
    unittest.main()
