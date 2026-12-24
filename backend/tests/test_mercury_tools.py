"""Tests for Mercury tool nodes against a mocked Mercury API."""

import httpx
import pytest

from app.services import mercury_tools
from app.services.mercury_tools import run_tool

CARDS = [
    {"coin": "BTC", "speculation_score": 80, "change_percent_4h": -2.5, "volume_change_24h": 120,
     "news_title": "ETF rumor", "news_url": "u1"},
    {"coin": "BTC", "speculation_score": 40, "change_percent_4h": 6.0, "volume_change_24h": 10,
     "news_title": "Calm", "news_url": "u2"},
    {"coin": "ETH", "speculation_score": 90, "change_percent_4h": 3.0, "volume_change_24h": 50,
     "news_title": "Upgrade", "news_url": "u3"},
]


@pytest.fixture
def mercury(monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/analytics/dashboard":
            return httpx.Response(200, json={"impact_cards": CARDS})
        if request.url.path == "/api/notifications/preferences":
            return httpx.Response(200, json={})
        if request.url.path == "/api/notifications/newsletter/send":
            return httpx.Response(201, json={"status": "sent", "subject": "Brief",
                                             "recipient_email": "you@example.com"})
        return httpx.Response(404)

    def client():
        return httpx.AsyncClient(base_url="http://mercury", transport=httpx.MockTransport(handler))

    monkeypatch.setattr(mercury_tools, "_client", client)
    return calls


async def test_impact_cards_filters_by_coin_speculation_and_move(mercury):
    result = await run_tool("mercury.impact_cards",
                            {"coins": ["btc"], "min_speculation_score": 70,
                             "min_abs_change_percent": 2}, [])

    assert result["error"] is None
    assert result["data"]["count"] == 1
    assert result["data"]["cards"][0]["news_title"] == "ETF rumor"


async def test_notify_skips_when_upstream_found_nothing(mercury):
    result = await run_tool("mercury.notify", {"email": "you@example.com"}, [{"count": 0}])

    assert result["data"] == {"sent": False, "reason": "No impact cards matched upstream filters."}
    assert mercury == []


async def test_notify_sends_when_cards_matched(mercury):
    result = await run_tool("mercury.notify", {"email": "you@example.com"}, [{"count": 2}])

    assert result["data"]["sent"] is True
    assert ("PUT", "/api/notifications/preferences") in mercury


async def test_unknown_tool_and_bad_params_return_errors():
    assert "Unknown tool" in (await run_tool("mercury.nope", {}, []))["error"]
    assert "ValidationError" in (await run_tool("mercury.scrape", {"sources": []}, []))["error"]
