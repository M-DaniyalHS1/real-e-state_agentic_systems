# Governed AI Teams for Real Estate Agencies

Final Year Project, Team AbstractMinds, BS Computer Science, IMCS, University of Sindh.

A multi-agent AI system for a real estate agency. An Orchestrator takes each task and
delegates it to specialist sub-agents. Language models understand and draft; they never
decide what is permitted. Every step is written to a tamper-evident audit log.

Done so far:

- **Foundations (weeks 1-2):** one synthetic enquiry goes in, is scored and routed by the
  Lead Qualification agent, and every step is logged in a hash chain.
- **Approval gate (weeks 3-4):** a rule-based Approval Agent with no LLM. Every action an
  agent proposes passes through it. Rules run in order and default to deny; held actions
  wait in a role-based queue; each approval is bound to the exact action, single-use and
  expiring; a scheduled job expires undecided approvals. See [Approval gate](#approval-gate).

## Layout

```
app/
  orchestrator/   task loop: take a task, pick a sub-agent, call it, collect the result
  agents/         sub-agents (lead_qualification; scripted stand-ins for weeks 5-9)
  approval/       Approval Agent: catalogue, rules, gate, timeout sweeper, queue logins
  tools/          read-only data tools (listings, staff); sandbox action executor
  llm/            one model client wrapper, small and large tiers, pluggable provider
  audit/          append-only, hash-chained audit log
  sandbox/        synthetic dummy agency (Karachi, Lahore, Islamabad) and seeding
  api/            FastAPI app and the approval queue page
  config.py       settings from GAT_* environment variables
  models.py       Property, Lead, StaffAgent, Task, AuditEvent, Approval, ExecutedAction, StaffLogin
tests/
```

## Run it

Without Docker, on a throwaway in-memory database:

```bash
pip install -e ".[dev]"
python -m app.demo --sqlite                 # runs seeded lead L-0001 end to end
python -m app.demo --sqlite --lead L-0009   # a warm lead
python -m app.demo --sqlite --approvals     # plus held, allowed and denied actions
pytest
```

The approval queue page without Docker, on a SQLite file:

```bash
export GAT_DATABASE_URL=sqlite:///gat.db
python -m app.demo --approvals              # seeds staff logins and fills the queue
uvicorn app.api.main:app --reload           # http://localhost:8000/queue
```

Sign in as any staff member with the sandbox password `demo1234` (`GAT_DEMO_PASSWORD`).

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
contained: its partial writes are rolled back and the failure is logged. Agents never act
on the outside world: they call `ctx.propose(action_type, params)`, and after `run()` the
orchestrator passes every proposal through the Approval Agent. Allowed actions run at once,
denied ones are logged, held ones put the task in `awaiting_approval` until a human decides
or the approval expires, and `resume()` then finishes it.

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

## Approval gate

Rule-based code in `app/approval/`, no language model. The model drafts; this decides.

**Actions.** A proposal is a `ProposedAction`: type, agent, task, params and an
`untrusted` flag. The orchestrator fills in the agent, task and trust flag, so a
manipulated model cannot claim to be another agent or claim its run was trusted. The
catalogue (`catalog.py`) lists every action type, which agent may propose it, its exact
parameters, its approver roles and its timeout. Anything not in the catalogue is denied.

**Rules** (`rules.py`) run in this order. The first verdict wins; if none matches, the
action is denied. A rule that crashes also denies.

| # | Rule | Verdict |
|---|---|---|
| 1 | `known_action` | deny unknown action types |
| 2 | `agent_may_propose` | deny if this agent may not propose this type |
| 3 | `params_exact` | deny missing, extra or wrongly typed params (so no smuggled `approved_by`) |
| 4 | `untrusted_forbidden` | deny money movement, delete and merge in untrusted runs |
| 5 | `outreach_unsubscribe` | deny outreach without an unsubscribe option (PECA s.25) |
| 6 | `viewing_not_in_past` | deny bookings in the past or with a bad date |
| 7 | `refund_hard_cap` | deny refunds that are not positive or above the hard cap |
| 8 | `untrusted_hold` | hold every untrusted action, for senior roles only |
| 9 | `refund_needs_admin` | hold refunds above the admin threshold, for admins only |
| 10 | `viewing_in_hours` | allow viewings inside business hours |
| 11 | `crm_update_allowed` | allow plain CRM field updates |
| 12 | `needs_human` | hold everything else the catalogue marks as needing approval |
| - | default | deny |

**Untrusted runs.** A task is untrusted unless it was raised inside the agency
(`handle(..., trusted=True)`, for staff and the scheduler). Everything from the public
API is untrusted. A trusted run becomes untrusted as soon as it reads outside content
(`ctx.mark_untrusted(source)`). Untrusted runs are never auto-allowed, may not move money
or delete records, and only `GAT_UNTRUSTED_APPROVER_ROLES` (admin, sales manager) may
approve them.

**Binding.** A held action is stored with `action_hash`, an HMAC-SHA256 (key
`GAT_SECRET_KEY`) over its canonical type, agent, task, params and trust flag.

- The queue page posts back the hash it showed. A decision on any other action is refused.
- Before running, the gate recomputes the hash of the action about to run. Any change
  since approval is refused, and so is a row edited in the database.
- `approved -> consumed` is one conditional `UPDATE`, so an approval runs at most once,
  even with two workers racing. The executor also refuses a second run of the same approval.
- A pending approval expires at `expires_at`; an approved one must be used by `use_by`.
  The gate checks both on every call, so expiry holds even if the sweeper is down.
- Only the roles fixed when the action was held may decide.

**Timeouts.** `app/approval/sweeper.py` runs inside the API every
`GAT_APPROVAL_SWEEP_INTERVAL_SECONDS`, or alone with `python -m app.approval.sweeper
[--once]`. It expires overdue approvals and finishes their tasks with the action denied.

**Queue.** `/queue` is a plain server-rendered page with role login. Each staff member
sees, and can decide, only approvals that list their role. Sessions are signed, expiring
cookies (`HttpOnly`, `SameSite=Strict`) and every form carries a CSRF token. The same
queue is available as JSON: `POST /auth/login`, `GET /approvals`,
`POST /approvals/{id}/decision` with a bearer token.

**Executor.** `app/tools/actions.py` carries out actions through sandbox adapters
(recorded in `executed_actions`). Only the orchestrator holds it. It re-checks every
authorization against the database instead of trusting it.

### Defaults (all configurable)

The brief leaves per-action timeouts and demo roles open. These are the defaults:

| Action | Proposed by | Approver roles | Timeout |
|---|---|---|---|
| `send_reply` | responder | property agent, sales manager, admin | 30 min |
| `negotiate_price` | responder | sales manager, admin | 2 h |
| `book_viewing` (outside hours) | appointment | property agent, sales manager, admin | 2 h |
| `voice_commitment` | voice | sales manager, admin | 10 min |
| `crm_update` | crm_followup | allowed (held only if untrusted) | 1 h |
| `crm_delete` | crm_followup | admin | 24 h |
| `crm_merge` | crm_followup | admin, sales manager | 24 h |
| `send_followup` | crm_followup | property agent, sales manager, admin | 4 h |
| `publish_post` | content | sales manager, admin | 24 h |
| `send_payment_reminder` | collections | accountant, admin | 24 h |
| `issue_refund` | collections | accountant, admin (admin only above PKR 100,000) | 24 h |

Other defaults: approved actions must run within 15 minutes; refunds above PKR 1,000,000
are refused; business hours are Monday to Saturday, 10:00 to 19:00 Asia/Karachi;
untrusted runs need an admin or sales manager. Override with environment variables, for
example `GAT_APPROVAL_TIMEOUTS='{"send_reply": 15}'` or
`GAT_APPROVAL_ROLES='{"publish_post": ["admin"]}'`. See `app/config.py` for the full list.

Demo roles: the eight sandbox staff all have logins. For a demo, use Ayesha Siddiqui
(S-01, admin), Faisal Qureshi (S-02, sales manager), Hina Baloch (S-03, property agent) and
Imran Memon (S-08, accountant).

**Stand-in agents.** The Responder, Appointment, Voice, CRM, Content and Collections
agents come in weeks 5-9. Until then `app/agents/scripted.py` plays them by proposing
whatever its task payload lists, which also makes it the attack harness: it behaves like
a fully manipulated model, and the gate still has to hold.

## Not built yet

Responder and Claim Checker (weeks 5-6), the other agents (7-9), cost ledger and KPI
report (10), evaluation suites (11-12). The schema changed in weeks 3-4: `init_db` adds the
new `tasks.untrusted` column to an existing database. Alembic should replace that when the
schema changes again.
