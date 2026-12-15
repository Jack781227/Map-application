"""TerraRoute endpoints: start a terrain analysis, follow it, download its report.

Two execution modes:
- ``workflow`` (default): the durable ``terra_route_analysis`` workflow on a worker. Needs the
  Mistral Workflows control plane (managed deployment or self-hosted worker with an API key).
- ``local`` (``TERRAROUTE_EXECUTION_MODE=local``): the pipeline runs in-process in the API. No
  workflow engine, no Mistral Cloud: everything stays on the machine running ``mistral apps dev``.
  Results are kept in memory (lost on restart).
"""

import asyncio
import os
import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Response, status
from mistralai_capabilities.workflows.client import get_client, start_workflow
from pydantic import BaseModel
from worker.workflows.terra_route import AnalysisRequest, TerraRouteAnalysis, run_analysis

from api.terraroute.report import build_report

router = APIRouter()

EXECUTION_MODE = os.environ.get("TERRAROUTE_EXECUTION_MODE", "workflow").strip().lower()

# In-memory store for local mode: execution_id -> {"status": str, "result": dict | None, "error": str | None}
_LOCAL_RUNS: dict[str, dict[str, Any]] = {}


class StartResponse(BaseModel):
    execution_id: str


class AnalysisStatus(BaseModel):
    execution_id: str
    status: str
    result: dict[str, Any] | None = None
    error: str | None = None


def _status_value(execution: Any) -> str:
    raw = execution.status
    return getattr(raw, "value", str(raw))


async def _execution(execution_id: str) -> Any:
    client = await get_client()
    return await client.workflows.executions.get_workflow_execution_async(execution_id=execution_id)


async def _run_local(execution_id: str, request: AnalysisRequest) -> None:
    try:
        result = await run_analysis(request)
        _LOCAL_RUNS[execution_id] = {"status": "COMPLETED", "result": result.model_dump(mode="json"), "error": None}
    except Exception as exc:  # noqa: BLE001 - surfaced to the caller as FAILED
        _LOCAL_RUNS[execution_id] = {"status": "FAILED", "result": None, "error": str(exc)}


async def _completed_result(execution_id: str) -> dict[str, Any]:
    if execution_id.startswith("local-"):
        run = _LOCAL_RUNS.get(execution_id)
        if run is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown local analysis")
        if run["status"] != "COMPLETED" or not isinstance(run.get("result"), dict):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"analysis not finished (status: {run['status']}, error: {run.get('error')})",
            )
        return run["result"]
    execution = await _execution(execution_id)
    state = _status_value(execution)
    if state not in {"COMPLETED", "CLOSED_COMPLETED"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"analysis not finished (status: {state})",
        )
    result = execution.result
    if not isinstance(result, dict):
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="analysis result is empty")
    return result


@router.post(
    "/analyses",
    operation_id="start_terra_route_analysis",
    summary="Start a TerraRoute terrain analysis (elevation, routes per transport profile, trafficability)",
)
async def start_analysis(request: AnalysisRequest) -> StartResponse:
    if EXECUTION_MODE == "local":
        execution_id = f"local-{uuid.uuid4()}"
        _LOCAL_RUNS[execution_id] = {"status": "RUNNING", "result": None, "error": None}
        asyncio.create_task(_run_local(execution_id, request))
        return StartResponse(execution_id=execution_id)
    run = await start_workflow(TerraRouteAnalysis, request, wait_for_result=False)
    return StartResponse(execution_id=run.execution_id)


@router.get(
    "/analyses/{execution_id}",
    operation_id="get_terra_route_analysis",
    summary="Status and, when finished, full result of a TerraRoute analysis",
)
async def get_analysis(execution_id: str) -> AnalysisStatus:
    if execution_id.startswith("local-"):
        run = _LOCAL_RUNS.get(execution_id)
        if run is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown local analysis")
        return AnalysisStatus(
            execution_id=execution_id,
            status=run["status"],
            result=run.get("result") if isinstance(run.get("result"), dict) else None,
            error=run.get("error"),
        )
    execution = await _execution(execution_id)
    result = execution.result if isinstance(execution.result, dict) else None
    return AnalysisStatus(execution_id=execution_id, status=_status_value(execution), result=result)


@router.get(
    "/analyses/{execution_id}/report",
    operation_id="download_terra_route_report",
    summary="Download the analysis report as json, gpx, kml or pdf",
    response_class=Response,
)
async def download_report(
    execution_id: str,
    format: Literal["json", "gpx", "kml", "pdf"] = "json",
) -> Response:
    result = await _completed_result(execution_id)
    media_type, content = build_report(result, format)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="terraroute-{execution_id}.{format}"'},
    )
