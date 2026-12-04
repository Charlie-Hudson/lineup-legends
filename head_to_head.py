"""Head to head mode: two players share one device and take turns.

Each player has 3 lives. On your turn you make one guess:
  - a new starter        -> you score them, turn passes
  - a wrong name / a sub -> you lose a life, turn passes
  - already found        -> no penalty, guess again
First player to lose all their lives loses. If every starter is found
before that, the player who found the most wins (equal counts = draw).

Works with any mode that create_match() understands, so new modes only
need adding to H2H_MODES.
"""

from flask import Blueprint
from flask import redirect
from flask import render_template
from flask import request
from flask import session


STARTING_LIVES = 3

# mode key -> label shown on the board
H2H_MODES = {
    "random": "Random Match",
    "bigsix": "Big Six Matchup",
}

bp = Blueprint("head_to_head", __name__)

# Filled in by init_head_to_head() so this module never imports app.py
_create_match = None
_player_matches = None
_get_display_name = None


def init_head_to_head(app, create_match, player_matches, get_display_name):

    global _create_match, _player_matches, _get_display_name

    _create_match = create_match
    _player_matches = player_matches
    _get_display_name = get_display_name

    app.register_blueprint(bp)


def _clean_name(raw, fallback):

    name = (raw or "").strip()[:20]

    return name or fallback


def _start_game(mode, names):

    # create_match() stores the fixture in session["match"]. Move it into
    # the head to head state so it doesn't leak into the solo game.
    _create_match(mode)

    match = session.pop("match")
    session.pop("found_players", None)

    session["h2h"] = {
        "mode": mode,
        "match": match,
        "players": [
            {"name": name, "lives": STARTING_LIVES, "found": []}
            for name in names
        ],
        "turn": 0,
        "found_by": {},
        "last_result": "",
        "winner": None,
        "game_over": False,
    }


def _find_player(match, guess, key):

    for team in match["teams"]:

        if key == "players":
            names = [player["name"] for player in team["players"]]
        else:
            names = team["substitutes"]

        for name in names:
            if _player_matches(guess, name):
                return name

    return None


def apply_guess(state, guess):
    """Apply one guess to the game state. Returns the updated state."""

    if state["game_over"] or not guess:
        return state

    current = state["players"][state["turn"]]
    match = state["match"]

    starter = _find_player(match, guess, "players")

    if starter and starter in state["found_by"]:

        state["last_result"] = (
            f"⚠ {starter} is already found. "
            f"{current['name']}, guess again."
        )
        return state

    if starter:

        state["found_by"][starter] = state["turn"]
        current["found"].append(starter)
        state["last_result"] = (
            f"✅ {current['name']} found {starter}!"
        )

    else:

        current["lives"] -= 1

        bench = _find_player(match, guess, "substitutes")

        if bench:
            state["last_result"] = (
                f"🟡 {bench} was on the bench. "
                f"{current['name']} loses a life."
            )
        else:
            state["last_result"] = (
                f"❌ \"{guess}\" didn't start. "
                f"{current['name']} loses a life."
            )

    total_starters = sum(len(team["players"]) for team in match["teams"])

    if current["lives"] <= 0:

        state["game_over"] = True
        state["winner"] = 1 - state["turn"]

    elif len(state["found_by"]) >= total_starters:

        state["game_over"] = True
        scores = [len(player["found"]) for player in state["players"]]

        if scores[0] == scores[1]:
            state["winner"] = None
        else:
            state["winner"] = 0 if scores[0] > scores[1] else 1

    else:

        state["turn"] = 1 - state["turn"]

    return state


@bp.route("/h2h/start", methods=["POST"])
def h2h_start():

    mode = request.form.get("mode", "random")

    if mode not in H2H_MODES:
        mode = "random"

    names = [
        _clean_name(request.form.get("player1"), "Player 1"),
        _clean_name(request.form.get("player2"), "Player 2"),
    ]

    _start_game(mode, names)

    return redirect("/h2h")


@bp.route("/h2h/rematch")
def h2h_rematch():

    state = session.get("h2h")

    if not state:
        return redirect("/")

    names = [player["name"] for player in state["players"]]

    # Whoever went second last time goes first this time
    _start_game(state["mode"], names[::-1])

    return redirect("/h2h")


@bp.route("/h2h", methods=["GET", "POST"])
def h2h_game():

    state = session.get("h2h")

    if not state:
        return redirect("/")

    if request.method == "POST":

        guess = request.form.get("guess", "").strip()
        session["h2h"] = apply_guess(state, guess)

        # Post/redirect/get so a refresh doesn't resubmit the guess
        return redirect("/h2h")

    return render_template(
        "head_to_head.html",
        state=state,
        match=state["match"],
        mode_label=H2H_MODES.get(state["mode"], state["mode"]),
        lives_max=STARTING_LIVES,
        get_display_name=_get_display_name,
    )


@bp.route("/h2h/quit")
def h2h_quit():

    session.pop("h2h", None)

    return redirect("/")
