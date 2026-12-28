"""HTTP routes for registered SQL Server sources."""
import logging

from fastapi import APIRouter, HTTPException, Request

from app.credentials import CredentialStoreError
from app.contracts import SourceListResponse
from app.contracts.requests import SourceRequest

router = APIRouter(tags=["sources"])
logger = logging.getLogger(__name__)


def _restore_legacy_source_profile(request: Request) -> None:
    """Restore the former single-connection preferences into the source registry."""
    preferences = request.app.state.preferences
    sources = request.app.state.sources
    saved = preferences.load()
    host = str(saved.get("host") or "").strip()
    database = str(saved.get("database") or "").strip()
    username = str(saved.get("username") or "").strip()
    if not (host and database and username):
        return

    try:
        port = int(saved.get("port") or 1433)
    except (TypeError, ValueError):
        logger.warning("Legacy SQL connection has an invalid port; it was not restored.")
        return

    profiles = sources.list()
    restored = next(
        (
            item for item in profiles
            if item["host"].casefold() == host.casefold()
            and item["database"].casefold() == database.casefold()
            and item["username"].casefold() == username.casefold()
            and item["port"] == port
        ),
        None,
    )
    if restored is None:
        if profiles:
            return
        try:
            restored = sources.add(
                {
                    "display_name": str(saved.get("display_name") or f"{host}/{database}"),
                    "host": host,
                    "port": port,
                    "database": database,
                    "username": username,
                    "driver": str(saved.get("driver") or "ODBC Driver 18 for SQL Server"),
                    "encrypt": saved.get("encrypt", True),
                    "trust_server_certificate": saved.get("trust_server_certificate", False),
                },
                activate=True,
            )
        except (TypeError, ValueError) as exc:
            logger.warning(
                "Legacy SQL connection metadata could not be restored (%s).",
                type(exc).__name__,
            )
            return

    # Keep the old credential untouched; retry this copy on later source-list reads
    # if the operating-system credential vault was unavailable on an earlier attempt.
    try:
        legacy_password = request.app.state.default_credentials.get("SQLServer")
        if legacy_password and not request.app.state.source_credentials.get(restored["source_id"]):
            request.app.state.source_credentials.set(restored["source_id"], legacy_password)
    except Exception as exc:
        logger.warning(
            "Legacy SQL credential could not be copied to the source vault (%s).",
            type(exc).__name__,
        )


@router.get("/api/sources", response_model=SourceListResponse)
def list_sources(request: Request):
    _restore_legacy_source_profile(request)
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
