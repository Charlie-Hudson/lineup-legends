import functools
import hashlib
import os
import secrets
import sqlite3
import time
import unicodedata

from datetime import date
from datetime import datetime
from datetime import timedelta

from flask import Flask
from flask import render_template
from flask import session
from flask import redirect
from flask import request
from flask import jsonify
from flask import send_from_directory
from flask import g
from flask import has_request_context

from dotenv import load_dotenv
from werkzeug.middleware.proxy_fix import ProxyFix

import classics
import database
import nfl
import online_store

load_dotenv()

app = Flask(__name__)

# Render sits behind a proxy; trust its headers so full links (like the
# link preview image) use https and the real domain.
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

app.jinja_env.add_extension("jinja2.ext.do")

# A fingerprint of the stylesheet, added to its link as ?v=... so phones and
# the offline cache fetch the new styles whenever app.css changes. (It used
# to be a number bumped by hand, and a missed bump left phones showing new
# pages with old styles.)
def _asset_version():
    css = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "css", "app.css")
    try:
        with open(css, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()[:10]
    except OSError:
        return "1"


ASSET_VERSION = _asset_version()


# The site's public address, used in link previews, the sitemap and the
# "canonical" link that tells Google which address is the real one (so the
# old onrender.com address doesn't compete with the custom domain).
# Set SITE_URL to override it, e.g. when testing on your own computer.
SITE_URL = os.getenv("SITE_URL", "https://lineuplegendsgame.com").rstrip("/")
app.config["SITE_URL"] = SITE_URL


@app.context_processor
def page_settings():

    return {
        "asset_version": ASSET_VERSION,
        "site_url": SITE_URL or request.host_url.rstrip("/")
    }

# Set SECRET_KEY in the environment (e.g. on Render). The fallback is random
# per process, so sessions reset on restart if it is not set.
app.secret_key = (
    os.getenv("SECRET_KEY") or
    secrets.token_hex(32)
)

# Login cookie: only sent to this site, and only over https on Render
app.config.update(
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=bool(os.getenv("RENDER")),
    PERMANENT_SESSION_LIFETIME=timedelta(days=60),
)


BIG_SIX = [
    "Arsenal",
    "Chelsea",
    "Liverpool",
    "Manchester City",
    "Manchester United",
    "Tottenham"
]

TEAM_COLOURS = {
    "Arsenal": {"shirt": "#EF0107", "text": "#FFFFFF"},
    "Aston Villa": {"shirt": "#670E36", "text": "#FFFFFF"},
    "Birmingham": {"shirt": "#1D3E8F", "text": "#FFFFFF"},
    "Blackburn": {"shirt": "#009EE0", "text": "#FFFFFF"},
    "Blackpool": {"shirt": "#F68712", "text": "#000000"},
    "Bolton": {"shirt": "#FFFFFF", "text": "#000000"},
    "Bournemouth": {"shirt": "#DA291C", "text": "#FFFFFF"},
    "Brentford": {"shirt": "#D2001C", "text": "#FFFFFF"},
    "Brighton": {"shirt": "#0057B8", "text": "#FFFFFF"},
    "Burnley": {"shirt": "#6C1D45", "text": "#FFFFFF"},
    "Cardiff": {"shirt": "#0070B5", "text": "#FFFFFF"},
    "Chelsea": {"shirt": "#034694", "text": "#FFFFFF"},
    "Crystal Palace": {"shirt": "#1B458F", "text": "#FFFFFF"},
    "Everton": {"shirt": "#003399", "text": "#FFFFFF"},
    "Derby": {"shirt": "#FFFFFF", "text": "#000000"},
    "Fulham": {"shirt": "#FFFFFF", "text": "#000000"},
    "Huddersfield": {"shirt": "#0E63AD", "text": "#FFFFFF"},
    "Hull City": {"shirt": "#F4A300", "text": "#000000"},
    "Portsmouth": {"shirt": "#001489", "text": "#FFFFFF"},
    "QPR": {"shirt": "#1D5BA4", "text": "#FFFFFF"},
    "Reading": {"shirt": "#004494", "text": "#FFFFFF"},
    "Ipswich": {"shirt": "#0057B8", "text": "#FFFFFF"},
    "Leeds": {"shirt": "#FFFFFF", "text": "#000000"},
    "Leicester": {"shirt": "#003090", "text": "#FFFFFF"},
    "Liverpool": {"shirt": "#C8102E", "text": "#FFFFFF"},
    "Luton": {"shirt": "#FF6A13", "text": "#FFFFFF"},
    "Manchester City": {"shirt": "#6CABDD", "text": "#000000"},
    "Manchester United": {"shirt": "#DA291C", "text": "#FFFFFF"},
    "Middlesbrough": {"shirt": "#D71920", "text": "#FFFFFF"},
    "Newcastle": {"shirt": "#241F20", "text": "#FFFFFF"},
    "Norwich": {"shirt": "#FFF200", "text": "#000000"},
    "Nottingham Forest": {"shirt": "#DD0000", "text": "#FFFFFF"},
    "Sheffield United": {"shirt": "#EE2737", "text": "#FFFFFF"},
    "Sheffield Utd": {"shirt": "#EE2737", "text": "#FFFFFF"},
    "Southampton": {"shirt": "#D71920", "text": "#FFFFFF"},
    "Stoke City": {"shirt": "#E30613", "text": "#FFFFFF"},
    "Sunderland": {"shirt": "#EB172B", "text": "#FFFFFF"},
    "Swansea": {"shirt": "#FFFFFF", "text": "#000000"},
    "Tottenham": {"shirt": "#FFFFFF", "text": "#000000"},
    "Watford": {"shirt": "#FBEE23", "text": "#000000"},
    "West Brom": {"shirt": "#122F67", "text": "#FFFFFF"},
    "West Ham": {"shirt": "#7A263A", "text": "#FFFFFF"},
    "Wigan": {"shirt": "#1D59AF", "text": "#FFFFFF"},
    "Wolves": {"shirt": "#FDB913", "text": "#000000"}
}


SPECIAL_LETTERS = {
    "ø": "o",
    "æ": "ae",
    "ß": "ss",
    "ł": "l",
    "đ": "d",
    "ı": "i",
    "þ": "th",
    "ð": "d"
}


def normalise_text(text):

    text = "".join(
        char
        for char in unicodedata.normalize(
            "NFD",
            text or ""
        )
        if unicodedata.category(char) != "Mn"
    ).lower()

    # Letters that don't break down into a plain letter plus an accent
    for char, plain in SPECIAL_LETTERS.items():
        text = text.replace(char, plain)

    for char in ".'’":
        text = text.replace(char, "")

    text = text.replace("-", " ")

    return " ".join(text.split())


def get_display_name(full_name):

    parts = full_name.split()

    if len(parts) <= 2:
        return parts[-1]

    return " ".join(parts[1:])


# How closely a guess matches a player's name.
# Higher is stronger. 0 means no match.
FULL_NAME = 3
INITIAL_AND_SURNAME = 2
NAME_PART = 1


def match_strength(guess, player_name):

    guess = normalise_text(guess)
    parts = normalise_text(player_name).split()

    if not guess or not parts:
        return 0

    if guess == " ".join(parts):
        return FULL_NAME

    guess_parts = guess.split()

    # "Reece James" should match "R. James"
    if len(parts) >= 2 and len(guess_parts) >= 2:

        if (
            len(parts[0]) == 1 and
            guess_parts[0].startswith(parts[0]) and
            guess_parts[1:] == parts[1:]
        ):
            return INITIAL_AND_SURNAME

    valid_names = set()

    for part in parts:

        if len(part) > 2:
            valid_names.add(part)

    if len(parts) >= 2:
        valid_names.add(" ".join(parts[1:]))

    if guess in valid_names:
        return NAME_PART

    return 0


def player_matches(guess, player_name):

    return match_strength(guess, player_name) > 0


# Spelling slips. A guess that isn't an exact match can still count if it
# is only a few letters off one of the player's names, e.g. "Arnautovich"
# for Arnautović, "Odegard" for Ødegaard or "Alderwierald" for
# Alderweireld. Longer names allow more slips: about one per four letters.
# Short names (four letters or fewer) must be spelled right, so "Kane" can
# never turn into "Kante".
#   5 to 7 letters: 1 slip   8 to 11 letters: 2 slips   12 or more: 3 slips
MAX_TYPOS = 3
def allowed_typos(name):

    length = len(name.replace(" ", ""))

    if length < 5:
        return 0

    return min(max(length // 4, 1), MAX_TYPOS)


def typo_distance(a, b):
    """
    How many single letter changes turn a into b: a letter added, removed,
    swapped for another, or two neighbouring letters the wrong way round.
    """

    previous_previous = None
    previous = list(range(len(b) + 1))

    for i, char_a in enumerate(a, 1):

        current = [i] + [0] * len(b)

        for j, char_b in enumerate(b, 1):

            cost = 0 if char_a == char_b else 1

            current[j] = min(
                previous[j] + 1,
                current[j - 1] + 1,
                previous[j - 1] + cost
            )

            if (
                previous_previous is not None and
                i > 1 and j > 1 and
                char_a == b[j - 2] and
                a[i - 2] == char_b
            ):
                current[j] = min(
                    current[j],
                    previous_previous[j - 2] + 1
                )

        previous_previous, previous = previous, current

    return previous[-1]


def typo_score(guess, player_name, typing=False):
    """
    The fewest slips between the guess and any name the player answers to,
    or None if the guess isn't close enough to count.

    With typing (the name is checked as it's typed) a guess shorter than
    the name never counts, so "Fernand" can't jump to Fernandes while
    someone is still typing Fernandinho.
    """

    guess = normalise_text(guess)
    parts = normalise_text(player_name).split()

    if not guess or not parts:
        return None

    # Surnames and the full name only. First names are left out, because
    # a slip on "Aaron" or "David" is far more likely to be another
    # player's surname (Aarons, Davis) than a typo.
    targets = {" ".join(parts)}

    if len(parts) == 1:
        targets.add(parts[0])
    else:
        targets.add(" ".join(parts[1:]))

        for part in parts[1:]:
            if len(part) > 2:
                targets.add(part)

    best = None

    for target in targets:

        # The first letter has to be right. People rarely get it wrong, and
        # it stops "Mane" style guesses drifting onto a different player.
        if target[0] != guess[0]:
            continue

        limit = min(
            allowed_typos(target),
            allowed_typos(guess)
        )

        if limit == 0:
            continue

        if typing and len(guess) < len(target):
            continue

        distance = typo_distance(guess, target)

        if 0 < distance <= limit and (best is None or distance < best):
            best = distance

    return best


@functools.lru_cache(maxsize=1)
def known_player_names():
    """
    Every surname and full name in the match database, spelled the way
    normalise_text writes them. Loaded once.
    """

    names = set()

    if not os.path.exists(database.DB_PATH):
        return frozenset()

    try:
        conn = database.connect()

        try:
            rows = conn.execute("SELECT name FROM players").fetchall()
        finally:
            conn.close()

    except sqlite3.Error:
        return frozenset()

    rows = list(rows) + [(name,) for name in classics.player_names()]

    for (name,) in rows:

        parts = normalise_text(name).split()

        if not parts:
            continue

        names.add(" ".join(parts))

        if len(parts) >= 2:
            names.add(" ".join(parts[1:]))
            names.add(parts[-1])

    return frozenset(names)


def known_names():
    """Real players' names for the sport being played."""

    if has_request_context() and nfl.is_nfl_match(session.get("match")):
        return nfl.known_player_names(normalise_text)

    return known_player_names()


def find_best_matches(guess, names, rivals=(), typos=True, typing=False):
    """
    The players in names that the guess most likely means.

    rivals are other players in the same match who aren't being looked for
    (the bench when checking starters, and the other way round). They stop
    a spelling slip from landing on the wrong person: if the guess is an
    exact match for a rival, or a rival is at least as close a spelling,
    nobody in names is returned.

    With typos False only exact matches count. With typing (checking as
    the player types) slips only count once the guess is at least as long
    as the name and isn't the start of some other real player's name.
    """

    scored = [
        (match_strength(guess, name), name)
        for name in names
    ]

    best = max(
        (score for score, _ in scored),
        default=0
    )

    if best > 0:
        return [
            name
            for score, name in scored
            if score == best
        ]

    if not typos:
        return []

    if any(match_strength(guess, rival) > 0 for rival in rivals):
        return []

    plain = normalise_text(guess)

    # "Matic" is a real player, so it's never read as a slip for Matip
    known = known_names()

    if plain in known:
        return []

    if typing and any(
        name.startswith(plain)
        for name in known
    ):
        return []

    close = [
        (typo_score(guess, name), name)
        for name in names
    ]

    close = [(score, name) for score, name in close if score is not None]

    if not close:
        return []

    closest = min(score for score, _ in close)

    for rival in rivals:

        score = typo_score(guess, rival)

        if score is not None and score <= closest:
            return []

    best = [
        name
        for score, name in close
        if score == closest
    ]

    # While typing, the closest player must also be fully typed out. If
    # not, wait: "Semeyo" is on its way to Semenyo, not a slip for Semedo.
    if typing and any(
        typo_score(guess, name, typing=True) is None
        for name in best
    ):
        return []

    return best


# API-Football's grid ("row:col") only follows real positions from the
# 2022/23 season on. Before that the source lists players in a jumbled
# order and the grid is just numbered off that order, so e.g. a left
# back can land at centre back and a striker in midfield. For those
# seasons the rows are built from each player's position letter instead.
FIRST_RELIABLE_GRID_SEASON = 2022

# Position letters in pitch order, goalkeeper first
POSITION_ORDER = {"G": 0, "D": 1, "M": 2, "F": 3}


def parse_grid(grid):

    try:
        row, col = str(grid).split(":")
        return int(row), int(col)
    except (ValueError, AttributeError):
        return None


def build_rows(team):
    """
    Group a team's starters into pitch rows, goalkeeper last
    (bottom of the pitch). Within a row players run from the team's
    left to its right (grid column 1 is the left side).
    """

    if team.get("sport") == "nfl":
        return nfl.build_rows(team)

    players = team["players"]

    positions = [
        parse_grid(player.get("grid"))
        for player in players
    ]

    grid_usable = (
        team.get("grid_reliable", True) and
        all(position is not None for position in positions)
    )

    if not grid_usable:
        positions = positions_from_letters(team)

    rows = {}

    for player, (row, col) in zip(players, positions):
        rows.setdefault(row, []).append((col, player))

    return [
        [
            player
            for col, player in sorted(
                rows[row],
                key=lambda item: item[0]
            )
        ]
        for row in sorted(rows, reverse=True)
    ]


def formation_sizes(formation):

    try:
        return [1] + [
            int(size)
            for size in str(formation).split("-")
        ]
    except ValueError:
        return []


def positions_from_letters(team):
    """
    Lay players out without trusting the grid: sort them goalkeeper,
    defenders, midfielders, forwards by their position letter, then
    fill the formation's rows in that order (e.g. 4-2-3-1 gives rows
    of 1, 4, 2, 3, 1). Players with no letter keep their listed order.
    """

    players = team["players"]

    def sort_key(index):
        letter = (players[index].get("pos") or "").upper()
        grid = parse_grid(players[index].get("grid")) or (99, 0)
        return (
            POSITION_ORDER.get(letter, 2),
            grid[0],
            index
        )

    order = sorted(range(len(players)), key=sort_key)

    sizes = formation_sizes(team.get("formation"))

    if sum(sizes) != len(players):
        sizes = rows_from_letters_only(players, order)

    positions = [None] * len(players)
    slot = iter(order)

    for row, size in enumerate(sizes, start=1):
        for col in range(1, size + 1):
            positions[next(slot)] = (row, col)

    return positions


def rows_from_letters_only(players, order):
    """Row sizes when the formation is missing or doesn't add up."""

    counts = {}

    for index in order:
        letter = (players[index].get("pos") or "M").upper()
        band = POSITION_ORDER.get(letter, 2)
        counts[band] = counts.get(band, 0) + 1

    return [counts[band] for band in sorted(counts)]




def match_from_database(mode, season=None):

    if not os.path.exists(database.DB_PATH):
        return None

    conn = database.connect()

    try:
        return database.random_match(
            conn,
            BIG_SIX if mode == "bigsix" else None,
            season
        )
    finally:
        conn.close()


_seasons_cache = None


def available_seasons():
    """
    Seasons in the match database, oldest first (start years). Read once
    per server start: the database only changes with a deploy.
    """

    global _seasons_cache

    if _seasons_cache is None:

        if not os.path.exists(database.DB_PATH):
            return []

        conn = database.connect()

        try:
            _seasons_cache = database.playable_seasons(conn)
        finally:
            conn.close()

    return _seasons_cache


def season_label(start):
    """2019 -> "2019/20"."""

    return f"{start}/{str(start + 1)[-2:]}"


# Seasons are offered in blocks of three, counted from 2008/09, so a block
# never changes when older or newer seasons are added (2002/03-2004/05,
# 2005/06-2007/08, 2008/09-2010/11 ...).
SEASON_GROUP_SIZE = 3
SEASON_GROUP_ANCHOR = 2008


def season_group_start(year):

    return year - (year - SEASON_GROUP_ANCHOR) % SEASON_GROUP_SIZE


def season_groups():
    """
    [(group start year, label, [season years])], newest first, built
    from the seasons in the database.
    """

    groups = {}

    for year in available_seasons():
        groups.setdefault(season_group_start(year), []).append(year)

    result = []

    for start in sorted(groups, reverse=True):
        years = groups[start]
        label = season_label(years[0])
        if len(years) > 1:
            label += f" – {season_label(years[-1])}"
        result.append((start, label, years))

    return result


def picked_groups():
    """The season blocks remembered for this player ([] means all)."""

    valid = {start for start, _, _ in season_groups()}

    return [g for g in session.get("season_groups", []) if g in valid]


def chosen_season():
    """
    The seasons picked on the single player page as a list of start
    years, or None for all seasons. A ?seasons= in the link (block start
    years, comma separated, or "all") wins and is remembered for
    "New match".
    """

    text = request.args.get("seasons")

    if text is not None:
        valid = {start for start, _, _ in season_groups()}
        session["season_groups"] = sorted({
            int(part) for part in text.split(",")
            if part.strip().isdigit() and int(part) in valid
        })

    picked = set(picked_groups())

    if not picked:
        return None

    return [
        year for start, _, years in season_groups()
        if start in picked for year in years
    ]


def create_match(mode, season=None):

    if mode == "classic":
        return create_classic_match()

    if mode in nfl.MODES:
        built = nfl.load_match(mode)
    else:
        match = match_from_database(mode, season)

        # A season with no match for this mode: fall back to any season
        if match is None and season is not None:
            match = match_from_database(mode)

        built = build_match(match) if match else None

    if built is None:
        return False

    session["match"] = built

    session["found_players"] = []
    session["hints"] = {}
    session["hints_used"] = 0
    session["mode"] = mode

    return True


def create_classic_match():
    """
    Start a random Classic match, one not played yet this session until
    every classic has had a turn.
    """

    seen = session.get("classic_seen", [])

    if len(seen) >= classics.count():
        seen = []

    match = classics.random_match(seen)

    if match is None:
        return False

    session["classic_seen"] = seen + [match["id"]]
    session["match"] = build_match(match)

    session["found_players"] = []
    session["hints"] = {}
    session["hints_used"] = 0
    session["mode"] = "classic"

    return True


def build_match(match):
    """Turn a match from the database or the API into what the game shows."""

    teams = []

    # transfermarkt grids are built from each player's position that day,
    # and Kaggle's from each player's spot on the pitch (checked against
    # Transfermarkt when imported), so they are right for every season.
    # API-Football's are only right from 2022/23.
    grid_reliable = (
        match.get("source") in ("transfermarkt", "kaggle", "classic") or
        match["season"] >= FIRST_RELIABLE_GRID_SEASON
    )

    for team in match["teams"]:

        colours = TEAM_COLOURS.get(
            team["name"],
            {
                "shirt": "#FF00FF",
                "text": "#FFFFFF"
            }
        )

        teams.append({
            "name": team["name"],
            "formation": team["formation"],
            "shirt_colour": colours["shirt"],
            "text_colour": colours["text"],
            "players": team["players"],
            "substitutes": team["substitutes"],
            "grid_reliable": grid_reliable
        })

    match_date = datetime.fromisoformat(
        match["kickoff"].replace(
            "Z",
            "+00:00"
        )
    )

    season_start = match["season"]

    season_display = (
        f"{season_start}/"
        f"{str(season_start + 1)[-2:]}"
    )

    return {
        "id": match.get("id"),
        "title": match.get("title"),
        "home_team": match["home_team"],
        "away_team": match["away_team"],
        "score": (
            f"{match['home_goals']} - "
            f"{match['away_goals']}"
        ),
        "stadium": match["venue"],
        "date": match_date.strftime(
            "%d %B %Y"
        ),
        "season": season_display,
        "teams": teams
    }


# ---------------------------------------------------------------
# Daily challenge
#
# Everyone gets the same match each day. The match is picked from a
# random number generator seeded with the date, so it needs no saved
# state on the server (Render wipes the disk on every deploy).
# Players' results are saved in their own browser for the history page.
# ---------------------------------------------------------------

# Challenge #1 is on this date. Earlier dates have no challenge.
DAILY_START_DATE = date(2026, 12, 1)

# How many days the history page lists.
DAILY_HISTORY_DAYS = 60

try:
    from zoneinfo import ZoneInfo
    DAILY_TIMEZONE = ZoneInfo("Europe/London")
except Exception:
    DAILY_TIMEZONE = None

# Built daily matches, kept in memory so each day's match is only built once
_daily_match_cache = {}


def today_for_daily():

    return datetime.now(DAILY_TIMEZONE).date()


def daily_number(day):

    return (day - DAILY_START_DATE).days + 1


def parse_daily_date(text):

    try:
        day = date.fromisoformat(text)
    except (TypeError, ValueError):
        return None

    if day < DAILY_START_DATE or day > today_for_daily():
        return None

    return day



def daily_pick_score(day, match_key):
    """
    Each match gets a score for the day, and the lowest score wins.
    The key is the match's date and teams, not a database id, so
    rebuilding the database never changes a day's pick, and adding
    matches only changes it if a new match beats it.
    """

    digest = hashlib.sha256(
        f"lineup-legends-daily-{day.isoformat()}-{match_key}".encode()
    ).hexdigest()

    return digest


# The first challenges were picked from API-Football before the match
# database existed. These keep those days (and the rest of December 2026,
# as the old picker would have chosen them) the same for everyone.
# Date of challenge: (match date, home team, away team)
PINNED_DAILY = {
    "2026-12-01": ("2025-05-11", "Liverpool", "Arsenal"),
    "2026-12-02": ("2018-12-08", "Cardiff", "Southampton"),
    "2026-12-03": ("2022-04-17", "Newcastle", "Leicester"),
    "2026-12-04": ("2021-03-13", "Crystal Palace", "West Brom"),
    "2026-12-05": ("2022-12-30", "Liverpool", "Leicester"),
    "2026-12-06": ("2019-01-02", "West Ham", "Brighton"),
    "2026-12-07": ("2024-02-26", "West Ham", "Brentford"),
    "2026-12-08": ("2017-04-05", "Southampton", "Crystal Palace"),
    "2026-12-09": ("2022-02-13", "Burnley", "Liverpool"),
    "2026-12-10": ("2025-01-20", "Chelsea", "Wolves"),
    "2026-12-11": ("2019-12-26", "Bournemouth", "Arsenal"),
    "2026-12-12": ("2017-02-25", "Chelsea", "Swansea"),
    "2026-12-13": ("2017-09-16", "Watford", "Manchester City"),
    "2026-12-14": ("2022-09-03", "Tottenham", "Fulham"),
    "2026-12-15": ("2025-03-09", "Manchester United", "Arsenal"),
    "2026-12-16": ("2017-01-21", "Bournemouth", "Watford"),
    "2026-12-17": ("2017-09-16", "Crystal Palace", "Southampton"),
    "2026-12-18": ("2021-02-08", "Leeds", "Crystal Palace"),
    "2026-12-19": ("2018-12-22", "Manchester City", "Crystal Palace"),
    "2026-12-20": ("2024-03-03", "Burnley", "Bournemouth"),
    "2026-12-21": ("2017-02-11", "Sunderland", "Southampton"),
    "2026-12-22": ("2021-01-31", "West Ham", "Liverpool"),
    "2026-12-23": ("2022-08-30", "Southampton", "Chelsea"),
    "2026-12-24": ("2024-11-23", "Fulham", "Wolves"),
    "2026-12-25": ("2022-03-05", "Wolves", "Crystal Palace"),
    "2026-12-26": ("2023-09-30", "Aston Villa", "Brighton"),
    "2026-12-27": ("2017-12-09", "Tottenham", "Stoke City"),
    "2026-12-28": ("2020-09-20", "Southampton", "Tottenham"),
    "2026-12-29": ("2018-01-03", "Arsenal", "Chelsea"),
    "2026-12-30": ("2019-02-10", "Tottenham", "Leicester"),
    "2026-12-31": ("2025-01-04", "Bournemouth", "Everton"),
}


def pinned_daily_id(conn, day):
    """The database id of a pinned day's match, or None."""

    pinned = PINNED_DAILY.get(day.isoformat())

    if not pinned:
        return None

    match_day, home, away = pinned
    match_day = date.fromisoformat(match_day)

    sql, params = database._playable_query("m.id, m.kickoff", None)

    # Dates can differ by a day between sources (UTC vs UK time)
    rows = conn.execute(
        sql + " AND h.name = ? AND a.name = ?",
        params + [home, away]
    ).fetchall()

    for row in rows:
        kickoff = date.fromisoformat(row["kickoff"][:10])
        if abs((kickoff - match_day).days) <= 1:
            return row["id"]

    return None


def daily_match_from_database(day):

    if not os.path.exists(database.DB_PATH):
        return None

    conn = database.connect()

    try:

        best_id = pinned_daily_id(conn, day)

        if best_id is None:

            sql, params = database._playable_query(
                "m.id, m.kickoff, h.name, a.name",
                None
            )

            rows = conn.execute(sql, params).fetchall()

            if not rows:
                return None

            best_id = min(
                rows,
                key=lambda row: daily_pick_score(
                    day,
                    f"{row[1][:10]}|{row[2]}|{row[3]}"
                )
            )[0]

        sql, params = database._playable_query(
            "m.*, h.name AS home_team, a.name AS away_team",
            None
        )

        row = conn.execute(
            sql + " AND m.id = ?",
            params + [best_id]
        ).fetchone()

        return database.load_match(conn, row)

    finally:
        conn.close()



def get_daily_match(day):
    """
    Today's match comes from the match database (data/lineup_legends.db).
    """

    key = day.isoformat()

    if key in _daily_match_cache:
        return _daily_match_cache[key]

    match = daily_match_from_database(day)

    if match is None:
        return None

    match = build_match(match)

    _daily_match_cache[key] = match

    return match


# Pads formation lines in the share text, per missing square: an en space
# and a thin space, about half a square in most chat apps. Stripped for the
# on-page copy, which is centred by CSS.
SHARE_PAD = "\u2002\u2009"


def share_square(name, found_players, hinted_players):
    """🟩 found unaided, 🟨 found after a hint, ⬛ not found."""

    if name not in found_players:
        return "⬛"

    return "🟨" if name in hinted_players else "🟩"


def daily_share_text(match, daily, found_players, streak=0, hints_used=0):

    # Starters a hint was used on. The hints feature adds each player's
    # full name to daily["hinted"] when a hint for them is revealed.
    hinted_players = set(daily.get("hinted") or [])

    found = daily_found_count(match, found_players)

    # The score itself goes in the challenge line under the grid; the top
    # line just adds whether they gave up or used hints
    extras = []
    if daily.get("gave_up") and found < 22:
        extras.append("🏳️ gave up")
    if hints_used:
        extras.append(f"💡 {hints_used} hint{'s' if hints_used != 1 else ''}")

    lines = [
        f"⚽ Lineup Legends Daily #{daily['number']}"
        + (" · " + " · ".join(extras) if extras else ""),
    ]

    # Each team in its formation, like the pitch: the home team's
    # goalkeeper at the top, the away team's at the bottom, attackers
    # meeting in the middle. No names, so it doesn't spoil the answer.
    teams = []

    for side, team in enumerate(match["teams"]):

        rows = build_rows(team)

        # build_rows lists attackers first and the goalkeeper last
        if side == 0:
            rows = list(reversed(rows))

        teams.append([
            [
                share_square(player["name"], found_players, hinted_players)
                for player in row
            ]
            for row in rows
        ])

    widest = max(len(row) for team in teams for row in team)

    for side, team in enumerate(teams):

        if side:
            lines.append("")

        for row in team:
            # Centre each line so it keeps its shape when pasted into a chat
            lines.append(SHARE_PAD * (widest - len(row)) + "".join(row))

    lines.append("")
    lines.append(share_challenge(found, len(daily["guesses"])))

    if streak >= 2:
        lines.append(f"🔥 {streak} day streak and counting")

    return "\n".join(lines)


def share_challenge(found, guesses):
    """A line that dares friends to have a go, pitched to the score."""

    if found == 22:
        return f"🏆 I named the full lineup in {guesses} guesses. Think you can match that?"

    score = f"I got {found}/22 in {guesses} {'guess' if guesses == 1 else 'guesses'}"

    if found >= 18:
        return f"🔥 {score}. So close! Can you beat me?"
    if found >= 11:
        return f"💪 {score}. Can you beat me?"
    if found >= 1:
        return f"😅 {score}. Can you beat me?"

    return "🙈 I didn't get a single one! Surely you can beat me?"


def daily_found_count(match, found_players):

    return sum(
        1
        for team in match["teams"]
        for player in team["players"]
        if player["name"] in found_players
    )


def clear_game():

    session.pop("match", None)
    session.pop("found_players", None)
    session.pop("result", None)
    session.pop("daily", None)
    session.pop("auto_accepted", None)
    session.pop("hints", None)
    session.pop("hints_used", None)
    session.pop("intro", None)


# Bump when daily matches change (e.g. a new data source with different
# player names), so progress saved in old cookies starts afresh.
DAILY_PROGRESS_VERSION = 2


def save_daily_progress():
    """
    Keep the daily progress apart from the current game, so a player
    can try a random match and come back to today's challenge.
    """

    daily = session.get("daily")

    if not daily:
        return

    progress = session.get("daily_progress")

    # Older cookies held a single entry
    if not isinstance(progress, dict) or "date" in progress:
        progress = {}

    progress[daily["date"]] = {
        **daily,
        "v": DAILY_PROGRESS_VERSION,
        "found_players": session.get(
            "found_players",
            []
        ),
        "hints": session.get("hints") or {},
        "hints_used": session.get("hints_used", 0)
    }

    # Keep today's progress and the challenge being played, so the
    # session cookie stays small
    keep = {
        today_for_daily().isoformat(),
        daily["date"]
    }

    session["daily_progress"] = {
        key: value
        for key, value in progress.items()
        if key in keep
    }

    save_daily_to_account(progress[daily["date"]])


def save_daily_to_account(entry):
    """Logged in: keep the daily on the account too, so it carries over to
    any phone or computer they log in on (see daily_progress_for)."""

    user = g.get("user")

    if not user or entry.get("player") not in (None, user["id"]):
        return

    # A score-only copy of a result from another device: never save it
    # over the real thing
    if entry.get("restored"):
        return

    try:
        online_store.save_daily_state(user["id"], entry["date"], entry)
    except Exception:
        app.logger.exception("Couldn't save daily progress to the account")


def daily_progress_for(day):
    """
    The progress to resume for a daily. Logged out, it's this browser's.
    Logged in, it's whichever is further on: this browser's or the one
    saved on the account from another device. A finished daily always
    wins, so it can't be played again on a second device.
    """

    key = day.isoformat()

    local = (session.get("daily_progress") or {}).get(key)

    if local and local.get("v") != DAILY_PROGRESS_VERSION:
        local = None

    user = g.get("user")

    if not user:
        return local

    if local and local.get("player") not in (None, user["id"]):
        # Played by someone else who was logged in on this browser
        local = None

    try:
        saved = online_store.get_daily_state(user["id"], key)
        result = None
        if not (saved and saved.get("finished")):
            result = next(
                (row for row in online_store.daily_results_for(user["id"]) if row["day"] == key),
                None
            )
    except Exception:
        app.logger.exception("Couldn't load daily progress from the account")
        return local

    if saved and saved.get("v") != DAILY_PROGRESS_VERSION:
        saved = None

    if saved and saved.get("finished"):
        return saved

    if local and local.get("finished"):
        return local

    if result:
        # Finished on another device before progress was kept on accounts:
        # we know the score but not which starters were found
        return {
            "date": key,
            "number": daily_number(day),
            "guesses": ["c"] * result["guesses"],
            "finished": True,
            "gave_up": bool(result["gave_up"]),
            "found": result["found"],
            "player": user["id"],
            "restored": True,
            "v": DAILY_PROGRESS_VERSION,
            "found_players": [],
        }

    candidates = [entry for entry in (local, saved) if entry]

    if not candidates:
        return None

    # Further on = more guesses; this browser wins a tie
    return max(candidates, key=lambda entry: len(entry.get("guesses") or []))


def mark_daily_finished(daily):
    """Note when and by whom a daily was finished, for streaks and the
    leaderboard (see daily_stats.py)."""

    daily["finished"] = True
    daily["finished_on"] = today_for_daily().isoformat()
    daily["found"] = daily_found_count(
        session["match"],
        session.get("found_players", [])
    )
    user = g.get("user")
    daily["player"] = user["id"] if user else None


def record_daily_guess(result):

    daily = session.get("daily")

    if not daily or daily["finished"]:
        return

    # c = correct, b = on the bench, w = not in the squad
    if result.startswith("✅"):
        daily["guesses"].append("c")
    elif result.startswith("🟡"):
        daily["guesses"].append("b")
    elif result.startswith("❌"):
        daily["guesses"].append("w")

    found = daily_found_count(
        session["match"],
        session.get("found_players", [])
    )

    if found == 22:
        mark_daily_finished(daily)

    session["daily"] = daily
    save_daily_progress()


@app.route("/daily")
def play_daily_today():

    return redirect(
        f"/daily/{today_for_daily().isoformat()}"
    )


@app.route("/daily/<day_text>")
def play_daily(day_text):

    day = parse_daily_date(day_text)

    if day is None:
        return redirect("/daily/history")

    match = get_daily_match(day)

    if match is None:
        return render_template(
            "daily_unavailable.html",
            number=daily_number(day),
            day=day
        )

    save_daily_progress()
    clear_game()

    progress = daily_progress_for(day)

    if progress:

        found_players = progress["found_players"]
        hints = progress.get("hints") or {}
        hints_used = progress.get("hints_used", 0)

        daily = {
            key: value
            for key, value in progress.items()
            if key not in ("found_players", "v", "hints", "hints_used")
        }

    else:

        found_players = []
        hints = {}
        hints_used = 0

        daily = {
            "date": day.isoformat(),
            "number": daily_number(day),
            "guesses": [],
            "finished": False,
            "gave_up": False
        }

    session["match"] = match
    session["found_players"] = found_players
    session["hints"] = hints
    session["hints_used"] = hints_used
    session["daily"] = daily
    session["mode"] = "daily"

    # Only a fresh start gets the match reveal intro, not a game resumed
    session["intro"] = not progress

    save_daily_progress()

    return redirect("/game")


@app.route("/daily/give-up", methods=["POST"])
def give_up_daily():

    daily = session.get("daily")

    if daily and not daily["finished"]:

        daily["gave_up"] = True
        mark_daily_finished(daily)
        session["daily"] = daily

        save_daily_progress()

    return redirect("/game")


@app.route("/daily/history")
def daily_history():

    today = today_for_daily()

    days = []

    for offset in range(DAILY_HISTORY_DAYS):

        day = today - timedelta(days=offset)

        if day < DAILY_START_DATE:
            break

        days.append({
            "date": day.isoformat(),
            "number": daily_number(day),
            "label": day.strftime("%a %d %b %Y"),
            "is_today": day == today
        })

    return render_template(
        "daily_history.html",
        days=days,
        stats=daily_stats.safe_player_stats()
    )

    return True


def seconds_to_next_daily():
    """Seconds until midnight UK time, when the next challenge starts."""

    now = datetime.now(DAILY_TIMEZONE)

    midnight = datetime.combine(
        now.date() + timedelta(days=1),
        datetime.min.time(),
        tzinfo=DAILY_TIMEZONE
    )

    return max(0, int(midnight.timestamp() - now.timestamp()))


@app.route("/")
def title_screen():

    today = today_for_daily()

    return render_template(
        "home.html",
        daily_number=daily_number(today),
        daily_date=today.isoformat(),
        seconds_to_next_daily=seconds_to_next_daily(),
        stats=daily_stats.safe_player_stats()
    )


@app.route("/solo")
def single_player():

    seasons = available_seasons()

    return render_template(
        "solo.html",
        season_groups=season_groups(),
        picked_groups=picked_groups(),
        classics_ready=classics.count() > 0,
        season_range=(
            f"{season_label(seasons[0])} to {season_label(seasons[-1])}"
            if seasons else ""
        )
    )


@app.route("/multiplayer")
def multiplayer():

    return render_template("multiplayer.html")


@app.route("/about")
def about():

    return render_template(
        "info_page.html",
        heading="About",
        description=(
            "How Lineup Legends works: a free football guessing game where "
            "you name every starter from real Premier League matches."
        ),
        content="info/about.html"
    )


@app.route("/privacy")
def privacy():

    return render_template(
        "info_page.html",
        heading="Privacy",
        description="What Lineup Legends stores about you, and why.",
        content="info/privacy.html",
        updated="4 December 2026"
    )


# Search engines. robots.txt says which addresses crawlers may visit, and
# sitemap.xml lists the public pages worth showing in search results.
# Game screens and accounts carry a "noindex" tag instead (see base.html).
ROBOTS_DISALLOW = [
    "/game", "/play/", "/new-game", "/main-menu",
    "/daily/give-up", "/h2h/start", "/h2h/rematch", "/h2h/quit",
    "/online/", "/account", "/logout", "/friends", "/challenge/",
]

SITEMAP_PAGES = [
    # (path, how often it changes, priority)
    ("/", "daily", "1.0"),
    ("/daily/history", "daily", "0.8"),
    ("/leaderboard", "daily", "0.6"),
    ("/solo", "monthly", "0.7"),
    ("/multiplayer", "monthly", "0.7"),
    ("/h2h/new", "monthly", "0.7"),
    ("/about", "monthly", "0.5"),
    ("/privacy", "yearly", "0.2"),
]


@app.route("/robots.txt")
def robots_txt():

    lines = ["User-agent: *", "Allow: /"]
    lines += [f"Disallow: {path}" for path in ROBOTS_DISALLOW]
    lines += ["", f"Sitemap: {SITE_URL}/sitemap.xml", ""]

    return app.response_class("\n".join(lines), mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap_xml():

    today = today_for_daily().isoformat()

    entries = []

    for path, changefreq, priority in SITEMAP_PAGES:

        lastmod = f"<lastmod>{today}</lastmod>" if changefreq == "daily" else ""

        entries.append(
            f"<url><loc>{SITE_URL}{path}</loc>{lastmod}"
            f"<changefreq>{changefreq}</changefreq>"
            f"<priority>{priority}</priority></url>"
        )

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(entries) +
        "\n</urlset>\n"
    )

    return app.response_class(xml, mimetype="application/xml")


# Installable app (PWA). The manifest and service worker are served from
# the site root so the app covers every page.
PWA_FOLDER = os.path.join(app.static_folder, "pwa")


@app.route("/manifest.webmanifest")
def web_manifest():

    return send_from_directory(
        PWA_FOLDER, "manifest.webmanifest",
        mimetype="application/manifest+json"
    )


@app.route("/sw.js")
def service_worker():

    response = send_from_directory(
        PWA_FOLDER, "sw.js",
        mimetype="application/javascript"
    )
    # Always check for a new version of the app
    response.cache_control.no_cache = True
    return response


@app.route("/offline")
def offline():

    return render_template("offline.html")


@app.route("/play/random")
def play_random():

    save_daily_progress()
    clear_game()

    # A fresh match: the match reveal intro plays once on the next page
    session["intro"] = create_match("random", chosen_season())

    return redirect("/game")


@app.route("/play/bigsix")
def play_bigsix():

    save_daily_progress()
    clear_game()

    # A fresh match: the match reveal intro plays once on the next page
    session["intro"] = create_match("bigsix", chosen_season())

    return redirect("/game")


@app.route("/play/classic")
def play_classic():

    save_daily_progress()
    clear_game()

    # A fresh match: the match reveal intro plays once on the next page
    session["intro"] = create_match("classic")

    # Every classic still on hold: back to the menu
    if "match" not in session:
        return redirect("/solo")

    return redirect("/game")


# ---------------------------------------------------------------
# American football (hidden preview, see nfl.py). Nothing links here
# and the pages ask search engines not to index them.
# ---------------------------------------------------------------

def nfl_page(response):

    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.route("/nfl")
def nfl_menu():

    if not nfl.available():
        return redirect("/")

    conn = nfl.connect()

    try:
        first, last, count = conn.execute(
            "SELECT MIN(season), MAX(season), COUNT(*) FROM games"
        ).fetchone()
    finally:
        conn.close()

    return nfl_page(app.make_response(render_template(
        "nfl.html",
        first_season=first,
        last_season=last,
        game_count=f"{count:,}",
        credit=nfl.CREDIT
    )))


def start_nfl(mode):

    save_daily_progress()
    clear_game()

    # A fresh game: the match reveal intro plays once on the next page
    session["intro"] = create_match(mode)

    if "match" not in session:
        return redirect("/nfl")

    return nfl_page(redirect("/game"))


@app.route("/play/nfl")
def play_nfl():

    return start_nfl("nfl")


@app.route("/play/nfl-playoffs")
def play_nfl_playoffs():

    return start_nfl("nfl_playoffs")


@app.route("/game", methods=["GET", "POST"])
def game():

    if "match" not in session:
        return redirect("/")

    if request.method == "POST":

        guess = request.form.get(
            "guess",
            ""
        ).strip()

        daily = session.get("daily")

        if daily and daily["finished"]:
            return redirect("/game")

        if just_auto_accepted(guess):
            # Enter was pressed as the same name was being accepted
            # while typing. It already counted, so say so.
            session["result"] = "✅ Correct"
        else:
            session["result"] = check_guess(guess)

            if daily:
                record_daily_guess(session["result"])

        # Redirect so refreshing the page doesn't resubmit the guess
        return redirect("/game")

    result = session.pop("result", "")

    # True only on the first look at a freshly started match, so the
    # intro never replays when a guess reloads the page
    intro = session.pop("intro", False)

    found_players = session.get(
        "found_players",
        []
    )

    daily = session.get("daily")

    share_text = None
    stats = None
    rank = None

    hints = session.get("hints") or {}
    hints_used = session.get("hints_used", 0)

    if daily and daily["finished"]:

        stats = daily_stats.safe_player_stats()

        # The streak only goes in the share text for today's challenge
        streak = 0
        if stats and daily["date"] == today_for_daily().isoformat():
            streak = stats["streak"]

        # A result restored from another device has the score but not
        # which starters were found, so there's no grid to share
        if not daily.get("restored"):
            share_text = daily_share_text(
                session["match"],
                daily,
                found_players,
                streak,
                hints_used
            )

        if stats and daily["date"] in stats["results"]:
            try:
                rank = daily_stats.my_rank(daily["date"], g.user["id"])
            except Exception:
                app.logger.exception("Couldn't work out the daily rank")

    return render_template(
        "index.html",
        match=session["match"],
        result=result,
        found_players=found_players,
        daily=daily,
        share_text=share_text,
        stats=stats,
        rank=rank,
        leaderboard_link=(
            "/leaderboard?day=yesterday"
            if daily and daily["date"] == (today_for_daily() - timedelta(days=1)).isoformat()
            else "/leaderboard"
        ),
        found_count=(
            daily["found"]
            if daily and daily.get("restored")
            else daily_found_count(session["match"], found_players)
        ),
        mode=session.get("mode"),

        intro=intro,
        hints_allowed=hints_allowed(),
        show_hint_tip=hint_tip_due(hints_used),
        hint_info=hint_info(found_players, hints),
        hints_used=hints_used,
        get_display_name=get_display_name,
        build_rows=build_rows
    )


# ---------------------------------------------------------------
# Hints
#
# Tap a shirt you can't name for a hint: first the player's
# nationality, then their shirt number. Each hint is counted. The
# count shows on the result and in the daily share text, where a
# player found after a hint is a yellow square instead of green.
# Head to head (and any mode not listed here) has no hints, so both
# players are on equal terms.
# ---------------------------------------------------------------

HINT_MODES = {"daily", "random", "bigsix", "classic", *nfl.MODES}

# 1 = nationality shown, 2 = shirt number shown as well
MAX_HINT_LEVEL = 2


def hints_allowed():

    match = session.get("match")
    daily = session.get("daily")

    return bool(
        match and match.get("id") and
        session.get("mode") in HINT_MODES and
        not (daily and daily["finished"]) and
        daily_found_count(match, session.get("found_players", [])) < 22
    )


def load_hint_facts(names):

    match = session.get("match") or {}

    if names and str(match.get("id")).startswith(classics.ID_PREFIX):
        return classics.hint_facts(match["id"], names)

    if nfl.is_nfl_match(match):
        return nfl.hint_facts(match.get("id"), names)

    if not names or not match.get("id") or not os.path.exists(database.DB_PATH):
        return {}

    conn = database.connect()

    try:
        return database.hint_facts(conn, match["id"], names)
    finally:
        conn.close()


def hint_info(found_players, hints):
    """
    What each hinted player's shirt shows: {name: {"level", "nationality",
    "number"}}. Only facts already paid for are included, so the page
    never holds a hint the player hasn't asked for. Found players only
    need marking as hinted.
    """

    unfound = [name for name in hints if name not in found_players]
    facts = load_hint_facts(unfound)

    info = {}

    for name, level in hints.items():

        if name in found_players:
            info[name] = {"level": level, "nationality": None, "number": None}
            continue

        fact = facts.get(name, {})

        info[name] = {
            "level": level,
            "nationality": fact.get("nationality") if level >= 1 else None,
            "number": fact.get("number") if level >= 2 else None
        }

    return info


# The one-time bubble that points at a ? shirt. The browser remembers
# it in localStorage; a logged in player's account remembers it too, so
# they don't see it again on another device.
HINT_TIP = "hints"


def hint_tip_due(hints_used):

    if not hints_allowed() or hints_used:
        return False

    user = g.get("user")

    if user:
        try:
            return not online_store.has_seen_tip(user["id"], HINT_TIP)
        except Exception:
            app.logger.exception("Couldn't check the hint tip")

    return True


def mark_hint_tip_seen():

    user = g.get("user")

    if user:
        try:
            online_store.mark_tip_seen(user["id"], HINT_TIP)
        except Exception:
            app.logger.exception("Couldn't save the hint tip")


@app.route("/tips/hints/seen", methods=["POST"])
def hint_tip_seen():

    mark_hint_tip_seen()

    return ("", 204)


@app.route("/game/hint", methods=["POST"])
def take_hint():

    mark_hint_tip_seen()

    if not hints_allowed():
        return redirect("/game")

    try:
        team = session["match"]["teams"][int(request.form.get("team", ""))]
        player = team["players"][int(request.form.get("slot", ""))]
    except (KeyError, IndexError, TypeError, ValueError):
        return redirect("/game")

    name = player["name"]

    if name in session.get("found_players", []):
        return redirect("/game")

    hints = session.get("hints") or {}
    level = hints.get(name, 0)

    if level >= MAX_HINT_LEVEL:
        return redirect("/game")

    fact = load_hint_facts([name]).get(name, {})

    level += 1

    # No nationality on record: go straight to the shirt number rather
    # than charge for a blank hint
    if level == 1 and not fact.get("nationality"):
        level = 2

    if level == 2 and fact.get("number") is None:
        session["result"] = "🤷 No more hints for this player"
        return redirect("/game")

    hints[name] = level
    session["hints"] = hints
    session["hints_used"] = session.get("hints_used", 0) + 1

    daily = session.get("daily")

    if daily:
        hinted = daily.setdefault("hinted", [])
        if name not in hinted:
            hinted.append(name)
        session["daily"] = daily
        save_daily_progress()

    return redirect("/game")


@app.route("/game/check", methods=["POST"])
def check_as_you_type():
    """
    Called by the page while the player is typing. If the text already
    names exactly one starter who hasn't been found, the guess is accepted
    just as if Submit had been pressed. Anything else (a miss, a sub, a name
    shared by two starters) is ignored, so no answers leak to the browser
    and a half-typed name never counts as a wrong guess.
    """

    if "match" not in session:
        return jsonify(accepted=False)

    daily = session.get("daily")

    if daily and daily["finished"]:
        return jsonify(accepted=False)

    guess = request.form.get(
        "guess",
        ""
    ).strip()

    starter = new_starter_match(guess)

    if not starter:
        return jsonify(accepted=False)

    session["result"] = check_guess(guess)

    session["auto_accepted"] = {
        "name": starter,
        "at": time.time()
    }

    if daily:
        record_daily_guess(session["result"])

    return jsonify(accepted=True)


# How long after a name is accepted while typing that pressing Enter on
# the same name still counts as "Correct" rather than "Already found".
AUTO_ACCEPT_GRACE_SECONDS = 5


def just_auto_accepted(guess):
    """
    True if this guess names the player who was accepted while typing
    a moment ago. Used once, then forgotten.
    """

    recent = session.pop("auto_accepted", None)

    if not recent:
        return False

    if time.time() - recent["at"] > AUTO_ACCEPT_GRACE_SECONDS:
        return False

    starters = [
        player["name"]
        for team in session["match"]["teams"]
        for player in team["players"]
    ]

    return find_best_matches(guess, starters) == [recent["name"]]


def new_starter_match(guess):
    """
    The one unfound starter this guess names, or None.
    """

    if not normalise_text(guess):
        return None

    found_players = session.get(
        "found_players",
        []
    )

    starters = [
        player["name"]
        for team in session["match"]["teams"]
        for player in team["players"]
    ]

    unfound = [
        name
        for name in find_best_matches(guess, starters, typing=True)
        if name not in found_players
    ]

    if len(unfound) == 1:
        return unfound[0]

    return None


def check_guess(guess):

    if not normalise_text(guess):
        return "✏️ Type a player's name first"

    found_players = session.get(
        "found_players",
        []
    )

    starters = [
        player["name"]
        for team in session["match"]["teams"]
        for player in team["players"]
    ]

    substitutes = [
        name
        for team in session["match"]["teams"]
        for name in team["substitutes"]
    ]

    matches = find_best_matches(
        guess,
        starters,
        rivals=substitutes
    )

    if matches:

        unfound = [
            name
            for name in matches
            if name not in found_players
        ]

        if not unfound:
            return "⚠ Already found"

        if len(unfound) > 1:
            return (
                "🤔 More than one player matches that - "
                "try their full name"
            )

        found_players.append(
            unfound[0]
        )

        session["found_players"] = (
            found_players
        )

        return "✅ Correct"

    bench_matches = find_best_matches(
        guess,
        substitutes,
        rivals=starters
    )

    if bench_matches and nfl.is_nfl_match(session.get("match")):
        return (
            f"🟡 Near Miss - "
            f"{bench_matches[0]} played, but didn't start."
        )

    if bench_matches:
        return (
            f"🟡 Near Miss - "
            f"{bench_matches[0]} was on the bench."
        )

    return "❌ Not in squad"


@app.route("/new-game")
def new_game():

    mode = session.get(
        "mode",
        "random"
    )

    if mode == "daily":
        return redirect("/daily")

    save_daily_progress()
    clear_game()

    # A fresh match: the match reveal intro plays once on the next page
    session["intro"] = create_match(mode, chosen_season())

    return redirect("/game")


@app.route("/main-menu")
def main_menu():

    playing_nfl = session.get("mode") in nfl.MODES

    save_daily_progress()
    clear_game()

    return redirect("/nfl" if playing_nfl else "/")


from head_to_head import init_head_to_head

init_head_to_head(
    app,
    create_match,
    find_best_matches,
    get_display_name,
    build_rows,
    lambda: get_daily_match(today_for_daily())
)


# Accounts and online head to head (stored in DATABASE_URL, see online_store.py)
from accounts import init_accounts
from online_h2h import init_online_h2h

init_accounts(app)
init_online_h2h(app, get_display_name, build_rows)

from friends import init_friends

init_friends(app)

# Daily streaks, stats and leaderboards (after accounts, so the logged in
# player is known when finished dailies are saved)
import daily_stats

daily_stats.init_daily_stats(app, today_for_daily, daily_number)


if __name__ == "__main__":
    app.run(debug=True)