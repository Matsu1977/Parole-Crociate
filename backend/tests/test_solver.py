"""Unit tests for the crossword solver — no live server needed.

These cover italian_crossword.py and crossword.py directly, so a solver
regression is caught without spinning up the API.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import italian_crossword as ic
from crossword import build_from_fallback, normalize_word

DATA = os.path.join(os.path.dirname(__file__), "..", "data")


def _clues():
    with open(os.path.join(DATA, "clues_by_word.json"), encoding="utf-8") as f:
        return json.load(f)


# ---------- pattern generation ----------
def test_gen_pattern_is_valid_and_connected():
    # same parameters build_italian_crossword uses in production
    blocked = ic.gen_pattern(9, 9, min_run=3, max_run=8)
    assert blocked is not None
    assert ic._runs_ok(9, 9, blocked, min_run=3, max_run=8)
    assert ic._connected(9, 9, blocked)


def test_get_slots_have_min_length_and_cells_in_bounds():
    blocked = ic.gen_pattern(9, 9, min_run=3, max_run=8)
    assert blocked is not None
    slots = ic.get_slots(9, 9, blocked)
    assert slots, "expected at least one slot"
    for s in slots:
        assert s["len"] == len(s["cells"]) >= 2
        for r, c in s["cells"]:
            assert 0 <= r < 9 and 0 <= c < 9
            assert (r, c) not in blocked


# ---------- word normalization ----------
def test_normalize_word_strips_accents_and_symbols():
    assert normalize_word("  città ") == "CITTA"
    assert normalize_word("l'aquila") == "LAQUILA"
    assert normalize_word("") == ""


# ---------- full build: internal consistency ----------
def test_build_crossword_is_internally_consistent():
    puz = ic.build_italian_crossword(difficulty="facilissima", total_budget=45)
    assert puz is not None, "solver failed to build a facilissima crossword"
    clues = _clues()

    # letters from across and down entries must agree on shared cells
    letters = {}
    for e in puz["across"] + puz["down"]:
        assert clues.get(e["answer"]), f"answer without a definition: {e['answer']}"
        for i, ch in enumerate(e["answer"]):
            r = e["row"] + (i if e["direction"] == "down" else 0)
            c = e["col"] + (i if e["direction"] == "across" else 0)
            if (r, c) in letters:
                assert letters[(r, c)] == ch, f"conflicting letter at {(r, c)}"
            letters[(r, c)] = ch

    # solution map matches the entry letters, cells is a flat list of dicts
    assert puz["solution"] == {f"{r}-{c}": ch for (r, c), ch in letters.items()}
    assert isinstance(puz["cells"], list)
    assert {(c["row"], c["col"]) for c in puz["cells"]} == set(letters)


def test_fallback_puzzle_shape():
    puz = build_from_fallback()
    assert puz is not None
    assert isinstance(puz["cells"], list) and puz["cells"]
    assert all(isinstance(c, dict) and "row" in c and "col" in c for c in puz["cells"])
    assert puz["across"] and puz["down"]
    for e in puz["across"] + puz["down"]:
        assert e["clue"].strip()
        assert e["answer"]


# ---------- Fase 4: dimensioni monotone e definizioni ----------
def test_grid_sizes_are_monotonic():
    sizes = [ic._GRID_SIZE_BY_DIFFICULTY[d] for d in ic._TIER_ORDER]
    assert sizes == sorted(sizes), f"grid sizes not monotonic: {sizes}"
    assert sizes == [9, 10, 11, 12, 13]


def test_no_duplicate_clue_texts_in_puzzle():
    clues = _clues()
    puz = ic.build_italian_crossword(difficulty="facilissima", total_budget=45)
    assert puz is not None
    texts = [clues.get(e["answer"]) for e in puz["across"] + puz["down"]]
    assert len(texts) == len(set(texts)), "duplicated clue text in one puzzle"


def test_generic_clue_texts_detected():
    generic = ic.generic_clue_texts()
    assert "Nome proprio di persona femminile" in generic
    assert "Nome proprio di persona maschile" in generic
