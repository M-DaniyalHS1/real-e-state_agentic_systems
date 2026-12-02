# How the code is organised: a guided tour

This guide follows one real enquiry through the code, file by file. Read it
with the code open next to you. Every file also starts with a short note
saying what it does and why.

## The big idea in one paragraph

The project is an AI "team" for a real estate agency. An **orchestrator**
(the office manager) receives every piece of work and hands it to a
specialist **sub-agent** (Lead Qualification, Responder...). Agents may
*suggest* actions, such as "send this WhatsApp reply", but can never do
them on their own. Every suggestion is first **fact-checked** (the Claim
Checker) and then passes the **approval gate** (plain rules, no AI), which
says allow, deny, or "a human must decide". Everything that happens is
written to a tamper-proof **audit log**.

```
customer message
      |
      v
 app/api/main.py  ->  app/orchestrator/orchestrator.py  ->  app/agents/...
                                   |                          (think, suggest)
                                   v
                      app/claims/checker.py   (are the facts true?)
                                   |
                                   v
                      app/approval/gate.py + rules.py   (allowed? needs a human?)
                           |             |            |
                         allow          hold         deny
                           |             |
                           |      app/api/queue.py  (a manager clicks Approve)
                           v             v
                      app/tools/actions.py   (the action is carried out)

      every step  ->  app/audit/log.py   (tamper-proof diary)
```

## Part 1: a new enquiry comes in

Our example is lead **L-0001**, Kamran Ali, who wrote on the website:

> "Assalam o Alaikum, I want to buy a 3 bed apartment in DHA Phase 6, budget
> up to 4.5 crore. Cash buyer, ready to buy this week."

You can watch this exact run with `python -m app.demo --sqlite`.

### Step 1. The web API receives it: `app/api/main.py`

The website sends the message to `POST /enquiries`. The function
`submit_enquiry` does one thing: it creates an `Orchestrator` and calls
`handle("new_enquiry", ...)`. Anything from the public is marked
*untrusted*, because a stranger's message could contain tricks.

### Step 2. The orchestrator takes charge: `app/orchestrator/orchestrator.py`

`Orchestrator.handle()`:

1. Saves a new `Task` row (see `app/models.py`) and writes `task_received`
   in the audit log.
2. Calls `pick_agent()`, which looks for the agent whose `handles` list
   contains `"new_enquiry"`. That is the Lead Qualification agent.
3. Builds an `AgentContext` (the agent's toolbox, from `app/agents/base.py`)
   and calls the agent's `run()`.

### Step 3. The agent qualifies the lead: `app/agents/lead_qualification.py`

`LeadQualificationAgent.run()` works in four steps:

1. **Read the message.** It asks the small AI model, through
   `app/llm/client.py`, to pull out the facts. (Today the "model" is an
   offline stand-in, `rule_based_extract()`, that uses keyword rules.) The
   result: buy, apartment, 3 bedrooms, DHA Phase 6, Karachi, budget
   PKR 45,000,000 (4.5 crore), high urgency.
2. **Check the stock.** It asks the listings tool (`app/tools/listings.py`)
   how many available apartments for sale in DHA Phase 6 fit that budget.
   The numbers come from the database, never from the AI.
3. **Score it.** `score_lead()` gives points for intent (up to 40), budget
   (up to 30) and area (up to 30). Kamran scores 100: **hot**.
4. **Route it.** The staff tool (`app/tools/staff.py`) finds who covers DHA
   Phase 6: S-03, Hina Baloch. Next action: "Call within 1 hour".

The agent saves the score on the lead. It only changes the lead's own
record, so it needs no approval.

### Step 4. Everything is written down: `app/audit/log.py`

Each step above added a line to the audit log, in order:

```
#1 orchestrator        task_received
#2 orchestrator        agent_selected
#3 model_client        model_call
#4 lead_qualification  fields_extracted
#5 lead_qualification  tool_call
#6 lead_qualification  lead_scored
#7 lead_qualification  lead_routed
#8 orchestrator        agent_completed
#9 orchestrator        task_completed
```

Each line has a fingerprint (hash) that includes the previous line's
fingerprint, like links in a chain. `AuditLog.verify()` recomputes them all;
if anyone edits an old line, the chain breaks at that point. On Postgres the
database also refuses edits outright (`app/db.py`).

## Part 2: replying to Kamran

Now the agency wants to answer Kamran. Try it with
`python -m app.demo --sqlite --replies`.

### Step 5. The Responder writes a draft: `app/agents/responder.py`

`POST /replies` creates a `"reply"` task, which the orchestrator gives to
the `ResponderAgent`. It:

1. **Understands the question** (`rule_classify`): which listings, which
   amenities, is it a bargaining attempt?
2. **Gathers facts** (this is "RAG"): listing facts from
   `app/tools/listings.py`, plus any matching FAQ or policy answer from
   `app/retrieval/knowledge.py`. FAQ search works by meaning, using the
   number lists made in `app/retrieval/embeddings.py`.
3. **Writes the draft** from those facts only. Anything it does not know,
   it hands to the human agent ("Hina Baloch will confirm").

For Kamran the draft says P-003, a 3-bed apartment in DHA Phase 6, is
available at PKR 42,000,000 and is 2,100 sq ft. The agent then calls
`ctx.propose("send_reply", {...})`. It does **not** send anything.

### Step 6. The facts are checked: `app/claims/checker.py`

Back in the orchestrator, `_screen()` hands the draft to the
`ClaimChecker`. It finds every fact in the text (the price, the size, the
bedrooms, "available") and compares each with the database by exact match.
All 7 claims match, so the draft may continue. If the draft had said
PKR 40,000,000, or "has a swimming pool", it would be blocked right here and
no human would ever see it.

### Step 7. The approval gate decides: `app/approval/`

`_gate()` asks `ApprovalGate.evaluate()` (`gate.py`), which runs the 12
rules in `rules.py`, top to bottom. The menu of possible actions and who
may approve them lives in `catalog.py`. For a reply that read a customer's
message, rule 10 (`untrusted_hold`) answers **hold**: only an admin or a
sales manager may approve.

`ApprovalGate.request()` creates an `Approval` row with status `pending`,
a deadline (30 minutes for a reply), and the action's fingerprint from
`actions.py`. The task now waits with status `awaiting_approval`.

### Step 8. A human approves: `app/api/queue.py`

The sales manager signs in at `/queue` (passwords and login passes are in
`app/approval/auth.py`), sees the draft, and clicks **Approve**. The form
sends back the fingerprint it showed, so the approval applies only to that
exact text.

`app/approval/service.py` records the decision with `ApprovalGate.decide()`
and then calls `Orchestrator.resume()`.

### Step 9. The action happens: `app/tools/actions.py`

`resume()` checks the facts once more (the flat might have been sold in the
meantime), then `ApprovalGate.consume()` marks the approval as used, so it
can never send a second message. Finally `SandboxExecutor.execute()`
double-checks the paperwork and records the sent message in
`executed_actions`. In this sandbox nothing really goes out; later this is
where WhatsApp or email would be connected.

If nobody had decided within 30 minutes, the background job in
`app/approval/sweeper.py` would have marked the approval `expired`, which
counts as "no".

## Part 3: the core agents (weeks 7-9)

Five more agents joined the team: Appointment, CRM and Follow-up, Content and
Posting, Collections and Ops, and Voice. They all follow the same pattern as
the Responder, so once you know one you know them all. Let's follow
Mehwish (lead L-0002) booking a viewing of flat P-009.

### Step 10. The request arrives: `app/api/main.py` or `app/jobs.py`

From the website it comes in as `POST /viewings` with
`{"lead_id": "L-0002", "property_id": "P-009", "start": "2026-12-02T11:00:00+05:00"}`.
Anything from the website is **untrusted**. Routine work that starts inside
the agency (the morning reminder run, the weekly review of quiet leads) comes
from `python -m app.jobs ...` instead, and is trusted.

### Step 11. The agent looks things up: `app/agents/appointment.py`

The orchestrator gives the `viewing` task to the Appointment agent. It reads
only through the **read-only tools** in `app/tools/`:

- `listings.get_listing("P-009")`: is the flat still available? (yes)
- `calendar.listing_agent("P-009")`: who shows it? (Usman, S-04)
- `calendar.is_free(...)`: is Usman free at 11:00 on 2 December? (yes)

So it proposes `book_viewing`. If 11:00 had been taken, it would have
proposed `offer_viewing_slots` with the next three free hours instead.

The other agents work the same way: the CRM agent reads `app/tools/crm.py`
(who has gone quiet, who is a duplicate), the Collections agent reads
`app/tools/ledger.py` (what is owed, what can be refunded), and the Content
and Voice agents read the listings tool.

### Step 12. The gate decides: `app/approval/rules.py`

`book_viewing` at 11:00 is inside office hours, so from staff it would be
allowed by rule 12 (`viewing_in_hours`). But this came from the website, so
rule 10 (`untrusted_hold`) holds it for a sales manager or admin. An evening
booking from staff would be held by rule 15 (`needs_human`), as the brief
asks ("bookings outside hours").

### Step 13. Could it happen at all? The adapter check: `app/adapters/`

Before anyone is asked, the orchestrator asks the action's **sandbox
adapter**, here `app/adapters/calendar.py`, whether the booking is possible:
does the lead exist, is the flat available, is S-04 the right agent, is the
hour still free? If not, the action is denied with rule `adapter_check`, and
no human wastes time on it.

### Step 14. A person approves, and the adapter does it

Once a sales manager approves on `/queue`, the executor
(`app/tools/actions.py`) hands the action to the same adapter, which checks
again (someone else may have taken 11:00 meanwhile) and then writes the
`Appointment` row V-0003. If it refuses, a savepoint undoes everything it
wrote. Agents never import `app/adapters/`; `tests/test_adapters.py` fails if
one does.

What the other adapters do, all pretend: `messaging.py` writes "sent"
messages to `outbound_messages`, `crm.py` updates, merges and deletes leads,
`social.py` writes `social_posts`, `payments.py` adds refunds to the ledger,
and `voice.py` writes callbacks for staff.

One adapter can be made real: with `GAT_EMAIL_PROVIDER=gmail` in `.env`,
`messaging.py` hands every approved email to `email_sender.py`, which really
sends it through Gmail as the very last step (setup: `docs/GMAIL_SETUP.md`).

## Part 4: what did it cost? (week 10)

Every time an agent asks the AI model something, the agency pays for it
(once a real model is connected). The brief wants to know the **cost per
verified outcome**: how much AI money it takes to get one useful thing
done. Let's follow the money for Kamran's reply from Part 2.

### Step 15. Every model call is priced: `app/llm/client.py` and `app/cost/`

When the Responder drafts Kamran's reply it calls `ctx.model.complete(...)`
twice: once on the small model to understand the question, once on the large
model to write the draft. After each call, `ModelClient.complete()` now:

1. looks up the model's price in the settings (`model_prices` in
   `app/config.py`, read by `app/cost/prices.py`). Prices are in US dollars
   per **million tokens**, one price for what we send and one for what comes
   back;
2. works out the cost, e.g. 800 tokens in and 150 out on the large model:
   800/1,000,000 x 3 + 150/1,000,000 x 15 = USD 0.00465;
3. writes one row in the **cost ledger** (`ModelCall` in `app/models.py`,
   written by `app/cost/ledger.py`) with the task, the task type, the agent,
   the purpose (`draft_reply`), the model, the tokens and the cost;
4. puts the same cost on the `model_call` line of the audit log.

The stub models are free, so they have *placeholder* prices: the large one
about 12 times dearer than the small one, like real models. When the team
picks a real AI company, only `GAT_MODEL_PRICES` changes.

Two safety nets: if an agent crashes, the orchestrator undoes its work, but
`restore_after_rollback()` puts its model calls back in the ledger (the
money was spent anyway). And if `GAT_TASK_BUDGET_USD` is set, a task that has
spent its budget is refused any more calls.

### Step 16. The weekly report: `app/agents/kpi_report.py` and `app/tools/kpi.py`

Every Monday the scheduler runs `python -m app.jobs kpi-report`. The
orchestrator gives the `kpi_report` task to the **KPI and Cost Report**
agent. It:

1. works out the period (by default the last 7 days);
2. asks the read-only tool `kpi.weekly_kpis()` for the numbers: new leads,
   how fast we first replied, viewings booked, approvals and how long people
   took, actions blocked by each safety check, estimated staff minutes, and
   the AI cost by agent and by model;
3. fills in a fixed Markdown template with those numbers.

It uses **no AI model** and proposes **no actions**, so it costs nothing and
needs no approval. A model could write nicer sentences, but it could also
get a number wrong, and nothing would check it.

A **verified outcome** is something that really happened after every check:
Kamran's reply counts only once a manager approved it and it was sent (an
`ExecutedAction` row). A scored enquiry also counts. A blocked or rejected
draft does not, so the money spent on it shows up as **wasted spend**.
Cost per verified outcome = all AI spend / number of verified outcomes.

Try it: `python -m app.demo --sqlite --replies --agents --report`.

### Step 17. Comparing the four set-ups: `app/eval/costs.py`

`python -m app.eval.costs` runs the same pretend week under each of the four
configurations from `app/eval/configs.py` and prints one row each. With
model routing on, easy jobs go to the small model and one verified outcome
costs about half as much. Without RAG, many drafts have wrong facts, a
reviewer rejects them, and the money is wasted. This table feeds the
evaluation in weeks 11-12.

## Part 5: connecting a real AI model

Until now every answer came from the **stub**, a pretend model with fixed
answers. That keeps tests free and predictable, but to know how good the
system really is we need a real model. For development we use **free**
ones; for the public version, paid Claude models. Switching is one line in
`.env`, and no agent changes.

### Step 18. Picking the company: `app/config.py` and `app/llm/presets.py`

`GAT_MODEL_PROVIDER` says which company answers: `stub`, `groq`, `gemini`,
`ollama` or `anthropic`. `presets.py` has one entry per company with its web
address, the name of its API key setting, and its default SMALL and LARGE
model. For Groq that is `openai/gpt-oss-20b` (small: understanding
Kamran's message) and `openai/gpt-oss-120b` (large: writing the reply).

When the settings are read, `Settings._fill_model_names()` fills in those
defaults unless you chose your own with `GAT_MODEL_SMALL` / `GAT_MODEL_LARGE`.
API keys are `SecretStr`, so they print as `**********` and never land in a log.

### Step 19. The connectors: `app/llm/providers.py`

`build_provider()` in `client.py` reads the preset and builds a connector:

- **`OpenAICompatibleProvider`** for Groq, Gemini and Ollama. They all accept
  the same "chat completions" message: a *system* part (our instructions) and
  a *user* part (the prompt with Kamran's message). The answer contains the
  reply text and the token counts, which go to the cost ledger as before.
- **`AnthropicProvider`** for Claude, through Anthropic's official
  `anthropic` library.

When an agent wants data back (for example the lead qualifier's
`{"area": ..., "budget_max_pkr": ...}`), the connector adds "reply with one
valid json object only" to the instructions, and `parse_json_reply()` digs
the object out even if the model wrapped it in a code fence or added a
sentence. If there is no JSON at all, the client writes
`model_reply_not_json` in the audit log and gives the agent an empty result.
The agent's own checks (`_validate`) then treat every field as unknown, so a
confused model can make a lead "cold" but can never invent a listing.

### Step 20. Too many requests: `app/llm/retry.py`

Free tiers allow only a few requests a minute. Over the limit, the company
answers **429 Too Many Requests**, often with "wait 2 seconds".
`call_with_retries()` waits that long (or 1, 2, 4... seconds) and tries
again, up to `GAT_MODEL_MAX_RETRIES` times. Busy servers (500-599) and
network blips are retried the same way. A wrong key is not: trying again
would not help, so it stops at once with a clear message. And if the
company asks us to wait more than a minute, the daily free limit is
probably used up, so it stops instead of freezing the app.

### Step 21. Did it work? `app/llm/check.py`

`python -m app.llm.check` sends three tiny questions (a one-word answer, a
small JSON extraction, a one-sentence WhatsApp reply) and prints the reply,
tokens and seconds for each. `--list` prints the model names the company
offers today, handy when a model is retired.

**Cost:** the free models are in `GAT_MODEL_PRICES` at 0, so the weekly
report shows USD 0 while developing. Claude Haiku and Sonnet have their real
prices, so the same report shows real money once you switch.

## Where everything lives

| Folder or file | In one line |
|---|---|
| `app/config.py` | All settings, changeable with `GAT_...` environment variables |
| `app/db.py` | Connecting to the database and creating tables |
| `app/models.py` | The tables: leads, properties, staff, tasks, approvals, audit log... |
| `app/api/` | The web API (`main.py`) and the approval queue page (`queue.py`) |
| `app/orchestrator/` | The office manager that runs every task |
| `app/agents/` | The AI sub-agents (Lead Qualification, Responder, Appointment, CRM, Content, Collections, Voice, KPI and Cost Report) |
| `app/adapters/` | The pretend outside world (calendar, messaging, CRM, social, payments, voice); only the executor uses it |
| `app/llm/` | The one door to the AI model: offline stand-in, free Groq / Gemini / Ollama, or paid Claude; retries, prices and logs every call |
| `app/cost/` | The cost ledger: model prices, and one priced row per AI call |
| `app/tools/` | Facts from the database (listings, staff, calendar, CRM, ledger, weekly KPIs), and the executor that carries out actions |
| `app/retrieval/` | FAQ and policy search by meaning |
| `app/claims/` | The Claim Checker (fact-checker) |
| `app/approval/` | The approval gate, its rules, logins and the timeout job |
| `app/audit/` | The tamper-proof audit log |
| `app/sandbox/` | The pretend agency used for tests and demos |
| `app/eval/` | Experiments for the report: four configurations, trap questions, cost per outcome |
| `app/demo.py` | A demo that runs everything and prints the results (`--agents` for weeks 7-9) |
| `app/jobs.py` | Routine jobs for the scheduler: reminders, stale-lead review, collections, weekly report |
| `tests/` | Automatic checks; run them all with `pytest` |

## Words you will meet

- **Agent / sub-agent**: an AI worker with one job (score leads, write replies).
- **Orchestrator**: the part that gives tasks to agents and checks their suggestions.
- **Task**: one piece of work, such as "qualify lead L-0001".
- **Proposal / action**: something an agent wants done in the real world.
- **Gate / Approval Agent**: plain-code rules that allow, deny or hold actions.
- **Untrusted**: the task read text from outside the agency, so it gets stricter rules.
- **Hash / fingerprint**: a short code computed from some data; change the data and the code changes.
- **HMAC**: a fingerprint that also needs a secret key, so it cannot be faked.
- **RAG**: fetch real facts first, then let the AI write from them.
- **Embedding**: a list of numbers that stands for the meaning of a text.
- **Stub provider**: an offline stand-in for a real AI model, with predictable answers.
- **Provider**: the AI company that answers (Groq, Gemini, Ollama, Anthropic), chosen with `GAT_MODEL_PROVIDER`.
- **API key**: a secret password from the AI company; kept only in `.env`.
- **Rate limit / 429**: the company saying "too many requests, slow down"; we wait and try again.
- **JSON**: a simple text format for data, like `{"area": "DHA Phase 6"}`.
- **Session (database)**: one conversation with the database; changes are saved on `commit()`.
- **Adapter**: the piece that would talk to the real outside world (WhatsApp, a calendar, a bank). Here it only pretends.
- **Ledger**: the agency's money book: rent and commission owed, deposits paid, refunds.
- **Stale lead**: a lead nobody has contacted for 14 days.
- **Opt-out / do not contact**: the customer said STOP, so no more marketing messages (PECA s.25).
- **Crore / lakh**: 1 crore = 10,000,000 PKR; 1 lakh = 100,000 PKR.
- **Marla / kanal**: land units; 1 kanal = 20 marla.
- **Token**: the unit AI companies charge by, roughly 4 letters of text.
- **Cost ledger**: the table with one priced row for every AI model call (not the agency's money ledger).
- **Verified outcome**: something useful that really happened after every check, e.g. a reply sent after approval.
- **Cost per verified outcome**: all AI spend divided by the number of verified outcomes.
- **KPI**: key performance indicator, a number managers watch every week (new leads, viewings booked...).

## Suggested reading order

1. `app/models.py` to see what data exists.
2. `app/orchestrator/orchestrator.py`, the heart of the system.
3. `app/agents/lead_qualification.py`, the simplest agent.
4. `app/approval/rules.py`, then `gate.py`.
5. `app/agents/responder.py` and `app/claims/checker.py`.
6. `app/agents/appointment.py` with `app/tools/calendar.py` and `app/adapters/calendar.py`:
   the same propose-check-do pattern, for the core agents.
7. `app/llm/client.py`, `app/cost/ledger.py` and `app/agents/kpi_report.py`:
   how every AI call is priced and turned into the weekly report.
8. `app/llm/presets.py`, `providers.py` and `retry.py`: how a real model is connected.
9. Pick any test in `tests/` and run it alone, e.g.
   `pytest tests/test_approval_rules.py -v`, to see each piece working.
