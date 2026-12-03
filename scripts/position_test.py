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
        "fixture": 1208187
    }
)

data = response.json()

for team in data["response"]:

    print()
    print(team["team"]["name"])
    print()

    for player in team["startXI"]:

        print(
            player["player"]["name"],
            "-",
            player["player"]["grid"]
        )
