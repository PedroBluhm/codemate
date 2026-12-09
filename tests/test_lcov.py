from __future__ import annotations

from codemate.coverage.lcov import parse_lcov, uncovered_blocks, union

BS = chr(92)


def test_parse_lcov_normalizes_absolute_windows_paths(tmp_path):
    text = f"SF:{tmp_path}{BS}src{BS}a.ts\nDA:1,3\nDA:2,0\nend_of_record\n"
    assert parse_lcov(text, tmp_path, tmp_path) == {"src/a.ts": {1: 3, 2: 0}}


def test_parse_lcov_resolves_relative_paths_against_cwd(tmp_path):
    (tmp_path / "pkg").mkdir()
    text = "SF:src/a.ts\nDA:1,1\nend_of_record\n"
    assert parse_lcov(text, tmp_path, tmp_path / "pkg") == {"pkg/src/a.ts": {1: 1}}


def test_parse_lcov_drops_files_outside_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    text = f"SF:{tmp_path}{BS}other{BS}x.ts\nDA:1,1\nend_of_record\nSF:{repo}{BS}y.ts\nDA:2,0\nend_of_record\n"
    assert parse_lcov(text, repo, repo) == {"y.ts": {2: 0}}


def test_parse_lcov_is_case_insensitive_on_windows(tmp_path):
    import os

    if os.name != "nt":
        return
    text = f"SF:{str(tmp_path).swapcase()}{BS}a.ts\nDA:1,1\nend_of_record\n"
    assert parse_lcov(text, tmp_path, tmp_path) == {"a.ts": {1: 1}}


def test_parse_lcov_tolerates_checksum_crlf_blank_and_other_records(tmp_path):
    text = (
        "TN:\r\nSF:a.ts\r\nFN:1,foo\r\n\r\nDA:1,2,abcdef\r\nDA:2,0\r\nLF:2\r\nLH:1\r\nend_of_record\r\n"
    )
    assert parse_lcov(text, tmp_path, tmp_path) == {"a.ts": {1: 2, 2: 0}}


def test_parse_lcov_ignores_garbage_da(tmp_path):
    text = "SF:a.ts\nDA:x,1\nDA:3\nDA:4,1\nend_of_record\n"
    assert parse_lcov(text, tmp_path, tmp_path) == {"a.ts": {4: 1}}


def test_union_sums_hits():
    assert union([{"a": {1: 1}}, {"a": {1: 2, 2: 0}}]) == {"a": {1: 3, 2: 0}}


def test_union_keeps_files_from_each_map():
    assert union([{"a": {1: 1}}, {"b": {2: 0}}]) == {"a": {1: 1}, "b": {2: 0}}


def test_uncovered_blocks_bridge_uninstrumented_lines():
    hits = {10: 0, 11: 0, 13: 0, 14: 3}
    assert uncovered_blocks(hits, {10, 11, 12, 13, 14}) == [(10, 13)]


def test_uncovered_blocks_split_on_covered_line():
    hits = {1: 0, 2: 5, 3: 0}
    assert uncovered_blocks(hits, {1, 2, 3}) == [(1, 1), (3, 3)]


def test_uncovered_blocks_ignore_unchanged_and_uninstrumented_only():
    assert uncovered_blocks({1: 0, 5: 0}, {2, 3}) == []


def test_uncovered_blocks_split_on_covered_unchanged_lines_between_changes():
    hits = {10: 0, **{n: 1 for n in range(11, 40)}, 40: 0}
    assert uncovered_blocks(hits, {10, 40}) == [(10, 10), (40, 40)]


def test_uncovered_blocks_bridge_unchanged_lines_that_are_also_uncovered():
    hits = {10: 0, 11: 0, 12: 0}
    assert uncovered_blocks(hits, {10, 12}) == [(10, 12)]
