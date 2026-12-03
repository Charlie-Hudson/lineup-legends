import os
import random
import requests
from dotenv import load_dotenv

load_dotenv()

api_key = os.getenv("API_FOOTBALL_KEY")

headers = {
    "x-apisports-key": api_key
}


def get_valid_names(player_name):
    """
    Generate all acceptable answers for a player.
    """

    cleaned_name = (
        player_name
        .lower()
        .replace(".", "")
        .replace("-", " ")
    )

    parts = cleaned_name.split()

    valid = set()

    # Full name
    valid.add(" ".join(parts))

    # Individual names
    for part in parts:
        if len(part) > 2:
            valid.add(part)

    # Surnames
    if len(parts) >= 2:
        surname = " ".join(parts[1:])
        valid.add(surname)

        # Last surname segment
        valid.add(parts[-1])

    return valid


def find_matching_players(guess, players):

    guess = guess.lower().strip()

    matches = []

    for player in players:

        valid_names = get_valid_names(player)

        if guess in valid_names:
            matches.append(player)

    return matches


print("Loading match...")

fixtures_response = requests.get(
    "https://v3.football.api-sports.io/fixtures",
    headers=headers,
    params={
        "league": 39,
        "season": 2024
    }
)

fixtures = fixtures_response.json()["response"]

fixture = random.choice(fixtures)

fixture_id = fixture["fixture"]["id"]

home_team = fixture["teams"]["home"]["name"]
away_team = fixture["teams"]["away"]["name"]

home_score = fixture["goals"]["home"]
away_score = fixture["goals"]["away"]

stadium = fixture["fixture"]["venue"]["name"]

lineups_response = requests.get(
    "https://v3.football.api-sports.io/fixtures/lineups",
    headers=headers,
    params={
        "fixture": fixture_id
    }
)

lineups = lineups_response.json()["response"]

starters = []
substitutes = []

formations = []

for team in lineups:

    formations.append({
        "team": team["team"]["name"],
        "formation": team["formation"]
    })

    for player in team["startXI"]:
        starters.append(player["player"]["name"])

    for player in team["substitutes"]:
        substitutes.append(player["player"]["name"])

lives = 3
found = []

print()
print("===================================")
print(home_team, "vs", away_team)
print(home_score, "-", away_score)
print(stadium)
print("===================================")

print()
print("FORMATIONS")
print()

for item in formations:
    print(f"⚽ {item['team']} ({item['formation']})")

print()
print("===================================")
print()

while lives > 0 and len(found) < len(starters):

    print("-----------------------------------")
    print("Players found:", len(found), "/", len(starters))
    print("Lives:", lives)

    print()
    print("Found so far:")

    if len(found) == 0:
        print("None")

    for player in found:
        print("✅", player)

    print()

    guess = input("Enter player name: ").strip()

    if guess == "":
        print("Please enter a name.")
        print()
        continue

    starter_matches = find_matching_players(
        guess,
        starters
    )

    if len(starter_matches) > 1:

        print("⚠ Ambiguous answer")
        print("More than one player matches.")
        print("Please be more specific.")
        print()

        continue

    if len(starter_matches) == 1:

        player = starter_matches[0]

        if player not in found:

            found.append(player)

            print("✅ Correct:", player)

        else:

            print("Already found!")

        print()
        continue

    bench_matches = find_matching_players(
        guess,
        substitutes
    )

    if len(bench_matches) > 1:

        print("⚠ Ambiguous answer")
        print("More than one substitute matches.")
        print("Please be more specific.")
        print()

        continue

    if len(bench_matches) == 1:

        print("🟡 Near Miss")
        print(bench_matches[0], "was on the bench.")
        print()

        continue

    lives -= 1

    print("❌ Incorrect")
    print()

print()

if len(found) == len(starters):
    print("🏆 You win!")
else:
    print("💀 Game Over")