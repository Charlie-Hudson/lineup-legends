"""
Checks the hidden racing game: its data and how guesses match drivers.

Run from the project folder with:  python -m unittest discover tests
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app  # noqa: E402,F401  (sets up racing's name helpers)
import racing  # noqa: E402


def season(year):
    return racing.seasons_by_year()[year]


def names(ids, year):
    people = {d["id"]: d["name"] for _, d in racing.entries(season(year))}
    return sorted(people[i] for i in ids)


class RacingData(unittest.TestCase):

    def test_every_team_has_two_seats(self):
        for s in racing.load_data()["seasons"]:
            for team in s["teams"]:
                with self.subTest(year=s["year"], team=team["name"]):
                    self.assertEqual(sum(d["seat"] for d in team["drivers"]), 2)

    def test_stand_ins_are_bonus(self):
        red_bull = next(t for t in season(2005)["teams"] if t["name"] == "Red Bull")
        seats = [d["name"] for d in red_bull["drivers"] if d["seat"]]
        self.assertEqual(sorted(seats), ["Christian Klien", "David Coulthard"])


class RacingGuesses(unittest.TestCase):

    def test_surname(self):
        self.assertEqual(names(racing.matching_drivers("Hamilton", season(2008)), 2008), ["Lewis Hamilton"])

    def test_shared_surname_needs_full_name(self):
        self.assertEqual(len(racing.matching_drivers("Schumacher", season(2001))), 2)
        self.assertEqual(names(racing.matching_drivers("Ralf Schumacher", season(2001)), 2001), ["Ralf Schumacher"])

    def test_typo(self):
        self.assertEqual(names(racing.matching_drivers("Raikonen", season(2007)), 2007), ["Kimi Räikkönen"])

    def test_other_real_driver_is_not_a_typo(self):
        # Massa raced in 2008; "Senna" is a real driver, not a slip
        self.assertEqual(racing.matching_drivers("Senna", season(2008)), [])

    def test_typing_waits_for_full_name(self):
        self.assertEqual(racing.matching_drivers("Verstap", season(2020), typing=True), [])


if __name__ == "__main__":
    unittest.main()
