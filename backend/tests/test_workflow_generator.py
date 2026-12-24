"""Tests for prompt-to-workflow spec validation and the repair loop."""

import json

import pytest

from app.services import workflow_generator
from app.services.workflow_generator import (
    GenerationError,
    SpecEdge,
    SpecNode,
    WorkflowSpec,
    _layout,
    generate_spec,
    validate_spec,
)


def node(key, kind, params=None, system_prompt=""):
    return SpecNode(
        key=key,
        kind=kind,
        name=key.replace("_", " ").title(),
        role="",
        system_prompt=system_prompt,
        model="claude-opus-5-5",
        params_json=json.dumps(params or {}),
    )


def mercury_spec(**overrides):
    nodes = overrides.pop("nodes", [
        node("scrape", "mercury.scrape",
             {"sources": [{"name": "CoinDesk", "url": "https://www.coindesk.com"}]}),
        node("cards", "mercury.impact_cards", {"coins": ["BTC"], "min_speculation_score": 70}),
        node("brief", "claude_agent", system_prompt="Write a cautious brief."),
        node("notify", "mercury.notify", {"email": "you@example.com"}),
    ])
    edges = overrides.pop("edges", [
        SpecEdge(from_key="scrape", to_key="cards"),
        SpecEdge(from_key="cards", to_key="brief"),
        SpecEdge(from_key="cards", to_key="notify"),
    ])
    return WorkflowSpec(name="BTC speculation watch", description="", schedule="*/15 * * * *",
                        assumptions=[], nodes=nodes, edges=edges, **overrides)


def test_valid_mercury_spec_passes():
    assert validate_spec(mercury_spec()) == []


def test_validation_reports_bad_params_unknown_edges_and_cycles():
    spec = mercury_spec(
        nodes=[
            node("scrape", "mercury.scrape", {"sources": [{"name": "X", "url": "coindesk"}]}),
            node("notify", "mercury.notify", {"email": "not-an-email"}),
            node("brief", "claude_agent"),
        ],
        edges=[SpecEdge(from_key="scrape", to_key="ghost")],
    )

    errors = validate_spec(spec)

    assert any("scrape" in e and "url" in e for e in errors)
    assert any("notify" in e and "email" in e for e in errors)
    assert any("brief" in e and "system_prompt" in e for e in errors)
    assert any("unknown node 'ghost'" in e for e in errors)
    assert any("must follow a mercury.impact_cards" in e for e in errors)


def test_cycle_is_rejected():
    spec = mercury_spec(edges=[
        SpecEdge(from_key="scrape", to_key="cards"),
        SpecEdge(from_key="cards", to_key="scrape"),
        SpecEdge(from_key="cards", to_key="notify"),
    ])

    assert any("cycle" in e for e in validate_spec(spec))


def test_layout_places_nodes_by_depth():
    positions = _layout(mercury_spec())

    assert positions["scrape"][0] < positions["cards"][0] < positions["brief"][0]
    assert positions["brief"][0] == positions["notify"][0]
    assert positions["brief"][1] != positions["notify"][1]


class FakeResponse:
    def __init__(self, spec):
        self.parsed_output = spec
        self.stop_reason = "end_turn"


class FakeAsyncClient:
    """Stands in for anthropic.AsyncAnthropic; returns queued specs in order."""

    queued: list = []
    requests: list = []

    def __init__(self, **kwargs):
        self.beta = self
        self.messages = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def parse(self, **kwargs):
        FakeAsyncClient.requests.append(kwargs)
        return FakeResponse(FakeAsyncClient.queued.pop(0))


@pytest.fixture
def fake_claude(monkeypatch):
    FakeAsyncClient.queued, FakeAsyncClient.requests = [], []
    monkeypatch.setattr(workflow_generator.anthropic, "AsyncAnthropic", FakeAsyncClient)
    return FakeAsyncClient


async def test_generator_repairs_invalid_draft(fake_claude):
    broken = mercury_spec(edges=[SpecEdge(from_key="scrape", to_key="notify")])
    fake_claude.queued = [broken, mercury_spec()]

    spec, attempts = await generate_spec("watch BTC speculation", api_key="test")

    assert attempts == 2
    assert validate_spec(spec) == []
    repair_prompt = fake_claude.requests[1]["messages"][0]["content"]
    assert "<validation_errors>" in repair_prompt
    assert "must follow a mercury.impact_cards" in repair_prompt
    assert fake_claude.requests[0]["output_format"] is WorkflowSpec


async def test_generator_gives_up_after_repair_rounds(fake_claude):
    broken = mercury_spec(edges=[SpecEdge(from_key="scrape", to_key="notify")])
    fake_claude.queued = [broken, broken, broken]

    with pytest.raises(GenerationError) as exc:
        await generate_spec("watch BTC speculation", api_key="test")

    assert exc.value.errors
    assert len(fake_claude.requests) == 3
