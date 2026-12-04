"""Online head to head: two logged in players on their own devices.

Same rules as pass-and-play (head_to_head.py does the actual scoring);
the only difference is where the game lives. Instead of the session
cookie, the game is stored in the database (online_store.py) so both
players see it. Browsers check for changes about once a second.

Two kinds of game share all of this: head to head (take turns, lives)
and co-op (coop.py: both guess at once against a shared 10 minute clock).

Flow:
  1. A player picks a match on /online and gets a 5 letter code and link
  2. They send it to a friend, who opens it and taps Join
  3. Both play on /online/<code>; the host goes first, rematches swap
"""

import time

from flask import Blueprint
from flask import abort
from flask import g
from flask import jsonify
from flask import redirect
from flask import render_template
from flask import request

import coop
import head_to_head as rules
import online_store

from accounts import login_required


bp = Blueprint("online_h2h", __name__)

# Online games are always head to head against another player, so the
# single-player Daily Challenge isn't offered here
ONLINE_MODES = {key: label for key, label in rules.H2H_MODES.items() if key != "daily"}

# Kind of online game -> label
KINDS = {"h2h": "Head to Head", "coop": "Co-op"}


def kind_of(state):
    """Games made before co-op existed have no kind: they're head to head."""

    return state.get("kind", "h2h")


def _clean_kind(kind):

    return kind if kind in KINDS else "h2h"

# How often browsers check for the other player's move
POLL_SECONDS = 1.5

# Attempts to save a move if the other player saved at the same moment
SAVE_RETRIES = 5

_get_display_name = None
_build_rows = None


def init_online_h2h(app, get_display_name, build_rows):

    global _get_display_name, _build_rows

    _get_display_name = get_display_name
    _build_rows = build_rows

    app.register_blueprint(bp)


def _new_state(mode, host, guest=None, kind="h2h"):
    """A fresh game, or None if no match could be loaded."""

    match = rules._new_match(mode)

    if match is None:
        return None

    players = [host] + ([guest] if guest else [])

    return {
        "kind": kind,
        "mode": mode,
        "match": match,
        "players": [
            {
                "name": player["username"],
                "user_id": player["id"],
                "lives": rules.STARTING_LIVES,
                "found": [],
            }
            for player in players
        ],
        "turn": 0,
        "found_by": {},
        "last_result": "",
        "winner": None,
        "game_over": False,
        "turn_started": time.time(),
        "rematch_code": None,
    }


def _my_index(game):
    """0 or 1 for the logged in player, or None if they're not in the game."""

    for index, player in enumerate(game["state"]["players"]):
        if player["user_id"] == g.user["id"]:
            return index

    return None


def _change(code, change):
    """Load a game, apply change(game) and save it, retrying on clashes.

    change() returns the extra columns to save (like status), or None to
    leave the game as it is.
    """

    for _ in range(SAVE_RETRIES):

        game = online_store.get_game(code)

        if game is None:
            return None

        columns = change(game)

        if columns is None:
            return game

        if game["state"]["game_over"]:
            columns["status"] = "finished"

        if online_store.save_game(game, **columns):
            return game

    # Gave up after repeated clashes; the browser will simply try again
    return online_store.get_game(code)


def _start(state):
    """The second player is in: start the clocks."""

    state["turn_started"] = time.time()

    if kind_of(state) == "coop":
        coop.start_clock(state)


def _expire_clock(game):
    """Time ran out with nobody submitting (e.g. the player left)."""

    state = game["state"]

    if kind_of(state) == "coop":
        if game["status"] == "playing" and not state["game_over"] and coop.expired(state):
            coop.finish_on_time(state)
            return {}
        return None

    if game["status"] == "playing" and not state["game_over"] and rules._turn_expired(state):
        rules.apply_timeout(state)
        return {}

    return None


# ---------- lobby ----------

@bp.route("/online")
@login_required
def lobby():

    return render_template(
        "online_lobby.html",
        my_games=online_store.recent_games(g.user["id"]),
        error=request.args.get("error", ""),
    )


@bp.route("/online/create", methods=["POST"])
@login_required
def create():

    mode = request.form.get("mode", "random")
    kind = request.form.get("kind", "h2h")

    code = new_waiting_game(mode, g.user, kind)

    if code is None:
        return redirect("/online?error=Couldn't load a match right now. Please try again.")

    return redirect(f"/online/{code}")


def new_waiting_game(mode, host, kind="h2h"):
    """Make a game waiting for a second player. Returns its code, or None."""

    if mode not in ONLINE_MODES:
        mode = "random"

    state = _new_state(mode, host, kind=_clean_kind(kind))

    if state is None:
        return None

    # Keep the database tidy; cheap enough to do here
    online_store.delete_stale_games()

    return online_store.create_game(host["id"], state)


@bp.route("/online/join", methods=["POST"])
@login_required
def join_by_code():

    code = "".join(ch for ch in request.form.get("code", "") if ch.isalnum()).upper()

    if not code or not online_store.get_game(code):
        return redirect("/online?error=No game found with that code.")

    return redirect(f"/online/join/{code}")


@bp.route("/online/join/<code>", methods=["GET", "POST"])
@login_required
def join(code):

    code = code.upper()
    game = online_store.get_game(code)

    if game is None:
        return redirect("/online?error=That game doesn't exist any more.")

    if _my_index(game) is not None or game["status"] != "waiting":
        # Already in it, or it's started without us: the game page sorts it out
        return redirect(f"/online/{code}")

    challenge = online_store.get_challenge(code)

    if challenge and challenge["to_id"] != g.user["id"]:
        return redirect("/online?error=That challenge was sent to someone else.")

    if request.method == "POST":

        def take_seat(game):
            if game["status"] != "waiting" or _my_index(game) is not None:
                return None
            state = game["state"]
            state["players"].append({
                "name": g.user["username"],
                "user_id": g.user["id"],
                "lives": rules.STARTING_LIVES,
                "found": [],
            })
            # The clock starts now, not when the game was made
            _start(state)
            return {"guest_id": g.user["id"], "status": "playing"}

        _change(code, take_seat)

        return redirect(f"/online/{code}")

    return render_template(
        "online_join.html",
        code=code,
        host=game["state"]["players"][0]["name"],
        mode_label=rules.H2H_MODES.get(game["state"]["mode"], ""),
        kind=kind_of(game["state"]),
        kind_label=KINDS[kind_of(game["state"])],
    )


# ---------- playing ----------

@bp.route("/online/<code>")
@login_required
def play(code):

    code = code.upper()
    game = _change(code, _expire_clock)

    if game is None:
        return redirect("/online?error=That game doesn't exist any more.")

    me = _my_index(game)

    if me is None:
        if game["status"] == "waiting":
            return redirect(f"/online/join/{code}")
        return redirect("/online?error=That game is already full.")

    state = game["state"]
    common = {
        "code": code,
        "game": game,
        "state": state,
        "me": me,
        "mode_label": rules.H2H_MODES.get(state["mode"], state["mode"]),
        "kind": kind_of(state),
        "kind_label": KINDS[kind_of(state)],
        "poll_seconds": POLL_SECONDS,
    }

    if game["status"] == "waiting":
        challenge = online_store.get_challenge(code)
        challenged = online_store.get_user(challenge["to_id"]) if challenge else None
        return render_template(
            "online_wait.html",
            challenged=challenged["username"] if challenged else None,
            **common,
        )

    if kind_of(state) == "coop":
        return render_template(
            "online_coop.html",
            match=state["match"],
            get_display_name=_get_display_name,
            build_rows=_build_rows,
            seconds_left=int(round(coop.seconds_left(state))),
            total_starters=coop.total_starters(state),
            **common,
        )

    return render_template(
        "online_game.html",
        match=state["match"],
        lives_max=rules.STARTING_LIVES,
        get_display_name=_get_display_name,
        build_rows=_build_rows,
        seconds_left=int(round(rules.seconds_left(state))),
        my_turn=(not state["game_over"] and state["turn"] == me),
        **common,
    )


@bp.route("/online/<code>/poll")
@login_required
def poll(code):
    """Tiny answer the browser checks to see if anything changed."""

    game = _change(code.upper(), _expire_clock)

    if game is None or _my_index(game) is None:
        return jsonify({"gone": True})

    return jsonify({
        "version": game["version"],
        "status": game["status"],
        "rematch": game["state"].get("rematch_code"),
    })


@bp.route("/online/<code>/guess", methods=["POST"])
@login_required
def guess(code):

    code = code.upper()
    text = request.form.get("guess", "").strip()[:60]
    game = online_store.get_game(code)

    if game is not None and kind_of(game["state"]) == "coop":
        return _coop_guess(code, text)

    def make_guess(game):
        me = _my_index(game)
        state = game["state"]
        if game["status"] != "playing" or me is None or state["turn"] != me:
            return None
        rules.apply_guess(state, text)
        return {}

    _change(code, make_guess)

    return redirect(f"/online/{code}")


def _coop_guess(code, text):
    """Either player, any time. The page sends these in the background
    (auto=1 while typing) and gets JSON back, so the keyboard stays open."""

    auto = request.form.get("auto") == "1"
    outcome = {"changed": False, "message": ""}

    def make_guess(game):
        me = _my_index(game)
        if game["status"] != "playing" or me is None:
            return None
        changed, message = coop.apply_guess(game["state"], me, text, auto=auto)
        outcome["message"] = message
        outcome["changed"] = changed
        return {} if changed else None

    game = _change(code, make_guess)

    if request.form.get("ajax") != "1":
        return redirect(f"/online/{code}")

    return jsonify({
        "accepted": outcome["changed"] and text != "",
        "message": outcome["message"],
        "version": game["version"] if game else None,
    })


@bp.route("/online/<code>/timeout", methods=["POST"])
@login_required
def timeout(code):
    """The browser's clock hit zero. The server double-checks the time."""

    code = code.upper()

    def time_up(game):
        state = game["state"]
        if game["status"] != "playing" or _my_index(game) is None:
            return None
        if kind_of(state) == "coop":
            if state["game_over"] or not coop.expired(state, soft=True):
                return None
            coop.finish_on_time(state)
            return {}
        if state["game_over"] or not rules._turn_expired_soft(state):
            return None
        rules.apply_timeout(state)
        return {}

    _change(code, time_up)

    return redirect(f"/online/{code}")


@bp.route("/online/<code>/leave", methods=["POST"])
@login_required
def leave(code):
    """Cancel a game nobody has joined, or give up a game in play."""

    code = code.upper()

    def give_up(game):
        me = _my_index(game)
        state = game["state"]
        if me is None or state["game_over"]:
            return None
        if game["status"] == "waiting":
            state["game_over"] = True
            return {}
        state["game_over"] = True
        if kind_of(state) == "coop":
            found = len(state["found_by"])
            state["last_result"] = (
                f"🏁 {state['players'][me]['name']} ended the game. "
                f"You found {found}/{coop.total_starters(state)} together."
            )
            return {}
        state["winner"] = 1 - me
        state["last_result"] = f"🏳️ {state['players'][me]['name']} gave up."
        return {}

    _change(code, give_up)

    return redirect("/online")


@bp.route("/online/<code>/rematch", methods=["POST"])
@login_required
def rematch(code):

    code = code.upper()
    game = online_store.get_game(code)

    if game is None or _my_index(game) is None or not game["state"]["game_over"]:
        return redirect("/online")

    if game["state"].get("rematch_code"):
        return redirect(f"/online/{game['state']['rematch_code']}")

    if len(game["state"]["players"]) < 2:
        return redirect("/online")

    old = game["state"]["players"]
    # Whoever went second last time goes first this time
    second = online_store.get_user(old[1]["user_id"])
    first = online_store.get_user(old[0]["user_id"])

    if not first or not second:
        return redirect("/online?error=Your opponent's account no longer exists.")

    state = _new_state(game["state"]["mode"], second, first, kind=kind_of(game["state"]))

    if state is None:
        return redirect(f"/online/{code}")

    new_code = online_store.create_game(second["id"], state)

    def link_rematch(game):
        if game["state"].get("rematch_code"):
            return None
        game["state"]["rematch_code"] = new_code
        return {}

    game = _change(code, link_rematch)
    linked = game["state"].get("rematch_code")

    if linked != new_code:
        # Both asked at once: use the other one, drop ours
        online_store.delete_game(new_code)
        return redirect(f"/online/{linked}")

    # Start the new game straight away with both players
    def start(new_game):
        _start(new_game["state"])
        return {"guest_id": first["id"], "status": "playing"}

    _change(new_code, start)

    return redirect(f"/online/{new_code}")
