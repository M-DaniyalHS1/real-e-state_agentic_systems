"""Tests for Lead Qualification: reading budgets like "4.5 crore" or
"80 lakh" correctly, ignoring phone numbers, and scoring leads hot, warm
or cold.
"""
import pytest

from app.agents.lead_qualification import rule_based_extract, score_lead
from app.models import Lead
from app.tools.listings import known_areas


@pytest.fixture
def areas(session):
    return known_areas(session)


@pytest.mark.parametrize(
    "message, expected",
    [
        ("budget up to 4.5 crore", 45_000_000),
        ("around 80 lakh", 8_000_000),
        ("Rs 500,000 monthly", 500_000),
        ("60k per month", 60_000),
        ("PKR 25,000,000", 25_000_000),
    ],
)
def test_budget_units(areas, message, expected):
    assert rule_based_extract(message, areas)["budget_max_pkr"] == expected


def test_budget_range(areas):
    f = rule_based_extract("Budget 5 to 5.5 crore", areas)
    assert (f["budget_min_pkr"], f["budget_max_pkr"]) == (50_000_000, 55_000_000)


def test_sizes_phones_and_phase_numbers_are_not_budgets(areas):
    f = rule_based_extract("10 marla house in DHA Phase 5 Lahore, call 0300 1234567", areas)
    assert f["budget_max_pkr"] is None
    assert f["size_marla"] == 10
    assert f["area"] == "DHA Phase 5 Lahore"  # longest match wins over a shorter area name


def test_extracts_core_fields(areas):
    f = rule_based_extract(
        "I want to buy a 3 bed apartment in DHA Phase 6, ready to buy this week", areas
    )
    assert f["listing_type"] == "sale"
    assert f["property_type"] == "apartment"
    assert f["bedrooms"] == 3
    assert f["area"] == "DHA Phase 6" and f["city"] == "Karachi"
    assert f["urgency"] == "high"


def test_score_is_bounded_and_explained():
    full = {"urgency": "high", "listing_type": "sale", "property_type": "house",
            "budget_max_pkr": 10_000_000, "area": "F-7", "city": "Islamabad"}
    s = score_lead(full, has_contact=True,
                   inventory={"in_area": 3, "in_area_within_budget": 2, "in_city_within_budget": 5})
    assert s["total"] == 100
    assert len(s["reasons"]) >= 5

    empty = score_lead({}, has_contact=False,
                       inventory={"in_area": 0, "in_area_within_budget": 0, "in_city_within_budget": 0})
    assert empty["total"] == 10  # unstated urgency only


@pytest.mark.parametrize(
    "lead_id, tier, agent",
    [
        ("L-0001", "hot", "S-03"),   # DHA Phase 6, cash buyer, fits inventory
        ("L-0009", "warm", "S-06"),  # area covered, budget too low for a house there
        ("L-0003", "cold", "S-05"),  # no budget, no area, no phone: Lahore sales manager
    ],
)
def test_seeded_leads_are_tiered_and_routed(orchestrator, session, lead_id, tier, agent):
    result = orchestrator.handle("new_enquiry", {"lead_id": lead_id})
    assert result.status == "completed"
    assert result.result["tier"] == tier
    assert result.result["assigned_agent_id"] == agent
    lead = session.get(Lead, lead_id)
    assert lead.status == "qualified" and lead.tier == tier and lead.assigned_agent_id == agent


def test_model_output_is_validated(orchestrator, session):
    """A model that returns an unknown area, bad types or extra keys must not
    leak them into the lead record."""
    from app.llm import ModelResponse

    class BadProvider:
        name = "bad"

        def generate(self, request):
            data = {"area": "Mars Colony", "budget_max_pkr": "lots", "urgency": "extreme",
                    "listing_type": "sale", "drop_table": True}
            return ModelResponse(text="", model=request.model, provider=self.name, data=data)

    orchestrator.model.provider = BadProvider()
    result = orchestrator.handle("new_enquiry", {"lead_id": "L-0001"})
    fields = result.result["fields"]
    assert fields["area"] is None
    assert fields["budget_max_pkr"] is None
    assert fields["urgency"] is None
    assert "drop_table" not in fields
