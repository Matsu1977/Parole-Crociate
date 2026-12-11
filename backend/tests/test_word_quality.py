"""Tests for word-pool quality: no proper names, entities or junk clues.

Regression guard for the 2026-12-11 feedback: grids were filled with
person names (ERIC), entities (ENPAPI), English clues (EFFE) and obscure
verb forms with grammatical descriptions (LARGII), because the solver
could fall back to the full 299k-word dictionary at every difficulty.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import italian_crossword as ic


def _all_pool_words(difficulty, widen=False):
    words_by_len, _, _, _ = ic._pool_for_difficulty(difficulty, widen=widen)
    return {w for ws in words_by_len.values() for w in ws}


def test_excluded_words_never_in_pool():
    ic._load()
    for difficulty in ic._TIER_ORDER:
        pool = _all_pool_words(difficulty, widen=True)
        for junk in ("ERIC", "ENPAPI", "ASE", "EFFE", "EMME", "ERRE"):
            assert junk not in pool, f"{junk} in {difficulty} pool"


def test_easy_pools_have_no_altissima_words():
    ic._load()
    for difficulty in ("facilissima", "facile"):
        pool = _all_pool_words(difficulty)
        offenders = [w for w in pool
                     if (ic._DIFFICULTY or {}).get(w, "altissima") == "altissima"]
        assert not offenders, f"{difficulty} pool has altissima words: {offenders[:5]}"


def test_media_alta_altissima_fillers_have_real_definitions():
    ic._load()
    for difficulty in ("media", "alta"):
        pool = _all_pool_words(difficulty)
        offenders = [
            w for w in pool
            if (ic._DIFFICULTY or {}).get(w, "altissima") == "altissima"
            and w in ic._GRAMMATICAL
        ]
        assert not offenders, \
            f"{difficulty} pool has grammatical altissima fillers: {offenders[:5]}"


def test_facilissima_grid_is_clean():
    puzzle = ic.build_italian_crossword(difficulty="facilissima", total_budget=30)
    assert puzzle is not None
    words = [e["answer"] for e in puzzle["across"] + puzzle["down"]]
    assert all((ic._DIFFICULTY or {}).get(w, "altissima") != "altissima"
               for w in words)
    assert all(not (ic._CLUE_TEXT.get(w) or "").startswith("Nome proprio")
               for w in words)


def test_alta_grid_has_no_proper_names():
    puzzle = ic.build_italian_crossword(difficulty="alta", total_budget=25)
    assert puzzle is not None
    words = [e["answer"] for e in puzzle["across"] + puzzle["down"]]
    assert all(not (ic._CLUE_TEXT.get(w) or "").startswith("Nome proprio")
               for w in words)
    junk = sum(
        1 for w in words
        if (ic._DIFFICULTY or {}).get(w, "altissima") == "altissima"
        or w in ic._GRAMMATICAL
    )
    # Before the fix this share was around 50% plus proper names.
    assert junk <= 0.55 * len(words), f"junk share too high: {junk}/{len(words)}"
