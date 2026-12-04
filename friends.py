"""Friends: add players by username, accept requests, and challenge friends.

A request waits until the other player accepts it. Either player can remove
a friend at any time, and blocking stops someone from sending requests or
challenges. A challenge is an online head to head game (online_h2h.py)
that only the challenged friend can join; they see it on the home page
badge and on their friends page.
"""

from flask import Blueprint
from flask import g
from flask import jsonify
from flask import redirect
from flask import render_template
from flask import request

import online_store

from accounts import login_required
from online_h2h import DEFAULT_LENGTH
from online_h2h import DEFAULT_TURN
from online_h2h import GAME_LENGTHS
from online_h2h import KINDS
from online_h2h import TURN_TIMES
from online_h2h import duration_label
from online_h2h import ONLINE_MODES
from online_h2h import new_waiting_game


bp = Blueprint("friends", __name__)

MAX_FRIENDS = 200


def init_friends(app):

    app.register_blueprint(bp)

    @app.context_processor
    def incoming_counts():
        """Badge numbers for the home page, for logged in players."""

        user = g.get("user")

        if not user:
            return {"incoming": None}

        try:
            challenges, requests = online_store.count_incoming(user["id"])
        except Exception:
            app.logger.exception("Couldn't count incoming challenges")
            return {"incoming": None}

        return {"incoming": {"challenges": challenges, "requests": requests,
                             "total": challenges + requests}}


def _back(message="", error=""):

    if error:
        return redirect("/friends?error=" + error)

    return redirect("/friends" + ("?note=" + message if message else ""))


def _other(user_id_text):
    """The other player from a form or URL, or None."""

    try:
        other = online_store.get_user(int(user_id_text))
    except (TypeError, ValueError):
        return None

    if not other or other["id"] == g.user["id"]:
        return None

    return other


@bp.route("/friends")
@login_required
def friends_page():

    me = g.user["id"]
    rows = online_store.friend_rows(me)

    friends = [row for row in rows if row["status"] == "accepted"]
    incoming = [row for row in rows if row["status"] == "pending" and row["requested_by"] != me]
    outgoing = [row for row in rows if row["status"] == "pending" and row["requested_by"] == me]
    blocked = [row for row in rows if row["status"] == "blocked" and row["blocked_by"] == me]

    challenges = online_store.open_challenges(me)

    return render_template(
        "friends.html",
        friends=friends,
        incoming=incoming,
        outgoing=outgoing,
        blocked=blocked,
        challenges_in=[c for c in challenges if c["to_id"] == me],
        challenges_out={c["to_id"]: c for c in challenges if c["from_id"] == me},
        modes=ONLINE_MODES,
        kinds=KINDS,
        turn_times=[(seconds, duration_label(seconds, short=True)) for seconds in TURN_TIMES],
        game_lengths=[(seconds, duration_label(seconds, short=True)) for seconds in GAME_LENGTHS],
        default_turn=DEFAULT_TURN,
        default_length=DEFAULT_LENGTH,
        note=request.args.get("note", ""),
        error=request.args.get("error", ""),
    )


@bp.route("/friends/count")
@login_required
def count():
    """For the badge to update without a page refresh."""

    challenges, requests = online_store.count_incoming(g.user["id"])

    return jsonify({"challenges": challenges, "requests": requests})


@bp.route("/friends/add", methods=["POST"])
@login_required
def add():

    me = g.user["id"]
    name = request.form.get("username", "").strip()
    other = online_store.get_user_by_name(name) if name else None

    if not other:
        return _back(error="No player with that username.")

    if other["id"] == me:
        return _back(error="That's you!")

    existing = online_store.get_friendship(me, other["id"])

    if existing:
        if existing["status"] == "accepted":
            return _back(f"You're already friends with {other['username']}.")
        if existing["status"] == "blocked":
            if existing["blocked_by"] == me:
                return _back(error=f"Unblock {other['username']} first.")
            # Don't tell people they've been blocked
            return _back(f"Friend request sent to {other['username']}.")
        if existing["requested_by"] != me:
            # They already asked us: adding them back accepts it
            online_store.set_friendship(me, other["id"], "accepted", existing["requested_by"])
            return _back(f"You and {other['username']} are now friends.")
        return _back(f"Friend request sent to {other['username']}.")

    if len(online_store.friend_rows(me)) >= MAX_FRIENDS:
        return _back(error="Your friends list is full.")

    online_store.set_friendship(me, other["id"], "pending", me)

    return _back(f"Friend request sent to {other['username']}.")


@bp.route("/friends/<int:other_id>/<action>", methods=["POST"])
@login_required
def respond(other_id, action):

    me = g.user["id"]
    other = _other(other_id)

    if other is None:
        return _back(error="That player doesn't exist any more.")

    existing = online_store.get_friendship(me, other["id"])

    if action == "accept":
        if existing and existing["status"] == "pending" and existing["requested_by"] != me:
            online_store.set_friendship(me, other["id"], "accepted", existing["requested_by"])
            return _back(f"You and {other['username']} are now friends.")
        return _back()

    if action in ("decline", "remove", "cancel"):
        if existing and existing["status"] != "blocked":
            online_store.delete_friendship(me, other["id"])
        return _back()

    if action == "block":
        online_store.set_friendship(me, other["id"], "blocked", me, blocked_by=me)
        _cancel_challenges_between(me, other["id"])
        return _back(f"{other['username']} is blocked.")

    if action == "unblock":
        if existing and existing["status"] == "blocked" and existing["blocked_by"] == me:
            online_store.delete_friendship(me, other["id"])
        return _back(f"{other['username']} is unblocked.")

    if action == "challenge":
        if not existing or existing["status"] != "accepted":
            return _back(error="You can only challenge friends.")
        return _challenge(other)

    return _back()


def _challenge(other):

    me = g.user["id"]

    # One open challenge per friend: reuse it if there is one
    for challenge in online_store.open_challenges(me):
        if challenge["from_id"] == me and challenge["to_id"] == other["id"]:
            return redirect(f"/online/{challenge['game_code']}")

    kind = request.form.get("kind", "h2h")
    timing = request.form.get("length" if kind == "coop" else "turn")
    code = new_waiting_game(request.form.get("mode", "random"), g.user, kind, timing)

    if code is None:
        return _back(error="Couldn't load a match right now. Please try again.")

    online_store.create_challenge(code, me, other["id"])

    return redirect(f"/online/{code}")


def _cancel_challenges_between(a, b):

    for challenge in online_store.open_challenges(a):
        if {challenge["from_id"], challenge["to_id"]} == {a, b}:
            _cancel_game(challenge["game_code"])


def _cancel_game(code):

    game = online_store.get_game(code)

    if game and game["status"] == "waiting":
        game["state"]["game_over"] = True
        online_store.save_game(game, status="finished")

    online_store.delete_challenge(code)


@bp.route("/challenge/<code>/decline", methods=["POST"])
@login_required
def decline_challenge(code):

    challenge = online_store.get_challenge(code)

    if challenge and challenge["to_id"] == g.user["id"]:
        _cancel_game(code)

    return _back()
