"""Deterministic tool nodes backed by the Project Mercury API.

A tool node is an agent whose ``config`` holds ``{"tool": <name>, "params": {...}}``. The
executor runs it with :func:`run_tool` instead of calling an LLM. Each tool validates its
params with a Pydantic model so generated workflows can be checked before they run.
"""

import json
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.config import settings

SCRAPE_TIMEOUT_SECONDS = 300


class SourceParam(BaseModel):
    name: str = Field(min_length=1)
    url: str = Field(pattern=r"^https?://")


class ScrapeParams(BaseModel):
    sources: list[SourceParam] = Field(min_length=1, max_length=3)


class ImpactCardParams(BaseModel):
    coins: list[str] = []
    min_speculation_score: int = Field(default=0, ge=0, le=100)
    min_abs_change_percent: float = Field(default=0, ge=0)
    min_volume_change_percent: float | None = None
    limit: int = Field(default=20, ge=1, le=100)


class NotifyParams(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    min_speculation_score: int = Field(default=70, ge=0, le=100)
    min_price_change_percent: float = Field(default=5, ge=0, le=100)
    skip_if_no_cards: bool = True


class WarehouseSyncParams(BaseModel):
    pass


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    params_model: type[BaseModel]
    handler: Callable[[BaseModel, list[dict]], Awaitable[dict[str, Any]]]


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=settings.mercury_base_url.rstrip("/"), timeout=60)


async def _scrape(params: ScrapeParams, upstream: list[dict]) -> dict[str, Any]:
    async with _client() as client:
        existing = (await client.get("/api/news-sources")).raise_for_status().json()
        by_url = {source["url"].rstrip("/"): source for source in existing}
        jobs = []
        for source in params.sources:
            record = by_url.get(source.url.rstrip("/"))
            if record is None:
                record = (await client.post("/api/news-sources", json={
                    "name": source.name,
                    "source_type": "rss_or_website",
                    "url": source.url,
                    "crawl_frequency_minutes": 30,
                    "enabled": True,
                })).raise_for_status().json()
            job = (await client.post(
                f"/api/jobs/manual-scrape/{record['id']}",
                timeout=SCRAPE_TIMEOUT_SECONDS,
            )).raise_for_status().json()
            jobs.append({
                "source": record["name"],
                "status": job["status"],
                "articles_processed": job.get("articles_processed", 0),
                "message": job.get("message", ""),
            })
    failed = [job for job in jobs if job["status"] != "completed"]
    data = {"jobs": jobs, "articles_processed": sum(job["articles_processed"] for job in jobs)}
    if failed:
        data["error"] = "; ".join(f"{job['source']}: {job['message']}" for job in failed)
    return data


async def _impact_cards(params: ImpactCardParams, upstream: list[dict]) -> dict[str, Any]:
    async with _client() as client:
        dashboard = (await client.get("/api/analytics/dashboard")).raise_for_status().json()
    coins = {coin.upper() for coin in params.coins}
    cards = [
        card for card in dashboard.get("impact_cards", [])
        if (not coins or card["coin"] in coins)
        and card["speculation_score"] >= params.min_speculation_score
        and abs(card["change_percent_4h"]) >= params.min_abs_change_percent
        and (
            params.min_volume_change_percent is None
            or card["volume_change_24h"] >= params.min_volume_change_percent
        )
    ][:params.limit]
    keep = (
        "coin", "news_title", "news_url", "published_at", "event_type", "sentiment",
        "speculation_score", "confidence_score", "summary", "impact_reason",
        "price_before", "price_after_4h", "change_percent_4h", "volume_change_24h",
    )
    return {"cards": [{key: card.get(key) for key in keep} for card in cards], "count": len(cards)}


async def _notify(params: NotifyParams, upstream: list[dict]) -> dict[str, Any]:
    upstream_counts = [item["count"] for item in upstream if isinstance(item.get("count"), int)]
    if params.skip_if_no_cards and upstream_counts and sum(upstream_counts) == 0:
        return {"sent": False, "reason": "No impact cards matched upstream filters."}
    async with _client() as client:
        (await client.put("/api/notifications/preferences", json={
            "email": params.email,
            "newsletter_enabled": True,
            "alerts_enabled": True,
            "minimum_speculation_score": params.min_speculation_score,
            "minimum_price_change_percent": params.min_price_change_percent,
        })).raise_for_status()
        event = (await client.post("/api/notifications/newsletter/send")).raise_for_status().json()
    # Mercury's "log" email provider records the email as "logged" instead of sending it.
    return {"sent": event.get("status") in {"sent", "logged"}, "status": event.get("status"),
            "subject": event.get("subject"), "recipient": event.get("recipient_email")}


async def _warehouse_sync(params: WarehouseSyncParams, upstream: list[dict]) -> dict[str, Any]:
    async with _client() as client:
        return (await client.post("/api/warehouse/sync")).raise_for_status().json()


TOOLS: dict[str, ToolSpec] = {
    spec.name: spec for spec in (
        ToolSpec(
            "mercury.scrape",
            "Crawl 1-3 crypto news sites, analyze each article with Claude (coins, event "
            "type, sentiment, speculation score) and attach exchange price windows.",
            ScrapeParams, _scrape,
        ),
        ToolSpec(
            "mercury.impact_cards",
            "Read analyzed article/coin impact cards and filter them by coin, speculation "
            "score, absolute 4h price move, and volume change. Outputs cards and a count.",
            ImpactCardParams, _impact_cards,
        ),
        ToolSpec(
            "mercury.notify",
            "Email a newsletter of current impact cards to one address. Skips sending when "
            "upstream impact_cards found nothing (unless skip_if_no_cards is false).",
            NotifyParams, _notify,
        ),
        ToolSpec(
            "mercury.warehouse_sync",
            "Export article/coin impact facts to the Doris analytics warehouse.",
            WarehouseSyncParams, _warehouse_sync,
        ),
    )
}


def validate_tool_params(tool: str, params: dict[str, Any]) -> list[str]:
    """Return human-readable validation errors for a tool node's params."""
    spec = TOOLS.get(tool)
    if spec is None:
        return [f"unknown tool '{tool}'"]
    try:
        spec.params_model.model_validate(params)
    except ValidationError as exc:
        return [
            f"{'.'.join(str(part) for part in error['loc']) or 'params'}: {error['msg']}"
            for error in exc.errors()
        ]
    return []


async def run_tool(tool: str, params: dict[str, Any], upstream: list[dict]) -> dict[str, Any]:
    """Run a tool node and return a result shaped like an LLM gateway result."""
    t0 = time.monotonic()
    spec = TOOLS.get(tool)
    try:
        if spec is None:
            raise ValueError(f"Unknown tool '{tool}'.")
        data = await spec.handler(spec.params_model.model_validate(params), upstream)
        error = data.pop("error", None)
    except (httpx.HTTPError, ValidationError, ValueError, KeyError) as exc:
        data, error = {}, f"{type(exc).__name__}: {exc}"
    return {
        "content": json.dumps(data, ensure_ascii=False, default=str),
        "data": data,
        "error": error,
        "tokens": 0,
        "latency_ms": int((time.monotonic() - t0) * 1000),
    }


def tool_catalog_text() -> str:
    """Describe every tool and its params schema for the workflow generator prompt."""
    lines = []
    for spec in TOOLS.values():
        schema = json.dumps(spec.params_model.model_json_schema(), separators=(",", ":"))
        lines.append(f"- {spec.name}: {spec.description}\n  params JSON schema: {schema}")
    return "\n".join(lines)
