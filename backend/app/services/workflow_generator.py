"""Prompt-to-workflow generation.

Claude drafts a :class:`WorkflowSpec` with structured outputs, the spec is validated against
the tool catalog and graph rules, and validation errors are sent back for repair. A valid
spec is then materialized into a workflow with agents and connections.
"""

import json
from collections import defaultdict, deque
from typing import Literal
from uuid import UUID

import anthropic
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.agent import Agent
from app.models.connection import Connection
from app.models.workflow import Workflow
from app.services.mercury_tools import TOOLS, tool_catalog_text, validate_tool_params

MAX_REPAIR_ROUNDS = 2
ClaudeModel = Literal["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
NodeKind = Literal[
    "mercury.scrape",
    "mercury.impact_cards",
    "mercury.notify",
    "mercury.warehouse_sync",
    "claude_agent",
]


class SpecNode(BaseModel):
    key: str
    kind: NodeKind
    name: str
    role: str
    system_prompt: str
    model: ClaudeModel
    params_json: str


class SpecEdge(BaseModel):
    from_key: str
    to_key: str


class WorkflowSpec(BaseModel):
    name: str
    description: str
    schedule: str
    assumptions: list[str]
    nodes: list[SpecNode]
    edges: list[SpecEdge]


class GenerationError(Exception):
    def __init__(self, message: str, errors: list[str] | None = None):
        super().__init__(message)
        self.errors = errors or []


GENERATOR_SYSTEM = f"""You are the workflow architect for Andromeda, a visual agent \
orchestration studio. Turn the user's description into a workflow graph.

Prefer deterministic tool nodes; add a claude_agent node only where judgment or writing is \
needed (for example summarizing or explaining filtered results). Keep graphs small and \
linear unless the user asks for branches.

Tool nodes:
{tool_catalog_text()}

Node rules:
- key: short unique snake_case id. Edges reference keys and must form a DAG.
- Tool nodes: params_json is a JSON object matching that tool's params schema. Set \
system_prompt to "" and model to "claude-haiku-5-5" (unused).
- claude_agent nodes: params_json is "{{}}". Write a focused system_prompt. Its input is \
the upstream nodes' outputs. Use claude-opus-5-5 unless the user asks for another model.
- schedule: a cron expression if the user asked for recurring runs, otherwise "".
- assumptions: anything you had to assume (sources, thresholds, email). If the user gave no \
email for notifications, use "you@example.com" and say so in assumptions.
- This is market research, not trading advice: never add nodes that place trades."""


def validate_spec(spec: WorkflowSpec) -> list[str]:
    """Check node params, references, and graph shape. Returns a list of errors."""
    errors: list[str] = []
    keys = [node.key for node in spec.nodes]
    if not spec.nodes:
        errors.append("workflow has no nodes")
    duplicates = {key for key in keys if keys.count(key) > 1}
    errors += [f"duplicate node key '{key}'" for key in sorted(duplicates)]

    for node in spec.nodes:
        try:
            params = json.loads(node.params_json or "{}")
        except json.JSONDecodeError as exc:
            errors.append(f"node '{node.key}': params_json is not valid JSON ({exc.msg})")
            continue
        if not isinstance(params, dict):
            errors.append(f"node '{node.key}': params_json must be a JSON object")
            continue
        if node.kind == "claude_agent":
            if not node.system_prompt.strip():
                errors.append(f"node '{node.key}': claude_agent needs a system_prompt")
        else:
            errors += [f"node '{node.key}' ({node.kind}): {error}"
                       for error in validate_tool_params(node.kind, params)]

    known = set(keys)
    for edge in spec.edges:
        for end in (edge.from_key, edge.to_key):
            if end not in known:
                errors.append(f"edge {edge.from_key}->{edge.to_key} references unknown node '{end}'")
        if edge.from_key == edge.to_key:
            errors.append(f"edge {edge.from_key}->{edge.to_key} is a self-loop")
    if not errors and len(_levels(spec)) < len(spec.nodes):
        errors.append("edges contain a cycle; the workflow must be a DAG")

    upstream = defaultdict(set)
    kinds = {node.key: node.kind for node in spec.nodes}
    for edge in spec.edges:
        upstream[edge.to_key].add(kinds.get(edge.from_key))
    for node in spec.nodes:
        if node.kind == "mercury.notify" and "mercury.impact_cards" not in upstream[node.key]:
            errors.append(f"node '{node.key}': mercury.notify must follow a mercury.impact_cards node")
    return errors


async def generate_spec(prompt: str, api_key: str = "") -> tuple[WorkflowSpec, int]:
    """Draft a spec with Claude and repair it until it validates. Returns (spec, attempts)."""
    client = anthropic.AsyncAnthropic(api_key=api_key or settings.anthropic_api_key or None)
    request = f"<workflow_request>{prompt}</workflow_request>"
    errors: list[str] = []
    async with client:
        for attempt in range(1, MAX_REPAIR_ROUNDS + 2):
            response = await client.beta.messages.parse(
                model=settings.generator_model,
                max_tokens=16000,
                system=GENERATOR_SYSTEM,
                messages=[{"role": "user", "content": request}],
                output_format=WorkflowSpec,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            if response.stop_reason == "refusal" or response.parsed_output is None:
                raise GenerationError(f"Claude did not return a workflow (stop: {response.stop_reason}).")
            spec = response.parsed_output
            errors = validate_spec(spec)
            if not errors:
                return spec, attempt
            request = (
                f"<workflow_request>{prompt}</workflow_request>\n"
                f"<draft_spec>{spec.model_dump_json()}</draft_spec>\n"
                "<validation_errors>\n" + "\n".join(f"- {error}" for error in errors) +
                "\n</validation_errors>\nReturn a corrected spec that fixes every error."
            )
    raise GenerationError("Generated workflow failed validation.", errors)


async def materialize_spec(db: AsyncSession, spec: WorkflowSpec) -> Workflow:
    """Create a workflow, its agents, and connections from a validated spec."""
    description = spec.description
    if spec.schedule:
        description += f"\nSchedule: {spec.schedule}"
    if spec.assumptions:
        description += "\nAssumptions: " + "; ".join(spec.assumptions)
    workflow = Workflow(name=spec.name[:255], description=description)
    db.add(workflow)
    await db.flush()

    positions = _layout(spec)
    agent_ids: dict[str, UUID] = {}
    for node in spec.nodes:
        params = json.loads(node.params_json or "{}")
        is_tool = node.kind in TOOLS
        x, y = positions[node.key]
        agent = Agent(
            workflow_id=workflow.id,
            template_id=f"generated:{node.kind}",
            name=node.name[:255],
            role=node.role[:255],
            model_provider="tool" if is_tool else "anthropic",
            model="none" if is_tool else node.model,
            system_prompt="" if is_tool else node.system_prompt,
            skills=[node.kind] if is_tool else [],
            config={"tool": node.kind, "params": params} if is_tool else {},
            position_x=x,
            position_y=y,
            avatar_seed=node.key,
        )
        db.add(agent)
        await db.flush()
        agent_ids[node.key] = agent.id

    for edge in spec.edges:
        db.add(Connection(
            workflow_id=workflow.id,
            from_agent_id=agent_ids[edge.from_key],
            to_agent_id=agent_ids[edge.to_key],
        ))
    await db.commit()
    await db.refresh(workflow)
    return workflow


def _levels(spec: WorkflowSpec) -> dict[str, int]:
    """Longest-path depth of each node (Kahn's algorithm); cyclic nodes are omitted."""
    incoming = {node.key: 0 for node in spec.nodes}
    children = defaultdict(list)
    for edge in spec.edges:
        if edge.from_key in incoming and edge.to_key in incoming:
            incoming[edge.to_key] += 1
            children[edge.from_key].append(edge.to_key)
    queue = deque(key for key, count in incoming.items() if count == 0)
    level = {key: 0 for key in queue}
    while queue:
        key = queue.popleft()
        for child in children[key]:
            level[child] = max(level.get(child, 0), level[key] + 1)
            incoming[child] -= 1
            if incoming[child] == 0:
                queue.append(child)
    return {key: depth for key, depth in level.items() if incoming[key] == 0}


def _layout(spec: WorkflowSpec) -> dict[str, tuple[float, float]]:
    """Place nodes left-to-right by depth, stacking siblings vertically."""
    levels = _levels(spec)
    rows: dict[int, int] = defaultdict(int)
    positions = {}
    for node in spec.nodes:
        depth = levels.get(node.key, 0)
        positions[node.key] = (120.0 + depth * 300.0, 120.0 + rows[depth] * 180.0)
        rows[depth] += 1
    return positions
