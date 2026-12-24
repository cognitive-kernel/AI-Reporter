"""HTTP routes that submit restart-safe database scan tasks."""
from fastapi import APIRouter, HTTPException, Request

from app.contracts import ScanJobAccepted
from app.contracts.requests import ConnectionRequest
from app.credentials import CredentialStoreError

router = APIRouter(tags=["scans"])


@router.post("/api/database/scan-jobs", response_model=ScanJobAccepted)
def start_database_scan_job(payload: ConnectionRequest, request: Request):
    credentials = request.app.state.default_credentials
    try:
        password = payload.password or credentials.get("SQLServer")
    except CredentialStoreError as exc:
        raise HTTPException(
            status_code=503, detail="مخزن امن اعتبارنامه در دسترس نیست."
        ) from exc
    if not password:
        raise HTTPException(
            status_code=400,
            detail="رمز عبور وارد یا در تنظیمات ذخیره نشده است.",
        )

    source_key = f"{payload.host.casefold()}:{payload.port}:{payload.database.casefold()}"
    task_payload = payload.model_dump(exclude={"password"})
    return request.app.state.scan_jobs.start_task(
        "database_scan",
        task_payload,
        source_key,
        secret_store=credentials,
        secret=password,
    )


@router.post("/api/sources/{source_id}/scan-jobs", response_model=ScanJobAccepted)
def start_registered_source_scan_job(
    source_id: str, request: Request, force_rebuild: bool = False,
    max_inference_batches: int | None = None,
):
    return request.app.state.scan_jobs.start_task(
        "registered_source_scan",
        {
            "source_id": source_id,
            "force_rebuild": force_rebuild,
            "max_inference_batches": max_inference_batches,
        },
        f"registered:{source_id}",
    )
