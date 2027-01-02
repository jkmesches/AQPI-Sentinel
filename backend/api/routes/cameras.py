"""What the camera archive has saved, read-only. Off where no pictures are saved."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/cameras")


@router.get("/saved")
async def saved(request: Request) -> dict[str, Any]:
    """Describe the camera archive.

    Args:
        request: The request, for the app's running task.

    Returns:
        `enabled`, and where it is on, each camera's state and the time of its last saved picture,
        the flood alerts in effect, and how many days ordinary pictures are kept.
    """
    task = getattr(request.app.state, "camera_archive", None)
    return {"enabled": False} if task is None else {"enabled": True, **task.status()}
