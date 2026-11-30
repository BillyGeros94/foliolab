"""Greek stays tested while it is switched off for the release (agent.agent.GREEK, owner 2026-11-30): every test runs
with Greek on, except those that set it off themselves."""
import pytest


@pytest.fixture(autouse=True)
def greek_on(monkeypatch):
    from agent import agent
    monkeypatch.setattr(agent, "GREEK", True)
