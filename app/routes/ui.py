"""Static application shell routes."""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

router = APIRouter(tags=["ui"])


@router.get("/", include_in_schema=False)
def index(request: Request):
    return FileResponse(request.app.state.static_dir / "index.html")


@router.get("/favicon.ico", include_in_schema=False)
def favicon(request: Request):
    icon_path = request.app.state.static_dir / "favicon.ico"
    if not icon_path.is_file():
        raise HTTPException(status_code=404, detail="Favicon not found")
    return FileResponse(icon_path, media_type="image/x-icon")
