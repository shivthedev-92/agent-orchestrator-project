from uuid import UUID

import anthropic

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models.workflow import Workflow
from app.schemas.workflow import (
    WorkflowCreate,
    WorkflowDetail,
    WorkflowGenerateRequest,
    WorkflowGenerateResponse,
    WorkflowResponse,
    WorkflowUpdate,
)
from app.services.workflow_generator import (
    GenerationError,
    WorkflowSpec,
    generate_spec,
    materialize_spec,
    validate_spec,
)

router = APIRouter(prefix="/api/workflows", tags=["workflows"])


@router.get("", response_model=list[WorkflowResponse])
async def list_workflows(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Workflow).order_by(Workflow.updated_at.desc()))
    return result.scalars().all()


@router.post("", response_model=WorkflowResponse, status_code=201)
async def create_workflow(data: WorkflowCreate, db: AsyncSession = Depends(get_db)):
    wf = Workflow(name=data.name, description=data.description)
    db.add(wf)
    await db.commit()
    await db.refresh(wf)
    return wf


async def _load_detail(db: AsyncSession, workflow_id: UUID) -> Workflow:
    result = await db.execute(
        select(Workflow)
        .options(selectinload(Workflow.agents), selectinload(Workflow.connections))
        .where(Workflow.id == workflow_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one()


@router.post("/generate", response_model=WorkflowGenerateResponse, status_code=201)
async def generate_workflow(body: WorkflowGenerateRequest, db: AsyncSession = Depends(get_db)):
    """Generate a workflow from a natural-language prompt with Claude."""
    if not body.prompt.strip():
        raise HTTPException(422, "Prompt is required")
    try:
        spec, attempts = await generate_spec(body.prompt, body.api_keys.get("anthropic", ""))
    except GenerationError as exc:
        raise HTTPException(422, {"message": str(exc), "errors": exc.errors})
    except anthropic.AuthenticationError:
        raise HTTPException(401, "Add a valid Anthropic API key to generate workflows.")
    except anthropic.AnthropicError as exc:
        raise HTTPException(502, f"Claude request failed: {exc}")
    workflow = await materialize_spec(db, spec)
    return {
        "workflow": await _load_detail(db, workflow.id),
        "attempts": attempts,
        "schedule": spec.schedule,
        "assumptions": spec.assumptions,
    }


@router.post("/from-spec", response_model=WorkflowDetail, status_code=201)
async def create_workflow_from_spec(spec: WorkflowSpec, db: AsyncSession = Depends(get_db)):
    """Create a workflow from an explicit spec (import, tests, or reviewed generations)."""
    errors = validate_spec(spec)
    if errors:
        raise HTTPException(422, {"message": "Spec failed validation.", "errors": errors})
    workflow = await materialize_spec(db, spec)
    return await _load_detail(db, workflow.id)


@router.get("/{workflow_id}", response_model=WorkflowDetail)
async def get_workflow(workflow_id: UUID, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Workflow)
        .options(selectinload(Workflow.agents), selectinload(Workflow.connections))
        .where(Workflow.id == workflow_id)
    )
    wf = result.scalar_one_or_none()
    if not wf:
        raise HTTPException(404, "Workflow not found")
    return wf


@router.put("/{workflow_id}", response_model=WorkflowResponse)
async def update_workflow(workflow_id: UUID, data: WorkflowUpdate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Workflow).where(Workflow.id == workflow_id))
    wf = result.scalar_one_or_none()
    if not wf:
        raise HTTPException(404, "Workflow not found")
    if data.name is not None:
        wf.name = data.name
    if data.description is not None:
        wf.description = data.description
    await db.commit()
    await db.refresh(wf)
    return wf


@router.delete("/{workflow_id}", status_code=204)
async def delete_workflow(workflow_id: UUID, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Workflow).where(Workflow.id == workflow_id))
    wf = result.scalar_one_or_none()
    if not wf:
        raise HTTPException(404, "Workflow not found")
    await db.delete(wf)
    await db.commit()
