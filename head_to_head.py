"""Head to head mode: two players share one device and take turns.

Each player has 3 lives. On your turn you make one guess:
  - a new starter        -> you score them, turn passes
  - a sub (near miss)    -> no penalty, turn passes
  - a wrong name         -> you lose a life, turn passes
  - already found, or a guess that fits two starters
                         -> no penalty, guess again
First player to lose all their lives loses. If every starter is found
before that, the player with the most lives left wins. Level on lives:
most starters found wins, and if that's level too it's a draw.

Each turn has a TURN_SECONDS timer. Running out of time counts as a
wrong guess: you lose a life and the turn passes. The server checks the
clock itself, so refreshing the page doesn't buy extra time.

Works with any mode that create_match() understands, so new modes only
need adding to H2H_MODES.
"""

import time

from flask import Blueprint
from flask import redirect
from flask import render_template
from flask import request
from flask import session


STARTING_LIVES = 3
TURN_SECONDS = 60

# Small allowance for page load / network lag before a guess is refused
GRACE_SECONDS = 2

# mode key -> label shown on the board
H2H_MODES = {
    "daily": "Daily Challenge",
    "random": "Random Match",
    "bigsix": "Big Six Matchup",
}

bp = Blueprint("head_to_head", __name__)

# Filled in by init_head_to_head() so this module never imports app.py
_create_match = None
_find_best_matches = None
_get_display_name = None
_build_rows = None
_daily_match = None


def init_head_to_head(
    app,
    create_match,
    find_best_matches,
    get_display_name,
    build_rows,
    daily_match
):
    """daily_match() returns today's daily challenge match, or None."""

    global _create_match, _find_best_matches
    global _get_display_name, _build_rows, _daily_match

    _create_match = create_match
    _find_best_matches = find_best_matches
    _get_display_name = get_display_name
    _build_rows = build_rows
    _daily_match = daily_match

    app.register_blueprint(bp)


def _clean_name(raw, fallback):

    name = (raw or "").strip()[:20]

    return name or fallback


SOLO_KEYS = ("match", "found_players", "mode")


def _new_match(mode):
    """A fresh match for head to head, or None if none could be loaded."""

    if mode == "daily":
        # Same fixture as today's solo daily challenge. Head to head games
        # don't count towards the daily streak or history.
        return _daily_match()

    # create_match() writes the solo game's session keys. Keep any solo
    # game in progress safe and take the new match for head to head.
    saved = {key: session[key] for key in SOLO_KEYS if key in session}

    try:
        if not _create_match(mode):
            return None
        return session["match"]
    finally:
        for key in SOLO_KEYS:
            session.pop(key, None)
        session.update(saved)


def _start_game(mode, names):
    """Start a game. Returns False if no match could be loaded."""

    match = _new_match(mode)

    if match is None:
        return False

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
        "turn_started": time.time(),
    }

    return True


def _find_players(match, guess, key, typing=False):
    """Starters (key "players") or subs the guess names. The other group
    is passed along so a spelling slip can't land on the wrong player."""

    starters = []
    substitutes = []

    for team in match["teams"]:
        starters += [player["name"] for player in team["players"]]
        substitutes += team["substitutes"]

    if key == "players":
        names, rivals = starters, substitutes
    else:
        names, rivals = substitutes, starters

    return _find_best_matches(guess, names, rivals=rivals, typing=typing)


def turn_seconds(state):
    """Time per guess. Online games can pick their own (1 minute to 24 hours)."""

    return state.get("turn_seconds") or TURN_SECONDS


def seconds_left(state):

    elapsed = time.time() - state.get("turn_started", time.time())

    return max(0, turn_seconds(state) - elapsed)


def _turn_expired(state):

    elapsed = time.time() - state.get("turn_started", time.time())

    return elapsed > turn_seconds(state) + GRACE_SECONDS


def apply_timeout(state):
    """The current player ran out of time: lose a life, turn passes."""

    if state["game_over"]:
        return state

    current = state["players"][state["turn"]]
    current["lives"] -= 1

    state["last_result"] = (
        f"⏰ Time's up! {current['name']} loses a life."
    )

    return _end_turn(state)


def _turn_expired_soft(state):
    """For the browser's own time-up signal: allow a second of clock drift."""

    return seconds_left(state) <= 1


def apply_guess(state, guess):
    """Apply one guess to the game state. Returns the updated state."""

    if state["game_over"]:
        return state

    if _turn_expired(state):
        return apply_timeout(state)

    if not guess:
        return state

    current = state["players"][state["turn"]]
    match = state["match"]

    matches = _find_players(match, guess, "players")
    unfound = [name for name in matches if name not in state["found_by"]]

    if matches and not unfound:

        state["last_result"] = (
            f"⚠ {matches[0]} is already found. "
            f"{current['name']}, guess again."
        )
        return state

    if len(unfound) > 1:

        state["last_result"] = (
            "🤔 More than one player matches that. "
            f"{current['name']}, try their full name."
        )
        return state

    starter = unfound[0] if unfound else None

    if starter:

        state["found_by"][starter] = state["turn"]
        current["found"].append(starter)
        # The page flips this player's shirt
        state["last_found"] = starter
        state["last_result"] = (
            f"✅ {current['name']} found {starter}!"
        )

    else:

        bench_matches = _find_players(match, guess, "substitutes")
        bench = bench_matches[0] if bench_matches else None

        if bench:
            # Near miss: no life lost, but the turn still passes
            state["last_result"] = (
                f"🟡 {bench} was on the bench. "
                f"No life lost."
            )
        else:
            current["lives"] -= 1
            state["last_result"] = (
                f"❌ \"{guess}\" didn't start. "
                f"{current['name']} loses a life."
            )

    return _end_turn(state)


def _end_turn(state):
    """Check for a winner, otherwise hand the turn to the other player."""

    current = state["players"][state["turn"]]
    match = state["match"]

    total_starters = sum(len(team["players"]) for team in match["teams"])

    if current["lives"] <= 0:

        state["game_over"] = True
        state["winner"] = 1 - state["turn"]

    elif len(state["found_by"]) >= total_starters:

        state["game_over"] = True
        # Most lives left wins; if lives are level, most starters found
        scores = [
            (player["lives"], len(player["found"]))
            for player in state["players"]
        ]

        if scores[0] == scores[1]:
            state["winner"] = None
        else:
            state["winner"] = 0 if scores[0] > scores[1] else 1

    else:

        state["turn"] = 1 - state["turn"]
        state["turn_started"] = time.time()

    return state


@bp.route("/h2h/new")
def h2h_setup():

    return render_template("h2h_setup.html", names=["", ""], error="")


def _no_match(names):

    return render_template(
        "h2h_setup.html",
        names=names,
        error="Couldn't load a match right now. Please try again.",
    )


@bp.route("/h2h/start", methods=["POST"])
def h2h_start():

    mode = request.form.get("mode", "random")

    if mode not in H2H_MODES:
        mode = "random"

    names = [
        _clean_name(request.form.get("player1"), "Player 1"),
        _clean_name(request.form.get("player2"), "Player 2"),
    ]

    if not _start_game(mode, names):
        return _no_match(names)

    return redirect("/h2h")


@bp.route("/h2h/rematch")
def h2h_rematch():

    state = session.get("h2h")

    if not state:
        return redirect("/")

    names = [player["name"] for player in state["players"]]

    # Whoever went second last time goes first this time
    if not _start_game(state["mode"], names[::-1]):
        return _no_match(names)

    return redirect("/h2h")


@bp.route("/h2h", methods=["GET", "POST"])
def h2h_game():

    state = session.get("h2h")

    if not state:
        return redirect("/")

    if request.method == "POST":

        if request.form.get("timeout"):
            if _turn_expired_soft(state):
                state = apply_timeout(state)
        else:
            guess = request.form.get("guess", "").strip()
            state = apply_guess(state, guess)

        session["h2h"] = state

        # Post/redirect/get so a refresh doesn't resubmit the guess
        return redirect("/h2h")

    # Clock ran out while nobody was submitting (e.g. tab left open)
    if not state["game_over"] and _turn_expired(state):
        state = apply_timeout(state)
        session["h2h"] = state

    return render_template(
        "head_to_head.html",
        state=state,
        match=state["match"],
        mode_label=H2H_MODES.get(state["mode"], state["mode"]),
        lives_max=STARTING_LIVES,
        get_display_name=_get_display_name,
        build_rows=_build_rows,
        seconds_left=int(round(seconds_left(state))),
        turn_seconds=TURN_SECONDS,
    )


@bp.route("/h2h/quit")
def h2h_quit():

    session.pop("h2h", None)

    return redirect("/")
