import os
import random
import requests
from dotenv import load_dotenv

load_dotenv()

api_key = os.getenv("API_FOOTBALL_KEY")

headers = {
    "x-apisports-key": api_key
}

print("Getting fixtures...")

response = requests.get(
    "https://v3.football.api-sports.io/fixtures",
    headers=headers,
    params={
        "league": 39,
        "season": 2024
    }
)

data = response.json()

fixtures = data["response"]

fixture = random.choice(fixtures)

print()
print("MATCH SELECTED")
print()

print(
    fixture["teams"]["home"]["name"],
    "vs",
    fixture["teams"]["away"]["name"]
)

print(
    fixture["goals"]["home"],
    "-",
    fixture["goals"]["away"]
)

print(
    fixture["fixture"]["venue"]["name"]
)

print()
print("Fixture ID:", fixture["fixture"]["id"])