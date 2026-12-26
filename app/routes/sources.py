"""HTTP routes for registered SQL Server sources."""
from fastapi import APIRouter, HTTPException, Request

from app.credentials import CredentialStoreError
from app.contracts import SourceListResponse
from app.contracts.requests import SourceRequest

router = APIRouter(tags=["sources"])


@router.get("/api/sources", response_model=SourceListResponse)
def list_sources(request: Request):
    sources = request.app.state.sources
    return {"sources": sources.list(), "active_source": sources.get_active()}


@router.post("/api/sources", status_code=201)
def create_source(payload: SourceRequest, request: Request):
    sources = request.app.state.sources
    credentials = request.app.state.source_credentials
    profile = payload.model_dump(exclude={"password"})
    try:
        created = sources.add(profile)
        try:
            credentials.set(created["source_id"], payload.password)
        except CredentialStoreError as exc:
            sources.delete(created["source_id"])
            raise HTTPException(
                status_code=503,
                detail="ذخیره رمز این منبع در مخزن امن اعتبارنامه ناموفق بود؛ منبع ثبت نشد.",
            ) from exc
        return {"source": created}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/sources/{source_id}/activate")
def activate_source(source_id: str, request: Request):
    try:
        active = request.app.state.sources.set_active(source_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="منبع موردنظر پیدا نشد.") from exc
    return {"active_source": active}


@router.delete("/api/sources/{source_id}")
def delete_source(source_id: str, request: Request):
    sources = request.app.state.sources
    if sources.get(source_id) is None:
        raise HTTPException(status_code=404, detail="منبع موردنظر پیدا نشد.")
    try:
        request.app.state.source_credentials.delete(source_id)
    except CredentialStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail="حذف رمز از مخزن امن اعتبارنامه ناموفق بود؛ منبع حذف نشد.",
        ) from exc
    sources.delete(source_id)
    return {"deleted": True, "source_id": source_id}
