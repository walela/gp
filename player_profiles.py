"""Reviewed profile links. Source registrations and GP scoring stay independent."""

# Alternate registration -> the ID used for the public profile. Never infer
# these from a name alone. Different players can have identical names.
ALIASES = {
    "10856420": "10833331",    # Jean-Christophe Mugisha, NJC -> Mavens
    "554001897": "10884602",   # Will Njoroge Maina, NJC -> GP
    "554003296": "554004454",  # Arthur Danstun -> Arthur Danstan, Kitale
    "10896953": "10849912",    # Jamar Gavril -> Gavril Jamar
    "554014697": "554018374",  # Asaph Ndungu, second CTC registration
    "55400499": "554004799",   # Symon Sogomo, missing digit in old Kitale link
    "10838590": "10837590",    # Joy Waruguru, old Kiambu Open link
}


def canonical_id(fide_id):
    return ALIASES.get(fide_id, fide_id)


def kitale_player_id(cursor):
    # The stored Kitale row lacks the ID listed on Chess-Results card 45.
    row = cursor.execute("""
        SELECT p.id FROM players p JOIN results r ON r.player_id = p.id
        WHERE r.tournament_id = '1220011' AND r.start_rank = 45
          AND p.name = 'Arthur Danstan' AND p.fide_id IS NULL
    """).fetchone()
    return row[0] if row else None


def gp_profile(cursor, fide_id):
    """Return the main registration and all database keys for its history."""
    registrations = [fide_id] + [alt for alt, main in ALIASES.items() if main == fide_id]
    marks = ",".join("?" for _ in registrations)
    rows = cursor.execute(f"""
        SELECT id, name, fide_id, federation, gender FROM players
        WHERE fide_id IN ({marks}) ORDER BY fide_id = ? DESC
    """, (*registrations, fide_id)).fetchall()
    if fide_id == "554004454":
        player_id = kitale_player_id(cursor)
        if player_id:
            rows.extend(cursor.execute(
                "SELECT id, name, fide_id, federation, gender FROM players WHERE id = ?",
                (player_id,),
            ))
    if not rows:
        return None, ()
    return {**dict(rows[0]), "fide_id": fide_id}, tuple(row["id"] for row in rows)


def played_entries(results, *, profile_id=None, tournament_id=None):
    # At CTC 2026, card 84 recorded only forfeits and unpaired rounds.
    # Keep card 78 with the games. Never collapse separate sections.
    if profile_id != "554018374" and tournament_id != "1543893":
        return results

    def is_ctc(row, number, registration):
        return (
            (tournament_id or row["tournament_id"]) == "1543893"
            and row.get("start_rank") == number
            and (profile_id is not None or row["player"]["fide_id"] == registration)
        )

    if not any(is_ctc(row, 78, "554018374") for row in results):
        return results
    return [row for row in results if not (
        is_ctc(row, 84, "554014697") and row["points"] == 0 and not row["tpr"]
        and row.get("result_status") == "walkover"
    )]


def public_standings(tournament_id, results):
    if tournament_id != "1220011":
        return played_entries(results, tournament_id=tournament_id)
    for row in results:
        player = row["player"]
        if (row.get("start_rank") == 45
                and player["name"] == "Arthur Danstan" and not player["fide_id"]):
            player["fide_id"] = "554004454"
    return results
