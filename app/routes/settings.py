"""HTTP routes for user preferences and default connection credentials."""
from fastapi import APIRouter, HTTPException, Request

from app.credentials import CredentialStoreError
from app.contracts.requests import PreferencesRequest

router = APIRouter(tags=["settings"])


@router.get("/api/settings")
def get_preferences(request: Request):
    saved = request.app.state.preferences.load()
    try:
        has_password = bool(request.app.state.default_credentials.get("SQLServer"))
        credential_store_available = True
    except CredentialStoreError:
        # Non-secret preferences remain useful even when the OS vault is temporarily
        # unavailable. Do not turn a vault outage into an empty connection form.
        has_password = None
        credential_store_available = False
    return {
        **saved,
        "password": "",
        "has_password": has_password,
        "credential_store_available": credential_store_available,
    }


@router.put("/api/settings")
def save_preferences(payload: PreferencesRequest, request: Request):
    values = payload.model_dump(exclude={"password"})
    if payload.password:
        try:
            request.app.state.default_credentials.set("SQLServer", payload.password)
        except CredentialStoreError as exc:
            raise HTTPException(
                status_code=503,
                detail="ذخیره رمز عبور در مخزن امن اعتبارنامه ناموفق بود؛ تنظیمات ذخیره نشد.",
            ) from exc
    request.app.state.preferences.save(values)
    request.app.state.update_ollama(
        values["ollama_base_url"], values["ollama_timeout_seconds"]
    )
    try:
        has_password = bool(request.app.state.default_credentials.get("SQLServer"))
        credential_store_available = True
    except CredentialStoreError:
        # Preferences have been committed successfully. Report vault status
        # separately instead of returning an error that suggests the save failed.
        has_password = None
        credential_store_available = False
    return {
        "saved": True,
        "has_password": has_password,
        "credential_store_available": credential_store_available,
    }


@router.delete("/api/settings")
def delete_preferences(request: Request):
    try:
        request.app.state.default_credentials.delete("SQLServer")
    except CredentialStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail="حذف رمز از مخزن امن اعتبارنامه ناموفق بود؛ تنظیمات حفظ شدند.",
        ) from exc
    request.app.state.preferences.clear()
    return {"deleted": True}
