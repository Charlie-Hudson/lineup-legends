"""
Fill and correct player nationalities from Wikidata (CC0).

A player's nationality here is the country they represent in football,
not where they were born. For each player we take, in order:

  1. their senior national team (the one they joined most recently),
  2. Wikidata's "country for sport" (P1532), if it has one value,
  3. their citizenship (P27), if it has one value,
  4. for British citizens, the home nation they were born in.

Only a senior national team may change a nationality that is already set:
"country for sport" on Wikidata often follows youth teams or birthplace,
so for players without senior caps Transfermarkt's value is kept.

Players are found on Wikidata by their Transfermarkt id (P2446). Players
from the Kaggle data have no Transfermarkt id, so they are found by birth
date plus an exact name match, and skipped when that is ambiguous.

Usage:
    python scripts/fill_nationalities_wikidata.py --kaggle "<database.sqlite>"
    python scripts/fill_nationalities_wikidata.py --dry-run
"""

import argparse
import json
import os
import re
import sqlite3
import time
import unicodedata
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(ROOT, "data", "lineup_legends.db")
ENDPOINT = "https://query.wikidata.org/sparql"
USER_AGENT = "LineupLegendsDataScript/1.0 (football quiz data import)"

# Wikidata labels that Transfermarkt (and so this database) spells differently.
RENAME = {
    "Republic of Ireland": "Ireland",
    "Ivory Coast": "Cote d'Ivoire",
    "Côte d'Ivoire": "Cote d'Ivoire",
    "Democratic Republic of the Congo": "DR Congo",
    "Republic of the Congo": "Congo",
    "Turkey": "Türkiye",
    "South Korea": "Korea, South",
    "Kingdom of the Netherlands": "Netherlands",
    "People's Republic of China": "China",
    "China PR": "China",
    "Curaçao": "Curacao",
    "Bosnia and Herzegovina": "Bosnia-Herzegovina",
    "Czechia": "Czech Republic",
    "Saint Kitts and Nevis": "St. Kitts & Nevis",
    "Saint Lucia": "St. Lucia",
    "Saint Vincent and the Grenadines": "St. Vincent & Grenadinen",
    "United States of America": "United States",
    "USA": "United States",
    "Gambia": "The Gambia",
    "Cabo Verde": "Cape Verde",
    "Kingdom of Denmark": "Denmark",
    "Macedonia": "North Macedonia",
    "Russian Federation": "Russia",
    "Iran, Islamic Republic of": "Iran",
    "Canadian": "Canada",
}

# Citizenships that don't say which football country someone plays for.
NOT_A_FOOTBALL_COUNTRY = {"United Kingdom", "Kingdom of Great Britain", "Soviet Union",
                          "Yugoslavia", "Czechoslovakia", "Serbia and Montenegro",
                          "Euskal-Erria", "Granada", "Netherlands Antilles"}

# "national association football team" and "men's national association
# football team" (Wikidata uses both). Youth teams are dropped by name below.
NATIONAL_TEAM_KINDS = "wd:Q6979593 wd:Q135408445"

# Players Wikidata couldn't settle, checked by hand. Applied last, so they
# always win.
CHECKED_BY_HAND = {
    "Andrew Dawson": "England", "Andy Griffin": "England",
    "Ashley R. Westwood": "England", "Benni McCarthy": "South Africa",
    "Daniel Potts": "England", "Darius Vassell": "England",
    "Do-Heon Kim": "Korea, South", "Elliott L. Ward": "England",
    "Ethan Wady": "United States", "Euan Pollock": "England",
    "Franck Queudrue": "France", "Joe Wormleighton": "England",
    "Jonathan Spector": "United States", "Jonathon Grounds": "England",
    "Jordan Spence": "England", "Kieren Westwood": "Ireland",
    "Matt Duke": "England", "Pedro Pele Monteiro": "Cape Verde",
    "Shaleum Logan": "England", "Stuart Holden": "United States",
    "Tugay Kerimoglou": "Türkiye", "Won-Hee Cho": "Korea, South",
    "Zak Whitbread": "United States", "Zat Knight": "England",
}

# England, Scotland, Wales, Northern Ireland.
HOME_NATIONS = {"Q21": "England", "Q22": "Scotland", "Q25": "Wales", "Q26": "Northern Ireland"}

# Youth, Olympic and B teams are not the country a player represents.
NOT_SENIOR = re.compile(
    r"under|olympic|junior|\bB\b|\bU-?\d|representative|youth|amateur|futsal|beach|women", re.I)

TEAM_SUFFIX = re.compile(
    r"\s+(men's\s+)?national\s+(association\s+)?(football|soccer)\s+team$", re.I)


def sparql(query, tries=5):
    data = urllib.parse.urlencode({"query": query, "format": "json"}).encode()
    for attempt in range(tries):
        try:
            request = urllib.request.Request(
                ENDPOINT, data=data,
                headers={"User-Agent": USER_AGENT,
                         "Accept": "application/sparql-results+json"})
            with urllib.request.urlopen(request, timeout=120) as response:
                return json.load(response)["results"]["bindings"]
        except Exception as error:  # rate limits and timeouts: back off and retry
            if attempt == tries - 1:
                raise
            wait = 5 * (attempt + 1)
            print(f"  Wikidata request failed ({error}); retrying in {wait}s")
            time.sleep(wait)


def qid(binding):
    return binding["value"].rsplit("/", 1)[-1]


def normalise(name):
    name = unicodedata.normalize("NFKD", name)
    name = "".join(ch for ch in name if not unicodedata.combining(ch))
    name = re.sub(r"[^a-z ]", " ", name.lower().replace("-", " "))
    return " ".join(name.split())


def clean_country(label):
    label = TEAM_SUFFIX.sub("", label.strip())
    return RENAME.get(label, label)


def chunks(items, size):
    items = list(items)
    for start in range(0, len(items), size):
        yield items[start:start + size]


def load_players(conn):
    players = {pid: {"name": name, "nationality": nat, "tm": [], "kaggle": []}
               for pid, name, nat in conn.execute(
                   "SELECT id, name, nationality FROM players")}
    for source, external_id, pid in conn.execute(
            "SELECT source, external_id, entity_id FROM external_ids "
            "WHERE entity_type = 'player'"):
        if pid in players and source in ("transfermarkt", "kaggle"):
            players[pid]["tm" if source == "transfermarkt" else "kaggle"].append(external_id)
    return players


def match_by_transfermarkt(players):
    by_tm = {tm: pid for pid, p in players.items() for tm in p["tm"]}
    found = {}
    for batch in chunks(by_tm, 300):
        values = " ".join(f'"{tm}"' for tm in batch)
        rows = sparql(f"SELECT ?item ?tm WHERE {{ VALUES ?tm {{ {values} }} "
                      f"?item wdt:P2446 ?tm . }}")
        items = {}
        for row in rows:
            items.setdefault(row["tm"]["value"], set()).add(qid(row["item"]))
        for tm, qids in items.items():
            if len(qids) == 1:
                found.setdefault(by_tm[tm], set()).update(qids)
    return {pid: q.pop() for pid, q in found.items() if len(q) == 1}


def match_by_birth_date(players, birthdays):
    """Find footballers born that day whose label or alias is the same name."""
    wanted = {}
    for pid, day in birthdays.items():
        wanted.setdefault(day, []).append(pid)
    found, ambiguous = {}, []
    for batch in chunks(wanted, 40):
        values = " ".join(f'"{day}T00:00:00Z"^^xsd:dateTime' for day in batch)
        rows = sparql(f"""
            SELECT ?item ?dob ?name WHERE {{
              VALUES ?dob {{ {values} }}
              ?item wdt:P569 ?dob ; wdt:P106 wd:Q937857 .
              {{ ?item rdfs:label ?name }} UNION {{ ?item skos:altLabel ?name }}
            }}""")
        names = {}
        for row in rows:
            day = row["dob"]["value"][:10]
            names.setdefault(day, {}).setdefault(normalise(row["name"]["value"]), set()).add(qid(row["item"]))
        for day in batch:
            for pid in wanted[day]:
                hits = names.get(day, {}).get(normalise(players[pid]["name"]), set())
                if len(hits) == 1:
                    found[pid] = next(iter(hits))
                elif len(hits) > 1:
                    ambiguous.append(pid)
    return found, ambiguous


def football_countries(qids):
    """For each Wikidata item: senior national teams, country for sport, citizenship."""
    info = {q: {"teams": {}, "sport": set(), "citizen": set()} for q in qids}
    team_starts, countries = [], []
    for batch in chunks(qids, 50):
        values = " ".join(f"wd:{q}" for q in batch)
        for row in sparql(f"""
            SELECT ?item ?team ?start WHERE {{
              VALUES ?item {{ {values} }}
              ?item p:P54 ?st . ?st ps:P54 ?team .
              OPTIONAL {{ ?st pq:P580 ?start }}
            }}"""):
            team_starts.append((qid(row["item"]), qid(row["team"]),
                                row.get("start", {}).get("value", "")))
        for prop, key in (("P1532", "sport"), ("P27", "citizen")):
            for row in sparql(f"""
                SELECT ?item ?c WHERE {{
                  VALUES ?item {{ {values} }}
                  ?item wdt:{prop} ?c .
                }}"""):
                countries.append((qid(row["item"]), key, qid(row["c"])))
        time.sleep(1)

    # Keep only senior national teams, then turn ids into English labels.
    senior = set()
    for batch in chunks({t for _, t, _ in team_starts}, 300):
        values = " ".join(f"wd:{t}" for t in batch)
        senior |= {qid(r["team"]) for r in sparql(
            f"SELECT DISTINCT ?team WHERE {{ VALUES ?team {{ {values} }} "
            f"VALUES ?kind {{ {NATIONAL_TEAM_KINDS} }} ?team wdt:P31 ?kind . }}")}
    labels = english_labels(senior | {c for _, _, c in countries})

    for item, team, start in team_starts:
        if team in senior and team in labels:
            teams = info[item]["teams"]
            teams[labels[team]] = max(teams.get(labels[team], ""), start)
    for item, key, country in countries:
        if country in labels:
            info[item][key].add(labels[country])
    return info


def english_labels(qids):
    labels = {}
    for batch in chunks(qids, 300):
        values = " ".join(f"wd:{q}" for q in batch)
        for row in sparql(f"""
            SELECT ?x ?label WHERE {{
              VALUES ?x {{ {values} }}
              ?x rdfs:label ?label . FILTER(LANG(?label) = "en")
            }}"""):
            labels[qid(row["x"])] = row["label"]["value"]
    return labels


def decide(entry, countries):
    """
    Return (country, how) or (None, reason). countries is the set of
    country names a team may resolve to: regional sides such as Catalonia
    or Galicia, and Great Britain at the Olympics, are not countries here.
    """
    teams = {}
    for label, start in entry["teams"].items():
        country = clean_country(label)
        if not NOT_SENIOR.search(label) and country in countries:
            teams[country] = max(teams.get(country, ""), start)
    sport = {clean_country(c) for c in entry["sport"]} - NOT_A_FOOTBALL_COUNTRY
    # A youth team for another country after the senior one means the
    # player switched (or Wikidata is muddled): don't trust the senior team.
    youth = {}
    for label, start in entry["teams"].items():
        if NOT_SENIOR.search(label) and start:
            for country in countries:
                if label.startswith(country) or label.startswith(
                        {v: k for k, v in RENAME.items()}.get(country, "\0")):
                    youth[country] = max(youth.get(country, ""), start)
    for country, start in list(teams.items()):
        if any(c != country and s > start for c, s in youth.items()) and start:
            del teams[country]
    if teams:
        if len(teams) == 1:
            return next(iter(teams)), "national team"
        latest = sorted(teams.items(), key=lambda t: t[1], reverse=True)
        undated = any(not start for start in teams.values())
        if not undated and latest[0][1] != latest[1][1]:
            return latest[0][0], "national team"
        both = sport & set(teams)
        if len(both) == 1:
            return both.pop(), "national team"
        return None, "several national teams"
    if len(sport) == 1:
        return sport.pop(), "country for sport"
    if len(sport) > 1:
        return None, "several sport countries"
    citizen = {clean_country(c) for c in entry["citizen"]} - NOT_A_FOOTBALL_COUNTRY
    if len(citizen) == 1 and not (entry["citizen"] & NOT_A_FOOTBALL_COUNTRY):
        return citizen.pop(), "citizenship"
    if entry["citizen"] == {"United Kingdom"} and len(entry.get("home", [])) == 1:
        return entry["home"][0], "born there"
    return None, "no single country"


def home_nations(qids):
    """The home nation each British player was born in, from their birthplace."""
    home = {}
    nations = " ".join(f"wd:{q}" for q in HOME_NATIONS)
    for batch in chunks(qids, 100):
        values = " ".join(f"wd:{q}" for q in batch)
        for row in sparql(f"""
            SELECT DISTINCT ?item ?nation WHERE {{
              VALUES ?item {{ {values} }}
              VALUES ?nation {{ {nations} }}
              ?item wdt:P19/wdt:P131* ?nation .
            }}"""):
            home.setdefault(qid(row["item"]), set()).add(HOME_NATIONS[qid(row["nation"])])
    return {q: sorted(n) for q, n in home.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--kaggle", help="Kaggle database.sqlite, for birth dates")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--cache", help="JSON file to save Wikidata answers in and reuse")
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    players = load_players(conn)
    known = {n for (n,) in conn.execute(
        "SELECT DISTINCT nationality FROM players WHERE nationality IS NOT NULL")}
    before = sum(1 for p in players.values() if p["nationality"])
    print(f"Before: {before} of {len(players)} players have a nationality.")

    if args.cache and os.path.exists(args.cache):
        with open(args.cache, encoding="utf-8") as f:
            saved = json.load(f)
        items = {int(k): v for k, v in saved["items"].items()}
        ambiguous = saved["ambiguous"]
        info = {q: {"teams": e["teams"], "sport": set(e["sport"]), "citizen": set(e["citizen"]),
                    **({"home": e["home"]} if "home" in e else {})}
                for q, e in saved["info"].items()}
    else:
        items, ambiguous, info = fetch(players, args.kaggle)
    if not any("home" in e for e in info.values()):
        british = [q for q, e in info.items() if e["citizen"] == {"United Kingdom"}]
        print(f"Finding birthplaces for {len(british)} British players...")
        home = home_nations(british)
        for q, e in info.items():
            e["home"] = home.get(q, [])
    if args.cache:
        with open(args.cache, "w", encoding="utf-8") as f:
            json.dump({"items": items, "ambiguous": ambiguous,
                       "info": {q: {"teams": e["teams"], "sport": sorted(e["sport"]),
                                    "citizen": sorted(e["citizen"]), "home": e["home"]}
                                for q, e in info.items()}}, f)

    # Real countries: those already in the database plus every citizenship
    # Wikidata gave (citizenship is only ever a sovereign state).
    countries = known | {clean_country(c) for e in info.values() for c in e["citizen"]}
    countries -= NOT_A_FOOTBALL_COUNTRY

    fills, changes, leftovers, new_names = [], [], [], set()
    for pid, p in players.items():
        country, how = (decide(info[items[pid]], countries) if pid in items
                        else (None, "not found on Wikidata"))
        if pid in ambiguous:
            how = "ambiguous name match"
        current = p["nationality"]
        if country and country not in known:
            new_names.add(country)
        if not current:
            if country:
                fills.append((pid, country, how))
            else:
                leftovers.append((pid, how))
        elif (country and country != current and how == "national team"
              and current not in {clean_country(c) for c in info[items[pid]]["sport"]}):
            changes.append((pid, current, country, how))

    print(f"\nFilled: {len(fills)}")
    print(f"Changed: {len(changes)}")
    for pid, old, new, how in sorted(changes, key=lambda c: players[c[0]]["name"]):
        print(f"  {players[pid]['name']}: {old} -> {new} ({how})")
    if new_names:
        print("Country names not used before (check the spelling): "
              + ", ".join(sorted(new_names)))
    print(f"Still missing: {len(leftovers)}")
    for pid, why in sorted(leftovers, key=lambda l: players[l[0]]["name"]):
        print(f"  {players[pid]['name']} ({why})")

    if args.dry_run:
        print("\nDry run: nothing was changed.")
        return
    conn.executemany("UPDATE players SET nationality = ? WHERE id = ?",
                     [(c, pid) for pid, c, _ in fills] +
                     [(new, pid) for pid, _, new, _ in changes])
    conn.executemany("UPDATE players SET nationality = ? WHERE name = ?",
                     [(c, name) for name, c in CHECKED_BY_HAND.items()])
    conn.commit()
    after = conn.execute(
        "SELECT COUNT(*) FROM players WHERE nationality IS NOT NULL AND nationality != ''"
    ).fetchone()[0]
    print(f"\nAfter: {after} of {len(players)} players have a nationality.")


def fetch(players, kaggle_path):
    print("Finding players on Wikidata by Transfermarkt id...")
    items = match_by_transfermarkt(players)
    print(f"  {len(items)} found")

    ambiguous = []
    if kaggle_path:
        kaggle = sqlite3.connect(kaggle_path)
        birth = {str(api): day[:10] for api, day in kaggle.execute(
            "SELECT player_api_id, birthday FROM Player") if day}
        birthdays = {}
        for pid, p in players.items():
            if pid not in items:
                days = {birth[k] for k in p["kaggle"] if k in birth}
                if len(days) == 1:
                    birthdays[pid] = days.pop()
        print(f"Finding {len(birthdays)} more by birth date and name...")
        extra, ambiguous = match_by_birth_date(players, birthdays)
        print(f"  {len(extra)} found, {len(ambiguous)} ambiguous")
        items.update(extra)

    print("Reading national teams and countries...")
    info = football_countries(sorted(set(items.values())))
    return items, ambiguous, info


if __name__ == "__main__":
    main()
