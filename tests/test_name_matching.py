"""
Checks how typed guesses are matched to player names.

Run from the project folder with:  python -m unittest discover tests
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app  # noqa: E402
from app import find_best_matches, normalise_text  # noqa: E402


class AccentsAndPunctuation(unittest.TestCase):

    def test_accents_are_ignored(self):
        for guess, name in [
            ("Arnautovic", "Marko Arnautović"),
            ("Odegaard", "Martin Ødegaard"),
            ("Ozil", "Mesut Özil"),
            ("Kante", "N'Golo Kanté"),
            ("Szczesny", "Wojciech Szczęsny"),
            ("Dubravka", "Martin Dúbravka"),
            ("Muñoz", "Daniel Munoz"),
        ]:
            with self.subTest(guess=guess):
                self.assertEqual(find_best_matches(guess, [name]), [name])

    def test_special_letters(self):
        self.assertEqual(normalise_text("Weiß"), "weiss")
        self.assertEqual(normalise_text("Fabiański"), "fabianski")
        self.assertEqual(normalise_text("Højbjerg"), "hojbjerg")

    def test_punctuation_hyphens_and_apostrophes(self):
        for guess, name in [
            ("Ngolo Kante", "N'Golo Kanté"),
            ("Alexander Arnold", "Trent Alexander-Arnold"),
            ("Alexander-Arnold", "Trent Alexander-Arnold"),
            ("OShea", "John O'Shea"),
            ("Walker Peters", "Kyle Walker-Peters"),
        ]:
            with self.subTest(guess=guess):
                self.assertEqual(find_best_matches(guess, [name]), [name])


class SpellingSlips(unittest.TestCase):

    def test_small_slips_are_accepted(self):
        for guess, name in [
            ("Arnautovich", "Marko Arnautović"),
            ("Arnautovick", "Marko Arnautović"),
            ("Odegard", "Martin Ødegaard"),
            ("Mkhitarian", "Henrikh Mkhitaryan"),
            ("Aubamayang", "Pierre-Emerick Aubameyang"),
            ("Aubamyeang", "Pierre-Emerick Aubameyang"),  # swapped letters
            ("Sczesny", "Wojciech Szczęsny"),
            ("Szczesney", "Wojciech Szczęsny"),
            ("Fabianksi", "Łukasz Fabiański"),
            ("Mitrovich", "Aleksandar Mitrović"),
            ("Haaland", "Erling Haaland"),
            ("Haland", "Erling Haaland"),
            ("Hojberg", "Pierre-Emile Højbjerg"),
            ("Marko Arnautovich", "Marko Arnautović"),
            ("Alderwierald", "Toby Alderweireld"),  # 12 letters: 3 slips
            ("Alderwerld", "Toby Alderweireld"),
            ("Calvert Lewin", "Dominic Calvert-Lewin"),
            ("Calvert-Lewen", "Dominic Calvert-Lewin"),
        ]:
            with self.subTest(guess=guess):
                self.assertEqual(find_best_matches(guess, [name]), [name])

    def test_too_far_off_is_rejected(self):
        for guess, name in [
            ("Arnatovicky", "Marko Arnautović"),  # three slips
            ("Kan", "Harry Kane"),
            ("Mitch", "Aleksandar Mitrović"),
        ]:
            with self.subTest(guess=guess):
                self.assertEqual(find_best_matches(guess, [name]), [])

    def test_short_names_must_be_exact(self):
        # Four letters or fewer: no slips allowed
        self.assertEqual(find_best_matches("Kame", ["Harry Kane"]), [])
        self.assertEqual(find_best_matches("Sala", ["Mohamed Salah"]), [])
        self.assertEqual(find_best_matches("Dyer", ["Eric Dier"]), [])

    def test_first_letter_must_be_right(self):
        self.assertEqual(find_best_matches("Arnautovic", ["Marko Brnautovic"]), [])

    def test_first_names_get_no_slips(self):
        # "Aarons" and "Davis" are surnames, not slips of Aaron or David
        self.assertEqual(find_best_matches("Aarons", ["Aaron Ramsdale"]), [])
        self.assertEqual(find_best_matches("Davis", ["David Raya"]), [])

    def test_slips_can_be_turned_off(self):
        # Used while typing, so a half typed name never jumps to someone
        self.assertEqual(
            find_best_matches("Arnautovich", ["Marko Arnautović"], typos=False),
            []
        )
        self.assertEqual(
            find_best_matches("Arnautovic", ["Marko Arnautović"], typos=False),
            ["Marko Arnautović"]
        )


class WhileTyping(unittest.TestCase):

    def test_fully_typed_slip_is_accepted(self):
        self.assertEqual(
            find_best_matches("Alderwierald", ["Toby Alderweireld"], typing=True),
            ["Toby Alderweireld"]
        )
        self.assertEqual(
            find_best_matches("Arnautovich", ["Marko Arnautović"], typing=True),
            ["Marko Arnautović"]
        )

    def test_half_typed_name_waits(self):
        # Shorter than the name: could still be heading somewhere else
        self.assertEqual(
            find_best_matches("Alderweir", ["Toby Alderweireld"], typing=True),
            []
        )
        self.assertEqual(
            find_best_matches("Fernand", ["Bruno Fernandes"], typing=True),
            []
        )

    def test_never_jumps_to_a_lookalike(self):
        # "Semeyo" is on its way to Semenyo, so it mustn't land on Semedo
        starters = ["Antoine Semenyo", "Nélson Semedo"]
        self.assertEqual(find_best_matches("Semeyo", starters, typing=True), [])

    def test_start_of_a_real_name_waits(self):
        # "Robinso" is the start of Robinson, a real player
        self.assertEqual(
            find_best_matches("Robinso", ["Andrew Robertson"], typing=True),
            []
        )


class NoMixUps(unittest.TestCase):

    def test_exact_name_beats_a_slip(self):
        starters = ["Joe Gomez", "Angel Gomes"]
        self.assertEqual(find_best_matches("Gomez", starters), ["Joe Gomez"])
        self.assertEqual(find_best_matches("Gomes", starters), ["Angel Gomes"])

    def test_equally_close_players_are_ambiguous(self):
        starters = ["Joe Gomez", "Angel Gomes"]
        self.assertEqual(
            sorted(find_best_matches("Gomex", starters)),
            ["Angel Gomes", "Joe Gomez"]
        )

    def test_closest_player_wins(self):
        starters = ["Marko Arnautović", "Aleksandar Mitrović"]
        self.assertEqual(
            find_best_matches("Arnautovich", starters),
            ["Marko Arnautović"]
        )

    def test_exact_bench_player_blocks_a_starter_slip(self):
        # Joe Gomez is on the bench: "Gomez" is a near miss, not Angel Gomes
        starters = ["Angel Gomes"]
        bench = ["Joe Gomez"]
        self.assertEqual(find_best_matches("Gomez", starters, rivals=bench), [])
        self.assertEqual(
            find_best_matches("Gomez", bench, rivals=starters),
            ["Joe Gomez"]
        )

    def test_closer_bench_player_blocks_a_starter_slip(self):
        starters = ["Nemanja Matić"]
        bench = ["Joel Matip"]
        self.assertEqual(find_best_matches("Matipp", starters, rivals=bench), [])

    def test_another_real_players_name_is_not_a_slip(self):
        # Matip is a real player, so typing it never finds Matić
        self.assertIn("matip", app.known_player_names())
        self.assertEqual(find_best_matches("Matip", ["Nemanja Matić"]), [])

    def test_exact_part_matches_still_work(self):
        self.assertEqual(find_best_matches("Reece James", ["R. James"]), ["R. James"])
        self.assertEqual(
            find_best_matches("de Bruyne", ["Kevin De Bruyne"]),
            ["Kevin De Bruyne"]
        )


if __name__ == "__main__":
    unittest.main()
