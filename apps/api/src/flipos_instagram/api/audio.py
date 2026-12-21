"""Post audio routes (docs/instagram/audio.md). Session, membership, CSRF and tenant rules as everywhere else.

    GET  /api/clients/{client_id}/audio/capabilities
    GET  /api/clients/{client_id}/audio/tracks                    the client's music library
    POST /api/clients/{client_id}/audio/tracks                    add a verified upload, with the rights confirmation
    POST /api/clients/{client_id}/audio/tracks/{track_id}/archive
    GET  /api/clients/{client_id}/audio/instagram                 search / trending (only when available)
    GET  /api/clients/{client_id}/drafts/{draft_id}/audio-renders
    POST /api/clients/{client_id}/drafts/{draft_id}/audio-renders queue one video with new audio
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Query, Request

from ..auth import ClientDep, ClientMutationDep, DbDep
from ..errors import err
from ..schemas import (
    AudioCapabilitiesOut,
    AudioRenderIn,
    AudioRenderList,
    AudioRenderOut,
    AudioTrackIn,
    AudioTrackList,
    AudioTrackOut,
    InstagramAudioList,
)
from ..services import audio as svc

router = APIRouter(prefix="/clients/{client_id}", tags=["audio"])


def _rid(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.get("/audio/capabilities", response_model=AudioCapabilitiesOut, responses=err(401, 403, 404))
def capabilities(ctx: ClientDep, db: DbDep):
    return svc.capabilities(db, ctx)


@router.get("/audio/tracks", response_model=AudioTrackList, responses=err(401, 403, 404))
def tracks(ctx: ClientDep, db: DbDep):
    return AudioTrackList(items=svc.list_tracks(db, ctx))


@router.post("/audio/tracks", response_model=AudioTrackOut, status_code=201, responses=err(401, 403, 404, 422, 429))
def add_track(body: AudioTrackIn, ctx: ClientMutationDep, db: DbDep, request: Request):
    return svc.add_track(db, ctx, body, _rid(request))


@router.post("/audio/tracks/{track_id}/archive", status_code=204, responses=err(401, 403, 404, 429))
def archive_track(track_id: uuid.UUID, ctx: ClientMutationDep, db: DbDep, request: Request) -> None:
    svc.archive_track(db, ctx, track_id, _rid(request))


@router.get("/audio/instagram", response_model=InstagramAudioList, responses=err(401, 403, 404, 409, 422, 429, 503))
def instagram_audio(ctx: ClientDep, db: DbDep, audio_type: Literal["music", "original_sound"] = "music",
                    q: str | None = Query(default=None, max_length=100)):
    """Exactly what Instagram returns for the connected account; without ``q``, its trending list."""
    return InstagramAudioList(items=svc.search_instagram(db, ctx, audio_type, (q or "").strip() or None))


@router.get("/drafts/{draft_id}/audio-renders", response_model=AudioRenderList, responses=err(401, 403, 404))
def renders(draft_id: uuid.UUID, ctx: ClientDep, db: DbDep):
    return AudioRenderList(items=svc.list_renders(db, ctx, draft_id))


@router.post("/drafts/{draft_id}/audio-renders", response_model=AudioRenderOut, status_code=202,
             responses=err(401, 403, 404, 409, 422, 429))
def request_render(draft_id: uuid.UUID, body: AudioRenderIn, ctx: ClientMutationDep, db: DbDep, request: Request):
    return svc.request_render(db, ctx, draft_id, body, _rid(request))
