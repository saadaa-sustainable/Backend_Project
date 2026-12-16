"""Who may open the Live Tracker, and which of its sections each person sees.

The tracker signs people in with Google. The browser holds a Google ID
token and sends it here; this module checks the token with Google's own
library, takes the verified email from it, and looks that email up in
`tracker_access`. An email that is not there is refused.

    admin    sees every section and edits this list
    viewer   sees the sections ticked for them

`TRACKER_ADMIN_EMAILS` names admins that need no row, so there is a way in
before the list has anyone on it, and no way to lock every admin out.

OFF UNTIL CONFIGURED. Without `GOOGLE_OAUTH_CLIENT_ID` the tracker stays
open exactly as before; `/me` says so and the page skips the sign-in.

WHAT THIS DOES NOT DO. It decides what the tracker page SHOWS. The data
endpoints the sections read are not checked against this list.
"""
from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Header, HTTPException
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.api.deps import SessionDep
from app.config import get_settings

router = APIRouter(prefix="/admin/analytics/tracker-access", tags=["analytics"])

#: Section ids, as the tracker page names them (tracker-draft/src/app/page.tsx).
SECTIONS = ("tracker", "pnl", "quantity", "campaigns", "offers", "audience", "budget",
            "pages", "ads", "inventory", "coins", "b2g1", "sources")

DDL = """
CREATE TABLE IF NOT EXISTS public.tracker_access (
    email      text PRIMARY KEY,          -- lower case
    role       text NOT NULL DEFAULT 'viewer' CHECK (role IN ('admin', 'viewer')),
    sections   text[] NOT NULL DEFAULT '{}',
    added_by   text,
    updated_at timestamptz NOT NULL DEFAULT now()
)
"""

#: Verified tokens, until they expire: Google's check costs a network call.
_verified: dict[str, tuple[float, dict]] = {}


def _client_id() -> str:
    return get_settings().google_oauth_client_id.strip()


def _env_admins() -> set[str]:
    return {e.strip().lower() for e in get_settings().tracker_admin_emails.split(",") if e.strip()}


async def _google_identity(authorization: str | None) -> dict:
    """The verified Google account behind a request, or 401."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Sign in with Google.")
    token = authorization[7:].strip()
    hit = _verified.get(token)
    if hit and hit[0] > time.time():
        return hit[1]
    try:
        info = await asyncio.to_thread(
            id_token.verify_oauth2_token, token, google_requests.Request(), _client_id())
    except ValueError:
        raise HTTPException(status_code=401, detail="The Google sign-in has expired. Sign in again.") from None
    if not info.get("email") or not info.get("email_verified"):
        raise HTTPException(status_code=401, detail="Google has not verified this email address.")
    if len(_verified) > 500:
        _verified.clear()
    _verified[token] = (float(info["exp"]), info)
    return info


class Me(BaseModel):
    #: False = sign-in is not configured and the tracker is open to all.
    enabled: bool
    email: str | None = None
    name: str | None = None
    picture: str | None = None
    role: str | None = None
    sections: list[str] = Field(default_factory=list)
    all_sections: list[str] = list(SECTIONS)


async def _me(session, authorization: str | None) -> Me:
    info = await _google_identity(authorization)
    email = info["email"].lower()
    await session.execute(text(DDL))
    row = (await session.execute(
        text("SELECT role, sections FROM public.tracker_access WHERE email = :e"), {"e": email})).first()
    if email in _env_admins():
        role, sections = "admin", list(SECTIONS)
    elif row is None:
        raise HTTPException(status_code=403, detail=f"{email} has not been given access to the tracker.")
    else:
        role = row.role
        sections = list(SECTIONS) if role == "admin" else [s for s in SECTIONS if s in (row.sections or [])]
    return Me(enabled=True, email=email, name=info.get("name"), picture=info.get("picture"),
              role=role, sections=sections)


async def _admin(session, authorization: str | None) -> Me:
    me = await _me(session, authorization)
    if me.role != "admin":
        raise HTTPException(status_code=403, detail="Only an admin can change who has access.")
    return me


@router.get("/me", response_model=Me)
async def get_me(session: SessionDep, authorization: str | None = Header(default=None)) -> Me:
    """Who is signed in and which sections they may open."""
    if not _client_id():
        return Me(enabled=False, sections=list(SECTIONS))
    me = await _me(session, authorization)
    await session.commit()  # the CREATE TABLE IF NOT EXISTS, the first time
    return me


class AccessUser(BaseModel):
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    role: str = Field(default="viewer", pattern="^(admin|viewer)$")
    sections: list[str] = Field(default_factory=list)


class AccessList(BaseModel):
    users: list[AccessUser]
    #: Admins named in TRACKER_ADMIN_EMAILS: always admin, not editable here.
    fixed_admins: list[str]


async def _list(session) -> AccessList:
    rows = (await session.execute(
        text("SELECT email, role, sections FROM public.tracker_access ORDER BY role, email"))).all()
    return AccessList(users=[AccessUser(email=r.email, role=r.role, sections=list(r.sections or [])) for r in rows],
                      fixed_admins=sorted(_env_admins()))


@router.get("/users", response_model=AccessList)
async def list_users(session: SessionDep, authorization: str | None = Header(default=None)) -> AccessList:
    await _admin(session, authorization)
    return await _list(session)


@router.post("/users", response_model=AccessList)
async def save_user(session: SessionDep, body: AccessUser,
                    authorization: str | None = Header(default=None)) -> AccessList:
    """Add a person or change what they see."""
    me = await _admin(session, authorization)
    unknown = [s for s in body.sections if s not in SECTIONS]
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown sections: {', '.join(unknown)}")
    await session.execute(text(
        "INSERT INTO public.tracker_access (email, role, sections, added_by) VALUES (:e, :r, :s, :by) "
        "ON CONFLICT (email) DO UPDATE SET role = EXCLUDED.role, sections = EXCLUDED.sections, "
        "added_by = EXCLUDED.added_by, updated_at = now()"),
        {"e": body.email.strip().lower(), "r": body.role, "s": body.sections, "by": me.email})
    await session.commit()
    return await _list(session)


class RemoveUser(BaseModel):
    email: str


@router.post("/users/remove", response_model=AccessList)
async def remove_user(session: SessionDep, body: RemoveUser,
                      authorization: str | None = Header(default=None)) -> AccessList:
    me = await _admin(session, authorization)
    email = body.email.strip().lower()
    if email == me.email:
        # The one mistake that needs a database session to undo.
        raise HTTPException(status_code=422, detail="You cannot remove your own access.")
    await session.execute(text("DELETE FROM public.tracker_access WHERE email = :e"), {"e": email})
    await session.commit()
    return await _list(session)
