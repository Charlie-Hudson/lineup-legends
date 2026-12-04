import os
import random
import requests
import unicodedata

from datetime import datetime

from flask import Flask
from flask import render_template
from flask import session
from flask import redirect
from flask import request

from dotenv import load_dotenv

import database

load_dotenv()

app = Flask(__name__)

app.secret_key = "lineuplegends-secret-key"

API_KEY = os.getenv("API_FOOTBALL_KEY")

headers = {
    "x-apisports-key": API_KEY
}

AVAILABLE_SEASONS = list(
    range(2016, 2025)
)

BIG_SIX = [
    "Arsenal",
    "Chelsea",
    "Liverpool",
    "Manchester City",
    "Manchester United",
    "Tottenham"
]

TEAM_COLOURS = {
    "Arsenal": {"shirt": "#EF0107", "text": "#FFFFFF"},
    "Aston Villa": {"shirt": "#670E36", "text": "#FFFFFF"},
    "Bournemouth": {"shirt": "#DA291C", "text": "#FFFFFF"},
    "Brentford": {"shirt": "#D2001C", "text": "#FFFFFF"},
    "Brighton": {"shirt": "#0057B8", "text": "#FFFFFF"},
    "Burnley": {"shirt": "#6C1D45", "text": "#FFFFFF"},
    "Cardiff": {"shirt": "#0070B5", "text": "#FFFFFF"},
    "Chelsea": {"shirt": "#034694", "text": "#FFFFFF"},
    "Crystal Palace": {"shirt": "#1B458F", "text": "#FFFFFF"},
    "Everton": {"shirt": "#003399", "text": "#FFFFFF"},
    "Fulham": {"shirt": "#FFFFFF", "text": "#000000"},
    "Huddersfield": {"shirt": "#0E63AD", "text": "#FFFFFF"},
    "Hull City": {"shirt": "#F4A300", "text": "#000000"},
    "Ipswich": {"shirt": "#0057B8", "text": "#FFFFFF"},
    "Leeds": {"shirt": "#FFFFFF", "text": "#000000"},
    "Leicester": {"shirt": "#003090", "text": "#FFFFFF"},
    "Liverpool": {"shirt": "#C8102E", "text": "#FFFFFF"},
    "Luton": {"shirt": "#FF6A13", "text": "#FFFFFF"},
    "Manchester City": {"shirt": "#6CABDD", "text": "#000000"},
    "Manchester United": {"shirt": "#DA291C", "text": "#FFFFFF"},
    "Middlesbrough": {"shirt": "#D71920", "text": "#FFFFFF"},
    "Newcastle": {"shirt": "#241F20", "text": "#FFFFFF"},
    "Norwich": {"shirt": "#FFF200", "text": "#000000"},
    "Nottingham Forest": {"shirt": "#DD0000", "text": "#FFFFFF"},
    "Sheffield United": {"shirt": "#EE2737", "text": "#FFFFFF"},
    "Southampton": {"shirt": "#D71920", "text": "#FFFFFF"},
    "Stoke City": {"shirt": "#E30613", "text": "#FFFFFF"},
    "Sunderland": {"shirt": "#EB172B", "text": "#FFFFFF"},
    "Swansea": {"shirt": "#FFFFFF", "text": "#000000"},
    "Tottenham": {"shirt": "#FFFFFF", "text": "#000000"},
    "Watford": {"shirt": "#FBEE23", "text": "#000000"},
    "West Brom": {"shirt": "#122F67", "text": "#FFFFFF"},
    "West Ham": {"shirt": "#7A263A", "text": "#FFFFFF"},
    "Wolves": {"shirt": "#FDB913", "text": "#000000"}
}


def normalise_text(text):

    return "".join(
        char
        for char in unicodedata.normalize(
            "NFD",
            text
        )
        if unicodedata.category(char) != "Mn"
    ).lower()


def get_display_name(full_name):

    parts = full_name.split()

    if len(parts) <= 2:
        return parts[-1]

    return " ".join(parts[1:])


def player_matches(guess, player_name):

    guess = normalise_text(
        guess.strip()
    )

    parts = normalise_text(
        player_name
    ).replace(".", "").split()

    valid_names = set()

    valid_names.add(
        " ".join(parts)
    )

    for part in parts:

        if len(part) > 2:
            valid_names.add(part)

    if len(parts) >= 3:
        valid_names.add(
            " ".join(parts[1:])
        )

    return guess in valid_names


def match_from_api(mode, max_attempts=10):

    # Fallback for when the database has no playable matches yet.
    # Capped so a quota error or empty response can't loop forever.

    for _ in range(max_attempts):

        selected_season = random.choice(
            AVAILABLE_SEASONS
        )

        response = requests.get(
            "https://v3.football.api-sports.io/fixtures",
            headers=headers,
            params={
                "league": 39,
                "season": selected_season
            },
            timeout=15
        )

        fixtures = response.json().get("response") or []

        if mode == "bigsix":
            fixtures = [
                f for f in fixtures
                if f["teams"]["home"]["name"] in BIG_SIX
                and f["teams"]["away"]["name"] in BIG_SIX
            ]

        if not fixtures:
            continue

        fixture = random.choice(fixtures)

        lineup_response = requests.get(
            "https://v3.football.api-sports.io/fixtures/lineups",
            headers=headers,
            params={
                "fixture": fixture["fixture"]["id"]
            },
            timeout=15
        )

        lineups = lineup_response.json().get("response") or []

        if len(lineups) != 2:
            continue

        return {
            "home_team": fixture["teams"]["home"]["name"],
            "away_team": fixture["teams"]["away"]["name"],
            "home_goals": fixture["goals"]["home"],
            "away_goals": fixture["goals"]["away"],
            "venue": fixture["fixture"]["venue"]["name"],
            "kickoff": fixture["fixture"]["date"],
            "season": fixture["league"]["season"],
            "teams": [
                {
                    "name": team["team"]["name"],
                    "formation": team["formation"],
                    "players": [
                        {
                            "name": p["player"]["name"],
                            "grid": p["player"]["grid"]
                        }
                        for p in team["startXI"]
                    ],
                    "substitutes": [
                        p["player"]["name"]
                        for p in team["substitutes"]
                    ]
                }
                for team in lineups
            ]
        }

    return None


def match_from_database(mode):

    if not os.path.exists(database.DB_PATH):
        return None

    conn = database.connect()

    try:
        return database.random_match(
            conn,
            BIG_SIX if mode == "bigsix" else None
        )
    finally:
        conn.close()


def create_match(mode):

    match = (
        match_from_database(mode)
        or match_from_api(mode)
    )

    if match is None:
        return False

    teams = []

    for team in match["teams"]:

        colours = TEAM_COLOURS.get(
            team["name"],
            {
                "shirt": "#FF00FF",
                "text": "#FFFFFF"
            }
        )

        teams.append({
            "name": team["name"],
            "formation": team["formation"],
            "shirt_colour": colours["shirt"],
            "text_colour": colours["text"],
            "players": team["players"],
            "substitutes": team["substitutes"]
        })

    match_date = datetime.fromisoformat(
        match["kickoff"].replace(
            "Z",
            "+00:00"
        )
    )

    season_start = match["season"]

    season_display = (
        f"{season_start}/"
        f"{str(season_start + 1)[-2:]}"
    )

    session["match"] = {
        "home_team": match["home_team"],
        "away_team": match["away_team"],
        "score": (
            f"{match['home_goals']} - "
            f"{match['away_goals']}"
        ),
        "stadium": match["venue"],
        "date": match_date.strftime(
            "%d %B %Y"
        ),
        "season": season_display,
        "teams": teams
    }

    session["found_players"] = []
    session["mode"] = mode

    return True


@app.route("/")
def title_screen():

    return render_template(
        "home.html"
    )


@app.route("/play/random")
def play_random():

    session.pop("match", None)
    session.pop("found_players", None)

    create_match("random")

    return redirect("/game")


@app.route("/play/bigsix")
def play_bigsix():

    session.pop("match", None)
    session.pop("found_players", None)

    create_match("bigsix")

    return redirect("/game")


@app.route("/game", methods=["GET", "POST"])
def game():

    if "match" not in session:
        return redirect("/")

    guess = ""
    result = ""

    if request.method == "POST":

        guess = request.form.get(
            "guess",
            ""
        ).strip()

        found_players = session.get(
            "found_players",
            []
        )

        matched_player = None

        for team in session["match"]["teams"]:

            for player in team["players"]:

                if player_matches(
                    guess,
                    player["name"]
                ):

                    matched_player = player["name"]
                    break

            if matched_player:
                break

        if matched_player:

            if matched_player in found_players:

                result = "⚠ Already found"

            else:

                found_players.append(
                    matched_player
                )

                session["found_players"] = (
                    found_players
                )

                result = "✅ Correct"

        else:

            bench_player = None

            for team in session["match"]["teams"]:

                for substitute in team["substitutes"]:

                    if player_matches(
                        guess,
                        substitute
                    ):

                        bench_player = substitute
                        break

                if bench_player:
                    break

            if bench_player:

                result = (
                    f"🟡 Near Miss - "
                    f"{bench_player} was on the bench."
                )

            else:

                result = "❌ Not in squad"

    return render_template(
        "index.html",
        match=session["match"],
        guess=guess,
        result=result,
        found_players=session.get(
            "found_players",
            []
        ),
        get_display_name=get_display_name
    )


@app.route("/new-game")
def new_game():

    session.pop("match", None)
    session.pop("found_players", None)

    mode = session.get(
        "mode",
        "random"
    )

    create_match(mode)

    return redirect("/game")


@app.route("/main-menu")
def main_menu():

    session.pop("match", None)
    session.pop("found_players", None)

    return redirect("/")


if __name__ == "__main__":
    app.run(debug=True)