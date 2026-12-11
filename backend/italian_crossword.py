import json
import logging
import math
import os
import random
import re
import time
from collections import Counter

logger = logging.getLogger(__name__)

ROOT = os.path.dirname(__file__)

_WORDS = None   # {L: [word,...]}  ordered: words WITH a real definition come first
_MASK = None    # {L: {(pos,ch): int_bitmask}}
_FULL = None    # {L: int full mask}
_DEFINED_COUNT = None  # {L: how many of _WORDS[L] have a real definition} (used as a 1-level group bound)
_CLUES_SET = None  # set of words that have a real definition
_CLUE_TEXT = {}  # word -> definition text
_GENERIC_CLUES = set()  # definition texts shared by >100 words (e.g. proper names)
_SPECIFIC_SET = set()  # words whose definition is specific, not a generic filler
_EXCLUDED = set()  # words never used: proper names, entities/acronyms, junk clues
_GRAMMATICAL = set()  # words whose clue only describes a grammatical form

# Definizioni che descrivono solo la forma grammaticale ("Plurale di porta",
# "Prima persona singolare dell'indicativo passato remoto di largire"): utili
# come riempitivo, ma non sono vere definizioni e vanno provate per ultime.
_GRAMMATICAL_RE = re.compile(
    r"^(Prima|Seconda|Terza) persona\b"
    r"|^(Participio|Gerundio|Infinito|Plurale|Femminile|Maschile) (passato|presente|di)\b"
)
_ENGLISH_CLUE_RE = re.compile(r"^(The|To|Having|Describing)\b|\bletter\b", re.IGNORECASE)
_NAME_DIMINUTIVE_RE = re.compile(r"^(Diminutivo|Vezzeggiativo|Accrescitivo) di [A-Z]")


def _is_excluded_clue(clue: str) -> bool:
    """True per definizioni che rendono la parola inutilizzabile in un
    cruciverba pensato per giocare: nomi propri di persona, enti e sigle
    (definizione = nome esteso, con le parole chiave maiuscole in fila),
    definizioni in inglese e residui di markup."""
    if not clue:
        return True
    if clue.startswith("Nome proprio"):
        return True
    if "http" in clue or "[[" in clue:
        return True
    if _ENGLISH_CLUE_RE.search(clue):
        return True
    if _NAME_DIMINUTIVE_RE.match(clue):
        return True
    words = [w.strip(".,;:()") for w in clue.split()]
    content = [w for w in words if len(w) > 2]
    if len(content) >= 2 and content[0][:1].isupper() and content[1][:1].isupper():
        caps = [w for w in content if w[:1].isupper()]
        if len(caps) >= 2 and len(caps) / len(content) > 0.6:
            return True
    return False


def generic_clue_texts() -> set:
    _load()
    return set(_GENERIC_CLUES)
_CAP = 200000
_DIFFICULTY = None  # {word: tier}
_TIER_ORDER = ["facilissima", "facile", "media", "alta", "altissima"]
_TIER_CACHE = {}  # difficulty -> (words_by_len, mask_by_len, full_by_len, group_bounds_by_len)

try:
    _popcount = int.bit_count
except AttributeError:  # py<3.10
    def _popcount(x):
        return bin(x).count("1")


def _build_tables(lst: list) -> tuple:
    """Given a word list (already ordered defined-words-first), build the
    (mask, full) lookup tables used by the solver."""
    full = (1 << len(lst)) - 1
    m = {}
    for i, w in enumerate(lst):
        bit = 1 << i
        for pos, ch in enumerate(w):
            key = (pos, ch)
            m[key] = m.get(key, 0) | bit
    return m, full


def _load() -> None:
    global _WORDS, _MASK, _FULL, _DIFFICULTY, _DEFINED_COUNT, _CLUES_SET
    if _WORDS is not None:
        return
    with open(os.path.join(ROOT, "data", "words_by_len.json")) as f:
        raw = json.load(f)

    clues_path = os.path.join(ROOT, "data", "clues_by_word.json")
    if os.path.exists(clues_path):
        with open(clues_path, encoding="utf-8") as f:
            _CLUE_TEXT.update(json.load(f))
        _CLUES_SET = set(_CLUE_TEXT.keys())
        counts = Counter(_CLUE_TEXT.values())
        _GENERIC_CLUES.update(t for t, n in counts.items() if n > 100)
        _SPECIFIC_SET.update(w for w, t in _CLUE_TEXT.items() if t not in _GENERIC_CLUES)
        for w, t in _CLUE_TEXT.items():
            if _is_excluded_clue(t):
                _EXCLUDED.add(w)
            elif _GRAMMATICAL_RE.match(t):
                _GRAMMATICAL.add(w)
    else:
        _CLUES_SET = set()

    def _real_definition(w):
        return w in _SPECIFIC_SET and w not in _GRAMMATICAL

    _WORDS, _MASK, _FULL, _DEFINED_COUNT = {}, {}, {}, {}
    for k, lst in raw.items():
        L = int(k)
        lst = [w for w in lst if w not in _EXCLUDED]
        defined = [w for w in lst if _real_definition(w)]
        undefined = [w for w in lst if not _real_definition(w)]
        if len(undefined) > _CAP:
            undefined = random.sample(undefined, _CAP)
        # Le parole con una definizione vera vengono provate per prime dal
        # risolutore (vedi _attempt); quelle con la sola descrizione
        # grammaticale restano come riempitivo di ultima istanza.
        ordered = defined + undefined
        _WORDS[L] = ordered
        _DEFINED_COUNT[L] = len(defined)
        _MASK[L], _FULL[L] = _build_tables(ordered)

    diff_path = os.path.join(ROOT, "data", "word_difficulty.json")
    if os.path.exists(diff_path):
        with open(diff_path, encoding="utf-8") as f:
            _DIFFICULTY = json.load(f)
    else:
        _DIFFICULTY = {}


def _pool_for_difficulty(difficulty: str, widen: bool = False):
    """Return (words_by_len, mask_by_len, full_by_len, group_bounds_by_len).

    Le parole fuori dalla lista di frequenza (livello "altissima": forme
    verbali rare, termini tecnici, nomi strani) sono ammesse solo se hanno
    una definizione vera, e sempre come ultimo gruppo di priorita': prima
    erano disponibili a ogni difficolta' senza distinzioni e finivano per
    riempire circa meta' degli schemi anche facili, con definizioni
    grammaticali o bislacche. Per facilissima e facile non servono affatto
    (gli schemi si riempiono con le sole parole in lista) e restano fuori.
    Dentro il pool ammesso, i gruppi di priorita' sono:
      1. livello giusto (<= difficolta') e definizione vera
      2. livello giusto, definizione grammaticale
      3. livello superiore (ma mai altissima) e definizione vera
      4. livello superiore, definizione grammaticale
      5. altissima con definizione vera (solo media/alta)
    group_bounds_by_len[L] is the list of cumulative group-end indices into the
    (reordered) word list, used by _attempt to bias its candidate order.
    """
    if difficulty not in _TIER_ORDER:
        difficulty = "alta"
    if difficulty == "altissima" or not _DIFFICULTY:
        # Nessuna restrizione di livello: la lista e' gia' ordinata
        # "definizione vera prima, grammaticale dopo" (vedi _load).
        bounds = {L: [c] for L, c in _DEFINED_COUNT.items()}
        return _WORDS, _MASK, _FULL, bounds
    if (difficulty, widen) in _TIER_CACHE:
        return _TIER_CACHE[(difficulty, widen)]

    tier_idx = _TIER_ORDER.index(difficulty)
    allowed_tiers = set(_TIER_ORDER[: tier_idx + 1])
    # Gli schemi media/alta sono troppo densi per riempirsi con le sole
    # parole in lista di frequenza: serve il gruppo 5 come riempitivo.
    # Per facilissima/facile il gruppo 5 e' solo una rete di sicurezza se
    # la generazione col pool ristretto si impunta (widen=True).
    allow_altissima_real = difficulty in ("media", "alta") or widen

    words_by_len, mask_by_len, full_by_len, group_bounds_by_len = {}, {}, {}, {}
    for L, lst in _WORDS.items():
        g1, g2, g3, g4, g5 = [], [], [], [], []
        for w in lst:
            tier = _DIFFICULTY.get(w, "altissima")
            defined = w in _SPECIFIC_SET and w not in _GRAMMATICAL
            if tier == "altissima":
                if allow_altissima_real and defined:
                    g5.append(w)
                continue
            tier_ok = tier in allowed_tiers
            if tier_ok and defined:
                g1.append(w)
            elif tier_ok:
                g2.append(w)
            elif defined:
                g3.append(w)
            else:
                g4.append(w)
        ordered = g1 + g2 + g3 + g4 + g5
        words_by_len[L] = ordered
        group_bounds_by_len[L] = [
            len(g1),
            len(g1) + len(g2),
            len(g1) + len(g2) + len(g3),
            len(g1) + len(g2) + len(g3) + len(g4),
        ]
        mask_by_len[L], full_by_len[L] = _build_tables(ordered)

    result = (words_by_len, mask_by_len, full_by_len, group_bounds_by_len)
    _TIER_CACHE[(difficulty, widen)] = result
    return result


def _runs_ok(R: int, C: int, blocked: set, min_run: int = 3, max_run: int = 13) -> bool:
    def check(cells):
        run = 0
        for cell in cells:
            if cell in blocked:
                if 0 < run < min_run:
                    return False
                run = 0
            else:
                run += 1
                if run > max_run:
                    return False
        if 0 < run < min_run:
            return False
        return True

    for r in range(R):
        if not check([(r, c) for c in range(C)]):
            return False
    for c in range(C):
        if not check([(r, c) for r in range(R)]):
            return False
    return True


def _connected(R: int, C: int, blocked: set) -> bool:
    whites = [(r, c) for r in range(R) for c in range(C) if (r, c) not in blocked]
    if not whites:
        return False
    seen = {whites[0]}
    stack = [whites[0]]
    while stack:
        r, c = stack.pop()
        for dr, dc in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            nr, nc = r + dr, c + dc
            if 0 <= nr < R and 0 <= nc < C and (nr, nc) not in blocked and (nr, nc) not in seen:
                seen.add((nr, nc))
                stack.append((nr, nc))
    return len(seen) == len(whites)


def _short_ok(R, C, blocked, min_run):
    def check(cells):
        run = 0
        for cell in cells:
            if cell in blocked:
                if 0 < run < min_run:
                    return False
                run = 0
            else:
                run += 1
        return not (0 < run < min_run)
    for r in range(R):
        if not check([(r, c) for c in range(C)]):
            return False
    for c in range(C):
        if not check([(r, c) for r in range(R)]):
            return False
    return True


def _long_runs(R, C, blocked, max_run):
    runs = []
    for r in range(R):
        cur = []
        for c in range(C):
            if (r, c) in blocked:
                if len(cur) > max_run:
                    runs.append(cur)
                cur = []
            else:
                cur.append((r, c))
        if len(cur) > max_run:
            runs.append(cur)
    for c in range(C):
        cur = []
        for r in range(R):
            if (r, c) in blocked:
                if len(cur) > max_run:
                    runs.append(cur)
                cur = []
            else:
                cur.append((r, c))
        if len(cur) > max_run:
            runs.append(cur)
    return runs


def gen_pattern(R: int, C: int, density: float = 0.12, min_run: int = 4, max_run: int = 9, restarts: int = 3000) -> set | None:
    for _ in range(restarts):
        blocked = set()
        ok = True
        for _ in range(400):
            longs = _long_runs(R, C, blocked, max_run)
            if not longs:
                break
            run = random.choice(longs)
            L = len(run)
            cands = list(range(min_run, L - min_run + 1))
            random.shuffle(cands)
            placed = False
            for p in cands:
                cell = run[p]
                sym = (R - 1 - cell[0], C - 1 - cell[1])
                if cell in blocked or sym in blocked:
                    continue
                trial = blocked | {cell, sym}
                if _short_ok(R, C, trial, min_run):
                    blocked = trial
                    placed = True
                    break
            if not placed:
                ok = False
                break
        else:
            ok = False
        if ok and _runs_ok(R, C, blocked, min_run=min_run, max_run=max_run) and _connected(R, C, blocked):
            return blocked
    return None


# ---------------------------------------------------------------------------
# Schemi classici per "alta" (12x12) e "altissima" (13x13).
#
# Il vecchio gen_pattern si limita a spezzare le corse troppo lunghe con il
# minimo indispensabile di nere: il risultato e' rado, con muri di nere e
# grandi vuoti. Uno schema classico invece ha:
#   - simmetria di rotazione a 180 gradi;
#   - densita' delle nere controllata (15-20%);
#   - nere distribuite senza macchie (limiti per riga/colonna, niente blocchi
#     2x2, niente barre da 4+, barre da 3 solo ancorate al bordo: con
#     min_run >= 3 sono strutturalmente necessarie vicino ai bordi);
#   - nessuna corsa bianca piu' corta di min_run (ogni casella e' incrociata
#     da una parola orizzontale e una verticale) ne' piu' lunga di max_run;
#   - bianche tutte connesse.
# ---------------------------------------------------------------------------

def _no_black_blobs(R: int, C: int, blocked: set) -> bool:
    """Regole anti-macchia sulle nere: niente quadrati 2x2, niente barre da
    4 o piu', barre da 3 solo se ancorate al bordo della griglia."""
    for (r, c) in blocked:
        if (r + 1, c) in blocked and (r, c + 1) in blocked and (r + 1, c + 1) in blocked:
            return False
    for r in range(R):
        run = start = 0
        for c in range(C + 1):
            if c < C and (r, c) in blocked:
                if run == 0:
                    start = c
                run += 1
            else:
                if run >= 4 or (run == 3 and start != 0 and start + run != C):
                    return False
                run = 0
    for c in range(C):
        run = start = 0
        for r in range(R + 1):
            if r < R and (r, c) in blocked:
                if run == 0:
                    start = r
                run += 1
            else:
                if run >= 4 or (run == 3 and start != 0 and start + run != R):
                    return False
                run = 0
    return True


def _symmetric_pairs(R: int, C: int) -> list:
    """Le celle della griglia raggruppate in coppie a simmetria 180 gradi
    (la cella centrale di una griglia dispari forma una coppia da sola)."""
    seen = set()
    pairs = []
    for r in range(R):
        for c in range(C):
            if (r, c) in seen:
                continue
            sym = (R - 1 - r, C - 1 - c)
            seen.add((r, c))
            seen.add(sym)
            pairs.append(frozenset({(r, c), sym}))
    return pairs


def gen_classic_pattern(R: int, C: int, min_run: int = 3, max_run: int = 8,
                        density_lo: float = 0.15, density_hi: float = 0.20,
                        restarts: int = 200) -> set | None:
    """Genera una mappa di nere 'classica': simmetria 180 gradi, densita'
    nella fascia density_lo..density_hi, distribuzione equilibrata.

    Fase A: spezza ogni corsa bianca piu' lunga di max_run (copertura di
    tutte le righe/colonne, come in gen_pattern ma senza fermarsi alla prima
    corsa non spezzabile: vicino ai bordi una corsa puo' richiedere prima la
    barra ancorata al bordo nella corsa adiacente).
    Fase B: aggiunge coppie simmetriche finche' la densita' non entra nella
    fascia voluta, sempre rispettando i vincoli anti-macchia.
    """
    total = R * C
    lo = math.ceil(density_lo * total)
    hi = math.floor(density_hi * total)
    row_cap = max(2, round(0.31 * C))
    col_cap = max(2, round(0.31 * R))
    all_pairs = _symmetric_pairs(R, C)
    for _ in range(restarts):
        blocked = set()
        row_cnt = [0] * R
        col_cnt = [0] * C

        def try_add(cells, cap):
            nonlocal blocked
            if cells & blocked or len(blocked) + len(cells) > cap:
                return False
            if any(row_cnt[x] >= row_cap for x, _ in cells) or \
               any(col_cnt[y] >= col_cap for _, y in cells):
                return False
            trial = blocked | cells
            if not _short_ok(R, C, trial, min_run) or not _no_black_blobs(R, C, trial) \
               or not _connected(R, C, trial):
                return False
            blocked = trial
            for x, y in cells:
                row_cnt[x] += 1
                col_cnt[y] += 1
            return True

        # Fase A: copertura — spezza tutte le corse troppo lunghe.
        ok = True
        for _pass in range(80):
            longs = _long_runs(R, C, blocked, max_run)
            if not longs:
                break
            random.shuffle(longs)
            progressed = False
            for run in longs:
                L = len(run)
                positions = list(range(min_run, L - min_run + 1))
                random.shuffle(positions)
                for p in positions:
                    cell = run[p]
                    if try_add({cell, (R - 1 - cell[0], C - 1 - cell[1])}, hi):
                        progressed = True
                        break
                if progressed:
                    break
            if not progressed:
                ok = False
                break
        if not ok or _long_runs(R, C, blocked, max_run):
            continue
        # Fase B: densita' — aggiungi coppie finche' serve.
        target = random.randint(max(lo, len(blocked)), hi)
        order = all_pairs[:]
        random.shuffle(order)
        for cells in order:
            if len(blocked) >= target:
                break
            try_add(cells, target)
        if lo <= len(blocked) <= hi and \
           _runs_ok(R, C, blocked, min_run, max_run) and _connected(R, C, blocked):
            return blocked
    return None


# Template classici fissi ('#' = nera, '.' = bianca), simmetrici a 180 gradi,
# densita' 15-20%, scelti tra gli schemi generati per riempibilita' (ognuno
# si completa con il risolutore entro il budget per tentativo) e varieta'.
_CLASSIC_TEMPLATES = {
    12: [
        (
            "......##...#",
            "......#....#",
            "......#.....",
            "...#....#...",
            "#....#......",
            "###....#....",
            "....#....###",
            "......#....#",
            "...#....#...",
            ".....#......",
            "#....#......",
            "#...##......",
        ),
        (
            "....##......",
            "....#.......",
            "....#.......",
            "......##....",
            "......#....#",
            "...#.....###",
            "###.....#...",
            "#....#......",
            "....##......",
            ".......#....",
            ".......#....",
            "......##....",
        ),
        (
            "......##....",
            "......#.....",
            "......#.....",
            "....##......",
            "....#....###",
            "...#.......#",
            "#.......#...",
            "###....#....",
            "......##....",
            ".....#......",
            ".....#......",
            "....##......",
        ),
    ],
    13: [
        (
            "#......#.....",
            ".......#.....",
            ".......#.....",
            ".....##....##",
            "###.....#....",
            "...#....#....",
            "...#.....#...",
            "....#....#...",
            "....#.....###",
            "##....##.....",
            ".....#.......",
            ".....#.......",
            ".....#......#",
        ),
        (
            ".....##.....#",
            ".....#.......",
            ".....#.......",
            "....#...#....",
            "...#...##....",
            "...#......###",
            "#.....#.....#",
            "###......#...",
            "....##...#...",
            "....#...#....",
            ".......#.....",
            ".......#.....",
            "#.....##.....",
        ),
        (
            "#.....##.....",
            ".......#.....",
            ".......#.....",
            "...#.....#...",
            ".....##.....#",
            "....#.....###",
            "....#...#....",
            "###.....#....",
            "#.....##.....",
            "...#.....#...",
            ".....#.......",
            ".....#.......",
            ".....##.....#",
        ),
    ],
}


def _blocked_from_rows(rows) -> set:
    return {(r, c) for r, row in enumerate(rows) for c, ch in enumerate(row) if ch == "#"}


def _is_classic_pattern(R: int, C: int, blocked: set, min_run: int, max_run: int) -> bool:
    return (
        blocked is not None
        and all((R - 1 - r, C - 1 - c) in blocked for (r, c) in blocked)
        and _runs_ok(R, C, blocked, min_run=min_run, max_run=max_run)
        and _connected(R, C, blocked)
        and _no_black_blobs(R, C, blocked)
    )


def _classic_candidates(R: int, C: int, min_run: int, max_run: int):
    """Flusso infinito di mappe classiche per la griglia R x C: prima i
    template fissi (in ordine casuale, solo quelli validi per i parametri
    richiesti), poi pattern generati. Come rete di sicurezza, se la
    generazione classica fallisce ripetutamente si ripiega su gen_pattern:
    uno schema deve sempre poter uscire."""
    seen = set()

    def fresh(blocked):
        if blocked is None:
            return None
        key = frozenset(blocked)
        if key in seen:
            return None
        seen.add(key)
        return blocked

    templates = []
    if R == C:
        for rows in _CLASSIC_TEMPLATES.get(R, []):
            blocked = _blocked_from_rows(rows)
            if _is_classic_pattern(R, C, blocked, min_run, max_run):
                templates.append(blocked)
    random.shuffle(templates)
    for blocked in templates:
        yield fresh(blocked)

    failures = 0
    while True:
        blocked = gen_classic_pattern(R, C, min_run=min_run, max_run=max_run)
        blocked = fresh(blocked)
        if blocked is not None:
            failures = 0
            yield blocked
            continue
        failures += 1
        if failures >= 5:
            failures = 0
            fallback = gen_pattern(R, C, min_run=min_run, max_run=max_run, restarts=200)
            fallback = fresh(fallback)
            if fallback is not None:
                yield fallback


def get_slots(R: int, C: int, blocked: set) -> list:
    slots = []
    for r in range(R):
        c = 0
        while c < C:
            if (r, c) in blocked:
                c += 1
                continue
            start = c
            while c < C and (r, c) not in blocked:
                c += 1
            if c - start >= 2:
                slots.append({"cells": [(r, start + i) for i in range(c - start)], "dir": "across", "len": c - start})
    for c in range(C):
        r = 0
        while r < R:
            if (r, c) in blocked:
                r += 1
                continue
            start = r
            while r < R and (r, c) not in blocked:
                r += 1
            if r - start >= 2:
                slots.append({"cells": [(start + i, c) for i in range(r - start)], "dir": "down", "len": r - start})
    return slots


def _bits(x):
    while x:
        b = x & -x
        yield b.bit_length() - 1
        x ^= b


_ALPHA = [chr(c) for c in range(65, 91)]


def _attempt(slots, neighbors, lens, masks, node_limit, words_by_len=None, full_by_len=None, group_bounds=None):
    words_by_len = words_by_len if words_by_len is not None else _WORDS
    full_by_len = full_by_len if full_by_len is not None else _FULL
    n = len(slots)
    domains = [full_by_len[L] for L in lens]
    filled = {}
    used = set()
    nodes = [0]

    def bt():
        nodes[0] += 1
        if nodes[0] > node_limit:
            return "cap"
        best = -1
        bestn = None
        for i in range(n):
            if i in filled:
                continue
            d = domains[i]
            if d == 0:
                return False
            m = _popcount(d)
            if bestn is None or m < bestn:
                bestn = m
                best = i
                if m == 1:
                    break
        if best == -1:
            return True
        words = words_by_len[lens[best]]
        bounds = group_bounds[best] if group_bounds else []
        ids = list(_bits(domains[best]))
        # Prova prima le parole nei gruppi piu' "preferiti" (difficolta' giusta,
        # definizione vera): se lo schema si puo' completare comunque, il
        # cruciverba finale ne avra' molte di piu' di quel tipo.
        ordered_ids = []
        prev = 0
        for b in bounds:
            group = [i for i in ids if prev <= i < b]
            random.shuffle(group)
            ordered_ids.extend(group)
            prev = b
        rest = [i for i in ids if i >= prev]
        random.shuffle(rest)
        ordered_ids.extend(rest)
        # Definizioni duplicate: le parole la cui definizione e' gia' usata
        # da una parola piazzata finiscono in fondo, cosi' il primo tentativo
        # di solito basta e non serve rigenerare l'intero schema.
        used_texts = {_CLUE_TEXT.get(w) for w in filled.values()}
        if used_texts:
            ordered_ids.sort(key=lambda i: _CLUE_TEXT.get(words[i]) in used_texts)
        nb = neighbors[best]
        for cid in ordered_ids:
            w = words[cid]
            if w in used:
                continue
            trail = []
            ok = True
            for pos_i, j, pos_j in nb:
                if j in filled:
                    continue
                mask = masks[j].get((pos_j, w[pos_i]), 0)
                nd = domains[j] & mask
                trail.append((j, domains[j]))
                domains[j] = nd
                if nd == 0:
                    ok = False
                    break
            if ok:
                filled[best] = w
                used.add(w)
                r = bt()
                if r is True:
                    return True
                if r == "cap":
                    for j, old in trail:
                        domains[j] = old
                    return "cap"
                del filled[best]
                used.discard(w)
            for j, old in trail:
                domains[j] = old
        return False

    r = bt()
    return dict(filled) if r is True else None


def solve(slots: list, time_budget: float = 6.0, words_by_len=None, mask_by_len=None, full_by_len=None, group_bounds_by_len=None) -> dict | None:
    words_by_len = words_by_len if words_by_len is not None else _WORDS
    mask_by_len = mask_by_len if mask_by_len is not None else _MASK
    full_by_len = full_by_len if full_by_len is not None else _FULL
    if group_bounds_by_len is None:
        group_bounds_by_len = {L: [c] for L, c in (_DEFINED_COUNT or {}).items()}
    across_at, down_at = {}, {}
    for i, s in enumerate(slots):
        store = across_at if s["dir"] == "across" else down_at
        for pos, cell in enumerate(s["cells"]):
            store[cell] = (i, pos)
    neighbors = []
    for i, s in enumerate(slots):
        perp = down_at if s["dir"] == "across" else across_at
        neighbors.append([(pos_i, *perp[cell]) for pos_i, cell in enumerate(s["cells"]) if cell in perp])
    lens = [s["len"] for s in slots]
    masks = [mask_by_len[L] for L in lens]
    group_bounds = [group_bounds_by_len.get(L, []) for L in lens]

    deadline = time.time() + time_budget
    node_limit = 6000
    while time.time() < deadline:
        res = _attempt(slots, neighbors, lens, masks, node_limit, words_by_len, full_by_len, group_bounds)
        if res is not None:
            return res
    return None


def _assemble(R, C, blocked, slots, filled):
    number_at = {}
    num = 1
    for r in range(R):
        for c in range(C):
            if (r, c) in blocked:
                continue
            sa = (c == 0 or (r, c - 1) in blocked) and (c + 1 < C and (r, c + 1) not in blocked)
            sd = (r == 0 or (r - 1, c) in blocked) and (r + 1 < R and (r + 1, c) not in blocked)
            if sa or sd:
                number_at[(r, c)] = num
                num += 1

    grid = {}
    for i, word in filled.items():
        for (r, c), ch in zip(slots[i]["cells"], word):
            grid[(r, c)] = ch

    across, down = [], []
    for i, word in filled.items():
        s = slots[i]
        r, c = s["cells"][0]
        entry = {"num": number_at.get((r, c)), "answer": word, "row": r, "col": c,
                 "length": s["len"], "direction": s["dir"], "clue": ""}
        (across if s["dir"] == "across" else down).append(entry)
    across.sort(key=lambda x: x["num"])
    down.sort(key=lambda x: x["num"])

    cells = []
    solution = {}
    for (r, c), ch in sorted(grid.items()):
        cell = {"row": r, "col": c}
        if (r, c) in number_at:
            cell["number"] = number_at[(r, c)]
        cells.append(cell)
        solution[f"{r}-{c}"] = ch

    return {"rows": R, "cols": C, "cells": cells, "across": across, "down": down, "solution": solution}


_GRID_SIZE_BY_DIFFICULTY = {
    "facilissima": 9,
    "facile": 10,
    "media": 11,
    "alta": 12,
    "altissima": 13,
}


def build_italian_crossword(R: int = None, C: int = None, total_budget: float = 60.0, per_solve: float = 3.0, min_run: int = 3, max_run: int = 8, difficulty: str = "alta") -> dict | None:
    _load()
    size = _GRID_SIZE_BY_DIFFICULTY.get(difficulty, 13)
    R = R or size
    C = C or size
    if difficulty in ("facilissima", "facile"):
        # Schemi radi: meglio provare tanti pattern in fretta che insistere
        # su uno difficile col pool ristretto.
        per_solve = min(per_solve, 1.0)
    words_by_len, mask_by_len, full_by_len, group_bounds_by_len = _pool_for_difficulty(difficulty)
    start = time.time()
    deadline = start + total_budget
    dup_candidate = None
    # Per media/alta il riempitivo fuori lista e' inevitabile (vedi
    # _pool_for_difficulty), ma la sua quota varia molto da schema a schema:
    # entro una finestra breve si generano piu' candidati e si tiene il piu'
    # pulito, invece del primo che capita.
    quality_window = difficulty in ("media", "alta")
    soft_deadline = start + min(12.0, total_budget)
    widened = False
    best_candidate = None
    best_score = None
    # Alta e altissima usano gli schemi classici (template fissi + pattern
    # generati con simmetria e densita' controllata); le altre difficolta'
    # restano sul generatore storico.
    candidates = _classic_candidates(R, C, min_run, max_run) \
        if difficulty in ("alta", "altissima") else None
    while time.time() < deadline:
        if quality_window and best_candidate is not None and time.time() >= soft_deadline:
            break
        if (
            not quality_window
            and not widened
            and difficulty in ("facilissima", "facile")
            and time.time() - start > 15.0
        ):
            # Rete di sicurezza: col pool ristretto la generazione si e'
            # impuntata, si ammette il riempitivo fuori lista (definizioni
            # vere) pur di consegnare uno schema in tempi ragionevoli.
            logger.warning(
                "Widening word pool for %s after %.1fs without a puzzle",
                difficulty, time.time() - start,
            )
            words_by_len, mask_by_len, full_by_len, group_bounds_by_len = \
                _pool_for_difficulty(difficulty, widen=True)
            widened = True
        if candidates is not None:
            blocked = next(candidates)
        else:
            blocked = gen_pattern(R, C, min_run=min_run, max_run=max_run)
        if not blocked:
            continue
        slots = get_slots(R, C, blocked)
        if any(s["len"] not in words_by_len for s in slots):
            continue
        filled = solve(
            slots,
            time_budget=min(per_solve, deadline - time.time()),
            words_by_len=words_by_len,
            mask_by_len=mask_by_len,
            full_by_len=full_by_len,
            group_bounds_by_len=group_bounds_by_len,
        )
        if filled is not None:
            puzzle = _assemble(R, C, blocked, slots, filled)
            # Obiettivo: nessuna definizione duplicata nello stesso schema.
            # Se il primo schema trovato ne ha, lo teniamo da parte e
            # riproviamo finche' c'e' budget; alla peggio vale quello.
            entries = puzzle["across"] + puzzle["down"]
            texts = [_CLUE_TEXT.get(e["answer"], "") for e in entries]
            duplicates = len(texts) - len(set(texts))
            if quality_window:
                junk = sum(
                    1 for e in entries
                    if (_DIFFICULTY or {}).get(e["answer"], "altissima") == "altissima"
                    or e["answer"] in _GRAMMATICAL
                )
                score = junk + 1000 * duplicates
                if best_score is None or score < best_score:
                    best_candidate, best_score = puzzle, score
                if duplicates == 0 and junk <= 0.30 * len(entries):
                    break
                continue
            if duplicates == 0:
                logger.info(
                    "Built %sx%s difficulty=%s words=%s duplicates=0 in %.1fs",
                    R, C, difficulty, len(texts), time.time() - (deadline - total_budget),
                )
                return puzzle
            if dup_candidate is None:
                dup_candidate = puzzle
    if best_candidate is not None:
        logger.info(
            "Built %sx%s difficulty=%s words=%s junk_score=%s in %.1fs",
            R, C, difficulty, len(best_candidate["across"]) + len(best_candidate["down"]),
            best_score, time.time() - start,
        )
        return best_candidate
    if dup_candidate is not None:
        logger.warning("Returning puzzle with duplicated clue texts for %sx%s difficulty=%s", R, C, difficulty)
    return dup_candidate


if __name__ == "__main__":
    import sys
    R = int(sys.argv[1]) if len(sys.argv) > 1 else 13
    C = int(sys.argv[2]) if len(sys.argv) > 2 else 13
    _load()
    t = time.time()
    p = build_italian_crossword(R, C, total_budget=40)
    dt = time.time() - t
    if p:
        print(f"{R}x{C} OK in {dt:.2f}s words={len(p['across'])+len(p['down'])}")
    else:
        print(f"{R}x{C} FAILED in {dt:.2f}s")