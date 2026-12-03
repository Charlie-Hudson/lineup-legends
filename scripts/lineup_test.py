import os
import requests
from dotenv import load_dotenv

load_dotenv()

api_key = os.getenv("API_FOOTBALL_KEY")

headers = {
    "x-apisports-key": api_key
}

fixture_id = 1208187

response = requests.get(
    "https://v3.football.api-sports.io/fixtures/lineups",
    headers=headers,
    params={
        "fixture": fixture_id
    }
)

data = response.json()

print("Results:", data["results"])

for team in data["response"]:
    print()
    print(team["team"]["name"])
    print("Formation:", team["formation"])

    print()

    for player in team["startXI"]:
        print(player["player"]["name"])