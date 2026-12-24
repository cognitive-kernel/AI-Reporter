"""HTTP routes that submit restart-safe SQL Server scan tasks."""
from fastapi import APIRouter, HTTPException, Request

from app.contracts import ScanJobAccepted
from app.contracts.requests import ConnectionRequest
from app.credentials import CredentialStoreError
from app.worker_supervisor import ensure_scan_worker

router = APIRouter(tags=["scans"])


@router.post("/api/database/scan-jobs", response_model=ScanJobAccepted)
def start_database_scan_job(payload: ConnectionRequest, request: Request):
    source_key = f"{payload.host.casefold()}:{payload.port}:{payload.database.casefold()}"
    try:
        password = payload.password or request.app.state.default_credentials.get("SQLServer")
        if not password:
            raise HTTPException(
                status_code=400,
                detail="برای اجرای اسکن پایدار، رمز عبور را وارد یا در مخزن امن ذخیره کنید.",
            )
        accepted = request.app.state.scan_jobs.start_task(
            "database_scan",
            {"connection": payload.model_dump(exclude={"password"})},
            source_key,
            secret_store=request.app.state.source_credentials,
            secret=password,
        )
        ensure_scan_worker()
        return accepted
    except CredentialStoreError as exc:
        raise HTTPException(
            status_code=503, detail="مخزن امن اعتبارنامه برای اجرای اسکن در دسترس نیست."
        ) from exc


@router.post("/api/sources/{source_id}/scan-jobs", response_model=ScanJobAccepted)
def start_registered_source_scan_job(
    source_id: str, request: Request, force_rebuild: bool = False,
    max_inference_batches: int | None = None,
):
    accepted = request.app.state.scan_jobs.start_task(
        "registered_source_scan",
        {
            "source_id": source_id,
            "force_rebuild": force_rebuild,
            "max_inference_batches": max_inference_batches,
        },
        f"registered:{source_id}",
    )
    ensure_scan_worker()
    return accepted
