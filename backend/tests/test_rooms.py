"""Backend API tests for Cruciverba Insieme — in-process via TestClient.

No live server and no REACT_APP_BACKEND_URL needed anymore: the suite talks
to the FastAPI app directly and follows the player-token contract (the token
is issued by create/join and resent via the X-Player-Token header).
"""
import os
import sys
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import server
from italian_crossword import _GRID_SIZE_BY_DIFFICULTY


@pytest.fixture(scope="module")
def client():
    server.ROOMS.clear()
    server._RATE_BUCKETS.clear()
    with TestClient(server.app) as c:
        yield c


def _headers(player):
    return {"X-Player-Token": player["token"]}


def _create(client, name="Mamma", difficulty=None):
    body = {"name": name}
    if difficulty:
        body["difficulty"] = difficulty
    r = client.post("/api/rooms", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _wait_puzzle_ready(client, code, timeout=180):
    start = time.time()
    while time.time() - start < timeout:
        r = client.get(f"/api/rooms/{code}/state")
        assert r.status_code == 200
        if r.json().get("puzzle_ready"):
            return time.time() - start
        time.sleep(0.5)
    raise AssertionError(f"puzzle not ready within {timeout}s")


@pytest.fixture(scope="module")
def room(client):
    t0 = time.time()
    data = _create(client, "Mamma")
    elapsed = time.time() - t0
    assert "player" in data and "state" in data
    assert "puzzle" not in data
    assert data["state"]["status"] == "generating"
    assert data["state"]["puzzle_ready"] is False
    assert elapsed < 5.0, f"create was slow: {elapsed:.2f}s"
    assert data["player"].get("token"), "create must issue a player token"
    return {"data": data, "code": data["state"]["code"], "create_elapsed": elapsed}


# ---- Create ----
def test_create_room_instant(room):
    assert room["create_elapsed"] < 5.0
    p = room["data"]["player"]
    assert p["index"] == 0 and p["color"].lower() == "#354a5f" and p["name"] == "Mamma"
    assert len(room["code"]) == 4
    # the token is issued to the player but never listed in room state
    state_players = room["data"]["state"]["players"]
    assert all("token" not in sp for sp in state_players)


def test_create_room_empty_name_rejected(client):
    r = client.post("/api/rooms", json={"name": "   "})
    assert r.status_code == 400


def test_create_room_long_name_rejected(client):
    r = client.post("/api/rooms", json={"name": "x" * 25})
    assert r.status_code == 400


# ---- Puzzle becomes ready ----
def test_puzzle_becomes_ready_and_is_well_formed(client, room):
    code = room["code"]
    _wait_puzzle_ready(client, code)
    r = client.get(f"/api/rooms/{code}/puzzle")
    assert r.status_code == 200
    puz = r.json()["puzzle"]
    assert "solution" not in puz
    for c in puz["across"] + puz["down"]:
        assert "answer" not in c
    total = len(puz["across"]) + len(puz["down"])
    expected = _GRID_SIZE_BY_DIFFICULTY["alta"]
    assert puz["rows"] == expected and puz["cols"] == expected, (
        f"expected {expected}x{expected} grid, got {puz['rows']}x{puz['cols']}"
    )
    assert 25 <= total <= 90, f"unexpected clue count: {total}"
    # cells is a flat list of {row, col, number?} dicts
    assert isinstance(puz["cells"], list)
    assert len(puz["cells"]) > 80, f"too few filled cells: {len(puz['cells'])}"
    assert all(isinstance(c, dict) and "row" in c and "col" in c for c in puz["cells"])
    # numbering starts at 1 and clues are non-empty and unique in the puzzle
    nums = sorted({c["num"] for c in puz["across"] + puz["down"]})
    assert nums[0] == 1
    texts = [c["clue"] for c in puz["across"] + puz["down"]]
    assert all(t.strip() for t in texts)
    assert len(texts) == len(set(texts)), "duplicated clue text in one puzzle"


# ---- Join ----
def test_join_room_second_player(client, room):
    r = client.post(f"/api/rooms/{room['code']}/join", json={"name": "Papa"})
    assert r.status_code == 200
    data = r.json()
    assert data["player"]["index"] == 1
    assert data["player"]["color"].lower() == "#c05c48"
    assert data["player"].get("token")
    assert len(data["state"]["players"]) == 2


def test_join_room_full_rejected(client, room):
    r = client.post(f"/api/rooms/{room['code']}/join", json={"name": "Third"})
    assert r.status_code == 403


def test_join_same_name_without_token_rejected(client, room):
    r = client.post(f"/api/rooms/{room['code']}/join", json={"name": "Mamma"})
    assert r.status_code == 403


def test_join_same_name_with_token_is_idempotent(client, room):
    p1 = room["data"]["player"]
    r = client.post(
        f"/api/rooms/{room['code']}/join", json={"name": "Mamma"}, headers=_headers(p1)
    )
    assert r.status_code == 200
    assert r.json()["player"]["id"] == p1["id"]


def test_join_empty_name_rejected(client, room):
    r = client.post(f"/api/rooms/{room['code']}/join", json={"name": "  "})
    assert r.status_code == 400


def test_join_unknown_room_404(client):
    r = client.post("/api/rooms/ZZZZ/join", json={"name": "x"})
    assert r.status_code == 404


# ---- Cell + focus, token required ----
def test_cell_requires_valid_token(client, room):
    code = room["code"]
    p1 = room["data"]["player"]
    puz = client.get(f"/api/rooms/{code}/puzzle").json()["puzzle"]
    entry = puz["across"][0]
    body = {"player_id": p1["id"], "row": entry["row"], "col": entry["col"], "letter": "A"}
    assert client.post(f"/api/rooms/{code}/cell", json=body).status_code == 403
    bad = {"X-Player-Token": "not-a-real-token"}
    assert client.post(f"/api/rooms/{code}/cell", json=body, headers=bad).status_code == 403


def test_state_and_cell_propagation(client, room):
    code = room["code"]
    p1 = room["data"]["player"]
    puz = client.get(f"/api/rooms/{code}/puzzle").json()["puzzle"]
    entry = puz["across"][0]
    r0, c0 = entry["row"], entry["col"]
    resp = client.post(
        f"/api/rooms/{code}/cell",
        json={"player_id": p1["id"], "row": r0, "col": c0, "letter": "A"},
        headers=_headers(p1),
    )
    assert resp.status_code == 200
    k = f"{r0}-{c0}"
    assert resp.json()["entries"][k]["letter"] == "A"
    assert resp.json()["entries"][k]["playerId"] == p1["id"]
    r2 = client.get(f"/api/rooms/{code}/state").json()
    assert r2["entries"][k]["letter"] == "A"
    resp = client.post(
        f"/api/rooms/{code}/cell",
        json={"player_id": p1["id"], "row": r0, "col": c0, "letter": ""},
        headers=_headers(p1),
    )
    assert resp.status_code == 200
    assert k not in resp.json()["entries"]


def test_cell_invalid_letter_400(client, room):
    p1 = room["data"]["player"]
    puz = client.get(f"/api/rooms/{room['code']}/puzzle").json()["puzzle"]
    entry = puz["across"][0]
    r = client.post(
        f"/api/rooms/{room['code']}/cell",
        json={"player_id": p1["id"], "row": entry["row"], "col": entry["col"], "letter": "1"},
        headers=_headers(p1),
    )
    assert r.status_code == 400


def test_cell_invalid_position_400(client, room):
    p1 = room["data"]["player"]
    r = client.post(
        f"/api/rooms/{room['code']}/cell",
        json={"player_id": p1["id"], "row": 999, "col": 999, "letter": "A"},
        headers=_headers(p1),
    )
    assert r.status_code == 400


def test_focus_validation(client, room):
    code = room["code"]
    p1 = room["data"]["player"]
    ok = client.post(
        f"/api/rooms/{code}/focus",
        json={"player_id": p1["id"], "row": 0, "col": 0, "direction": "across"},
        headers=_headers(p1),
    )
    assert ok.status_code == 200
    bad_dir = client.post(
        f"/api/rooms/{code}/focus",
        json={"player_id": p1["id"], "row": 0, "col": 0, "direction": "diagonal"},
        headers=_headers(p1),
    )
    assert bad_dir.status_code == 400
    oob = client.post(
        f"/api/rooms/{code}/focus",
        json={"player_id": p1["id"], "row": 999, "col": 0, "direction": "across"},
        headers=_headers(p1),
    )
    assert oob.status_code == 400
    no_token = client.post(
        f"/api/rooms/{code}/focus",
        json={"player_id": p1["id"], "row": 0, "col": 0, "direction": "across"},
    )
    assert no_token.status_code == 403


# ---- New puzzle ----
def test_new_puzzle_requires_token_and_regenerates(client, room):
    code = room["code"]
    p1 = room["data"]["player"]
    assert client.post(f"/api/rooms/{code}/new").status_code == 403
    t0 = time.time()
    r = client.post(f"/api/rooms/{code}/new", headers=_headers(p1))
    elapsed = time.time() - t0
    assert r.status_code == 200
    assert r.json().get("status") == "generating"
    assert elapsed < 5.0
    st = client.get(f"/api/rooms/{code}/state").json()
    assert st["status"] == "generating"
    assert st["puzzle_ready"] is False
    assert st["entries"] == {}
    _wait_puzzle_ready(client, code)


# ---- Completion locks the grid ----
def test_completed_room_rejects_further_cells(client):
    data = _create(client, "Solo", difficulty="facilissima")
    code = data["state"]["code"]
    player = data["player"]
    _wait_puzzle_ready(client, code)
    solution = server.ROOMS[code]["puzzle"]["solution"]
    last_key = None
    for key, letter in solution.items():
        r0, c0 = (int(x) for x in key.split("-"))
        last_key = (r0, c0)
        resp = client.post(
            f"/api/rooms/{code}/cell",
            json={"player_id": player["id"], "row": r0, "col": c0, "letter": letter},
            headers=_headers(player),
        )
        assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "completed"
    r0, c0 = last_key
    again = client.post(
        f"/api/rooms/{code}/cell",
        json={"player_id": player["id"], "row": r0, "col": c0, "letter": "Z"},
        headers=_headers(player),
    )
    assert again.status_code == 409


# ---- Difficulty ----
def test_create_room_with_difficulty_media(client):
    data = _create(client, "MediaP", difficulty="media")
    assert data["state"]["difficulty"] == "media"
    assert len(data["state"]["code"]) == 4


def test_create_room_with_difficulty_altissima(client):
    data = _create(client, "AltP", difficulty="altissima")
    assert data["state"]["difficulty"] == "altissima"


def test_create_room_invalid_difficulty_defaults(client):
    data = _create(client, "Foo", difficulty="bogus")
    assert data["state"]["difficulty"] == "alta"


def test_create_room_default_difficulty(client):
    data = _create(client, "DefP")
    assert data["state"]["difficulty"] == "alta"
