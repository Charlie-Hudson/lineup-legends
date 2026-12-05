"""
Racing: guess every driver lineup in a motor racing season.

A season shows every team with its two race seats. Type a driver's name
to fill their seat. Drivers who stood in for part of the season are
bonus finds, the racing version of the bench.

Hidden for now: every page here answers "not found" unless RACING_ENABLED
is set to 1 in the environment, and nothing on the football side links
here. Data comes from data/racing.json (see scripts/build_racing.py).

Note: "F1" and "Formula 1" are trademarks of the Formula 1 group, so the
game calls itself Racing. Team and driver names are fine to use.
"""

import functools
import json
import os
import random

from flask import Blueprint
from flask import abort
from flask import jsonify
from flask import redirect
from flask import render_template
from flask import request
from flask import session

DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "racing.json")

# Seasons are grouped five at a time for the era picker
ERA_LENGTH = 5

bp = Blueprint("racing", __name__, url_prefix="/racing")

# The name matching helpers live in app.py; init_app hands them over so
# this file doesn't import app.py (which imports this file).
helpers = {}


def init_app(flask_app, normalise_text, match_strength, typo_score):

    helpers.update(
        normalise_text=normalise_text,
        match_strength=match_strength,
        typo_score=typo_score,
    )
    flask_app.register_blueprint(bp)


def enabled():

    return os.getenv("RACING_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")


@bp.before_request
def hidden_until_launch():

    if not enabled():
        abort(404)


# ---------- data ----------

@functools.lru_cache(maxsize=1)
def load_data():

    try:
        with open(DATA_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"seasons": []}

    # Give every driver entry a short key ("3-1" = team 3, driver 1). The
    # page only ever sees these keys, never a name it hasn't earned.
    for season in data["seasons"]:
        for t, team in enumerate(season["teams"]):
            for d, driver in enumerate(team["drivers"]):
                driver["key"] = f"{t}-{d}"

    return data


def seasons_by_year():

    return {season["year"]: season for season in load_data()["seasons"]}


def era_groups():
    """
    [(start, "2000–04"), ...] over every season in the data
    """

    years = sorted(seasons_by_year())

    if not years:
        return []

    groups = []
    start = years[0] - years[0] % ERA_LENGTH

    while start <= years[-1]:
        end = min(start + ERA_LENGTH - 1, years[-1])
        label = str(start) if end == start else f"{start}–{str(end)[-2:]}"
        groups.append((start, label))
        start += ERA_LENGTH

    return groups


def picked_eras(text):

    starts = {start for start, _ in era_groups()}
    picked = []

    for part in (text or "").split(","):
        if part.strip().isdigit() and int(part) in starts:
            picked.append(int(part))

    return sorted(set(picked))


def years_for(eras):

    years = sorted(seasons_by_year())

    if not eras:
        return years

    return [y for y in years if any(start <= y < start + ERA_LENGTH for start in eras)]


@functools.lru_cache(maxsize=1)
def known_driver_names():
    """
    Every driver's full name and surname in the data, normalised. A guess
    that is exactly another real driver is never read as a typo.
    """

    normalise_text = helpers["normalise_text"]
    names = set()

    for season in load_data()["seasons"]:
        for team in season["teams"]:
            for driver in team["drivers"]:
                parts = normalise_text(driver["name"]).split()
                if not parts:
                    continue
                names.add(" ".join(parts))
                if len(parts) >= 2:
                    names.add(" ".join(parts[1:]))
                    names.add(parts[-1])

    return frozenset(names)


# ---------- game state ----------

def current_game():

    game = session.get("racing")

    if not game or game.get("year") not in seasons_by_year():
        return None, None

    return game, seasons_by_year()[game["year"]]


def entries(season):

    for team in season["teams"]:
        for driver in team["drivers"]:
            yield team, driver


def seat_count(season):

    return sum(1 for _, d in entries(season) if d["seat"])


def found_seats(season, found):

    return sum(1 for _, d in entries(season) if d["seat"] and d["id"] in found)


def is_finished(game, season):

    return game.get("gave_up") or found_seats(season, game["found"]) == seat_count(season)


def matching_drivers(guess, season, typing=False):
    """
    The driver ids in this season the guess most likely means: exact
    matches first (full name, or surname), then close spellings.
    """

    normalise_text = helpers["normalise_text"]
    match_strength = helpers["match_strength"]
    typo_score = helpers["typo_score"]

    people = {}
    for _, driver in entries(season):
        people[driver["id"]] = driver["name"]

    scored = [(match_strength(guess, name), driver_id) for driver_id, name in people.items()]
    best = max((score for score, _ in scored), default=0)

    if best > 0:
        return [driver_id for score, driver_id in scored if score == best]

    plain = normalise_text(guess)

    if not plain or plain in known_driver_names():
        return []

    if typing and any(name.startswith(plain) for name in known_driver_names()):
        return []

    close = [(typo_score(guess, name, typing=typing), driver_id) for driver_id, name in people.items()]
    close = [(score, driver_id) for score, driver_id in close if score is not None]

    if not close:
        return []

    closest = min(score for score, _ in close)

    return [driver_id for score, driver_id in close if score == closest]


def reveal(season, driver_ids, hints=None):
    """
    What the page may show for these drivers: their name on every seat or
    stand-in line they had that season.
    """

    shown = {}

    for _, driver in entries(season):
        if driver["id"] in driver_ids:
            shown[driver["key"]] = {
                "name": driver["name"],
                "flag": driver["flag"],
                "number": driver["number"],
            }

    return shown


def hint_view(season, hints):
    """
    Hints taken so far: level 1 shows the nationality, level 2 adds the
    car number.
    """

    shown = {}

    for _, driver in entries(season):
        level = hints.get(driver["key"], 0)
        if level:
            shown[driver["key"]] = {
                "flag": driver["flag"],
                "nationality": driver["nationality"],
                "number": driver["number"] if level >= 2 else "",
            }

    return shown


def summary(game, season):

    found = set(game["found"])

    return {
        "found": found_seats(season, found),
        "seats": seat_count(season),
        "standins_found": sum(1 for _, d in entries(season) if not d["seat"] and d["id"] in found),
        "standins": sum(1 for _, d in entries(season) if not d["seat"]),
        "finished": bool(is_finished(game, season)),
        "hints": sum(game["hints"].values()),
        "guesses": game["guesses"],
    }


def new_game(year):

    session["racing"] = {
        "year": year,
        "found": [],
        "hints": {},
        "guesses": 0,
        "gave_up": False,
    }


# ---------- pages ----------

@bp.route("/")
def home():

    eras = picked_eras(request.args.get("eras") or session.get("racing_eras", ""))
    years = sorted(seasons_by_year())

    return render_template(
        "racing_home.html",
        era_groups=era_groups(),
        picked_eras=eras,
        first_year=years[0] if years else "",
        last_year=years[-1] if years else "",
    )


@bp.route("/play")
def play():

    eras = picked_eras(request.args.get("eras", ""))
    session["racing_eras"] = ",".join(str(e) for e in eras)

    years = years_for(eras)
    if not years:
        return redirect("/racing/")

    current = session.get("racing", {}).get("year")
    choices = [y for y in years if y != current] or years
    new_game(random.choice(choices))

    return redirect("/racing/game")


@bp.route("/game")
def game_page():

    game, season = current_game()

    if not game:
        return redirect("/racing/")

    finished = is_finished(game, season)
    shown = set(game["found"])

    if finished:
        shown = {d["id"] for _, d in entries(season)}

    return render_template(
        "racing_game.html",
        season=season,
        revealed=reveal(season, shown),
        found_ids=set(game["found"]),
        hints=hint_view(season, game["hints"]),
        stats=summary(game, season),
        gave_up=game.get("gave_up", False),
        eras=session.get("racing_eras", ""),
    )


@bp.route("/guess", methods=["POST"])
def guess():
    """
    Checks a guess. With typing=1 (sent while the player types) only a
    single new driver is accepted and nothing else is reported, so a
    half-typed name never counts as a miss and no answers leak.
    """

    game, season = current_game()

    if not game or is_finished(game, season):
        return jsonify(ok=False)

    text = (request.form.get("guess") or "").strip()
    typing = request.form.get("typing") == "1"
    found = game["found"]

    if not helpers["normalise_text"](text):
        return jsonify(ok=False, message="✏️ Type a driver's name first", tone="warn")

    matches = matching_drivers(text, season, typing=typing)
    new = [driver_id for driver_id in matches if driver_id not in found]

    if typing and len(new) != 1:
        return jsonify(ok=False)

    if not typing:
        game["guesses"] += 1

    if len(new) == 1:
        found.append(new[0])
        session.modified = True
        # A driver can hold a seat at one team and stand in at another
        mine = [d for _, d in entries(season) if d["id"] == new[0]]
        if any(d["seat"] for d in mine):
            message = "✅ Correct"
        else:
            message = f"⭐ Stand-in! {mine[0]['name']}"
        return jsonify(
            ok=True,
            message=message,
            tone="good",
            revealed=reveal(season, {new[0]}),
            stats=summary(game, season),
        )

    session.modified = True

    if len(new) > 1:
        return jsonify(ok=False, message="🤔 More than one driver matches that - try their full name", tone="warn")

    if matches:
        return jsonify(ok=False, message="⚠ Already found", tone="warn")

    return jsonify(ok=False, message=f"❌ Didn't race in {season['year']}", tone="bad")


@bp.route("/hint", methods=["POST"])
def hint():
    """
    A hint on one empty seat: first the driver's nationality, then their
    car number.
    """

    game, season = current_game()

    if not game or is_finished(game, season):
        return jsonify(ok=False)

    key = request.form.get("key", "")
    driver = next((d for _, d in entries(season) if d["key"] == key and d["seat"]), None)

    if not driver or driver["id"] in game["found"]:
        return jsonify(ok=False)

    level = game["hints"].get(key, 0)
    if level < 2 and driver["number"]:
        game["hints"][key] = level + 1
    elif level < 1:
        game["hints"][key] = 1
    session.modified = True

    return jsonify(ok=True, hints=hint_view(season, game["hints"]), stats=summary(game, season))


@bp.route("/give-up", methods=["POST"])
def give_up():

    game, _ = current_game()

    if game:
        game["gave_up"] = True
        session.modified = True

    return redirect("/racing/game")
