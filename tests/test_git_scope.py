import subprocess

import pytest
from helpers import drop, edit, lines, make_repo

from codemate.model import Location, Scope
from codemate.scope.git import (
    ChangeSet,
    ScopeError,
    classify,
    collect_changes,
    repo_toplevel,
)


def test_committed_and_uncommitted_edits_are_both_changed(tmp_path):
    repo = make_repo(
        tmp_path,
        base={"a.py": lines(10)},
        head={"a.py": edit(lines(10), 3)},
        dirty={"a.py": edit(edit(lines(10), 3), 7)},
    )
    cs = collect_changes(repo, "main", all_files=False)
    assert cs.changed_lines["a.py"] == {3, 7} and cs.dirty is True


def test_untracked_file_counts_every_line(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": "x\n"}, untracked={"new.py": "1\n2\n3\n"})
    cs = collect_changes(repo, "main", False)
    assert cs.changed_lines["new.py"] == {1, 2, 3}
    assert "new.py" in cs.files


def test_deleted_file_is_not_analyzed(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": "x\n", "b.py": "y\n"}, head={"b.py": None})
    cs = collect_changes(repo, "main", False)
    assert "b.py" not in cs.files and "b.py" not in cs.changed_lines


def test_pure_deletion_marks_surrounding_lines(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": lines(10)}, head={"a.py": drop(lines(10), 5, 6)})
    assert collect_changes(repo, "main", False).changed_lines["a.py"] == {4, 5}


def test_all_mode_lists_every_file_and_keeps_changed_lines(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": lines(3), "b.py": lines(3)}, head={"a.py": edit(lines(3), 2)})
    cs = collect_changes(repo, "main", all_files=True)
    assert set(cs.files) == {"a.py", "b.py"} and cs.changed_lines == {"a.py": {2}}


def test_missing_base_ref_raises_scope_error(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": "x\n"}, branch="master")
    with pytest.raises(ScopeError, match="base ref 'main' not found; pass --base"):
        collect_changes(repo, "main", False)


def test_not_a_repo_raises_scope_error(tmp_path):
    with pytest.raises(ScopeError, match="not a git repository"):
        collect_changes(tmp_path, "main", False)


def test_rename_uses_new_path_and_non_ascii_paths_are_unquoted(tmp_path):
    body = lines(20)
    repo = make_repo(
        tmp_path,
        base={"old.py": body},
        head={"old.py": None, "módulo.py": edit(body, 2)},
    )
    cs = collect_changes(repo, "main", False)
    assert "módulo.py" in cs.files and "old.py" not in cs.files
    assert cs.changed_lines["módulo.py"] == {2}


def test_changeset_round_trips_through_dict():
    cs = ChangeSet("changed", "main", "b", "h", True, ["a.py"], {"a.py": {5, 1}})
    d = cs.to_dict()
    assert d["changed_lines"] == {"a.py": [1, 5]}
    assert ChangeSet.from_dict(d) == cs


def test_classify_scope():
    cs = ChangeSet("changed", "main", "b", "h", False, ["a.py"], {"a.py": {5}})
    assert classify(Location("a.py", 4, 6), cs) is Scope.CHANGED_LINES
    assert classify(Location("a.py", 7, 9), cs) is Scope.CHANGED_FILE
    assert classify(Location("z.py", 1, 1), cs) is Scope.UNCHANGED


def test_added_line_that_looks_like_a_diff_header_is_not_misparsed(tmp_path):
    base = lines(5)
    head = base.replace("line2\n", "++ not a header\nrename to evil.py\n")
    repo = make_repo(tmp_path, base={"a.py": base}, head={"a.py": head})
    cs = collect_changes(repo, "main", False)
    assert cs.files == ["a.py"] and cs.changed_lines == {"a.py": {2, 3}}


def test_non_utf8_changed_file_does_not_crash(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": lines(5)})
    (repo / "a.py").write_bytes(b"line1\ncaf\xe9\nline3\nline4\nline5\n")
    cs = collect_changes(repo, "main", False)
    assert cs.changed_lines["a.py"] == {2}


def test_mnemonic_prefix_config_does_not_break_paths(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": lines(5)})
    subprocess.run(["git", "config", "diff.mnemonicPrefix", "true"], cwd=repo, check=True)
    (repo / "a.py").write_text(edit(lines(5), 2), encoding="utf-8", newline="")
    cs = collect_changes(repo, "main", False)
    assert cs.changed_lines == {"a.py": {2}}


def test_noprefix_config_keeps_real_b_directory(tmp_path):
    repo = make_repo(tmp_path, base={"b/x.py": lines(5)})
    subprocess.run(["git", "config", "diff.noprefix", "true"], cwd=repo, check=True)
    (repo / "b" / "x.py").write_text(edit(lines(5), 2), encoding="utf-8", newline="")
    assert collect_changes(repo, "main", False).changed_lines == {"b/x.py": {2}}


def test_pure_rename_is_a_changed_file(tmp_path):
    repo = make_repo(
        tmp_path, base={"old.py": lines(20)}, head={"old.py": None, "new.py": lines(20)}
    )
    cs = collect_changes(repo, "main", False)
    assert cs.files == ["new.py"] and cs.changed_lines == {"new.py": set()}
    assert classify(Location("new.py", 3, 4), cs) is Scope.CHANGED_FILE


def test_empty_untracked_file_is_a_changed_file(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": "x\n"}, untracked={"empty.py": ""})
    cs = collect_changes(repo, "main", False)
    assert cs.changed_lines["empty.py"] == set() and "empty.py" in cs.files
    assert classify(Location("empty.py", 1, 1), cs) is Scope.CHANGED_FILE


def test_codemate_dir_is_never_part_of_the_change_scope(tmp_path):
    # A .codemate/ left by an older run, without its own ignore file.
    repo = make_repo(tmp_path, base={"a.py": lines(3)}, untracked={".codemate/runs/r1/run.json": "{}\n"})
    for all_files in (False, True):
        cs = collect_changes(repo, "main", all_files)
        assert cs.dirty is False
        assert not any(f.startswith(".codemate/") for f in [*cs.files, *cs.changed_lines])


def test_untracked_nested_repo_is_skipped_not_a_crash(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": "x\n"}, untracked={"new.py": "1\n"})
    nested = repo / "nested"
    nested.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=nested, check=True)
    (nested / "z.py").write_text("z\n", encoding="utf-8")
    for all_files in (False, True):
        cs = collect_changes(repo, "main", all_files)
        assert "new.py" in cs.files
        assert not any(f.startswith("nested") for f in [*cs.files, *cs.changed_lines])


def test_all_mode_leaves_out_tracked_files_deleted_from_the_working_tree(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": lines(3), "b.py": lines(3)})
    (repo / "b.py").unlink()
    cs = collect_changes(repo, "main", all_files=True)
    assert cs.files == ["a.py"]


def test_repo_toplevel_resolves_a_subdirectory(tmp_path):
    repo = make_repo(tmp_path, base={"pkg/a.py": "x\n"})
    assert repo_toplevel(repo / "pkg") == repo.resolve()
    assert repo_toplevel(repo) == repo.resolve()


def test_repo_toplevel_rejects_non_repos_and_missing_paths(tmp_path):
    with pytest.raises(ScopeError, match="not a git repository"):
        repo_toplevel(tmp_path)
    with pytest.raises(ScopeError, match="does not exist"):
        repo_toplevel(tmp_path / "nope")


def test_missing_git_is_a_scope_error(tmp_path, monkeypatch):
    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr("codemate.scope.git.subprocess.run", no_git)
    with pytest.raises(ScopeError, match="git"):
        repo_toplevel(tmp_path)
    with pytest.raises(ScopeError, match="git"):
        collect_changes(tmp_path, "main", False)
