"""Online co-op: two players team up to find every starter together.

Both players guess at the same time from their own phones against one
shared clock (COOP_SECONDS for the whole game). There are no lives and no
turns: a correct name counts for the team and is marked with the colour of
whoever found it. Wrong guesses only show to the player who made them.

The game ends when all 22 starters are found or the clock runs out.
head_to_head.py's matching is reused so names are checked the same way.
"""

import time

import head_to_head as rules


COOP_SECONDS = 10 * 60

# Small allowance for page load / network lag
GRACE_SECONDS = 2


def start_clock(state):
    """Called when the second player joins: the 10 minutes start now."""

    state["ends_at"] = time.time() + COOP_SECONDS


def seconds_left(state):

    ends_at = state.get("ends_at")

    if ends_at is None:
        return COOP_SECONDS

    return max(0, ends_at - time.time())


def total_starters(state):

    return sum(len(team["players"]) for team in state["match"]["teams"])


def expired(state, soft=False):
    """soft: the browser's own time-up signal, allowing a second of drift."""

    if state.get("ends_at") is None:
        return False

    if soft:
        return seconds_left(state) <= 1

    return time.time() > state["ends_at"] + GRACE_SECONDS


def finish_on_time(state):

    found = len(state["found_by"])
    state["game_over"] = True
    state["last_result"] = f"⏰ Time's up! You found {found}/{total_starters(state)} together."


def _clock_text(seconds):

    seconds = int(seconds)

    return f"{seconds // 60}:{seconds % 60:02d}"


def apply_guess(state, player_index, guess, auto=False):
    """One guess from either player.

    Returns (changed, message). changed means the shared game moved on and
    must be saved; message is for the player who guessed. With auto (the
    page checking as they type) only a clear new starter counts, and
    anything else is ignored quietly.
    """

    if state["game_over"]:
        return False, ""

    if expired(state):
        finish_on_time(state)
        return True, ""

    if not guess:
        return False, ""

    match = state["match"]
    player = state["players"][player_index]

    matches = rules._find_players(match, guess, "players")
    unfound = [name for name in matches if name not in state["found_by"]]

    if len(unfound) == 1:

        starter = unfound[0]
        state["found_by"][starter] = player_index
        player["found"].append(starter)
        state["last_found"] = starter
        state["last_result"] = f"✅ {player['name']} found {starter}!"

        if len(state["found_by"]) >= total_starters(state):
            state["game_over"] = True
            state["last_result"] = (
                f"🎉 All {total_starters(state)} found with "
                f"{_clock_text(seconds_left(state))} to spare!"
            )

        return True, state["last_result"]

    if auto:
        return False, ""

    if matches and not unfound:
        finder = state["players"][state["found_by"][matches[0]]]["name"]
        return False, f"⚠ {matches[0]} is already found (by {finder})."

    if len(unfound) > 1:
        return False, "🤔 More than one player matches that. Try their full name."

    bench_matches = rules._find_players(match, guess, "substitutes")

    if bench_matches:
        return False, f"🟡 {bench_matches[0]} was on the bench."

    return False, f"❌ \"{guess}\" didn't start."
