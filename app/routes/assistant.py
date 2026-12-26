"""HTTP routes dedicated to assistant question answering."""
from fastapi import APIRouter, Request

from app.contracts.requests import AskRequest, SourceAskRequest

router = APIRouter(tags=["assistant"])


@router.post("/api/assistant/ask")
def ask_database(payload: AskRequest, request: Request):
    return request.app.state.handlers["ask_database"](payload)


@router.post("/api/sources/{source_id}/ask")
def ask_registered_source(source_id: str, payload: SourceAskRequest, request: Request):
    return request.app.state.handlers["ask_registered_source"](source_id, payload)
