"""Tests for the classic pattern generation used by 'alta' and 'altissima'.

A classic schema must have: 180-degree rotational symmetry, black density
in the 15-20% band, no white run shorter than 3 (every cell is crossed by
an across and a down word) or longer than 8, fully connected whites and
no black clumps.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import italian_crossword as ic


def _assert_classic(R, C, blocked):
    assert blocked is not None
    # 180-degree rotational symmetry
    assert all((R - 1 - r, C - 1 - c) in blocked for (r, c) in blocked), \
        "pattern is not 180-degree symmetric"
    # black density in the classic band
    density = len(blocked) / (R * C)
    assert 0.15 <= density <= 0.20, f"density {density:.3f} outside 0.15-0.20"
    # no white run < 3 or > 8, in rows or columns
    assert ic._runs_ok(R, C, blocked, min_run=3, max_run=8)
    # whites are a single connected region
    assert ic._connected(R, C, blocked)
    # no black clumps (2x2 blocks, long bars)
    assert ic._no_black_blobs(R, C, blocked)
    # every slot is at least 3 cells long
    slots = ic.get_slots(R, C, blocked)
    assert slots
    assert all(s["len"] >= 3 for s in slots)


def test_classic_templates_are_valid():
    assert set(ic._CLASSIC_TEMPLATES) == {12, 13}
    for size, templates in ic._CLASSIC_TEMPLATES.items():
        assert len(templates) >= 2
        for rows in templates:
            assert len(rows) == size
            assert all(len(row) == size for row in rows)
            _assert_classic(size, size, ic._blocked_from_rows(rows))


def test_gen_classic_pattern_12x12():
    for _ in range(2):
        _assert_classic(12, 12, ic.gen_classic_pattern(12, 12, min_run=3, max_run=8))


def test_gen_classic_pattern_13x13():
    for _ in range(2):
        _assert_classic(13, 13, ic.gen_classic_pattern(13, 13, min_run=3, max_run=8))


def test_classic_candidates_start_with_templates():
    # build_italian_crossword draws its alta/altissima patterns from this
    # stream: the first candidates must be classic patterns of the right size
    for size in (12, 13):
        stream = ic._classic_candidates(size, size, min_run=3, max_run=8)
        for _ in range(2):
            _assert_classic(size, size, next(stream))
