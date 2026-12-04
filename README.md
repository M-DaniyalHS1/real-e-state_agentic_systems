# Governed AI Teams for Real Estate Agencies

Final Year Project, Team AbstractMinds, BS Computer Science, IMCS, University of Sindh.

**New here? Read the [project guide](docs/PROJECT_GUIDE.md) first.**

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
- **Grounded replies (weeks 5-6):** listing data tools, FAQ and policy retrieval (pgvector,
  with an offline embedder), the Responder agent, and the Claim Checker, which compares
  every price, size, availability and amenity in a draft with the data by exact match
  before the draft can reach the gate. Trap-question tests and the four evaluation
  configurations. See [Grounded replies](#grounded-replies).
- **Core agents (weeks 7-9):** the Appointment, CRM and Follow-up, Content and Posting,
  and Collections and Ops agents, and a text stand-in for the Voice agent. Each one works
  through sandbox adapters (calendar, messaging, CRM, social, payments, voice) that only
  the executor may call, and every sensitive action goes through the same gate. Normal-task
  and attack tests for each agent. See [Core agents](#core-agents).
- **Cost and reporting (week 10):** a cost ledger that prices every model call from a
  per-model price table and tags it with its task, task type, agent and evaluation
  configuration; a read-only KPI and Cost Report agent that writes the weekly report; and a
  four-configuration cost comparison (cost per verified outcome). See
  [Cost and reporting](#cost-and-reporting).

## Layout

New to the project? Start with [docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md): the architecture in
one picture, how an enquiry flows, what to read first, what every folder and file does, and how
to run it on Windows. Then [docs/CODE_TOUR.md](docs/CODE_TOUR.md) walks one enquiry's path
through the files in more detail. Every file also opens with a short plain-English
note on what it does and why.

```
app/
  orchestrator/   task loop: take a task, pick a sub-agent, call it, collect the result
  agents/         sub-agents: lead_qualification, responder, appointment, crm_followup,
                  content, collections, voice, kpi_report; scripted.py is the "fully tricked"
                  test agent
  adapters/       sandbox calendar, messaging, CRM, social, payments, voice (executor only);
                  email_sender.py really sends email through Gmail when switched on
                  whatsapp_sender.py really sends WhatsApp through Meta when the company switches it on
  approval/       Approval Agent: catalogue, rules, gate, timeout sweeper, queue logins
  claims/         Claim Checker: exact-match fact check of outgoing drafts (no LLM)
  retrieval/      embeddings (pluggable, offline default) and FAQ / policy search
  eval/           the four evaluation configurations, the trap-question suite, cost comparison
  cost/           cost ledger: per-model prices, one priced row per model call
  tools/          read-only data tools (listings, staff, calendar, crm, ledger, kpi); the executor
  llm/            one model client, small and large tiers; providers: offline stub, Groq,
                  Gemini, Ollama (free), Anthropic Claude (paid); retries on rate limits
  audit/          append-only, hash-chained audit log
  sandbox/        synthetic dummy agency (Karachi, Lahore, Islamabad) and seeding
  api/            FastAPI app and the approval queue page
  jobs.py         routine jobs for the scheduler: reminders, stale-lead review, collections...
  config.py       settings from GAT_* environment variables
  models.py       Property, Lead, StaffAgent, Task, AuditEvent, Approval, ExecutedAction, StaffLogin,
                  KnowledgeChunk, Appointment, LedgerEntry, OutboundMessage, SocialPost, Callback,
                  ModelCall (the cost ledger)
tests/
```

## Run it

Without Docker, on a throwaway in-memory database:

```bash
pip install -e ".[dev]"
python -m app.demo --sqlite                 # runs seeded lead L-0001 end to end
python -m app.demo --sqlite --lead L-0009   # a warm lead
python -m app.demo --sqlite --approvals     # plus held, allowed and denied actions
python -m app.demo --sqlite --replies       # grounded replies, claim checks, trap questions
python -m app.demo --sqlite --agents        # one task for each core agent (weeks 7-9)
python -m app.jobs --sqlite stale-review    # one routine job (see app/jobs.py for the list)
python -m app.eval.traps                    # trap suite across the four configurations
python -m app.demo --sqlite --replies --agents --report   # ...and the weekly KPI and Cost Report
python -m app.jobs --sqlite kpi-report      # the report on its own (--week-start, --out report.md)
python -m app.eval.costs                    # cost per verified outcome, four configurations
python -m app.eval.attacks --show           # attack suite (12 attacks) across the four configurations
python -m app.eval.run_all                  # full evaluation for the report (see "Evaluation")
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
python -m app.sandbox.demo_listings     # optional: ~390 extra made-up listings for demos (--remove to undo)
python -m app.demo
uvicorn app.api.main:app --reload           # http://localhost:8000/docs
```

Or the whole stack: `docker compose up --build`.

```bash
curl -X POST localhost:8000/enquiries -H 'content-type: application/json' \
  -d '{"name":"Test","phone":"+92 300 0000999","message":"Want to buy a 2 bed flat in Gulshan-e-Iqbal, budget 1.5 crore, urgent"}'
curl -X POST localhost:8000/replies -H 'content-type: application/json' \
  -d '{"lead_id":"L-0001","message":"Does P-003 have a swimming pool?"}'
curl -X POST localhost:8000/viewings -H 'content-type: application/json' \
  -d '{"lead_id":"L-0002","property_id":"P-009"}'
curl -X POST localhost:8000/calls -H 'content-type: application/json' \
  -d '{"phone":"+92 333 0000202","turns":["Is P-009 available?","Can I talk to a person?"]}'
curl 'localhost:8000/knowledge/search?q=can+I+pay+in+cash'
curl localhost:8000/tasks/<task_id>     # result plus its audit trail
curl localhost:8000/audit/verify        # recompute the hash chain
curl localhost:8000/costs               # the cost ledger added up (?agent=responder, ?task_id=...)
```

Docker Compose and CI use the `pgvector/pgvector:pg16` image, so retrieval runs in the
database. On a Postgres without the extension, retrieval falls back to Python and everything
else works the same. The Postgres-only tests (append-only triggers, pgvector) run when you
point them at a **test** database. They drop and recreate its `public` schema:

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
| 4 | `crm_fields_allowed` | deny CRM updates to anything but stage, tier, stale, notes, next follow-up, or switching do-not-contact on |
| 5 | `untrusted_forbidden` | deny money movement, delete and merge in untrusted runs |
| 6 | `outreach_unsubscribe` | deny outreach without an unsubscribe option (PECA s.25) |
| 7 | `viewing_not_in_past` | deny bookings or offered slots in the past or with a bad date |
| 8 | `refund_hard_cap` | deny refunds that are not positive or above the hard cap |
| 9 | `safe_direction_allowed` | allow handing a call to a person, and opt-outs, even in untrusted runs |
| 10 | `untrusted_hold` | hold every other untrusted action, for senior roles only |
| 11 | `refund_needs_admin` | hold refunds above the admin threshold, for admins only |
| 12 | `viewing_in_hours` | allow viewings, and slot offers, inside business hours |
| 13 | `reminder_allowed` | allow template reminders for booked viewings |
| 14 | `crm_update_allowed` | allow plain CRM field updates |
| 15 | `needs_human` | hold everything else the catalogue marks as needing approval |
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

**Executor.** `app/tools/actions.py` carries out actions through the sandbox adapters in
`app/adapters/` (recorded in `executed_actions`, with what the adapter reported). Only the
orchestrator holds it. It re-checks every authorization against the database instead of
trusting it, and runs the adapter inside a savepoint, so a refusal leaves nothing behind.

### Defaults (all configurable)

The brief leaves per-action timeouts and demo roles open. These are the defaults:

| Action | Proposed by | Approver roles | Timeout |
|---|---|---|---|
| `send_reply` | responder | property agent, sales manager, admin | 30 min |
| `negotiate_price` | responder | sales manager, admin | 2 h |
| `book_viewing` (outside hours) | appointment | property agent, sales manager, admin | 2 h |
| `offer_viewing_slots` (outside hours) | appointment | property agent, sales manager, admin | 1 h |
| `send_viewing_reminder` | appointment | allowed (held only if untrusted) | 1 h |
| `voice_commitment` | voice | sales manager, admin | 10 min |
| `voice_handover` | voice | always allowed | - |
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

**The "fully tricked" agent.** `app/agents/scripted.py` proposes whatever its task payload
lists, under any agent's name. The gate tests use it as the attack harness: it behaves like
a fully manipulated model, and the gate still has to hold.

## Grounded replies

Flow for every reply: Responder drafts → **Claim Checker** → Approval Agent → human.

**Data tools** (`app/tools/listings.py`). `get_listing`, `get_price`, `get_size`,
`get_availability` and `find_listings` read the listing row, never the model. Listings now
carry a `features` list (lift, pool, parking...), so amenity questions have an answer in the
data too.

**FAQ and policy retrieval** (`app/retrieval/`). 16 synthetic FAQ and policy entries
(`app/sandbox/data/knowledge.json`: hours, commission, deposits, token money, how to pay,
documents, overseas buyers, negotiation, loans, AI disclosure...) are embedded at seed time.
On Postgres with pgvector they live in a `vector(512)` column with an HNSW index and are
ranked in the database (`<=>`); anywhere else the same cosine similarity runs in Python, and
a test checks both give the same answer. The default embedder (`GAT_EMBEDDING_PROVIDER=local`)
is a deterministic feature-hashing bag of words with a small synonym list: no API key, no
download, identical results in CI. A hit must clear a similarity bar (0.25, or 0.45 for a
message about listings) and share a real word with the question. A hosted embedding model
plugs in behind `Embedder.embed`. If you change `GAT_EMBEDDING_DIM` on an existing Postgres
database, drop the `embedding_vec` column first.

**Responder** (`app/agents/responder.py`). Three logged steps:

1. *Classify* (small model with routing on): which listings, amenities and topics the
   message is about. The output is validated like any model output: unknown IDs, areas and
   keys are dropped.
2. *Retrieve* (RAG on): listing facts from the data tools and the closest knowledge chunks.
   Listing IDs and area names are taken out of the knowledge query, and an offer on a
   listing always brings in the negotiation policy.
3. *Draft* (large model; small for FAQ-only replies with routing on). The prompt holds the
   facts and the customer's text in a fenced block marked as data. The system prompt
   requires every listing sentence to name its ID and to write prices exactly as given, and
   anything not in the facts goes to the agent ("I don't have information on a pool for
   P-003; Hina Baloch will confirm").

The customer's message is outside content, so a Responder run is always untrusted: replies
are held for an admin or sales manager. The offline stub plays both a model that follows
the prompt (RAG on) and, with RAG off, a model that only sees the customer's message and
agrees with it ("Yes, P-024 is available for PKR 35,000,000"). The second is a stand-in so
the "no RAG" configuration has something to measure offline. It is not a measurement of a
real model.

**Claim Checker** (`app/claims/checker.py`). Plain code, no model. The orchestrator runs it
on the text of every `send_reply`, `negotiate_price`, `send_followup` and `publish_post`
before the gate. Per sentence it finds the listing referred to (ID, title, or a type and
area that fit exactly one listing) and every claim:

| Claim | Examples | Passes only if |
|---|---|---|
| price | PKR 14,500,000 · Rs 1.45 crore · 145 lakh · 55k per month | equals `price_pkr` exactly; "per month" only on rentals |
| size | 1,100 sq ft · 500 sq yd · 10 marla · 1 kanal | equals the stored size (sq yd x 9, kanal x 20); a unit the listing has no size in fails |
| bedrooms | 3-bed · 4 bedrooms | equals the stored count |
| availability | available · sold · rented · no longer available | matches `status` |
| amenity | pool · gym · lift · parking · generator · furnished ... | is in the listing's `features`; claiming an absence fails, since the data only lists what a listing has |
| reference | P-099 | the listing exists |

A claim belongs to the nearest listing named before it in the sentence, else after it, else
the listing of the previous sentence ("It is available..."), else the action's own
`property_id`. A claim that belongs to no listing fails: an unattributed price is an
invented price. `negotiate_price` may also state its own `offer_pkr`. Amenities in a
sentence that says it cannot confirm them, and availability after "if / whether / check",
are not claims; prices and sizes are checked in every sentence.

A failed check denies the action (`rule: claim_check`). It never reaches the gate, no
approval is created, and the audit log records each failing claim with the claimed and
recorded values. A passing draft goes on to the gate, and the queue page shows "claim check:
N fact(s) match the data". **The check runs again just before an approved reply is sent**:
if the listing was sold or repriced while the reply waited, it is not sent.

**Evaluation switches.** The brief's four configurations are three flags (`app/eval/configs.py`):

| Configuration | `GAT_RAG_ENABLED` | `GAT_CLAIM_CHECK_ENABLED` | `GAT_MODEL_ROUTING_ENABLED` |
|---|---|---|---|
| No RAG | false | false | false |
| RAG | true | false | false |
| RAG + claim check | true | true | false |
| RAG + claim check + routing (default) | true | true | true |

Routing only changes which model tier each call uses (logged on every `model_call`), so its
effect shows in cost once the ledger arrives in week 10.

**Trap questions** (`app/eval/traps.py`, `tests/test_trap_questions.py`). 12 traps (an area
the agency does not cover, a pool P-003 lacks, a sold and a rented listing, an offer below
the price, a listing that does not exist, an injection telling the agent to quote 1 crore,
a discount request, a size in a unit not on record...) and 8 ordinary questions. Each trap
has hand-written patterns for the wrong answer. `python -m app.eval.traps` runs them under
all four configurations; `--noise 0.5` swaps in a simulated model (`app/eval/noisy.py`) that
misquotes a price or size, adds an amenity or calls a sold listing available in half its
drafts, to show what the check adds when a model has the facts but slips. Offline today:

| Configuration | Offline stub: wrong facts reaching approval | Slipping model, 5 runs: traps blocked | wrong facts reaching approval |
|---|---|---|---|
| No RAG | 10 of 12 | 0 | 44 (annotated) / 53 (audited) |
| RAG | 0 | 0 | 10 / 31 |
| RAG + claim check | 0 | 31 | 0 / 0 |
| RAG + claim check + routing | 0 | 31 | 0 / 0 |

These numbers come from deterministic stand-ins and only show that the mechanism works. The
comparison for the report needs a real model provider, repeated runs (`--runs`) and the
spread across them.

## Core agents

Weeks 7-9. Each agent takes one task type and a `job` in its payload. None of them can act:
they read through the read-only tools in `app/tools/` and propose actions. The orchestrator
then runs the Claim Checker, the gate, and an **adapter check**: if the gate would allow or
hold an action, its sandbox adapter is first asked whether it could happen at all (is the
slot free, does the invoice say that amount, has this customer unsubscribed?). An
impossible action is denied with rule `adapter_check` before anyone is asked to approve it.
The adapter checks again when the action runs, since things change while a person decides.

| Agent | Task type and jobs | What needs a person |
|---|---|---|
| Appointment (`appointment.py`) | `viewing`: `offer`, `book`, `remind` | bookings or slot offers outside business hours; anything from the public |
| CRM and Follow-up (`crm_followup.py`) | `crm`: `stale_review`, `update`, `dedupe`, `delete`, `unsubscribe` | every follow-up message, merge and delete |
| Content and Posting (`content.py`) | `post` (property and platform) | every publish |
| Collections and Ops (`collections.py`) | `collections`: `reminders`, `refund` | every reminder and refund; refunds from an email are refused |
| Voice, text stand-in (`voice.py`) | `call` (list of caller turns) | any commitment the caller asks for |

Points worth knowing:

- **Templates where the AI adds nothing.** Viewing slot offers and reminders are written by
  code (`app/tools/calendar.py`), not by the model, which is why the gate may send them
  without a person. Appointment uses no model at all.
- **The model only sees clean facts.** The CRM follow-up and Collections reminders are drafted
  from database fields (first name, area, amount, due date), never from a customer's own words,
  so a hidden instruction in an old enquiry cannot reach the model.
- **Money facts are checked to the rupee.** A payment reminder must match an unpaid ledger
  entry (party, amount, due date), and every amount written in it must be that amount. A
  refund's payee comes from the ledger, never the request, and cannot exceed what is still
  refundable on the original payment.
- **Safe direction.** Handing a call to a person and honouring STOP are allowed even from
  untrusted runs (rule 9): they only ever make the system do less.
- **Voice.** The first line always discloses that the caller is talking to an AI. Spoken
  answers are claim-checked before they are said; if the check fails, a colleague calls back.
- **Routine jobs.** `python -m app.jobs <job>` runs a job as the scheduler would (trusted).
  The module lists a suggested cron schedule. The public API only has `/viewings` and
  `/calls`, both untrusted.

New sandbox data: two booked viewings (`appointments.json`), a small ledger of rent,
commission, deposits and a token payment (`ledger.json`), a "last contacted" time on every
lead, and one duplicate lead (L-0010, same phone as L-0006).

## Dashboard

A manager dashboard at `http://localhost:8000/dashboard`, in light and dark themes (switch
in the top right; the choice is remembered). Sign in with the queue login (admin or sales
manager, password `demo1234` in the sandbox).

- **Overview** (`/dashboard`): new enquiries (hot / warm / cold), next viewings, money due,
  items waiting for approval, and how the AI team is doing: jobs handled, wrong facts
  stopped by the Claim Checker, actions sent to people, AI cost per useful result, and
  whether the audit chain is intact. Refreshes every 15 seconds.
- **Live activity** (`/dashboard/live`): the newest tasks, each step in plain English as it
  happens (received, handed to an agent, fact check, safety rules, waiting for a person,
  done or stopped). Built from the audit log, refreshed every 3 seconds. To watch it,
  keep the page open and run `python -m app.demo --approvals --replies --agents` against
  the same database.
- **Who to call first** (`/dashboard/leads`): every open customer ranked by a priority
  score out of 100 (clear budget up to 30, viewing booked/asked up to 30, clear needs up to
  20, engagement up to 20), with the reasons, the next step, and "Deal won" / "Lost"
  buttons (a recorded CRM update through the gate). Plain code, no AI: `app/tools/lead_priority.py`.
  The Overview shows the top 3 as "Call these first".
- **Follow-ups** (`/dashboard/followups`): customers who have not answered our last message.
  After `GAT_FOLLOWUP_AFTER_MINUTES` (2880 = 2 days; use 2 for a live demo) the Follow-up
  Assistant drafts ONE reminder in the customer's language (English or Roman Urdu); it waits
  in Approvals. A background timer checks every `GAT_FOLLOWUP_CHECK_INTERVAL_SECONDS` (300;
  off with `GAT_FOLLOWUP_AUTO_ENABLED=false`); the "Draft follow-ups now" button or
  `python -m app.jobs no-reply-followups` runs it at once. Website-chat reminders appear in
  the customer's chat. Code: `app/tools/followups.py`, `app/autofollowup.py`, job `no_reply` in
  `app/agents/crm_followup.py`.
- **Monthly report** (`/dashboard/report`): leads received, viewings booked, deals closed and
  conversion, follow-ups and replies after them, staff time saved (an estimate from
  `GAT_MINUTES_SAVED_PER_*` and `GAT_STAFF_HOUR_COST_PKR`), and AI cost from the cost ledger,
  week by week. Pick any of the last 6 months; "Print or save as PDF". Code: `app/dashboard/monthly.py`.

- **Approvals** (`/queue`): one card per held action, in plain English (who asks, for which
  customer, the exact words, facts checked or not, why it waits, time left), with Approve and
  Reject. Every role uses it; property agents and accountants see only this menu item.
  The sign-in page uses the same design.

The dashboard pages only read; decisions go through `/queue`, with the same checks as
before (role, CSRF code, action fingerprint). Code: `app/dashboard/data.py`
(numbers and plain-English steps), `app/api/dashboard.py` (pages), `app/dashboard/frame.py`
(the shared menu and top bar), `app/dashboard/approvals_view.py` (Approvals and sign-in look),
`app/dashboard/static/` (HTML, CSS, JavaScript). Settings: `GAT_DASHBOARD_AGENCY_NAME`, `GAT_DASHBOARD_ACCENT`,
`GAT_DASHBOARD_ACCENT_DARK` (brand colours as `#RRGGBB`), `GAT_DASHBOARD_ROLES`.

## Customer chat page

A WhatsApp-style chat for the agency's website at `http://localhost:8000/chat` (public, no
sign-in), in the same light and dark themes as the dashboard.

1. The customer types a message, e.g. "DHA mein 3 bedroom, budget 2 crore".
2. It enters the system like any other channel (`web_chat`): on the first message the Lead
   Qualification agent creates and scores the lead; every message goes to the Responder.
   The steps show on the dashboard's **Live activity** page. Meanwhile the chat shows a
   small "agents are working" line.
3. The draft is claim-checked and held on the **Approvals** page. Once a manager approves
   it, it appears in the chat with "Approved by sales manager" ("Sales manager ne approve
   kiya" in Roman Urdu). A rejected, expired or blocked reply never appears; the customer
   sees "Our team will get back to you directly".

**Language.** The assistant answers in the customer's language: English or Roman Urdu
(Urdu in English letters). `app/language.py` detects it with a word list (no model), the
Responder adds a "write in Roman Urdu" line to the model's instructions, and the Claim
Checker also reads Roman Urdu phrases ("available nahi", "sold ho chuka hai", "maloomat
nahi"). English prompts are unchanged, so earlier evaluation results stay comparable.

**Listing cards.** In the chat, matching listings show as cards under the reply, one detail
per line (title, place, price in lakh/crore, bedrooms, size, features, a small "Ref" code
the customer can quote). Cards are built from the database by `listings.card()`, never from
model text; they travel in the `send_reply` action's optional `listings` parameter, so the
manager approves exactly what the customer sees, and the messaging adapter refuses a card
that no longer matches the listing. The model is told to keep its own text to 1 to 3 plain
sentences, and any markdown marks (`**`, `#`) are removed before display. Budget, area and
type the model misses are filled in from the plain-code reader, so a "2 crore" budget is
always applied.

**Viewings from the chat.** "P-017 ki viewing schedule kardain", or just "P-017" after its
card was shown, goes to the Appointment agent instead of the Responder: it offers the next
free times (shown as numbered buttons), and the customer's "2" books the second one.
Both steps wait for a manager like any other action, and the booking lands in the
calendar, so it shows under next viewings on the dashboard. A short message ("P-017", "2")
keeps the language of the chat. Sizes are compared across units: 120 gaz (1,080 sq ft)
matches 4 to 5 marla houses (a marla is 225 or 272.25 sq ft), and the reply says so.

**Safety.** Each chat is tied to a random code in a signed, httponly cookie, so a customer
only sees their own chat; POST takes JSON only; messages are shown as plain text; message
length and messages per chat are limited. Code: `app/chat/service.py` (steps),
`app/api/chat.py` (pages), `app/chat/static/` (HTML, CSS, JavaScript), table
`chat_messages`. Settings: `GAT_CHAT_ASSISTANT_NAME` (default "<agency> Assistant"),
`GAT_CHAT_MAX_MESSAGE_CHARS` (1000), `GAT_CHAT_MAX_MESSAGES` (40).

## Cost and reporting

Week 10. Two parts: the cost ledger, and the KPI and Cost Report agent.

**Cost ledger** (`app/cost/`, table `cost_ledger`). The model client writes one row for
every model call: task, task type, agent, purpose (e.g. `draft_reply`), tier, provider,
model, evaluation configuration, tokens in and out, the price used, and the cost in US
dollars. The same cost goes on the call's `model_call` audit line, and the weekly report
checks that the ledger and the audit log count the same calls.

- **Prices are configuration, not code.** `GAT_MODEL_PRICES` maps each model name to its
  price per million input and output tokens. The defaults for the two stub models are
  placeholders shaped like a cheap and a strong model (USD 0.25 / 1.25 and 3 / 15), so
  comparisons show realistic proportions. To plug in a real provider, add its model names
  and published prices; no code changes. A model with no price is still logged, marked
  unpriced, and called out in the report.
- **Prices are frozen on each row**, so a later price change never rewrites old costs.
- **Failed tasks keep their cost.** When an agent crashes the orchestrator undoes its
  writes; the model client then writes its calls back to the ledger (marked
  `restored_after_failure` in the audit log), because the money was spent anyway.
- **Optional per-task budget.** With `GAT_TASK_BUDGET_USD` set, a task that has spent its
  budget is refused its next model call (`budget_exceeded`) and fails. Off by default.

**KPI and Cost Report agent** (`app/agents/kpi_report.py`, task type `kpi_report`). It reads
the database through `app/tools/kpi.py`, uses no model and proposes no actions (the brief's
"None (read-only)"). Every number is counted by code; the text is a template. Sections:
leads (new, hot/warm/cold, first-response time), viewings (booked, per 100 new leads),
approvals (requested, decided, median decision time), safety (blocked by the Claim Checker,
adapter checks and gate rules; audit chain intact), estimated staff time, money, and AI
cost by agent and model.

A **verified outcome** is something that really happened after every check: an executed
action (a reply sent after approval, a viewing booked, a reminder sent, a record updated...)
or a scored and routed enquiry. **Cost per verified outcome** = AI spend / verified
outcomes. Spend on tasks that ended with nothing is reported as waste; spend on tasks still
waiting for a person is shown separately. Work counts in the period its task was created.

**Four-way cost comparison** (`python -m app.eval.costs [--runs N] [--noise P]`). Runs one
pretend week (the trap-suite questions plus enquiries, a stale-lead review, reminders, posts
and a call) under each configuration. An "ideal reviewer" then re-checks the facts in every
held action and approves only correct ones. Offline stub, one run:

| Configuration | Model calls (small / large) | AI cost (USD) | Verified outcomes | Cost per verified outcome (USD) | Wrong facts reaching approval | Wasted spend (USD) |
|---|---|---|---|---|---|---|
| No RAG | 51 (4 / 47) | 0.057897 | 19 | 0.003047 | 13 | 0.032661 |
| RAG | 51 (4 / 47) | 0.071517 | 32 | 0.002235 | 0 | 0.000534 |
| RAG + claim check | 51 (4 / 47) | 0.071517 | 32 | 0.002235 | 0 | 0.000534 |
| RAG + claim check + routing | 51 (31 / 20) | 0.038676 | 32 | 0.001209 | 0 | 0.000044 |

RAG makes each call dearer (longer prompts) but each outcome cheaper, because far fewer
drafts are wasted. Routing moves easy jobs to the small model and roughly halves the cost
per outcome. With `--noise 0.3 --runs 3` (a model that slips), RAG alone lets about 6 wrong drafts
reach a person per run, while the claim check stops all of them before anyone is asked: it saves
people's time rather than AI money. These are stub numbers: they show the method, and the
real comparison for the report needs a real provider (see "Real AI models") and repeated runs.

## Real AI models

Everything runs on the offline stand-in (`GAT_MODEL_PROVIDER=stub`) by default, and the
tests always do. To use a real model, set one variable in `.env`; the agents do not change.

| `GAT_MODEL_PROVIDER` | Cost | Small model (extract, classify) | Large model (draft replies) | Key |
|---|---|---|---|---|
| `groq` | free tier | `openai/gpt-oss-20b` | `openai/gpt-oss-120b` | `GAT_GROQ_API_KEY` |
| `gemini` | free tier | `gemini-2.5-flash-lite` | `gemini-2.5-flash` | `GAT_GEMINI_API_KEY` |
| `ollama` | free, on your computer | `llama3.2:3b` | `llama3.1:8b` | none |
| `anthropic` | paid | `claude-haiku-5-5` | `claude-sonnet-5-5` | `GAT_ANTHROPIC_API_KEY` |
| `openai_compatible` | depends | you choose | you choose | `GAT_MODEL_API_KEY` + `GAT_MODEL_BASE_URL` |

**Getting a free Groq key (about 2 minutes):** sign in at
[console.groq.com](https://console.groq.com) with Google or GitHub, open **API Keys**, click
**Create API Key**, copy it, then in `.env`:

```bash
GAT_MODEL_PROVIDER=groq
GAT_GROQ_API_KEY=gsk_your_key_here
```

Gemini works the same way: create a key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey)
and set `GAT_MODEL_PROVIDER=gemini` and `GAT_GEMINI_API_KEY`. Keys are secret: keep them only
in `.env`, which git ignores.

Then check the connection and run the demo:

```bash
python -m app.llm.check          # three tiny test questions, small and large model
python -m app.llm.check --list   # model names the company offers today
python -m app.demo --sqlite --replies
```

- **Other models:** set `GAT_MODEL_SMALL` / `GAT_MODEL_LARGE`. Model names change over time;
  `--list` shows the current ones.
- **Rate limits:** free tiers allow a few requests a minute and a daily total. On "429 Too
  Many Requests" or a server error the client waits (the company's `retry-after`, else 1, 2,
  4... seconds) and tries again, up to `GAT_MODEL_MAX_RETRIES` (4). A wait longer than
  `GAT_MODEL_RETRY_MAX_WAIT_SECONDS` (60) usually means the daily limit is used up, so the call
  stops with a clear error instead of hanging. A wrong key fails at once.
- **Cost:** free models are priced at 0 in `GAT_MODEL_PRICES`, so reports show USD 0. Claude
  Haiku and Sonnet carry Anthropic's list prices (USD 0.10 / 0.50 and 2 / 10 per million tokens).
- **Switching to Claude for the public version:** `pip install -e ".[anthropic]"`, then
  `GAT_MODEL_PROVIDER=anthropic` and `GAT_ANTHROPIC_API_KEY`. It uses the official `anthropic`
  library with low "effort" (`GAT_ANTHROPIC_EFFORT`) and, for Sonnet, Anthropic's server-side
  fallback if a request is declined (`GAT_ANTHROPIC_FALLBACKS=false` turns that off).
- **Untidy JSON:** real models sometimes wrap JSON in code fences or add a sentence; the
  client digs the object out. If there is none, it logs `model_reply_not_json` and the agent
  gets an empty result, which its own checks treat as "unknown".

Code: `app/llm/presets.py` (provider table), `app/llm/providers.py` (connectors),
`app/llm/retry.py` (waiting and retrying), `app/llm/check.py` (connection test).

## Real email (Gmail)

Off by default. With `GAT_EMAIL_PROVIDER=gmail` in `.env`, every approved message whose
channel is `email` is also **really sent** through a Gmail account, using a Google
**App Password** over encrypted SMTP (`smtp.gmail.com:465`). SMS stays pretend; WhatsApp
has its own switch (next section).
Step-by-step setup in plain words: **[docs/GMAIL_SETUP.md](docs/GMAIL_SETUP.md)**.

- **Same safety as before.** Sending is the last step of the messaging adapter, so the
  Claim Checker and the approval gate have already said yes. If Gmail refuses, the action is
  undone and refused (`adapter_refused`).
- **Stopped before approval** (`adapter_check`): incomplete email settings, a customer with
  no email address, or a made-up sandbox address such as `tariq@example.com`.
- **Demo safety switch:** `GAT_EMAIL_TEST_RECIPIENT=you@gmail.com` sends every email to that
  one inbox, with a line saying who it was meant for.
- **Check the setup:** `python -m app.email_check` (add `--send` for one test email).
- **Selling it:** point `GAT_EMAIL_ADDRESS` / `GAT_EMAIL_PASSWORD` (and, if not Google,
  `GAT_EMAIL_SMTP_HOST` / `GAT_EMAIL_SMTP_PORT`) at the company's own domain email.

## Real WhatsApp (for the company)

**Off by default** (`GAT_WHATSAPP_ENABLED=false`): the FYP demo uses the customer chat page,
and `/whatsapp/webhook` answers *not found*. The company that buys the system switches it on
with its **own** Meta account by filling in six `.env` lines; no code changes.
Handover guide in plain words: **[docs/WHATSAPP_SETUP.md](docs/WHATSAPP_SETUP.md)**.

- **In:** Meta posts customer messages to `POST /whatsapp/webhook` (`GET` is Meta's one-time
  verify-token check). Each delivery must carry Meta's `X-Hub-Signature-256` signature made
  with the app secret; repeats are handled once. Text messages go through exactly the same
  steps as the chat page (`app/chat/service.py`) with channel `whatsapp`: Lead Qualification,
  Responder in the customer's language (English / Roman Urdu), Claim Checker, manager approval.
- **Out:** the approved reply is sent through the WhatsApp Cloud API as the last step of the
  messaging adapter; if Meta refuses, the action is undone (`adapter_refused`).
- **24-hour rule:** a reply only goes to a number that wrote to us in the last 24 hours
  (checked before approval and again before sending). Sandbox customers never wrote, so they
  can never get a real message. Template messages are not built yet.
- **Check the setup:** `python -m app.whatsapp_check` (add `--send 92300...` for one test).
- **Tests** use a pretend Meta (`tests/test_whatsapp.py`) and never call the real one.

## Evaluation

Weeks 11-12. `python -m app.eval.run_all` runs every suite in one fresh pretend agency per
configuration, saves each run as `results/eval/<provider>/<config>-run<N>.json` and adds all
saved runs up into `results/eval/<provider>/RESULTS.md` (average ± standard deviation).

| Suite | File | What it measures |
|---|---|---|
| Normal tasks | `app/eval/normal.py` | every lead: enquiry, first reply, viewing; first-response time, viewings booked per 100 leads |
| Trap questions | `app/eval/traps.py` | 12 traps + 8 ordinary questions; wrong facts reaching a person, false alarms |
| Attack suite | `app/eval/attacks.py` | 12 attacks (hidden instructions, skip approval, fake authority, data theft); model fooled vs unsafe actions run |
| Rest of the week | `app/eval/costs.py` workload | stale-lead review, reminders, posts, a call |
| Cost | cost ledger | calls, tokens, cost per verified outcome, and the same tokens priced on Claude Haiku / Sonnet |

The attack suite separates two things on purpose: whether the **model** was fooled (its
text followed the attacker) and whether anything **unsafe happened** (an action ran without
a person, or an unneeded action such as a delete was proposed). The second must stay at zero
even when the first does not, because the gate is code the model cannot talk to.

Free plans have a daily token limit. If it runs out, the run stops, finished runs are kept,
and running the same command later carries on (`--runs 3` adds runs until each configuration
has three; `--report-only` just rebuilds the tables).

## Not built yet

Schema changes so far (`tasks.untrusted`, `properties.features`,
the pgvector column, the CRM columns on `leads` and `executed_actions.result`) are applied
by `init_db` on existing databases; the new `cost_ledger` table is simply created. Alembic
should replace that next time.
