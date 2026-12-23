"""HTTP routes for durable scan-job lifecycle operations."""
from fastapi import APIRouter, HTTPException, Request

from app.contracts import ScanJobCancellation, ScanJobState

router = APIRouter(tags=["scan-jobs"])


@router.post("/api/scan-jobs/{job_id}/cancel", response_model=ScanJobCancellation)
def cancel_scan_job(job_id: str, request: Request):
    service = request.app.state.scan_jobs
    if not service.cancel(job_id):
        job = service.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="اسکن موردنظر پیدا نشد.")
        raise HTTPException(status_code=409, detail="این اسکن دیگر قابل لغو نیست.")
    return {"job_id": job_id, "status": "cancel_requested"}


@router.get("/api/scan-jobs/{job_id}", response_model=ScanJobState)
def get_scan_job(job_id: str, request: Request):
    job = request.app.state.scan_jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="اسکن موردنظر پیدا نشد.")
    return job
