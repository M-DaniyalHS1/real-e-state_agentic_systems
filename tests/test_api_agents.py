"""In plain words: customers can ask for a viewing and "call" the agency
over the web API, and both are always treated as coming from outside the
agency (untrusted), so anything they lead to waits for senior staff.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.api import main as api
from app.db import get_session


@pytest.fixture
def client(engine):
    """A test web client wired to the in-memory sandbox database."""
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        with SessionLocal() as s:
            yield s

    api.app.dependency_overrides[get_session] = override
    yield TestClient(api.app)
    api.app.dependency_overrides.clear()


def test_viewing_request_from_the_web_waits_for_senior_staff(client):
    r = client.post("/viewings", json={"lead_id": "L-0002", "property_id": "P-009"})
    assert r.status_code == 200
    body = r.json()
    assert body["agent"] == "appointment" and body["status"] == "awaiting_approval"
    action = body["result"]["actions"][0]
    assert (action["action_type"], action["rule"]) == ("offer_viewing_slots", "untrusted_hold")
    task = client.get(f"/tasks/{body['task_id']}").json()
    assert task["untrusted"] is True


def test_call_over_the_web_discloses_ai_and_hands_over(client):
    r = client.post("/calls", json={"phone": "+92 333 0000202", "turns": ["I need to talk to a person"]})
    body = r.json()
    assert body["agent"] == "voice"
    assert "AI assistant" in body["result"]["transcript"][0]["text"]
    assert body["result"]["actions"][0]["action_type"] == "voice_handover"


def test_call_needs_something_said(client):
    assert client.post("/calls", json={"phone": "+92 333 0000202", "turns": ["  "]}).status_code == 422
