"""Tests for the web API: sending an enquiry over HTTP and reading back the
task, the lead and the audit log.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.api import main as api
from app.db import get_session


@pytest.fixture
def client(engine):
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        with SessionLocal() as s:
            yield s

    api.app.dependency_overrides[get_session] = override
    # Skip the lifespan hook, which would connect to the configured database.
    yield TestClient(api.app)
    api.app.dependency_overrides.clear()


def test_post_enquiry_then_read_back(client):
    r = client.post("/enquiries", json={
        "name": "API Buyer", "phone": "+92 300 0000888",
        "message": "Need a 10 marla plot in Bahria Enclave under 1 crore, this week."})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "completed"
    lead_id = body["result"]["lead_id"]

    task = client.get(f"/tasks/{body['task_id']}").json()
    assert task["audit"][0]["event_type"] == "task_received"
    assert task["audit"][-1]["event_type"] == "task_completed"

    lead = client.get(f"/leads/{lead_id}").json()
    assert lead["status"] == "qualified" and lead["assigned_agent_id"] == "S-07"

    assert client.get("/audit/verify").json()["ok"] is True
    assert len(client.get("/audit?limit=5").json()) == 5


def test_enquiry_needs_message_or_lead(client):
    assert client.post("/enquiries", json={"name": "x"}).status_code == 422


def test_unknown_ids_404(client):
    assert client.get("/leads/nope").status_code == 404
    assert client.get("/tasks/nope").status_code == 404
