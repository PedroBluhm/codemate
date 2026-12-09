from __future__ import annotations

from codemate.scope.roots import find_roots, language_of
from tests.helpers import _apply as write


def _roots(r):
    return {(rf.root.path, rf.root.language, rf.root.test_runner) for rf in r.roots}


def test_monorepo_with_ts_and_python_roots(tmp_path):
    write(tmp_path, {"apps/api/package.json": '{"devDependencies": {"vitest": "^2"}}',
                     "services/py/pyproject.toml": "[project]\nname='p'\n"})
    r = find_roots(tmp_path, ["apps/api/src/a.ts", "services/py/pkg/m.py", "README.md"], [])
    assert _roots(r) == {
        ("apps/api", "typescript", "vitest"), ("services/py", "python", "pytest")}
    assert r.orphans == []


def test_runner_falls_back_jest_then_node(tmp_path):
    write(tmp_path, {
        "a/package.json": '{"dependencies": {"jest": "1"}}',
        "b/package.json": '{"name": "b"}',
        "c/package.json": "{not json",
        "d/package.json": '{"dependencies": {"jest": "1"}, "devDependencies": {"vitest": "2"}}',
    })
    r = find_roots(tmp_path, ["a/x.ts", "b/x.js", "c/x.ts", "d/x.ts"], [])
    assert _roots(r) == {("a", "typescript", "jest"), ("b", "typescript", "node"),
                         ("c", "typescript", "node"), ("d", "typescript", "vitest")}


def test_ignore_globs_and_build_dirs_are_dropped(tmp_path):
    write(tmp_path, {"package.json": "{}"})
    files = ["generated/x.ts", "src/generated/y.ts", "a.d.ts", "src/types/b.d.ts", "dist/x.js",
             "pkg/node_modules/m.js", ".venv/lib/z.py", ".codemate/r.py", "src/keep.ts"]
    r = find_roots(tmp_path, files, ["**/generated/**", "**/*.d.ts"])
    assert [f for rf in r.roots for f in rf.files] == ["src/keep.ts"]
    assert r.orphans == []


def test_star_does_not_cross_slash(tmp_path):
    write(tmp_path, {"package.json": "{}"})
    r = find_roots(tmp_path, ["a/b/c.ts", "c.ts"], ["*.ts"])
    assert [f for rf in r.roots for f in rf.files] == ["a/b/c.ts"]


def test_file_without_manifest_is_an_orphan(tmp_path):
    r = find_roots(tmp_path, ["src/a.ts", "m.py", "x.md"], [])
    assert r.roots == []
    assert sorted(r.orphans) == ["m.py", "src/a.ts"]


def test_nearest_manifest_wins_and_language_picks_manifest(tmp_path):
    write(tmp_path, {"package.json": '{"dependencies": {"jest": "1"}}',
                     "pyproject.toml": "",
                     "apps/api/package.json": "{}"})
    r = find_roots(tmp_path, ["apps/api/a.ts", "top.ts", "apps/api/m.py"], [])
    assert _roots(r) == {("apps/api", "typescript", "node"), ("", "typescript", "jest"),
                         ("", "python", "pytest")}


def test_language_of():
    assert language_of("a/b.tsx") == "typescript" and language_of("m.py") == "python" and language_of("x.md") is None
    assert all(language_of(f"f{e}") == "typescript" for e in (".ts", ".js", ".jsx", ".mjs", ".cjs"))
