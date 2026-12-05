import unittest

import nfl


def team(*positions):
    return {"players": [{"name": f"P{i}", "pos": pos} for i, pos in enumerate(positions)]}


class FieldLayoutTest(unittest.TestCase):

    def test_standard_offense(self):
        rows = nfl.build_rows(team("QB", "RB", "WR", "WR", "WR", "TE", "T", "T", "G", "G", "C"))
        self.assertEqual(
            [[p["pos"] for p in row] for row in rows],
            [["WR", "WR", "TE", "WR"], ["T", "G", "C", "G", "T"], ["QB"], ["RB"]]
        )

    def test_jumbo_line_splits_long_rows(self):
        rows = nfl.build_rows(team("QB", "RB", "T", "T", "T", "T", "G", "G", "C", "G", "TE"))
        self.assertTrue(all(len(row) <= nfl.MAX_ROW for row in rows))
        self.assertEqual(sum(len(row) for row in rows), 11)

    def test_personnel(self):
        players = team("QB", "RB", "WR", "WR", "WR", "TE", "T", "T", "G", "G", "C")["players"]
        self.assertEqual(nfl.personnel(players), "3 WR · 1 TE · 1 RB")


@unittest.skipUnless(nfl.available(), "data/nfl.db not built")
class DatabaseTest(unittest.TestCase):

    def test_every_game_has_two_full_offenses(self):
        conn = nfl.connect()
        try:
            bad = conn.execute(
                "SELECT COUNT(*) FROM (SELECT game_id, team_code, COUNT(*) n "
                "FROM lineups WHERE starter = 1 GROUP BY 1, 2) WHERE n != 11"
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(bad, 0)

    def test_load_match(self):
        match = nfl.load_match("nfl_playoffs")
        self.assertEqual(match["sport"], "nfl")
        self.assertEqual([len(t["players"]) for t in match["teams"]], [11, 11])


if __name__ == "__main__":
    unittest.main()
