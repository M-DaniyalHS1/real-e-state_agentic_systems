"""In plain words: the extra demo listings load and unload cleanly, and a
customer who names two cities ("Lahore ya Islamabad") gets listings from both.

Why these tests: in December 2026 the chat answered "abhi koi listing available
nahi" to "120 gaz ka ghar 3 crore tak Lahore ya Islamabad mein", because only
one city was searched (or none, when the model wrote "Lahore or Islamabad")."""
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.responder import ResponderAgent, cities_mentioned
from app.llm.client import ModelClient
from app.models import Appointment, Property
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import default_agents
from app.sandbox import demo_listings
from app.sandbox.seed import load
from app.tools import listings

# The question from the screenshot that used to get "nothing available".
QUESTION = "bhai 120 gaz ka ghar chahia 3 crore ki range ma lahore ya islamabad ma"


def count(engine) -> int:
    """How many listings are in the database."""
    with Session(engine) as s:
        return s.execute(select(func.count()).select_from(Property)).scalar_one()


def test_demo_file_is_sensible():
    # Every demo id is new (P-101 and up), unique, and every listing has the fields the app needs.
    rows = demo_listings.load_rows()
    normal = {r["id"] for r in load("properties")}
    ids = [r["id"] for r in rows]
    assert len(rows) >= 300 and len(set(ids)) == len(ids) and not normal & set(ids)
    assert {r["city"] for r in rows} == {"Karachi", "Lahore", "Islamabad", "Rawalpindi"}
    for r in rows:
        assert r["listing_type"] in ("sale", "rent") and r["price_pkr"] > 0
        assert r["property_type"] in ("house", "apartment", "plot", "commercial")
        assert r["status"] in ("available", "sold", "rented")


def test_add_twice_then_remove_leaves_the_normal_25(engine):
    first = demo_listings.add(engine)
    assert first["added"] == len(demo_listings.load_rows())
    # Running it again adds nothing new.
    assert demo_listings.add(engine)["added"] == 0
    assert demo_listings.remove(engine)["removed"] == first["added"]
    assert count(engine) == len(load("properties"))


def test_remove_keeps_a_listing_with_a_booked_viewing(engine):
    demo_listings.add(engine)
    with Session(engine) as s:
        v = s.get(Appointment, "V-0001")
        v.property_id = "P-101"
        s.commit()
    assert demo_listings.remove(engine)["kept_because_viewing_booked"] == 1
    with Session(engine) as s:
        assert s.get(Property, "P-101") is not None


def test_cities_are_found_in_the_order_written(session):
    known = listings.known_areas(session)
    assert cities_mentioned(QUESTION, known) == ["Lahore", "Islamabad"]
    assert cities_mentioned("Islamabad or Karachi?", known) == ["Islamabad", "Karachi"]
    assert cities_mentioned("DHA mein ghar", known) == []


@pytest.mark.parametrize("model_city, kept", [("Lahore or Islamabad", None), ("lahore", "Lahore"),
                                              ("Lahore", "Lahore"), ("Dubai", None)])
def test_model_city_must_be_one_of_our_cities(session, model_city, kept):
    known = listings.known_areas(session)
    assert ResponderAgent._validate({"city": model_city}, known)["city"] == kept


def ask(session, settings, text, model_city=None):
    """Ask the Responder, optionally pretending the model wrote a messy city."""
    real = ModelClient.complete

    def messy(self, **kw):
        resp = real(self, **kw)
        if model_city and kw.get("purpose") == "classify_message":
            resp.data = {**(resp.data or {}), "city": model_city}
        return resp
    mp = pytest.MonkeyPatch()
    mp.setattr(ModelClient, "complete", messy)
    try:
        return Orchestrator(session, default_agents(), settings).handle(
            "reply", {"message": text, "channel": "web_chat"})
    finally:
        mp.undo()


@pytest.mark.parametrize("model_city", [None, "Lahore or Islamabad", "Islamabad"])
def test_two_cities_are_both_searched(session, settings, model_city):
    found = ask(session, settings, QUESTION, model_city).result["sources"]["listings"]
    cities = {listings.get_listing(session, pid).city for pid in found}
    # The normal sandbox has P-017 (5 marla, Bahria Town Lahore, 1.75 crore).
    assert "P-017" in found and "Lahore" in cities


def test_with_demo_listings_both_cities_get_options(engine, settings):
    demo_listings.add(engine)
    with Session(engine) as s:
        found = ask(s, settings, QUESTION).result["sources"]["listings"]
        facts = [listings.get_listing(s, pid) for pid in found]
    assert {f.city for f in facts} == {"Lahore", "Islamabad"}
    assert all(f.price_pkr <= 30_000_000 and f.property_type == "house" for f in facts)


def test_bahria_town_islamabad_plots_are_found(engine, settings):
    # December 2026: this got "no plots in Bahria Town Islamabad" with F-7 cards under it.
    demo_listings.add(engine)
    with Session(engine) as s:
        found = ask(s, settings, "I'm in London, looking for a plot in Bahria Town Islamabad as an investment")
        facts = [listings.get_listing(s, pid) for pid in found.result["sources"]["listings"]]
    assert facts and all(f.area == "Bahria Town Islamabad" and f.property_type == "plot" for f in facts)


def test_city_wide_results_are_explained_to_the_writer(session, settings):
    # No area named, only a city: the model is told these listings are from anywhere in that
    # city, so it does not say "nothing available" above cards from another area.
    prompts = []
    real = ModelClient.complete

    def spy(self, **kw):
        if kw.get("purpose") == "draft_reply":
            prompts.append(kw["prompt"])
        return real(self, **kw)
    mp = pytest.MonkeyPatch()
    mp.setattr(ModelClient, "complete", spy)
    try:
        Orchestrator(session, default_agents(), settings).handle(
            "reply", {"message": "Plot in Islamabad near the motorway please", "channel": "web_chat"})
        Orchestrator(session, default_agents(), settings).handle(
            "reply", {"message": "Plot in Bahria Enclave please", "channel": "web_chat"})
    finally:
        mp.undo()
    assert "anywhere in Islamabad" in prompts[0]
    assert "anywhere in" not in prompts[1]
