"""Pytest configuration for codemate's own tests."""

# The fixture projects hold their own tests (and deliberate lint errors); they only run inside
# a repository built by ``make_fixture_repo``, never as part of codemate's suite.
collect_ignore_glob = ["fixtures/*"]
