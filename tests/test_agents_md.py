"""AGENTS.md (entry point for Codex) must exist, point at the real rules, and
pass the same public-data guard as every other file in this public repo."""
import pathlib

from scripts.check_public import PERSONAL

TEXT = (pathlib.Path(__file__).resolve().parents[1] / "AGENTS.md").read_text(encoding="utf-8")


def test_points_to_rules_and_guard():
    for phrase in ("CLAUDE.md", "scripts/check_public.py", "不可以改它的允許清單"):
        assert phrase in TEXT


def test_contains_nothing_personal():
    assert PERSONAL.search(TEXT) is None
