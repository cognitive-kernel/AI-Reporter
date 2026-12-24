"""HTTP routes that submit restart-safe SQL Server scan tasks."""
from fastapi import APIRouter, HTTPException, Request

from app.contracts import ScanJobAccepted
from app.contracts.requests import ConnectionRequest
from app.credentials import CredentialStoreError
from app.worker_supervisor import ensure_scan_worker

router = APIRouter(tags=["scans"])


@router.post("/api/database/scan-jobs", response_model=ScanJobAccepted)
def start_database_scan_job(payload: ConnectionRequest, request: Request):
    try:
        ensure_scan_worker()
    except OSError as exc:
        raise HTTPException(
            status_code=503, detail="راه‌اندازی پردازشگر مستقل اسکن ناموفق بود."
        ) from exc

    source_key = f"{payload.host.casefold()}:{payload.port}:{payload.database.casefold()}"
    active = request.app.state.scan_jobs.store.find_active(source_key)
    if active:
        return {
            "job_id": active["job_id"],
            "status": active["status"],
            "reused": True,
        }

    try:
        password = (
            payload.password
            or request.app.state.default_credentials.get("SQLServer")
        )
    except CredentialStoreError as exc:
        raise HTTPException(
            status_code=503, detail="مخزن امن اعتبارنامه در دسترس نیست."
        ) from exc
    if not password:
        raise HTTPException(
            status_code=400,
            detail="رمز عبور وارد یا در تنظیمات ذخیره نشده است.",
        )

    try:
        return request.app.state.scan_jobs.start_task(
            "database_scan",
            {"connection": payload.model_dump(exclude={"password"})},
            source_key,
            secret_store=request.app.state.default_credentials,
            secret=password,
        )
    except CredentialStoreError as exc:
        raise HTTPException(
            status_code=503, detail="ذخیره امن اعتبارنامه برای اسکن پایدار ناموفق بود."
        ) from exc


@router.post("/api/sources/{source_id}/scan-jobs", response_model=ScanJobAccepted)
def start_registered_source_scan_job(
    source_id: str, request: Request, force_rebuild: bool = False,
    max_inference_batches: int | None = None,
):
    try:
        ensure_scan_worker()
    except OSError as exc:
        raise HTTPException(
            status_code=503, detail="راه‌اندازی پردازشگر مستقل اسکن ناموفق بود."
        ) from exc

    return request.app.state.scan_jobs.start_task(
        "registered_source_scan",
        {
            "source_id": source_id,
            "force_rebuild": force_rebuild,
            "max_inference_batches": max_inference_batches,
        },
        f"registered:{source_id}",
    )
