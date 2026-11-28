# Governed AI Teams for Real Estate Agencies

Final Year Project, Team AbstractMinds, BS Computer Science, IMCS, University of Sindh.

A multi-agent AI system for a real estate agency. An Orchestrator takes each task and
delegates it to specialist sub-agents. Language models understand and draft; they never
decide what is permitted. Every step is written to a tamper-evident audit log.

This is **week 1 of the Foundations phase**: one synthetic enquiry goes in, is scored and
routed by the Lead Qualification agent, and every step is logged in a hash chain. The
Approval Agent (rule-based, no LLM) comes in weeks 3-4.

## Layout

```
app/
  orchestrator/   task loop: take a task, pick a sub-agent, call it, collect the result
  agents/         sub-agents (week 1: lead_qualification)
  approval/       Approval Agent, weeks 3-4 (placeholder)
  tools/          read-only data tools (listings, staff directory); MCP servers later
  llm/            one model client wrapper, small and large tiers, pluggable provider
  audit/          append-only, hash-chained audit log
  sandbox/        synthetic dummy agency (Karachi, Lahore, Islamabad) and seeding
  api/            FastAPI app
  config.py       settings from GAT_* environment variables
  models.py       Property, Lead, StaffAgent, Task, AuditEvent
tests/
```

## Run it

Without Docker, on a throwaway in-memory database:

```bash
pip install -e ".[dev]"
python -m app.demo --sqlite                 # runs seeded lead L-0001 end to end
python -m app.demo --sqlite --lead L-0009   # a warm lead
pytest
```

With Postgres (Docker):

```bash
docker compose up -d db
cp .env.example .env
python -m app.sandbox.seed
python -m app.demo
uvicorn app.api.main:app --reload           # http://localhost:8000/docs
```

Or the whole stack: `docker compose up --build`.

```bash
curl -X POST localhost:8000/enquiries -H 'content-type: application/json' \
  -d '{"name":"Test","phone":"+92 300 0000999","message":"Want to buy a 2 bed flat in Gulshan-e-Iqbal, budget 1.5 crore, urgent"}'
curl localhost:8000/tasks/<task_id>     # result plus its audit trail
curl localhost:8000/audit/verify        # recompute the hash chain
```

The Postgres-only tests (append-only triggers) run when you point them at a **test**
database. They drop and recreate its `public` schema:

```bash
GAT_TEST_POSTGRES_URL=postgresql+psycopg://gat:gat@localhost:5432/gat pytest
```

## How it works

**Orchestrator** (`app/orchestrator/orchestrator.py`). Records the task, picks the
sub-agent that handles its type, runs it, and stores the result. An agent that raises is
contained: its partial writes are rolled back and the failure is logged. Any agent marked
`needs_approval=True` is refused until the approval gate exists, so nothing sensitive can
run ungated.

**Lead Qualification** (`app/agents/lead_qualification.py`). The model (small tier)
extracts fields from the enquiry text: buy or rent, property type, budget in PKR (crore,
lakh, k, "5 to 5.5 crore"), area, bedrooms, size in marla or kanal, and urgency. Its output
is treated as untrusted and validated: unknown areas, bad types and extra keys are dropped.
The score is plain code, out of 100:

| Part | Max | From |
|---|---|---|
| Intent | 40 | urgency, buy or rent stated, property type stated, phone given |
| Budget | 30 | budget stated, and whether available listings fit it in the area or city |
| Area | 30 | area is one the agency covers, and whether it has matching listings |

70+ is hot (call within 1 hour), 40-69 warm (within 24 hours), below 40 cold (nurture).
The lead is routed to the property agent covering the area, else the city's sales
manager. Inventory facts come from the listings tool, never from the model.

**Model client** (`app/llm/client.py`). One wrapper with two tiers. Every call is tagged
with task and agent and logged, ready for the cost ledger. The brief leaves the provider
open, so only an offline `StubProvider` exists: it returns the deterministic rule-based
extraction, which lets the whole system and its tests run without API keys. A real
provider implements `Provider.generate` and is selected with `GAT_MODEL_PROVIDER`.

**Audit log** (`app/audit/log.py`). Each row stores `hash = sha256(prev_hash + canonical
JSON of the row)`, starting from a genesis hash of zeros. Editing, deleting or reordering
any row breaks the chain, and `verify()` reports the first broken row. Rewriting a row and
fixing its own hash still breaks the next row's link. On Postgres, triggers also block
`UPDATE`, `DELETE` and `TRUNCATE` on the table, and an advisory lock stops two writers from
forking the chain.

**Sandbox data** (`app/sandbox/data/`). A fictional agency with 8 staff (admin, sales
managers, property agents, accountant), 25 listings across DHA, Clifton, Gulshan-e-Iqbal,
Bahria Town, Gulberg, F-7, E-11 and Bahria Enclave, and 9 enquiries ranging from hot to
cold. All names and numbers are synthetic.

## Not in week 1

Approval gate and role queue (weeks 3-4), Responder and Claim Checker (5-6), the other
agents (7-9), cost ledger and KPI report (10), evaluation suites (11-12). Database
migrations (Alembic) should come in when the schema starts changing.
