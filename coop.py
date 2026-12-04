"""Online co-op: two players team up to find every starter together.

Both players guess at the same time from their own phones against one
shared clock for the whole game. The host picks its length (GAME_LENGTHS),
or Unlimited: then there's no game clock, but the game ends if nobody
makes a guess for IDLE_SECONDS (24 hours). There are no lives and no
turns: a correct name counts for the team and is marked with the colour of
whoever found it. Wrong guesses only show to the player who made them.

The game ends when all 22 starters are found or the clock runs out.
head_to_head.py's matching is reused so names are checked the same way.
"""

import time

import head_to_head as rules


COOP_SECONDS = 10 * 60

# Unlimited games end after this long with no guess from either player
IDLE_SECONDS = 24 * 3600

# Small allowance for page load / network lag
GRACE_SECONDS = 2


def game_seconds(state):
    """The game's length in seconds, or None for unlimited."""

    if "game_seconds" in state:
        return state["game_seconds"]

    # Games made before lengths could be picked
    return COOP_SECONDS


def unlimited(state):

    return game_seconds(state) is None


def start_clock(state):
    """Called when the second player joins: the clock starts now."""

    now = time.time()
    state["last_guess_at"] = now

    if not unlimited(state):
        state["ends_at"] = now + game_seconds(state)


def _deadline(state):

    if unlimited(state):
        last = state.get("last_guess_at")
        return None if last is None else last + IDLE_SECONDS

    return state.get("ends_at")


def seconds_left(state):
    """Game time left, or for unlimited games, time left to make a guess."""

    deadline = _deadline(state)

    if deadline is None:
        return game_seconds(state) or IDLE_SECONDS

    return max(0, deadline - time.time())


def total_starters(state):

    return sum(len(team["players"]) for team in state["match"]["teams"])


def expired(state, soft=False):
    """soft: the browser's own time-up signal, allowing a second of drift."""

    deadline = _deadline(state)

    if deadline is None:
        return False

    if soft:
        return seconds_left(state) <= 1

    return time.time() > deadline + GRACE_SECONDS


def finish_on_time(state):

    found = len(state["found_by"])
    state["game_over"] = True

    if unlimited(state):
        state["last_result"] = (
            f"⏰ Nobody guessed for 24 hours, so the game ended. "
            f"You found {found}/{total_starters(state)} together."
        )
    else:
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

    # While typing (auto) only exact names count; slips count on Submit
    matches = rules._find_players(match, guess, "players", typos=not auto)
    unfound = [name for name in matches if name not in state["found_by"]]

    if not auto:
        # Any real guess keeps an unlimited game going for another 24 hours
        state["last_guess_at"] = time.time()

    if len(unfound) == 1:

        starter = unfound[0]
        state["last_guess_at"] = time.time()
        state["found_by"][starter] = player_index
        player["found"].append(starter)
        state["last_found"] = starter
        state["last_result"] = f"✅ {player['name']} found {starter}!"

        if len(state["found_by"]) >= total_starters(state):
            state["game_over"] = True
            if unlimited(state):
                state["last_result"] = f"🎉 All {total_starters(state)} found!"
            else:
                state["last_result"] = (
                    f"🎉 All {total_starters(state)} found with "
                    f"{_clock_text(seconds_left(state))} to spare!"
                )

        return True, state["last_result"]

    if auto:
        return False, ""

    # From here the guess didn't find anyone. In unlimited games it still
    # counts as activity, so save it (changed) to restart the 24 hours.
    keep_alive = unlimited(state)

    if matches and not unfound:
        finder = state["players"][state["found_by"][matches[0]]]["name"]
        return keep_alive, f"⚠ {matches[0]} is already found (by {finder})."

    if len(unfound) > 1:
        return keep_alive, "🤔 More than one player matches that. Try their full name."

    bench_matches = rules._find_players(match, guess, "substitutes")

    if bench_matches:
        return keep_alive, f"🟡 {bench_matches[0]} was on the bench."

    return keep_alive, f"❌ \"{guess}\" didn't start."
