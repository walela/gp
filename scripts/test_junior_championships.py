import csv
import io
import json
from pathlib import Path

import pytest

from app import app


@pytest.fixture
def client():
    return app.test_client()


@pytest.mark.parametrize("season, counts", [(2025, (40, 22)), (2026, (136, 62))])
def test_junior_sections_and_profiles(client, season, counts):
    config = json.loads((Path(__file__).parents[1] / "client/lib/qualifiers.json").read_text())
    path = f"/api/tournaments?season={season}"
    gp = client.get(path).get_json()
    events = client.get(path + "&include_juniors=true").get_json()
    assert [event for event in events if not event.get("is_junior")] == gp
    sections = [event for event in events if event.get("is_junior")]
    assert [event["results"] for event in sections] == list(counts)
    for event in sections:
        section = event["section"]
        standings = client.get(f"/api/tournament/{event['id']}?all_results=true").get_json()
        assert standings["sibling_id"] == next(s["id"] for s in sections if s["section"] != section)
        rows = standings["results"]
        assert rows[0]["player"]["fide_id"] == config[str(season)][section]["juniorChampion"]
        assert [row["rank"] for row in rows] == list(range(1, event["results"] + 1))
        for row in rows:
            player = row["player"]
            profile = client.get(f"/api/player/{player['profile_id']}?season={season}").get_json()
            assert profile["fide_id"] == player["fide_id"]
            if not player["fide_id"]:
                assert profile["ranking"] is None and not profile["results"]
            assert not any(r["tournament_id"] == event["id"] for r in profile["results"])
            result, = [r for r in profile["junior_results"] if r["tournament_id"] == event["id"]]
            assert result["section"] == section
            for field in ("rank", "start_rank", "tpr", "points"):
                assert result[field] == row[field]
            assert result["player_card_url"].endswith(f"tnr{event['id']}.aspx?lan=1&art=9&snr={row['start_rank']}")


def test_official_rank_survives_sort_pagination_and_export(client):
    path = "/api/tournament/1568050"
    second = client.get(path + "?page=2").get_json()
    assert second["results"][0]["rank"] == 26
    query = "?sort=start_rank&dir=asc"
    sorted_rows = client.get(path + query).get_json()["results"]
    assert sorted_rows[2]["rank"] == 1
    exported = client.get(path + "/export" + query)
    rows = list(csv.DictReader(io.StringIO(exported.get_data(as_text=True))))
    assert len(rows) == 136
    assert rows[2]["Rank"] == "1" and rows[2]["TPR"] == "2010"
    assert client.get(path).get_json()["results"][0]["rank"] == 1


def test_same_player_in_both_sections(client):
    path = "/api/player/10898255?season="
    results = client.get(path + "2026").get_json()["junior_results"]
    assert [(r["section"], r["rank"]) for r in results] == [("open", 133), ("ladies", 37)]
    assert results[0]["tpr"] is None
    assert client.get(path + "2025").get_json()["junior_results"] == []


@pytest.mark.parametrize("entry, fide_id", [
    ("njc-1568056-24", "10838112"),
    ("njc-1568050-123", "10893032"),
    ("njc-1568050-70", "554000530"),
    ("njc-1568050-135", "10883207"),
    ("njc-1568050-126", "554031737"),
    ("njc-1568050-120", "554030021"),
    ("njc-1568050-127", "554034051"),
])
def test_matched_entry_and_fide_profile_share_history(client, entry, fide_id):
    _, section, snr = entry.split("-")
    rows = client.get(f"/api/tournament/{section}?all_results=true").get_json()["results"]
    player, = [r["player"] for r in rows if r["start_rank"] == int(snr)]
    assert player["profile_id"] == player["fide_id"] == fide_id
    for season in (2025, 2026):
        original = client.get(f"/api/player/{entry}?season={season}").get_json()
        profile = client.get(f"/api/player/{fide_id}?season={season}").get_json()
        assert original == profile
        assert profile["fide_id"] == fide_id
        if season == 2026:
            assert [r["tournament_id"] for r in profile["junior_results"]] == [section]
        if fide_id == "10838112":
            assert [r["tournament_id"] for r in profile["results"]] == [
                "1297454" if season == 2025 else "1483832_ladies"
            ]


def test_uncertain_names_stay_separate(client):
    rows = client.get("/api/tournament/1568050?all_results=true").get_json()["results"]
    for snr in (119, 131):
        player, = [r["player"] for r in rows if r["start_rank"] == snr]
        assert player["fide_id"] is None
        assert player["profile_id"] == f"njc-1568050-{snr}"


@pytest.mark.parametrize("alias, primary, season, gp, njc", [
    ("10856420", "10833331", 2025, ["1126042"], ["1260744"]),
    ("554001897", "10884602", 2025, [], ["1260744"]),
    ("554001897", "10884602", 2026, ["1483831", "1498298"], []),
    ("554003296", "554004454", 2025, ["1220011"], ["1260744"]),
    ("10896953", "10849912", 2025, ["1095243", "1220011"], []),
    ("10896953", "10849912", 2026, ["1339853"], []),
    ("554014697", "554018374", 2026, ["1406639", "1483831", "1543893"], []),
    ("55400499", "554004799", 2025, ["1220011"], []),
    ("55400499", "554004799", 2026, ["1458107"], []),
    ("10838590", "10837590", 2025, ["1173578", "1173578_ladies"], ["1261123"]),
])
def test_linked_registrations(client, alias, primary, season, gp, njc):
    profile = client.get(f"/api/player/{alias}?season={season}").get_json()
    assert profile == client.get(f"/api/player/{primary}?season={season}").get_json()
    assert profile["fide_id"] == primary
    assert [row["tournament_id"] for row in profile["results"]] == gp
    assert [row["tournament_id"] for row in profile["junior_results"]] == njc
    assert client.get(f"/api/player/{alias}/export").data == client.get(f"/api/player/{primary}/export").data


def test_ctc_no_show_is_not_a_second_appearance(client):
    rows = client.get("/api/tournament/1543893?all_results=true").get_json()["results"]
    asaph, = [r for r in rows if r["player"]["fide_id"] in ("554014697", "554018374")]
    assert (asaph["start_rank"], asaph["points"], asaph["tpr"]) == (78, 3.5, 1507)
    profile = client.get("/api/player/554014697?season=2026").get_json()
    assert profile["ranking"]["tournaments_played"] == 3
    assert profile["ranking"]["rank"] == 117


def test_section_labels_and_separate_kiambu_results(client):
    lucy = client.get("/api/player/10820914?season=2026").get_json()
    nyeri, = [r for r in lucy["results"] if r["tournament_id"] == "1429665"]
    assert nyeri["section"] == "open" and not nyeri["has_ladies_section"]

    joy = client.get("/api/player/10837590?season=2025").get_json()
    assert [(r["section"], r["result_status"]) for r in joy["results"]] == [
        ("open", "walkover"), ("ladies", "valid")
    ]
    assert joy["results"][0]["has_ladies_section"]
    assert joy["ranking"]["tournaments_played"] == 1


def test_reconnected_results_do_not_change_gp_eligibility(client):
    profile = client.get("/api/player/10891420?season=2025").get_json()
    assert [r["tournament_id"] for r in profile["results"]] == ["1095243", "1220011", "1292319"]
    assert profile["ranking"] is None


def test_kitale_profile_from_rankings_and_standings(client):
    rankings = client.get("/api/rankings?season=2025&q=Arthur%20Danstan").get_json()["rankings"]
    assert [(r["fide_id"], r["rank"]) for r in rankings] == [("554004454", 582)]
    rows = client.get("/api/tournament/1220011?all_results=true").get_json()["results"]
    assert [r["player"]["fide_id"] for r in rows if r["start_rank"] == 45] == ["554004454"]
