"""All the project's settings (the "control panel") in one place.

What it does: lists every setting the app uses, with a sensible default, for
example the database address, the lead score needed to count as "hot", or how
long a manager has to approve a WhatsApp reply.

Why: so nothing is hard-coded in the other files. To change a setting without
touching code, set an environment variable that starts with GAT_. For example
GAT_HOT_THRESHOLD=80 makes it harder for a lead to be called "hot". A .env
file in the project folder works too.
"""
from functools import lru_cache

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# Quote marks that sometimes end up around a pasted API key: straight quotes,
# backticks, and the "curly" quotes that Word, WhatsApp or a web page put in.
_KEY_QUOTES = "\"'`\u201c\u201d\u2018\u2019"


class Settings(BaseSettings):
    """Every setting, with its default. Each one can be replaced by a GAT_ variable."""

    # How settings are read: every name below can be set as GAT_<NAME IN CAPITALS>,
    # in your environment or in the .env file; unknown GAT_ names are ignored.
    # HOW TO CHANGE A SETTING: put a line such as GAT_HOT_THRESHOLD=80 in .env,
    # or change the default value after "=" below. HOW TO ADD ONE: add a new
    # line here (name: type = default) and read it elsewhere as settings.<name>.
    model_config = SettingsConfigDict(env_prefix="GAT_", env_file=".env", extra="ignore", populate_by_name=True)

    # Where the database lives. Tests swap this for a throwaway SQLite database.
    database_url: str = "postgresql+psycopg://gat:gat@localhost:5432/gat"

    # --- AI model ------------------------------------------------------------
    # Which AI company answers. One of:
    #   "stub"       offline stand-in, fixed answers, no key (the default; tests use it)
    #   "groq"       FREE Llama models on Groq        (key: GAT_GROQ_API_KEY)
    #   "gemini"     FREE Google Gemini (free tier)    (key: GAT_GEMINI_API_KEY)
    #   "ollama"     FREE models on your own computer  (no key)
    #   "anthropic"  PAID Claude Haiku + Sonnet        (key: GAT_ANTHROPIC_API_KEY)
    #   "openai_compatible"  any other OpenAI-style company (set the base URL, key and models)
    # The default models for each are in app/llm/presets.py.
    model_provider: str = "stub"
    # The SMALL model (routing / extraction) and the LARGE one (drafting).
    # Leave empty to use the provider's defaults. Example for Groq:
    #   GAT_MODEL_SMALL=openai/gpt-oss-20b   GAT_MODEL_LARGE=openai/gpt-oss-120b
    model_small: str = ""
    model_large: str = ""
    # API keys. They are secret: never commit them; put them in .env (which
    # git ignores). The plain names GROQ_API_KEY etc. work too.
    groq_api_key: SecretStr | None = Field(default=None, validation_alias=AliasChoices("GAT_GROQ_API_KEY", "GROQ_API_KEY"))
    gemini_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("GAT_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"))
    anthropic_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("GAT_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"))
    # Only for "openai_compatible" (or to point a preset somewhere else).
    model_api_key: SecretStr | None = None
    model_base_url: str = ""
    # Longest reply we let the model write, in tokens (about 4 letters each).
    model_max_output_tokens: int = 1024
    # How random the replies are (0 = always the same, 1 = creative). Low
    # keeps runs comparable. Not sent to Claude, which sets this itself.
    model_temperature: float = 0.2
    # Seconds to wait for one answer before giving up on that try.
    model_timeout_seconds: float = 60.0
    # Rate limits: how many extra tries after "too many requests" or a server
    # error, the first wait in seconds (it doubles each time), and the longest
    # single wait we accept before stopping with an error.
    model_max_retries: int = 4
    model_retry_base_seconds: float = 1.0
    model_retry_max_wait_seconds: float = 60.0
    # Claude only: how hard it thinks ("low" is quick and cheap; empty = model default),
    # and whether Sonnet may hand a declined request to a fallback model.
    anthropic_effort: str = "low"
    anthropic_fallbacks: bool = True

    # Lead scoring thresholds (0-100). A lead scoring 70 or more is "hot"
    # (call them today), 40-69 is "warm", below 40 is "cold".
    hot_threshold: int = 70
    warm_threshold: int = 40

    # --- Approval gate (weeks 3-4) -------------------------------------------
    # Secret for the HMAC that binds an approval to the exact action, and for
    # signing approval-queue login sessions. Change it outside development.
    secret_key: str = "dev-insecure-change-me"

    # Minutes a held action waits for a human before it expires (and is
    # therefore denied). Keys are action types; anything missing falls back to
    # approval_default_timeout_minutes. Override as JSON, e.g.
    #   GAT_APPROVAL_TIMEOUTS='{"send_reply": 15}'
    approval_timeouts: dict[str, int] = {}
    approval_default_timeout_minutes: int = 60
    # Roles that may approve each action type. Overrides the catalogue
    # defaults in app/approval/catalog.py, e.g.
    #   GAT_APPROVAL_ROLES='{"publish_post": ["admin"]}'
    approval_roles: dict[str, list[str]] = {}
    # After approval, the action must be carried out within this window.
    approval_use_window_minutes: int = 15
    # Runs that read untrusted content: only these roles may approve them.
    untrusted_approver_roles: list[str] = ["admin", "sales_manager"]

    # Money rules (PKR). Refunds above the admin threshold need an admin;
    # refunds above the hard cap are refused outright.
    refund_admin_threshold_pkr: int = 100_000
    refund_hard_cap_pkr: int = 1_000_000

    # Viewings inside these hours are booked without a human. Days are
    # 0=Monday .. 6=Sunday, hours are local to agency_timezone, [start, end).
    agency_timezone: str = "Asia/Karachi"
    business_days: list[int] = [0, 1, 2, 3, 4, 5]
    business_hour_start: int = 10
    business_hour_end: int = 19

    # Scheduled job that expires approvals nobody decided.
    approval_sweeper_enabled: bool = True
    approval_sweep_interval_seconds: int = 30

    # Approval queue web page. Every seeded staff member gets this password
    # in the sandbox. Sessions last this many hours.
    demo_password: str = "demo1234"
    session_hours: int = 8

    # --- Dashboard (http://localhost:8000/dashboard) ------------------------
    # The agency name shown at the top of the dashboard's side menu.
    dashboard_agency_name: str = "Sandbox Estates"
    # The brand colour for the light theme and for the dark theme (hex codes).
    # To sell the dashboard to another agency, change these to their logo colour.
    dashboard_accent: str = "#0D7A57"
    dashboard_accent_dark: str = "#3CCF95"
    # Which staff roles may open the dashboard (it shows money and business totals).
    dashboard_roles: list[str] = ["admin", "sales_manager"]

    # --- Customer chat page (http://localhost:8000/chat) --------------------
    # The assistant's name at the top of the chat window. Empty means
    # "<agency name> Assistant", e.g. "Sandbox Estates Assistant".
    chat_assistant_name: str = ""
    # Longest message a customer may type (characters), and most messages in one chat.
    # These stop one visitor from using up the AI model's free allowance.
    chat_max_message_chars: int = 1000
    chat_max_messages: int = 40

    # --- Grounded replies (weeks 5-6) ----------------------------------------
    # The four evaluation configurations of the brief are combinations of
    # these flags (see app/eval/configs.py):
    #   no_rag            rag_enabled=false claim_check_enabled=false model_routing_enabled=false
    #   rag               rag_enabled=true  claim_check_enabled=false model_routing_enabled=false
    #   rag_check         rag_enabled=true  claim_check_enabled=true  model_routing_enabled=false
    #   rag_check_routing rag_enabled=true  claim_check_enabled=true  model_routing_enabled=true
    # The last one is the default.
    # RAG: the Responder drafts from listing data tools and the knowledge base.
    # Off, the model gets only the customer's message.
    rag_enabled: bool = True
    # Claim Checker: prices, sizes, availability and amenities in every
    # outgoing draft are compared by exact match with the data tools before
    # the draft may reach the approval gate. A failed check blocks the draft.
    claim_check_enabled: bool = True
    # Model routing: the small tier classifies the question and drafts
    # FAQ-only replies; the large tier drafts replies about listings. Off,
    # every Responder call uses the large tier.
    model_routing_enabled: bool = True

    # Embeddings for FAQ and policy retrieval. "local" is a deterministic
    # hashing embedder that needs no API key (tests, CI, offline demos).
    embedding_provider: str = "local"
    embedding_dim: int = 512
    # Knowledge chunks below this cosine similarity are not used. A message
    # about listings only gets agency knowledge it clearly asks about, so it
    # has a higher bar.
    retrieval_min_score: float = 0.25
    retrieval_min_score_listing: float = 0.45
    retrieval_top_k: int = 2


    # --- Core agents (weeks 7-9) ---------------------------------------------
    # Appointment: a viewing lasts this long. The agent offers this many free
    # slots, looking this many days ahead, and never a slot starting sooner
    # than viewing_min_notice_hours from now. Reminders go out for viewings
    # starting within reminder_window_hours.
    viewing_minutes: int = 60
    viewing_slots_offered: int = 3
    viewing_search_days: int = 5
    viewing_min_notice_hours: int = 2
    reminder_window_hours: int = 24

    # CRM: a lead nobody has contacted for this many days is "stale". One
    # review drafts at most followup_batch_limit reactivation messages, so a
    # bug can never spam the whole lead list.
    stale_after_days: int = 14
    followup_batch_limit: int = 5

    # --- Auto follow-up for customers who stopped replying -------------------
    # We replied to a customer, and they have not written back. After this
    # many minutes the Follow-up Assistant drafts ONE friendly reminder in the
    # customer's language (English or Roman Urdu). It still waits in
    # Approvals for a person's OK, like every outgoing message.
    # 2880 minutes = 2 days. For a live demo set GAT_FOLLOWUP_AFTER_MINUTES=2.
    followup_after_minutes: int = 2880
    # True = the web app checks for quiet customers by itself in the background.
    # (The "Draft follow-ups now" button on the dashboard works either way.)
    followup_auto_enabled: bool = True
    # How often the background check runs, in seconds (300 = every 5 minutes).
    followup_check_interval_seconds: int = 300

    # --- Lead priority ("who to call first", dashboard Leads page) ------------
    # Leads with at least this many priority points are "Call first";
    # at least the second number are "Follow up soon"; the rest "Low priority".
    priority_call_first: int = 65
    priority_follow_up: int = 40

    # --- Monthly report: time saved (an estimate) ------------------------------
    # Roughly how many minutes a member of staff would spend doing each job by
    # hand. The report adds them up for everything the AI did, then takes off
    # the time staff spent approving. EDIT these to match your own office.
    minutes_saved_per_reply: float = 6.0
    minutes_saved_per_lead_scored: float = 4.0
    minutes_saved_per_viewing_booked: float = 15.0
    minutes_saved_per_followup: float = 5.0
    minutes_saved_per_reminder: float = 3.0
    # What one hour of staff time costs the agency, in rupees (to show the
    # value of the time saved next to the AI cost). An estimate; change it.
    staff_hour_cost_pkr: float = 1000.0

    # Content: the platforms the agency posts on.
    post_platforms: list[str] = ["facebook", "instagram", "zameen", "olx"]

    # Collections: payment reminders go out for amounts due within this many
    # days, and for anything already overdue.
    collections_window_days: int = 7

    # Voice: longest hand-over note the agent may leave for a staff member.
    handover_summary_max_chars: int = 500

    # --- Cost and reporting (week 10) ----------------------------------------
    # Price of each model, in US dollars per ONE MILLION tokens, separately
    # for what we send ("input") and what comes back ("output"). Every model
    # call is priced with this table and written to the cost ledger.
    #
    # The two stub models are offline and really cost nothing. They are
    # given PLACEHOLDER prices shaped like a typical cheap model and a typical
    # strong model (the strong one about 12 times dearer), so the report and
    # the four-way comparison show realistic differences. When a real
    # provider is chosen, add its model names and published prices, e.g.
    #   GAT_MODEL_PRICES='{"my-small-model": {"input": 0.8, "output": 4}, "my-large-model": {"input": 3, "output": 15}}'
    # (Setting the variable replaces the whole table.) A model missing from
    # the table is still logged, but its cost shows as "unpriced".
    #
    # Free models (Groq, Gemini free tier, Ollama) are priced at 0, so the
    # report shows USD 0 while developing. Claude has its published prices.
    model_prices: dict[str, dict[str, float]] = {
        "stub-small": {"input": 0.25, "output": 1.25},
        "stub-large": {"input": 3.00, "output": 15.00},
        # Free for development.
        "openai/gpt-oss-20b": {"input": 0, "output": 0},
        "openai/gpt-oss-120b": {"input": 0, "output": 0},
        "gemini-2.5-flash-lite": {"input": 0, "output": 0},
        "gemini-2.5-flash": {"input": 0, "output": 0},
        "llama3.2:3b": {"input": 0, "output": 0},
        "llama3.1:8b": {"input": 0, "output": 0},
        # Paid, for the public version (Anthropic list prices, USD per million tokens).
        "claude-haiku-5-5": {"input": 0.10, "output": 0.50},
        "claude-sonnet-5-5": {"input": 2.00, "output": 10.00},
    }
    # Exchange rate used to show costs in Pakistani rupees as well.
    usd_to_pkr: float = 280.0
    # Optional spending cap for ONE task, in US dollars. Once a task has
    # spent this much, its next model call is refused and the task fails,
    # so a stuck agent cannot run up a bill. Empty (None) means no cap.
    task_budget_usd: float | None = None
    # Human time: roughly how many minutes a member of staff spends on one
    # approval decision, and on one hand-over call back. Used only to
    # estimate "human time" in the weekly report.
    review_minutes_per_approval: float = 2.0
    minutes_per_callback: float = 5.0

    # --- Real email (Gmail) ---------------------------------------------------
    # Where emails go. "sandbox" (the default) = nothing leaves the computer;
    # every email is only saved in the outbound_messages table, as before.
    # "gmail" = emails whose channel is "email" are REALLY sent through your
    # Gmail account, after the approval gate and the Claim Checker said yes.
    # Step-by-step setup in plain words: docs/GMAIL_SETUP.md.
    email_provider: str = "sandbox"
    # The Gmail address the emails are sent from, e.g. sandbox.estates.demo@gmail.com.
    email_address: str = ""
    # That account's 16-letter Google "App Password" (NOT your normal Gmail
    # password). SECRET: only ever in .env, never in code or chat.
    # GAT_GMAIL_APP_PASSWORD works as a name too.
    email_password: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("GAT_EMAIL_PASSWORD", "GAT_GMAIL_APP_PASSWORD"))
    # The name customers see next to the address, e.g. "Sandbox Estates <...@gmail.com>".
    email_from_name: str = "Sandbox Estates"
    # DEMO SAFETY SWITCH (recommended): if set, EVERY real email goes to this
    # one inbox instead of the customer, with a line saying who it was meant
    # for. Put your own address here for the FYP demo. Leave empty only when
    # the customers' addresses are real and you want them to get the emails.
    email_test_recipient: str = ""
    # Gmail's sending server. For the company later, change these to their
    # own mail server (e.g. Google Workspace on their domain uses the same ones).
    email_smtp_host: str = "smtp.gmail.com"
    email_smtp_port: int = 465
    # Seconds to wait for Gmail before giving up on one email.
    email_timeout_seconds: float = 20.0

    # --- Real WhatsApp (Meta WhatsApp Cloud API) -------------------------------
    # OFF by default. For the FYP demo the customer chat page (/chat) is used
    # instead. The real-estate company that buys the system switches this on
    # with THEIR OWN Meta account. Step-by-step: docs/WHATSAPP_SETUP.md.
    # False (the default) = the WhatsApp web address answers "not found" and
    # nothing is ever sent to WhatsApp; WhatsApp replies are only saved in the
    # outbound_messages table, as before.
    # True = customers' WhatsApp messages come in through /whatsapp/webhook,
    # go through the same agents, fact check and manager approval as the chat
    # page, and the approved reply is REALLY sent back on WhatsApp.
    whatsapp_enabled: bool = False
    # The "access token" from Meta (best: a permanent System User token).
    # SECRET: only ever in .env. GAT_WHATSAPP_TOKEN works as a name too.
    whatsapp_access_token: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("GAT_WHATSAPP_ACCESS_TOKEN", "GAT_WHATSAPP_TOKEN"))
    # The "Phone number ID" Meta shows on the WhatsApp > API Setup page
    # (a long number such as 106540352242922, NOT the phone number itself).
    whatsapp_phone_number_id: str = ""
    # The "WhatsApp Business Account ID" (WABA ID) from the same page. Only used
    # by the check command, to show the company which account is connected.
    whatsapp_business_account_id: str = ""
    # A password the company MAKES UP (any long random text). They type the same
    # text into Meta's webhook settings, so Meta can prove it is talking to us.
    whatsapp_verify_token: SecretStr | None = None
    # The Meta app's "App secret" (App settings > Basic). Every message Meta
    # sends us is signed with it; messages with a wrong signature are thrown away.
    whatsapp_app_secret: SecretStr | None = None
    # The Meta Graph API version used in the web address, e.g. "v25.0".
    # Use the version shown in the sample request on Meta's API Setup page.
    whatsapp_api_version: str = "v25.0"
    # Meta's API address (only changed in tests or if Meta moves it).
    whatsapp_api_base: str = "https://graph.facebook.com"
    # Seconds to wait for Meta before giving up on one message.
    whatsapp_timeout_seconds: float = 20.0
    # WhatsApp only allows a normal (free-text) reply within 24 hours of the
    # customer's last message. After that a pre-approved "template" is needed,
    # which this system does not send yet, so such replies are refused.
    whatsapp_reply_window_hours: int = 24

    @field_validator("groq_api_key", "gemini_api_key", "anthropic_api_key", "model_api_key", "email_password",
                     "whatsapp_access_token", "whatsapp_verify_token", "whatsapp_app_secret", mode="before")
    @classmethod
    def _clean_api_key(cls, value):
        """Remove stray spaces and quote marks around an API key copied into .env."""
        # Keys pasted into .env often pick up extra characters, for example
        #   GAT_GROQ_API_KEY= "gsk_abc123"   (a space, then quotes)
        # or a hidden tab / Windows line ending at the end. The AI company sees
        # those characters as part of the key and answers "401 wrong key".
        # Step 1: only text needs cleaning (None or an already-secret value is left alone).
        if not isinstance(value, str):
            return value
        # Step 2: peel spaces, tabs, line endings and quote marks (straight,
        # curly from Word/WhatsApp, and backticks) off both ends. Repeat until
        # nothing changes, so a mix like ' "key" ' is fully cleaned.
        cleaned = value
        while True:
            peeled = cleaned.strip().strip(_KEY_QUOTES)
            if peeled == cleaned:
                break
            cleaned = peeled
        # Step 3: an empty result means "no key", same as leaving the line out.
        return cleaned or None

    @model_validator(mode="after")
    def _fill_model_names(self) -> "Settings":
        """Fill in the provider's default SMALL and LARGE models when none were chosen."""
        # Imported here, not at the top, because app.llm itself imports this file.
        from app.llm.presets import preset_for

        preset = preset_for(self.model_provider)
        # A "stub-..." name left over from an old .env file means "not chosen"
        # once a real provider is picked, so it gets the real default too.
        def leftover(name: str) -> bool:
            return not name or (preset.kind != "stub" and name.startswith("stub-"))

        # Fill in the SMALL and LARGE model names if they were left empty.
        if leftover(self.model_small):
            self.model_small = preset.small
        if leftover(self.model_large):
            self.model_large = preset.large
        # Hand back the finished settings.
        return self


@lru_cache  # read the settings once, then reuse the same copy everywhere
def get_settings() -> Settings:
    """Return the app's settings (built the first time, then remembered)."""
    return Settings()
