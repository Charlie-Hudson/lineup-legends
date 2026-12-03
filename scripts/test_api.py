import os
import requests
from dotenv import load_dotenv

load_dotenv()

api_key = os.getenv("API_FOOTBALL_KEY")

headers = {
    "x-apisports-key": api_key
}

response = requests.get(
    "https://v3.football.api-sports.io/fixtures/lineups",
    headers=headers,
    params={
        "fixture": 1208021
    }
)

data = response.json()

print("Results:", data["results"])

for team in data["response"]:
    print()
    print("TEAM:", team["team"]["name"])

    print()
    print("Starting XI")

    for player in team["startXI"]:
        print("-", player["player"]["name"])

    print()
    print("Substitutes")

    for player in team["substitutes"]:
        print("-", player["player"]["name"])