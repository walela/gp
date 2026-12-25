"""Historical junior titles are a separate qualification route from GP results."""

import json

from server import REPO_ROOT
from server.players.player_profiles import canonical_id


def _average(rows, field, count):
    values = sorted((r[field] for r in rows if r[field]), reverse=True)[:count]
    return round(sum(values) / len(values)) if values else 0


def _load_archive():
    # Keep these out of the GP database, including its validity and forecast queries.
    archive = REPO_ROOT / "data" / "junior_championships.json"
    sections = {}
    players = {}
    aliases = {}
    for event in json.loads(archive.read_text(encoding="utf-8")):
        season = int(event["start_date"][:4])
        for section, sibling in (("open", "ladies"), ("ladies", "open")):
            source_id = event[section]["id"]
            rows = event[section]["results"]
            standings = []
            seen = set()
            for row in rows:
                # Keep the source ID intact. Only reviewed matches can fill a
                # missing ID, since even identical names can be different players.
                snr = row["start_rank"]
                entry_id = f"njc-{source_id}-{snr}"
                fide_id = canonical_id(row["fide_id"] or row.get("matched_fide_id"))
                profile_id = fide_id or entry_id
                if profile_id in seen:
                    raise ValueError(f"Duplicate player {profile_id} in section {source_id}")
                seen.add(profile_id)
                if not row["fide_id"] and fide_id:
                    aliases[entry_id] = fide_id
                player = {
                    "profile_id": profile_id,
                    "name": row["name"],
                    "fide_id": fide_id,
                    "federation": "KEN",
                }
                if row["fide_id"] and row["fide_id"] != fide_id:
                    player["source_fide_id"] = row["fide_id"]
                profile = players.setdefault(profile_id, {**player, "seasons": {}})
                if section == "ladies":
                    profile["gender"] = "F"
                score = {key: row[key] for key in ("rank", "start_rank", "points", "tpr")}
                standings.append({**score, "player": {**player, "rating": row["rating"]}})
                profile["seasons"].setdefault(season, []).append({
                    **score,
                    "tournament_id": source_id,
                    "section": section,
                    "rounds": event["rounds"],
                    "player_card_url": f"https://chess-results.com/tnr{source_id}.aspx?lan=1&art=9&snr={snr}",
                })

            sections[source_id] = {
                "id": source_id,
                "source_id": source_id,
                "name": f"Kenya National Junior Chess Championship {season} - {section.title()}",
                "short_name": "National Junior Championship",
                "is_junior": True,
                "section": section,
                "sibling_id": event[sibling]["id"],
                "start_date": event["start_date"],
                "end_date": event["end_date"],
                "location": event["location"],
                "rounds": event["rounds"],
                "avgTop10TPR": _average(rows, "tpr", 10),
                "avgTop24Rating": _average(rows, "rating", 24),
                "results": standings,
            }
    return sections, players, aliases


SECTIONS, PLAYERS, PROFILE_ALIASES = _load_archive()


def summaries(season):
    for event in SECTIONS.values():
        if not season or int(event["start_date"][:4]) == season:
            yield {**event, "results": len(event["results"]), "status": "Completed"}


def standings(tournament_id, sort, direction):
    rows = SECTIONS[tournament_id]["results"]
    # Stable sorting keeps the official tiebreak order for equal scores.
    if sort == "name":
        return sorted(rows, key=lambda r: r["player"]["name"].casefold(), reverse=direction == "desc")
    if sort in ("points", "rank", "start_rank"):
        return sorted(rows, key=lambda r: r[sort], reverse=direction == "desc")
    return rows
