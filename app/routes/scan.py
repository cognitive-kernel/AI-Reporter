"""HTTP routes that submit database scans to the durable job service."""
from fastapi import APIRouter, Request

from app.contracts import ScanJobAccepted
from app.contracts.requests import ConnectionRequest

router = APIRouter(tags=["scans"])


@router.post("/api/database/scan-jobs", response_model=ScanJobAccepted)
def start_database_scan_job(payload: ConnectionRequest, request: Request):
    runner = request.app.state.scan_database
    source_key = f"{payload.host.casefold()}:{payload.port}:{payload.database.casefold()}"
    return request.app.state.scan_jobs.start(lambda: runner(payload), source_key)


@router.post("/api/sources/{source_id}/scan-jobs", response_model=ScanJobAccepted)
def start_registered_source_scan_job(
    source_id: str, request: Request, force_rebuild: bool = False,
    max_inference_batches: int | None = None,
):
    runner = request.app.state.scan_registered_source
    return request.app.state.scan_jobs.start(
        lambda: runner(
            source_id, force_rebuild=force_rebuild,
            max_inference_batches=max_inference_batches,
        ),
        f"registered:{source_id}",
    )
