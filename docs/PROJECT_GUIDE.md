# Project guide: read this first

This guide is for a beginner who opens this project for the first time. It
explains, in simple English:

1. [What the project is](#1-what-the-project-is)
2. [Words you will see everywhere](#2-words-you-will-see-everywhere)
3. [The architecture, in one picture](#3-the-architecture-in-one-picture)
4. [How a customer enquiry flows through the system](#4-how-a-customer-enquiry-flows-through-the-system)
5. [Where to start reading, and in what order](#5-where-to-start-reading-and-in-what-order)
6. [What each folder contains](#6-what-each-folder-contains)
7. [What each file does](#7-what-each-file-does)
8. [How to run it on Windows](#8-how-to-run-it-on-windows)
9. [Common problems](#9-common-problems)
10. ["I want to change X, which file do I open?"](#10-i-want-to-change-x-which-file-do-i-open)

Short notes in Roman Urdu are marked like this:

> **Urdu note:** Yeh guide project ka naqsha (map) hai. Pehle yeh parhein,
> phir code kholein.

When you want even more detail, [CODE_TOUR.md](CODE_TOUR.md) follows one
enquiry through the code step by step, and every code file starts with a
short note saying what it does.

---

## 1. What the project is

An AI "team" for a real estate agency in Pakistan (Karachi, Lahore,
Islamabad). Customers send enquiries ("I want a 3 bed flat in DHA, budget 4.5
crore"). AI agents read them, score the lead, draft replies, book viewings,
send reminders, and so on.

The important part is the word **governed**: the AI is never trusted on its
own.

- The AI may only **suggest** an action ("send this WhatsApp message").
- A **fact checker** checks every price, size and amenity in the message
  against the database.
- A **rule-based gate** (no AI inside) decides: allow, deny, or "a human must
  approve".
- Risky actions wait on a web page where a manager clicks **Approve** or
  **Reject**.
- Every step is written in a **tamper-proof diary** (the audit log).

Everything runs on a pretend agency (the "sandbox") with fake leads, fake
properties and fake staff, so nothing real is ever sent.

> **Urdu note:** AI sirf mashwara deta hai, faisla nahi karta. Har kaam pehle
> fact-check hota hai, phir rules check karte hain, aur zaroori ho to manager
> approve karta hai. Sab kuch audit log mein likha jata hai.

## 2. Words you will see everywhere

| Word | Meaning in plain words |
| --- | --- |
| **Task** | One piece of work, e.g. "new enquiry from Kamran" or "reply to L-0001". |
| **Orchestrator** | The office manager. It receives every task and hands it to the right agent. |
| **Agent** (sub-agent) | A specialist team member, e.g. Lead Qualification, Responder, Appointment. |
| **Action** | Something that changes the outside world: send a message, book a viewing, issue a refund. Agents can only *propose* actions. |
| **Tool** | A read-only helper that agents use to look things up (listings, staff, calendar). Tools never change anything. |
| **Claim Checker** | The fact checker. Compares every fact in a draft with the database. |
| **Approval gate** | The security guard. Plain rules decide allow / hold / deny. |
| **Approval queue** | The web page (`/queue`) where managers approve or reject held actions. |
| **Executor** | The "hands". The only code that actually carries out an approved action. |
| **Adapter** | The pretend outside world (calendar, WhatsApp, payments...). Only the executor may use adapters. |
| **Audit log** | A diary where each line is chained to the one before by a fingerprint (hash). Editing an old line breaks the chain. |
| **Sandbox** | The fake agency data in `app/sandbox/data/`. |
| **Model / LLM** | The AI language model (Groq, Gemini, Claude...). |
| **Stub** | A pretend AI model with fixed answers. Used by tests, needs no internet and no key. |
| **Small / large model** | Two sizes of AI model. Small and cheap for easy jobs (reading a message), large for harder jobs (writing a reply). |
| **RAG** | "Retrieval": find real facts (listings, FAQ answers) first, then let the AI write only from those facts. |
| **Token** | A piece of a word. AI companies charge per token. |
| **Untrusted** | Anything that came from the public (website, phone). It can contain tricks, so it gets stricter rules. |

## 3. The architecture, in one picture

```
                    OUTSIDE WORLD
   customer (website / phone)          staff manager (browser)
              |                                   |
              v                                   v
   +---------------------+              +----------------------+
   |  Web API            |              |  Approval queue page |
   |  app/api/main.py    |              |  app/api/queue.py    |
   +---------------------+              +----------------------+
              |  task                             |  approve / reject
              v                                   |
   +---------------------------------------+      |
   |  ORCHESTRATOR (office manager)        |<-----+
   |  app/orchestrator/orchestrator.py     |
   +---------------------------------------+
        |  "you handle this"        ^  result + proposed actions
        v                           |
   +---------------------------------------+       +---------------------------+
   |  AGENTS (specialists)  app/agents/    |------>|  AI MODEL  app/llm/       |
   |  lead_qualification, responder,       |<------|  stub / Groq / Gemini /   |
   |  appointment, crm_followup, content,  |       |  Ollama / Claude          |
   |  collections, voice, kpi_report       |       +---------------------------+
   +---------------------------------------+
        |  look up facts (read only)
        v
   +---------------------------------------+
   |  TOOLS  app/tools/  + app/retrieval/  |-----> DATABASE  app/models.py
   |  listings, staff, calendar, crm, ...  |       (Postgres or SQLite)
   +---------------------------------------+

   Every proposed action then goes through three checks, in this order:

   proposed action
        |
        v
   [1] CLAIM CHECKER  app/claims/checker.py      are the facts true?   -- no --> BLOCKED
        |
        v
   [2] ADAPTER CHECK  app/adapters/*.py          is it possible?       -- no --> DENIED
        |
        v
   [3] APPROVAL GATE  app/approval/gate.py       what do the rules say?
        |  rules.py, catalog.py
        +--> allow ------------------------------+
        +--> hold  --> wait in /queue --> human approves
        +--> deny  --> stop                       |
                                                  v
                                   EXECUTOR  app/tools/actions.py
                                                  |
                                                  v
                                   ADAPTER  app/adapters/  (pretend WhatsApp,
                                            calendar, payments...)

   Side records written all the time:
     app/audit/log.py   every step, chained by fingerprints (tamper-proof)
     app/cost/          what every AI call cost
```

Three simple ideas hold the whole design together:

1. **Agents think, they do not act.** They return proposals. Only the
   executor acts, and only after the checks.
2. **Facts come from the database, never from the AI.** The AI only reads and
   writes words. Prices, sizes and availability come from tools.
3. **Rules, not AI, decide what is allowed.** The approval gate is ordinary
   Python `if` statements, so it cannot be talked into anything.

> **Urdu note:** Agent sochta hai, khud kaam nahi karta. Facts hamesha
> database se aate hain, AI se nahi. Ijazat ka faisla rules karte hain, AI
> nahi.

## 4. How a customer enquiry flows through the system

We follow Kamran (lead L-0001), who writes on the website:

> "I want to buy a 3 bed apartment in DHA Phase 6, budget up to 4.5 crore.
> Cash buyer, ready this week."

### Part A: the enquiry is scored (no approval needed)

| Step | What happens | File |
| --- | --- | --- |
| 1 | The website sends the message to `POST /enquiries`. It is marked *untrusted*. | `app/api/main.py` |
| 2 | The orchestrator saves a new **Task** and writes `task_received` in the audit log. | `app/orchestrator/orchestrator.py` |
| 3 | It picks the agent whose `handles` list contains `"new_enquiry"`: the Lead Qualification agent. | `app/orchestrator/orchestrator.py` (`pick_agent`) |
| 4 | The agent asks the **small** AI model to pull out facts: buy, apartment, 3 bed, DHA Phase 6, budget PKR 45,000,000. | `app/agents/lead_qualification.py`, `app/llm/client.py` |
| 5 | It asks the listings tool how many matching flats exist. | `app/tools/listings.py` |
| 6 | It scores the lead (intent + budget + area, out of 100). Kamran: 100, **hot**. | `app/agents/lead_qualification.py` |
| 7 | It finds the staff member who covers DHA Phase 6 (Hina, S-03). | `app/tools/staff.py` |
| 8 | Score and owner are saved on the lead. This only changes the lead's own record, so no approval is needed. | `app/models.py` |
| 9 | Every step above was written to the audit log, each line chained to the last. | `app/audit/log.py` |

### Part B: a reply is sent (approval needed)

| Step | What happens | File |
| --- | --- | --- |
| 10 | `POST /replies` creates a `reply` task. The orchestrator gives it to the Responder. | `app/api/main.py` |
| 11 | The Responder collects real facts: listing facts and matching FAQ answers. | `app/agents/responder.py`, `app/tools/listings.py`, `app/retrieval/knowledge.py` |
| 12 | The **large** AI model writes a draft from those facts only. | `app/agents/responder.py`, `app/llm/client.py` |
| 13 | The agent *proposes* `send_reply`. Nothing is sent yet. | `app/agents/base.py` (`ctx.propose`) |
| 14 | The Claim Checker compares every price, size, bedroom count and amenity with the database. One wrong fact and the draft is blocked. | `app/claims/checker.py` |
| 15 | The messaging adapter checks the reply is possible (lead exists, has not said STOP). | `app/adapters/messaging.py` |
| 16 | The approval gate runs its rules from top to bottom. The reply came from a customer message (untrusted), so the answer is **hold**: an admin or sales manager must approve within 30 minutes. | `app/approval/gate.py`, `app/approval/rules.py`, `app/approval/catalog.py` |
| 17 | A sales manager signs in at `/queue`, reads the draft and clicks **Approve**. The approval is tied to this exact text by a fingerprint. | `app/api/queue.py`, `app/approval/auth.py`, `app/approval/actions.py` |
| 18 | The orchestrator checks the facts once more (the flat may have been sold meanwhile) and marks the approval as used, so it cannot be used twice. | `app/approval/service.py`, `app/orchestrator/orchestrator.py` |
| 19 | The executor hands the action to the messaging adapter, which records the "sent" message. | `app/tools/actions.py`, `app/adapters/messaging.py` |
| 20 | If nobody decides in 30 minutes, a background timer marks it `expired`, which counts as "no". | `app/approval/sweeper.py` |

The other agents (Appointment, CRM, Content, Collections, Voice) follow the
same pattern as the Responder: read with tools, propose an action, pass the
three checks, wait for a human if the rules say so.

> **Urdu note:** Enquiry aati hai, orchestrator usay sahi agent ko deta hai,
> agent tools se facts lekar mashwara deta hai, phir fact-check, rules, aur
> manager ki approval ke baad hi message jata hai.

## 5. Where to start reading, and in what order

Do not read the files alphabetically. Read them in the order the work
happens. Each day builds on the one before.

**Day 1: see it work, read the big picture**

1. This guide, sections 1 to 4.
2. Run the demo (section 8, step 4) and watch the output.
3. `app/demo.py`: the script you just ran. It shows the whole system from the
   outside.
4. `app/models.py`: the database tables. Knowing what is stored makes the rest
   easy.

**Day 2: one enquiry, start to finish**

5. `app/api/main.py`: where the enquiry comes in.
6. `app/orchestrator/orchestrator.py`: the heart of the system. Read
   `handle()` first, then `_screen()`, `_gate()` and `resume()`.
7. `app/agents/base.py`: what every agent looks like and its toolbox
   (`AgentContext`).
8. `app/agents/lead_qualification.py`: the first and simplest real agent.
9. `app/tools/listings.py` and `app/tools/staff.py`: how agents get facts.
10. `app/audit/log.py`: how each step is written down and chained.

**Day 3: the safety system (the most important part for the viva)**

11. `app/approval/catalog.py`: the list of actions and who may approve them.
12. `app/approval/rules.py`: the rules, top to bottom.
13. `app/approval/gate.py`: how the rules are run and approvals are created.
14. `app/approval/actions.py`: the fingerprint that ties an approval to one
    exact action.
15. `app/api/queue.py`: the page managers use.
16. `app/tools/actions.py`: the executor, the only place actions happen.

**Day 4: grounded replies**

17. `app/agents/responder.py`: how a reply is drafted from facts.
18. `app/retrieval/knowledge.py` and `app/retrieval/embeddings.py`: FAQ
    search by meaning.
19. `app/claims/checker.py`: the fact checker.

**Day 5: the other agents and the outside world**

20. `app/agents/appointment.py`, then `crm_followup.py`, `content.py`,
    `collections.py`, `voice.py`. They all look alike now.
21. `app/adapters/`: the pretend calendar, WhatsApp, CRM, social, payments,
    phone.
22. `app/jobs.py`: routine jobs (morning reminders, weekly review).

**Day 6: AI models, cost and evaluation**

23. `app/config.py`: every setting.
24. `app/llm/client.py`, then `presets.py`, `providers.py`, `retry.py`.
25. `app/cost/` and `app/agents/kpi_report.py`: cost and the weekly report.
26. `app/eval/`: the experiments for the FYP report.

**Anytime:** the tests in `tests/` are the best examples of how each part is
used. Each test file starts with "In plain words: ..." explaining what it
proves.

> **Urdu note:** Files ko alphabetical order mein na parhein. Kaam jis
> tarteeb se hota hai usi tarteeb se parhein: API, orchestrator, agent,
> tools, audit log, phir approval system.

## 6. What each folder contains

```
real-e-state_agentic_systems/
  app/                  all the program code
    api/                the web server: customer endpoints and the approval queue page
    orchestrator/       the office manager that runs every task
    agents/             the AI specialists (one file per agent)
    tools/              read-only lookups for agents, plus the executor (actions.py)
    adapters/           the pretend outside world; only the executor uses them
    approval/           the approval gate: action menu, rules, logins, timeouts
    claims/             the fact checker for outgoing messages
    retrieval/          FAQ and policy search by meaning
    llm/                talking to AI models (stub, Groq, Gemini, Ollama, Claude)
    cost/               what each AI call cost
    audit/              the tamper-proof diary
    eval/               experiments and trap questions for the FYP report
    sandbox/            the fake agency and the script that loads it
      data/             the fake data as JSON files
  tests/                automatic tests (run with: pytest)
  docs/                 guides like this one
  .github/workflows/    GitHub runs the tests on every pull request (ci.yml)
```

## 7. What each file does

### Files in the top folder

| File | What it does |
| --- | --- |
| `README.md` | The project's front page: what is done, how to run it, the rules and defaults. |
| `.env.example` | A template of all settings. Copy it to `.env` and fill in your own values. |
| `.env` | Your own settings and secret keys. **Never commit it** (git ignores it). |
| `pyproject.toml` | The project's name, Python version (3.11+) and the libraries it needs. |
| `docker-compose.yml` | Starts Postgres (and optionally the whole app) with Docker. |
| `Dockerfile` | How to build the app into a Docker image. |
| `.gitignore` | Files git should never save (like `.env`). |
| `.github/workflows/ci.yml` | Makes GitHub run all tests on every push. |

### `app/` (top level)

| File | What it does |
| --- | --- |
| `config.py` | Every setting in one place (the "control panel"). Reads `GAT_*` values from `.env`. |
| `models.py` | The database tables: Property, Lead, StaffAgent, Task, AuditEvent, Approval, Appointment, ModelCall and more. |
| `db.py` | Connects to the database and creates the tables. On Postgres it also makes the audit log impossible to edit. |
| `demo.py` | A demo you can run to watch the whole system work. Good first thing to run. |
| `jobs.py` | Routine jobs from the command line: reminders, stale-lead review, no-reply follow-ups, collections, weekly report. |
| `autofollowup.py` | Background timer: every 5 minutes, drafts a reminder for customers who have not replied for 2 days (each waits in Approvals). |

### `app/api/`: the web server

| File | What it does |
| --- | --- |
| `main.py` | The web API. `POST /enquiries`, `/replies`, `/viewings`, `/calls`; `GET /tasks/{id}`, `/leads/{id}`, `/audit`, `/audit/verify`, `/costs`, `/knowledge/search`. |
| `queue.py` | The approval queue web page (`/queue`) and its API: sign in, list pending approvals, approve or reject. |
| `dashboard.py` | The manager dashboard pages: Overview, Who to call first, Follow-ups, Monthly report, Live activity, and their data. |

### `app/dashboard/`: the manager dashboard

| File | What it does |
| --- | --- |
| `data.py` | Overview and Live activity numbers, in plain English. |
| `pipeline.py` | Data for the "Who to call first" and Follow-ups pages. |
| `monthly.py` | The monthly report: leads, viewings, deals, time saved, AI cost, week by week. |
| `frame.py`, `approvals_view.py` | The shared page frame (side menu) and the Approvals page look. |
| `static/` | The HTML, CSS and JavaScript of every page (light and dark). |

### `app/orchestrator/`

| File | What it does |
| --- | --- |
| `orchestrator.py` | The office manager. Saves the task, picks the agent, runs it, sends each proposed action through the Claim Checker, adapter check and approval gate, and resumes after a human approves. |

### `app/agents/`: the AI specialists

| File | What it does |
| --- | --- |
| `__init__.py` | Makes all agents importable from one place. (The team list the orchestrator uses is at the bottom of `orchestrator.py`.) |
| `base.py` | What every agent looks like, and the toolbox (`AgentContext`) it gets: model, tools, `propose()`. |
| `lead_qualification.py` | Reads a new enquiry, scores it hot/warm/cold, and assigns a staff member. |
| `responder.py` | Writes a reply to a customer's question using only real listing facts and FAQ answers. |
| `appointment.py` | Offers free viewing times, books viewings, sends reminders. |
| `crm_followup.py` | Finds quiet leads and duplicates, drafts follow-ups (also "you have not replied for 2 days" reminders in English or Roman Urdu), honours "STOP". |
| `content.py` | Drafts listing posts for social media and property portals. |
| `collections.py` | Rent and commission reminders, and refunds. |
| `voice.py` | A text stand-in for a phone agent: says it is an AI, answers from data, hands over to a person. |
| `kpi_report.py` | Writes the weekly KPI and cost report from numbers. Uses no AI model. |
| `scripted.py` | A fake "fully tricked" agent used in tests to attack the gate. |

### `app/tools/`: read-only lookups (and the executor)

| File | What it does |
| --- | --- |
| `listings.py` | Look up properties: price, size, bedrooms, availability, amenities. |
| `staff.py` | Which staff member covers which area. |
| `calendar.py` | Who is free when, and upcoming viewings. |
| `crm.py` | Look up leads for follow-up: quiet leads, duplicates. |
| `ledger.py` | What money is owed, paid and refundable. |
| `kpi.py` | The numbers for the weekly report. |
| `followups.py` | Which customers stopped replying to us, and when their reminder is due. |
| `lead_priority.py` | The "who to call first" score out of 100: budget, viewing, clear needs, engagement. |
| `actions.py` | **The executor.** The only place where an approved action is carried out (through an adapter). |

### `app/adapters/`: the pretend outside world

| File | What it does |
| --- | --- |
| `__init__.py` | Picks the right adapter for each action. |
| `messaging.py` | "Sends" WhatsApp, SMS and email (writes them to a table). |
| `calendar.py` | Books viewings in the sandbox calendar. |
| `crm.py` | Changes, merges and deletes lead records. |
| `social.py` | "Publishes" listing posts. |
| `payments.py` | The only place money moves (refunds). |
| `voice.py` | Hands phone calls over to staff (call-backs). |

Each adapter checks twice: once before a human is asked ("is this even
possible?") and once again just before doing it.

### `app/approval/`: the safety gate

| File | What it does |
| --- | --- |
| `catalog.py` | The menu of allowed actions, their timeouts, and which roles may approve each one. |
| `rules.py` | The rules every action must pass, checked top to bottom. The first rule that matches decides. |
| `gate.py` | Runs the rules, creates approvals, records decisions, and marks an approval as used. |
| `actions.py` | A proposed action and its fingerprint (HMAC), so an approval works only for that exact action. |
| `auth.py` | Staff passwords and login passes for the queue page. |
| `service.py` | What happens after a human decides, or after time runs out. |
| `sweeper.py` | A background timer that expires approvals nobody answered. |

### `app/claims/`

| File | What it does |
| --- | --- |
| `checker.py` | The fact checker. Finds every price, size, bedroom count, availability and amenity in a draft and checks it against the database by exact match. |

### `app/retrieval/`

| File | What it does |
| --- | --- |
| `embeddings.py` | Turns text into lists of numbers so similar questions can be matched by meaning. Works offline. |
| `knowledge.py` | The FAQ and policy library and the search that finds the best answer. |

### `app/llm/`: talking to AI models

| File | What it does |
| --- | --- |
| `client.py` | The one door every agent uses to call a model. Picks small or large, records cost, writes the audit line. |
| `types.py` | The two small "envelopes" passed to and from the model (request and response). |
| `presets.py` | Ready-made settings per company (Groq, Gemini, Ollama, Claude): web address, key name, default models. |
| `providers.py` | The actual code that talks to each AI company over the internet. |
| `retry.py` | Waits and tries again when the company says "too many requests". |
| `check.py` | `python -m app.llm.check`: a quick test that your model and key work. |

### `app/cost/`

| File | What it does |
| --- | --- |
| `prices.py` | Turns tokens into money using the price table in settings. |
| `ledger.py` | Writes one row per AI call and adds up the totals. |

### `app/audit/`

| File | What it does |
| --- | --- |
| `log.py` | The tamper-proof diary. `verify()` recomputes every fingerprint to prove nothing was changed. |

### `app/eval/`: experiments for the FYP report

| File | What it does |
| --- | --- |
| `configs.py` | The four evaluation set-ups (RAG on/off, Claim Checker on/off, model routing on/off). |
| `traps.py` | Trick questions that tempt the AI to make things up. `python -m app.eval.traps` |
| `noisy.py` | A pretend AI that gets facts slightly wrong on purpose, to test the fact checker. |
| `costs.py` | Cost per verified outcome for each of the four set-ups. `python -m app.eval.costs` |

### `app/sandbox/`: the fake agency

| File | What it does |
| --- | --- |
| `seed.py` | `python -m app.sandbox.seed`: creates the tables and loads the fake data. Safe to run twice. |
| `data/agency.json` | The agency's name and cities. |
| `data/staff_agents.json` | 8 staff (S-01 to S-08) with roles: admin, sales manager, property agent, accountant. |
| `data/properties.json` | 25 properties (P-001 to P-025) with prices, sizes and amenities. |
| `data/leads.json` | 10 leads (L-0001 to L-0010). |
| `data/knowledge.json` | 16 FAQ and policy answers. |
| `data/appointments.json` | Viewings already booked. |
| `data/ledger.json` | Rent, commission and payment records. |

### `tests/`

One test file per part of the system. The name tells you what it tests,
e.g. `test_claim_checker.py` tests `app/claims/checker.py`. The special
ones:

| File | What it does |
| --- | --- |
| `conftest.py` | Shared setup for all tests: a fresh in-memory database with the sandbox loaded. |
| `test_approval_bypass.py` | Plays the attacker: tries every trick to get past the gate and checks each one fails. |
| `test_trap_questions.py` | Trick questions must never get a made-up answer through. |
| `test_postgres.py` | Tests that need a real Postgres. Skipped unless you set `GAT_TEST_POSTGRES_URL`. |
| `test_providers.py` | Tests the AI company connectors without touching the internet. |

## 8. How to run it on Windows

You need **Python 3.11 or newer** and **Git**. Use **PowerShell**. All
commands are run from the project folder, e.g.
`D:\FYP\real-e-state_agentic_systems`.

### Step 1: create a virtual environment and install

```powershell
cd D:\FYP\real-e-state_agentic_systems
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
```

You will see `(.venv)` at the start of the line. Run `.venv\Scripts\activate`
again every time you open a new PowerShell window.

### Step 2: make your settings file

```powershell
Copy-Item .env.example .env
notepad .env
```

In `.env`, change these lines:

```ini
# Easiest: a SQLite file, no Docker needed. (Use the Postgres line instead if you run Docker.)
GAT_DATABASE_URL=sqlite:///gat.db

# Free Groq models for development
GAT_MODEL_PROVIDER=groq
GAT_MODEL_SMALL=openai/gpt-oss-20b
GAT_MODEL_LARGE=openai/gpt-oss-120b
GAT_GROQ_API_KEY=gsk_your_key_here
```

Get a free Groq key at https://console.groq.com/keys. Paste it with **no
spaces and no quotes**. Keep `.env` private: never commit it or share it.

If you want to run without any AI key at all, leave
`GAT_MODEL_PROVIDER=stub`. Everything still works with fixed pretend answers.

### Step 3: check the AI connection

```powershell
python -m app.llm.check
```

It sends a few tiny questions to the small and the large model and tells you if
your key and model names work.

### Step 4: load the fake agency and try the demo

```powershell
python -m app.sandbox.seed
python -m app.demo --approvals
```

The seed command creates the tables and loads the fake leads, properties and
staff. The demo runs real tasks and fills the approval queue so you have
something to approve.

To try without touching your database (a throwaway one in memory):

```powershell
python -m app.demo --sqlite
python -m app.demo --sqlite --replies --agents --report
```

### Step 5: start the web server

```powershell
uvicorn app.api.main:app --reload
```

Leave this window open. `--reload` restarts the server when you change code.
Stop it with **Ctrl+C**.

### Step 6: use it in the browser

- **http://localhost:8000/docs**: every API endpoint with a **Try it out**
  button. Open `POST /enquiries`, click **Try it out**, paste this and press
  **Execute**:

  ```json
  {"name": "Sample Buyer", "phone": "+92 300 0000999",
   "message": "Salam, I want to buy a 2 bed flat in Gulshan-e-Iqbal, budget 1.5 crore, urgent please."}
  ```

  Copy the `task_id` from the answer into `GET /tasks/{task_id}` to see its
  audit trail. `GET /audit/verify` checks the whole chain.

- **http://localhost:8000/queue**: the approval page. Sign in as a staff
  member with password `demo1234`:
  - `S-01` Ayesha (admin)
  - `S-02` Faisal (sales manager)
  - `S-03` Hina (property agent)
  - `S-08` Imran (accountant)

  Each person sees only the approvals their role may decide.

### Step 7: run the tests

```powershell
pytest
```

Tests always use the stub model and an in-memory database, so they are free
and do not touch your `.env` database or your Groq key.

### Optional: use Postgres with Docker instead of SQLite

Install Docker Desktop, open it, then:

```powershell
docker compose up -d db
```

and in `.env` use
`GAT_DATABASE_URL=postgresql+psycopg://gat:gat@localhost:5432/gat`. Then do
steps 4 to 6 as before. `docker compose down -v` stops it and wipes the data.

> **Urdu note:** Windows par: venv banayein, `.env.example` ko `.env` mein
> copy karein, Groq key aur models likhein, `python -m app.sandbox.seed`
> chalayein, phir `uvicorn app.api.main:app --reload`. Browser mein `/docs`
> aur `/queue` kholein. Password `demo1234` hai.

## 9. Common problems

| Problem | What to do |
| --- | --- |
| `python` is not found | Install Python 3.11+ from python.org and tick "Add Python to PATH". |
| `.venv\Scripts\activate` is blocked | Run PowerShell commands one by one; or use `cmd` and run `.venv\Scripts\activate.bat`. |
| `ModuleNotFoundError: app` | You are not in the project folder, or you forgot `pip install -e ".[dev]"`. |
| Groq says **401** (bad key) | Check the key in `.env` has no spaces or quotes. Also check Windows has no old `GROQ_API_KEY` environment variable: a plain `GROQ_API_KEY` set in Windows wins over `.env`. |
| Groq says the model does not exist | Old Llama models were retired. Use `openai/gpt-oss-20b` and `openai/gpt-oss-120b`. |
| Groq says **429** (too many requests) | The free tier has limits. The code waits and retries; just wait a minute. |
| `/queue` is empty | Run `python -m app.demo --approvals` first, with the same `GAT_DATABASE_URL` as the server. |
| Port 8000 already in use | Another server is running. Close it, or run `uvicorn app.api.main:app --reload --port 8001`. |
| Want a fresh start (SQLite) | Stop the server, delete `gat.db`, run `python -m app.sandbox.seed` again. |

## 10. "I want to change X, which file do I open?"

| I want to... | Open |
| --- | --- |
| change a setting or add a new one | `app/config.py` and `.env.example` |
| change who may approve an action, or its timeout | `app/approval/catalog.py` |
| add or change a safety rule | `app/approval/rules.py` (and add a test in `tests/test_approval_rules.py`) |
| change how leads are scored | `app/agents/lead_qualification.py` (`score_lead`) |
| change the "who to call first" score | `app/tools/lead_priority.py` (cut-offs: `GAT_PRIORITY_CALL_FIRST`, `GAT_PRIORITY_FOLLOW_UP`) |
| change when a "no reply" reminder is sent, or its wording | `GAT_FOLLOWUP_AFTER_MINUTES` (2880 = 2 days); wording in `app/agents/crm_followup.py` |
| change the "time saved" estimate in the monthly report | `GAT_MINUTES_SAVED_PER_*` and `GAT_STAFF_HOUR_COST_PKR` in `app/config.py` |
| change how replies are written | `app/agents/responder.py` |
| add a new fake property, lead or FAQ | `app/sandbox/data/*.json`, then run `python -m app.sandbox.seed` |
| add a new database column or table | `app/models.py` |
| add a new API endpoint | `app/api/main.py` |
| switch AI company or model | `.env` (`GAT_MODEL_PROVIDER`, `GAT_MODEL_SMALL`, `GAT_MODEL_LARGE`) |
| add a new AI company | `app/llm/presets.py` and `app/llm/providers.py` |
| change AI prices for the cost report | `GAT_MODEL_PRICES` in `.env` |
| add a new agent | a new file in `app/agents/` (copy a small one like `content.py`), add it to the team list at the bottom of `app/orchestrator/orchestrator.py` and to `app/agents/__init__.py`, and add a test |

When you change code, run `pytest` before you commit. If the tests still
pass, you did not break anything they check.
