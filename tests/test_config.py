import re

import pytest

from codemate.config import Config, ConfigError, load_config


def test_defaults_match_spec(tmp_path):
    c = load_config(tmp_path, {}, {})
    assert c.base == "main" and c.max_annotations == 150
    assert (c.thresholds.ccn_medium, c.thresholds.ccn_high, c.thresholds.nloc, c.thresholds.params,
            c.thresholds.duplication_min_tokens, c.thresholds.function_coverage) == (10, 20, 50, 5, 50, 80)
    assert c.conventions_paths == ["CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md", "docs/conventions/**"]
    assert c.mutation.parallel is True
    assert c.mutation.browser is False
    assert c.phases_enabled == {0, 1, 2, 3, 4, 5}
    assert c.jobs is None and c.ignore == [] and c.tests == {}
    assert c.nplusone.command is None and c.nplusone.report is None


def test_defaults_are_not_shared_between_loads(tmp_path):
    a = load_config(tmp_path, {}, {})
    a.ignore.append("x")
    a.phases_enabled.add(9)
    a.conventions_paths.append("y")
    b = load_config(tmp_path, {}, {})
    assert b.ignore == [] and b.phases_enabled == {0, 1, 2, 3, 4, 5}
    assert len(b.conventions_paths) == 4


def test_file_then_env_then_cli_precedence(tmp_path):
    (tmp_path / "codemate.toml").write_text('base = "develop"\n[thresholds]\nccn_medium = 12\n')
    assert load_config(tmp_path, {}, {}).thresholds.ccn_medium == 12
    assert load_config(tmp_path, {}, {}).base == "develop"
    c = load_config(tmp_path, {"base": "trunk"}, {"CODEMATE_THRESHOLDS_CCN_MEDIUM": "14", "CODEMATE_BASE": "env"})
    assert c.thresholds.ccn_medium == 14 and c.base == "trunk"
    assert load_config(tmp_path, {}, {"CODEMATE_BASE": "env"}).base == "env"


def test_tests_overrides_by_root(tmp_path):
    (tmp_path / "codemate.toml").write_text('[tests]\n"apps/api" = { command = "pnpm vitest run", build = "pnpm build" }\n')
    assert load_config(tmp_path, {}, {}).tests["apps/api"].build == "pnpm build"


def test_tests_override_files_python_and_root_key(tmp_path):
    (tmp_path / "codemate.toml").write_text(
        '[tests]\n"." = { files = ["tests/**/*.py"], python = ".venv/bin/python" }\n'
    )
    o = load_config(tmp_path, {}, {}).tests[""]
    assert "." not in load_config(tmp_path, {}, {}).tests
    assert o.files == ["tests/**/*.py"] and o.python == ".venv/bin/python"
    assert o.command is None and o.build is None


def test_unknown_test_override_key_raises(tmp_path):
    (tmp_path / "codemate.toml").write_text('[tests]\n"apps/api" = { cmd = "x" }\n')
    with pytest.raises(ConfigError, match="tests.apps/api.cmd"):
        load_config(tmp_path, {}, {})


def test_invalid_toml_raises_config_error(tmp_path):
    (tmp_path / "codemate.toml").write_text("base = = nope\n")
    with pytest.raises(ConfigError, match="codemate.toml"):
        load_config(tmp_path, {}, {})


def test_unknown_key_raises_config_error_naming_it(tmp_path):
    (tmp_path / "codemate.toml").write_text("[thresholds]\nccn = 3\n")
    with pytest.raises(ConfigError, match="thresholds.ccn"):
        load_config(tmp_path, {}, {})


def test_unknown_section_and_top_level_key_raise(tmp_path):
    (tmp_path / "codemate.toml").write_text("[bogus]\na = 1\n")
    with pytest.raises(ConfigError, match="bogus"):
        load_config(tmp_path, {}, {})
    (tmp_path / "codemate.toml").write_text("nope = 1\n")
    with pytest.raises(ConfigError, match="nope"):
        load_config(tmp_path, {}, {})


def test_wrong_type_in_file_raises(tmp_path):
    (tmp_path / "codemate.toml").write_text('[thresholds]\nnloc = "many"\n')
    with pytest.raises(ConfigError, match="thresholds.nloc"):
        load_config(tmp_path, {}, {})


def test_full_file_maps_every_section(tmp_path):
    (tmp_path / "codemate.toml").write_text(
        'base = "dev"\nignore = ["vendor/**"]\njobs = 3\n'
        "[phases]\nenabled = [0, 2]\n"
        "[conventions]\npaths = [\"RULES.md\"]\n"
        "[agent]\nmax_annotations = 20\n"
        "[mutation]\nparallel = false\nbrowser = true\n"
        '[nplusone]\ncommand = "run"\nreport = "out.json"\n'
    )
    c = load_config(tmp_path, {}, {})
    assert (c.base, c.ignore, c.jobs) == ("dev", ["vendor/**"], 3)
    assert c.phases_enabled == {0, 2}
    assert c.conventions_paths == ["RULES.md"]
    assert c.max_annotations == 20
    assert c.mutation.parallel is False and c.mutation.browser is True
    assert (c.nplusone.command, c.nplusone.report) == ("run", "out.json")


def test_env_parsing_int_bool_string(tmp_path):
    c = load_config(tmp_path, {}, {
        "CODEMATE_JOBS": "4",
        "CODEMATE_AGENT_MAX_ANNOTATIONS": "7",
        "CODEMATE_MUTATION_PARALLEL": "FALSE",
        "CODEMATE_MUTATION_BROWSER": "True",
        "CODEMATE_NPLUSONE_COMMAND": "run it",
    })
    assert c.jobs == 4 and c.max_annotations == 7
    assert c.mutation.parallel is False and c.mutation.browser is True
    assert c.nplusone.command == "run it"


@pytest.mark.parametrize("var,val", [
    ("CODEMATE_JOBS", "four"),
    ("CODEMATE_THRESHOLDS_NLOC", "1.5"),
    ("CODEMATE_MUTATION_PARALLEL", "yes"),
])
def test_env_unparseable_value_names_variable(tmp_path, var, val):
    with pytest.raises(ConfigError, match=var):
        load_config(tmp_path, {}, {var: val})


def test_cli_overrides_and_none_means_not_given(tmp_path):
    (tmp_path / "codemate.toml").write_text('base = "dev"\njobs = 2\n[phases]\nenabled = [1]\n')
    c = load_config(tmp_path, {"base": None, "jobs": None, "phases": None}, {})
    assert (c.base, c.jobs, c.phases_enabled) == ("dev", 2, {1})
    c = load_config(tmp_path, {"base": "x", "jobs": 8, "phases": {0, 3}}, {"CODEMATE_JOBS": "5"})
    assert (c.base, c.jobs, c.phases_enabled) == ("x", 8, {0, 3})


def test_returns_config(tmp_path):
    assert isinstance(load_config(tmp_path, {}, {}), Config)


def test_tests_root_keys_are_normalized(tmp_path):
    (tmp_path / "codemate.toml").write_text(
        "[tests]\n"
        r"'apps\api' = { command = " + '"a" }\n'
        '"./web/" = { command = "w" }\n'
        '"./" = { command = "r" }\n'
    )
    t = load_config(tmp_path, {}, {}).tests
    assert set(t) == {"apps/api", "web", ""}


def test_tests_root_keys_colliding_raise(tmp_path):
    (tmp_path / "codemate.toml").write_text('[tests]\n"" = { command = "a" }\n"." = { command = "b" }\n')
    with pytest.raises(ConfigError, match="duplicate root"):
        load_config(tmp_path, {}, {})


@pytest.mark.parametrize(
    ("toml", "env", "cli"),
    [("jobs = 0\n", {}, {}), ("", {"CODEMATE_JOBS": "-2"}, {}), ("", {}, {"jobs": 0})],
)
def test_jobs_below_one_is_a_config_error(tmp_path, toml, env, cli):
    (tmp_path / "codemate.toml").write_text(toml, encoding="utf-8")
    with pytest.raises(ConfigError, match="jobs"):
        load_config(tmp_path, cli, env)


def test_class_string_pattern_default_matches_tailwind_literal(tmp_path):
    pattern = load_config(tmp_path, {}, {}).mutation.class_string_pattern
    assert re.match(pattern, '"h-4 w-4 rounded"')
    assert not re.match(pattern, '"percent must be between 0 and 100"')


def test_class_string_pattern_rejects_invalid_regex(tmp_path):
    (tmp_path / "codemate.toml").write_text('[mutation]\nclass_string_pattern = "(["\n')
    with pytest.raises(ConfigError, match="mutation.class_string_pattern: invalid regular expression"):
        load_config(tmp_path, {}, {})


def test_test_override_prefers_the_language_key(tmp_path):
    (tmp_path / "codemate.toml").write_text(
        '[tests]\n"apps/api" = { command = "a" }\n"apps/api:python" = { command = "b" }\n'
    )
    cfg = load_config(tmp_path, {}, {})
    assert cfg.test_override("apps/api", "python").command == "b"
    assert cfg.test_override("apps/api", "typescript").command == "a"
    assert cfg.test_override("apps/web", "typescript") is None


def test_test_override_language_key_normalizes_the_path(tmp_path):
    (tmp_path / "codemate.toml").write_text('[tests]\n"./apps/api/:python" = { command = "b" }\n".:typescript" = { command = "c" }\n')
    cfg = load_config(tmp_path, {}, {})
    assert cfg.test_override("apps/api", "python").command == "b"
    assert cfg.test_override("", "typescript").command == "c"


def test_test_override_rejects_an_unknown_language(tmp_path):
    (tmp_path / "codemate.toml").write_text('[tests]\n"apps/api:ruby" = { command = "x" }\n')
    with pytest.raises(ConfigError, match="unknown language 'ruby' in 'apps/api:ruby'"):
        load_config(tmp_path, {}, {})
