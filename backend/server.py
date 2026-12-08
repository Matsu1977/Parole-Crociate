from fastapi import FastAPI, APIRouter, HTTPException, Header, Request
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
import os
import re
import json
import time
import logging
import secrets
import string
import uuid
import asyncio
from pathlib import Path
from pydantic import BaseModel
from datetime import datetime, timezone

from crossword import build_from_fallback
from italian_crossword import build_italian_crossword, generic_clue_texts

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

# Le stanze vivono solo in RAM: niente database esterno.
# Si azzerano a ogni riavvio del server e scadono dopo ROOM_TTL_SECONDS
# di inattivita' (vedi cleanup_rooms).
ROOMS: dict = {}

ROOM_TTL_SECONDS = float(os.environ.get("ROOM_TTL_SECONDS", "7200"))
RATE_LIMIT_CREATE = int(os.environ.get("RATE_LIMIT_CREATE", "10"))
RATE_LIMIT_JOIN = int(os.environ.get("RATE_LIMIT_JOIN", "20"))

app = FastAPI()
api_router = APIRouter(prefix="/api")

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

PLAYER_COLORS = ["#354A5F", "#C05C48"]
NAME_MAX_LEN = 24
LETTER_RE = re.compile(r"^[A-Z]$")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def gen_code() -> str:
    return "".join(secrets.choice(string.ascii_uppercase) for _ in range(4))


def gen_token() -> str:
    return secrets.token_urlsafe(24)


# ---------- rate limiting (in-memory, per IP) ----------
_RATE_BUCKETS: dict = {}


def check_rate_limit(bucket: str, key: str, limit: int) -> None:
    now = time.time()
    hits = [t for t in _RATE_BUCKETS.get((bucket, key), []) if now - t < 60]
    if len(hits) >= limit:
        raise HTTPException(429, "Troppe richieste, riprova tra un minuto")
    hits.append(now)
    _RATE_BUCKETS[(bucket, key)] = hits


def client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


# ---------- room helpers ----------
def touch(room) -> None:
    room["last_activity"] = time.time()
    room["last_activity_iso"] = now_iso()


def get_room(code: str):
    room = ROOMS.get(code)
    if room is None:
        return None
    if time.time() - room.get("last_activity", 0) > ROOM_TTL_SECONDS:
        del ROOMS[code]
        return None
    return room


def require_player(room, token: str):
    """Return the player owning `token` in this room, or raise 403.

    The token is opaque and handled entirely by the client code: players
    never see it, type it or manage it (no login, no password).
    """
    if not token:
        raise HTTPException(403, "Token giocatore mancante")
    for p in room.get("players", []):
        if secrets.compare_digest(p.get("token", ""), token):
            return p
    raise HTTPException(403, "Token giocatore non valido per questa stanza")


def validate_name(raw: str) -> str:
    name = (raw or "").strip()
    if not name:
        raise HTTPException(400, "Nome richiesto")
    if len(name) > NAME_MAX_LEN:
        raise HTTPException(400, f"Nome troppo lungo (max {NAME_MAX_LEN} caratteri)")
    return name


async def cleanup_rooms() -> None:
    while True:
        await asyncio.sleep(300)
        now = time.time()
        expired = [c for c, r in ROOMS.items() if now - r.get("last_activity", 0) > ROOM_TTL_SECONDS]
        for c in expired:
            del ROOMS[c]
        if expired:
            logger.info("Removed %s expired rooms", len(expired))


@app.on_event("startup")
async def _startup() -> None:
    asyncio.create_task(cleanup_rooms())


# ---------- Puzzle generation ----------
DIFFICULTIES = {"facilissima", "facile", "media", "alta", "altissima"}

_CLUES = None


def load_clues():
    """Load the local Italian WordNet definitions once per server process."""
    global _CLUES
    if _CLUES is None:
        clue_path = ROOT_DIR / "data" / "clues_by_word.json"
        with open(clue_path, encoding="utf-8") as file:
            _CLUES = json.load(file)
        logger.info("Loaded %s local crossword definitions", len(_CLUES))
    return _CLUES


_GEN_SEMAPHORE = None
_GEN_SEMAPHORE_LOOP = None


def _gen_semaphore() -> asyncio.Semaphore:
    global _GEN_SEMAPHORE, _GEN_SEMAPHORE_LOOP
    loop = asyncio.get_running_loop()
    if _GEN_SEMAPHORE is None or _GEN_SEMAPHORE_LOOP is not loop:
        _GEN_SEMAPHORE = asyncio.Semaphore(2)
        _GEN_SEMAPHORE_LOOP = loop
    return _GEN_SEMAPHORE


async def make_puzzle(difficulty="alta"):
    loop = asyncio.get_event_loop()

    puz = await loop.run_in_executor(None, lambda: build_italian_crossword(difficulty=difficulty))
    if not puz:
        logger.error("classic crossword build failed; using sparse fallback")
        return build_from_fallback()

    clues = load_clues()
    for e in puz["across"] + puz["down"]:
        e["clue"] = clues.get(e["answer"]) or "Definizione non disponibile"
    return puz


async def generate_and_store(code, generation):
    room = ROOMS.get(code)
    if room is None:
        return
    difficulty = room.get("difficulty", "alta")
    started = time.time()
    puzzle = None
    try:
        async with _gen_semaphore():
            puzzle = await make_puzzle(difficulty)
    except Exception as e:
        logger.error(f"generation failed for {code}: {e}")
        try:
            puzzle = build_from_fallback()
        except Exception:
            puzzle = None

    # A newer generation may have started meanwhile: discard stale results.
    room = ROOMS.get(code)
    if room is None or room.get("generation") != generation:
        logger.info("Discarded stale generation %s for room %s", generation, code)
        return

    if puzzle is None:
        room["puzzle"] = None
        room["status"] = "error"
        logger.error("Generation failed for room %s: no puzzle available", code)
        return

    room["puzzle"] = puzzle
    room["status"] = "playing"
    touch(room)

    entries = puzzle["across"] + puzzle["down"]
    clue_texts = [e.get("clue", "") for e in entries]
    duplicates = len(clue_texts) - len(set(clue_texts))
    generic = sum(1 for t in clue_texts if t in generic_clue_texts())
    logger.info(
        "Generated puzzle room=%s difficulty=%s time=%.1fs words=%s duplicates=%s generic_clues=%s",
        code, difficulty, time.time() - started, len(entries), duplicates, generic,
    )


def public_puzzle(puzzle):
    rows = puzzle.get("rows", puzzle.get("size"))
    cols = puzzle.get("cols", puzzle.get("size"))
    return {
        "rows": rows,
        "cols": cols,
        "cells": puzzle["cells"],
        "across": [{k: v for k, v in c.items() if k != "answer"} for c in puzzle["across"]],
        "down": [{k: v for k, v in c.items() if k != "answer"} for c in puzzle["down"]],
    }


def player_view(p, include_token=False):
    view = {
        "id": p["id"],
        "name": p["name"],
        "index": p["index"],
        "color": p["color"],
        "focus": p.get("focus"),
        "last_seen": p.get("last_seen"),
    }
    if include_token:
        view["token"] = p.get("token")
    return view


def room_state(room, player_id=None):
    return {
        "code": room["code"],
        "status": room.get("status", "playing"),
        "puzzle_ready": room.get("puzzle") is not None,
        "difficulty": room.get("difficulty", "alta"),
        "entries": room.get("entries", {}),
        "players": [player_view(p) for p in room.get("players", [])],
    }


def new_player(name, idx):
    return {
        "id": str(uuid.uuid4()),
        "token": gen_token(),
        "name": name,
        "index": idx,
        "color": PLAYER_COLORS[idx],
        "last_seen": now_iso(),
        "focus": None,
    }


# ---------- Models ----------
class JoinBody(BaseModel):
    name: str


class CreateBody(BaseModel):
    name: str
    difficulty: str = "alta"


class CellBody(BaseModel):
    player_id: str
    row: int
    col: int
    letter: str


class FocusBody(BaseModel):
    player_id: str
    row: int
    col: int
    direction: str


# ---------- Routes ----------
@api_router.get("/")
async def root():
    return {"message": "Cruciverba Insieme API"}


@api_router.post("/rooms")
async def create_room(request: Request, body: CreateBody):
    check_rate_limit("create", client_key(request), RATE_LIMIT_CREATE)
    name = validate_name(body.name)
    difficulty = body.difficulty if body.difficulty in DIFFICULTIES else "alta"
    code = gen_code()
    while code in ROOMS:
        code = gen_code()
    player = new_player(name, 0)
    room = {
        "code": code,
        "puzzle": None,
        "entries": {},
        "players": [player],
        "status": "generating",
        "difficulty": difficulty,
        "created_at": now_iso(),
        "generation": 1,
    }
    touch(room)
    ROOMS[code] = room
    asyncio.create_task(generate_and_store(code, 1))
    return {"player": player_view(player, include_token=True), "state": room_state(room)}


@api_router.post("/rooms/{code}/join")
async def join_room(request: Request, code: str, body: JoinBody,
                    x_player_token: str = Header(default="")):
    check_rate_limit("join", client_key(request), RATE_LIMIT_JOIN)
    code = code.upper().strip()
    name = validate_name(body.name)
    room = get_room(code)
    if not room:
        raise HTTPException(404, "Stanza non trovata")
    players = room.get("players", [])
    existing = next((p for p in players if p["name"].lower() == name.lower()), None)
    if existing:
        # Rejoining with the same name is allowed only for the token owner:
        # the browser resends the token automatically, the player notices
        # nothing. Anyone else picking the same name is rejected.
        if x_player_token and secrets.compare_digest(existing.get("token", ""), x_player_token):
            existing["last_seen"] = now_iso()
            touch(room)
            return {"player": player_view(existing, include_token=True), "state": room_state(room)}
        raise HTTPException(403, "Questo nome e' gia' usato in questa stanza")
    if len(players) >= 2:
        raise HTTPException(403, "La stanza e' gia' al completo")
    player = new_player(name, len(players))
    players.append(player)
    room["players"] = players
    touch(room)
    return {"player": player_view(player, include_token=True), "state": room_state(room)}


@api_router.get("/rooms/{code}/puzzle")
async def get_puzzle(code: str):
    code = code.upper().strip()
    room = get_room(code)
    if not room:
        raise HTTPException(404, "Stanza non trovata")
    if not room.get("puzzle"):
        raise HTTPException(425, "Cruciverba in preparazione")
    return {"puzzle": public_puzzle(room["puzzle"])}


@api_router.get("/rooms/{code}/state")
async def get_state(code: str, player_id: str = ""):
    code = code.upper().strip()
    room = get_room(code)
    if not room:
        raise HTTPException(404, "Stanza non trovata")
    if player_id:
        for p in room.get("players", []):
            if p["id"] == player_id:
                p["last_seen"] = now_iso()
                touch(room)
    return room_state(room, player_id)


@api_router.post("/rooms/{code}/cell")
async def set_cell(code: str, body: CellBody,
                   x_player_token: str = Header(default="")):
    code = code.upper().strip()
    room = get_room(code)
    if not room:
        raise HTTPException(404, "Stanza non trovata")
    player = require_player(room, x_player_token)
    if body.player_id and body.player_id != player["id"]:
        raise HTTPException(403, "Giocatore non corrispondente al token")
    if room.get("status") == "completed":
        raise HTTPException(409, "Cruciverba gia' completato")
    if not room.get("puzzle"):
        raise HTTPException(425, "Cruciverba in preparazione")
    key = f"{body.row}-{body.col}"
    solution = room["puzzle"]["solution"]
    if key not in solution:
        raise HTTPException(400, "Cella non valida")
    letter = body.letter.strip().upper()
    if letter and not LETTER_RE.match(letter):
        raise HTTPException(400, "Lettera non valida: solo A-Z")
    entries = room.get("entries", {})
    if letter:
        entries[key] = {"letter": letter, "playerId": player["id"]}
    else:
        entries.pop(key, None)

    old_status = room.get("status", "playing")
    status = old_status
    if all(entries.get(k, {}).get("letter") == v for k, v in solution.items()):
        status = "completed"

    room["entries"] = entries
    room["status"] = status
    touch(room)
    if status == "completed" and old_status != "completed":
        room["completed_at"] = now_iso()
    return room_state(room)


@api_router.post("/rooms/{code}/focus")
async def set_focus(code: str, body: FocusBody,
                    x_player_token: str = Header(default="")):
    code = code.upper().strip()
    room = get_room(code)
    if not room:
        raise HTTPException(404, "Stanza non trovata")
    player = require_player(room, x_player_token)
    if body.player_id and body.player_id != player["id"]:
        raise HTTPException(403, "Giocatore non corrispondente al token")
    if body.direction not in ("across", "down"):
        raise HTTPException(400, "Direzione non valida")
    puzzle = room.get("puzzle")
    if puzzle:
        rows = puzzle.get("rows", puzzle.get("size"))
        cols = puzzle.get("cols", puzzle.get("size"))
        if not (0 <= body.row < rows and 0 <= body.col < cols):
            raise HTTPException(400, "Posizione fuori dalla griglia")
    player["focus"] = {"row": body.row, "col": body.col, "direction": body.direction}
    player["last_seen"] = now_iso()
    touch(room)
    return {"ok": True}


@api_router.post("/rooms/{code}/new")
async def new_puzzle(code: str, x_player_token: str = Header(default="")):
    code = code.upper().strip()
    room = get_room(code)
    if not room:
        raise HTTPException(404, "Stanza non trovata")
    require_player(room, x_player_token)
    room["puzzle"] = None
    room["entries"] = {}
    room["status"] = "generating"
    room.pop("completed_at", None)
    room["generation"] = room.get("generation", 0) + 1
    touch(room)
    asyncio.create_task(generate_and_store(code, room["generation"]))
    return {"status": "generating"}


app.include_router(api_router)

_cors_env = os.environ.get("CORS_ORIGINS")
if _cors_env:
    _cors_origins = [o.strip() for o in _cors_env.split(",") if o.strip()]
    _cors_origin_regex = None
else:
    # Development default: the local frontend plus this project's Vercel
    # domains. Vercel issues a new deployment URL on every deploy, so the
    # project's *.vercel.app origins are matched by regex; in production
    # CORS_ORIGINS can still override with an exact list.
    _cors_origins = ["http://localhost:3000"]
    _cors_origin_regex = r"https://parole-crociate(-[a-z0-9-]+)?\.vercel\.app"

app.add_middleware(
    CORSMiddleware,
    allow_credentials="*" not in _cors_origins,
    allow_origins=_cors_origins,
    allow_origin_regex=_cors_origin_regex,
    allow_methods=["*"],
    allow_headers=["*"],
)
