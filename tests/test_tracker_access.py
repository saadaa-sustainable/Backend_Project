"""Who gets in to the Live Tracker, and what they are shown."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI

from app.api.deps import get_session
from app.api.routers import tracker_access as ta


@pytest.fixture
def setup(monkeypatch):
    """A client whose Google check and settings are faked; `row` is the stored access row."""
    state = SimpleNamespace(row=None, email="viewer@example.com", client_id="cid", admins="boss@example.com")
    monkeypatch.setattr(ta, "get_settings", lambda: SimpleNamespace(
        google_oauth_client_id=state.client_id, tracker_admin_emails=state.admins))

    async def identity(authorization):
        if not authorization:
            raise ta.HTTPException(status_code=401, detail="Sign in with Google.")
        return {"email": state.email, "email_verified": True, "name": "N", "exp": 0}
    monkeypatch.setattr(ta, "_google_identity", identity)

    async def execute(stmt, params=None):
        result = MagicMock()
        result.first.return_value = state.row
        result.all.return_value = []
        return result
    session = SimpleNamespace(execute=AsyncMock(side_effect=execute), commit=AsyncMock())
    app = FastAPI()
    app.include_router(ta.router)

    async def override_session():
        yield session
    app.dependency_overrides[get_session] = override_session
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    return state, client, session


AUTH = {"Authorization": "Bearer token"}
ME = "/admin/analytics/tracker-access/me"


async def test_open_to_all_until_a_client_id_is_set(setup):
    state, client, _ = setup
    state.client_id = ""
    body = (await client.get(ME)).json()
    assert body["enabled"] is False and body["sections"] == list(ta.SECTIONS)


async def test_no_token_is_refused(setup):
    _, client, _ = setup
    assert (await client.get(ME)).status_code == 401


async def test_an_email_not_on_the_list_is_refused(setup):
    _, client, _ = setup
    assert (await client.get(ME, headers=AUTH)).status_code == 403


async def test_a_person_gets_the_sections_of_their_role(setup):
    state, client, _ = setup
    state.row = SimpleNamespace(role="Marketing", sections=["coins", "tracker", "not-a-section"])
    body = (await client.get(ME, headers=AUTH)).json()
    assert body["role"] == "Marketing" and body["sections"] == ["tracker", "coins"]


async def test_a_deleted_role_opens_nothing(setup):
    state, client, _ = setup
    state.row = SimpleNamespace(role="Gone", sections=None)
    assert (await client.get(ME, headers=AUTH)).json()["sections"] == []


async def test_an_env_admin_needs_no_row_and_sees_everything(setup):
    state, client, _ = setup
    state.email = "Boss@Example.com"
    body = (await client.get(ME, headers=AUTH)).json()
    assert body["role"] == "admin" and body["sections"] == list(ta.SECTIONS)


async def test_only_an_admin_can_change_roles_and_people(setup):
    state, client, session = setup
    base = "/admin/analytics/tracker-access"
    state.row = SimpleNamespace(role="Marketing", sections=["tracker"])
    role = {"name": "Ops", "sections": ["coins"]}
    assert (await client.post(f"{base}/roles", json=role, headers=AUTH)).status_code == 403
    session.commit.assert_not_awaited()
    state.email = "boss@example.com"
    assert (await client.post(f"{base}/roles", json=role, headers=AUTH)).status_code == 200
    assert (await client.post(f"{base}/roles", json={**role, "sections": ["nope"]}, headers=AUTH)).status_code == 422
    assert (await client.post(f"{base}/roles", json={"name": "Admin", "sections": []}, headers=AUTH)).status_code == 422
    assert (await client.post(f"{base}/users", json={"email": "new@example.com", "role": "Ops"}, headers=AUTH)).status_code == 200
    state.row = None  # no such role
    assert (await client.post(f"{base}/users", json={"email": "new@example.com", "role": "Nope"}, headers=AUTH)).status_code == 422
    assert (await client.post(f"{base}/users/remove", json={"email": "boss@example.com"}, headers=AUTH)).status_code == 422
