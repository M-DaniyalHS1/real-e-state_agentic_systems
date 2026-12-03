# Switching on WhatsApp — handover guide for the company

This guide is for the real-estate company that takes over this system. It
explains, step by step, how to connect **your own** WhatsApp Business number,
so customers can message you on WhatsApp and get replies from the AI team.

**Nothing in the code needs to change.** WhatsApp support is already built in
and is simply switched **off**. You fill in six lines in the `.env` file and
switch it on.

> Until then (and in the FYP demo) the website chat page at `/chat` does the
> same job: same agents, same fact check, same manager approval.

---

## How it works once it is on

1. A customer sends a WhatsApp message to your business number, e.g.
   *"DHA mein 3 bedroom chahiye, budget 2 crore"*.
2. Meta (WhatsApp's owner) forwards it to your server at
   `https://YOUR-DOMAIN/whatsapp/webhook`. The server checks Meta's signature,
   so nobody else can pretend to be a customer.
3. The AI team handles it exactly like a website chat message: Lead
   Qualification creates and scores the lead (with the customer's WhatsApp
   number and name), the Responder writes a reply **in the customer's own
   language** (English or Roman Urdu), and the Claim Checker checks every fact.
4. The reply waits on the **Approvals** page. A manager reads it and presses
   *Approve* (or *Reject*).
5. Only after approval, the reply is sent back to the customer on WhatsApp.
   You can watch every step on the dashboard's *Live activity* page.

Two WhatsApp rules the system follows for you:

- **24-hour window.** WhatsApp only allows a normal reply within 24 hours of
  the customer's last message. If a manager approves later than that, the
  system refuses to send and the Approvals/audit log says why. (Starting a
  conversation yourself, or replying after 24 hours, needs Meta-approved
  "template" messages, which this version does not send.)
- **Duplicates.** Meta sometimes delivers the same message twice. The system
  handles each message only once.

Photos, voice notes and stickers are noted but not answered by the AI (it
only reads text). Your staff can follow up on those directly.

---

## What you need before you start

| You need | Why |
|---|---|
| A Facebook account for the person setting it up | to log in to Meta's developer site |
| A **Meta Business portfolio** (business.facebook.com) for the company | WhatsApp numbers belong to a business |
| A **phone number** that is **not** already on the normal WhatsApp / WhatsApp Business app | it becomes the API number (or remove it from the app first) |
| A **server (VPS)** with a **domain name** and **HTTPS** | Meta only sends messages to a public `https://` address |
| A payment method in Meta Business settings | Meta charges per conversation after the free allowance |

Meta's prices change; check Meta's official WhatsApp pricing page for
Pakistan before going live. Replies to customers who message you first
(service conversations) are the cheapest kind.

---

## Step 1 — Create the Meta app

Meta renames menus from time to time, so the exact words may differ slightly.

1. Go to **developers.facebook.com** → *My Apps* → **Create app**.
2. Choose the use case **"Connect with customers through WhatsApp"** (or type
   *Business* → add the **WhatsApp** product).
3. Connect it to your company's **Business portfolio**.
4. Open **WhatsApp → API Setup**. Here you will see:
   - a **Phone number ID** (a long number, *not* the phone number itself),
   - a **WhatsApp Business Account ID** (WABA ID),
   - a sample request whose web address contains the API version, e.g.
     `https://graph.facebook.com/v25.0/...` (note the `v25.0` part).
5. Under *Step 5 / Add phone number*, add and verify **your real business
   number**, and set its display name (Meta reviews the name). Meta's free
   test number also works for a first try, but it can only message up to 5
   phone numbers you list there.

## Step 2 — Get a permanent access token

The token shown on the API Setup page expires after about 24 hours. For a
real server, make a permanent one:

1. Go to **business.facebook.com → Settings → Users → System users**.
2. **Add** a system user (role *Admin*), then **Assign assets**: give it your
   app and your WhatsApp account with full control.
3. Press **Generate new token**, pick your app, and tick the permissions
   **`whatsapp_business_messaging`** and **`whatsapp_business_management`**.
   Choose *never expire* if offered.
4. Copy the token (it starts with `EAA...`). Keep it secret.

## Step 3 — Get the App secret

In the developer site: **App settings → Basic → App secret → Show**. Copy it.
The server uses it to check that every message really comes from Meta.

## Step 4 — Make up a verify token

Invent a long random password, e.g. `sandbox-estates-7Gq2kP9xLm`. You will type
it in two places (the `.env` file and Meta's webhook page) so Meta can prove
it is talking to your server.

## Step 5 — Fill in `.env` on the server

Open the `.env` file in the project folder on the server and add:

```env
GAT_WHATSAPP_ENABLED=true
GAT_WHATSAPP_ACCESS_TOKEN=EAAG...your permanent token...
GAT_WHATSAPP_PHONE_NUMBER_ID=106540352242922
GAT_WHATSAPP_BUSINESS_ACCOUNT_ID=102290129340398
GAT_WHATSAPP_VERIFY_TOKEN=sandbox-estates-7Gq2kP9xLm
GAT_WHATSAPP_APP_SECRET=abc123...your app secret...
# Only if Meta's API Setup page shows a different version:
# GAT_WHATSAPP_API_VERSION=v25.0
```

(The numbers above are examples. Use yours.) Never put these values in the
code, in git, or in a chat. Then restart the app.

Check it:

```bash
python -m app.whatsapp_check
```

It shows which settings are filled in (secrets only as *set (hidden)*) and asks
Meta which number the token belongs to. If it prints *Connected to WhatsApp
number ...*, the token and Phone number ID are right.

## Step 6 — Put the server online with HTTPS

Meta must be able to reach `https://YOUR-DOMAIN/whatsapp/webhook`.

A simple, common setup on a Linux VPS (Ubuntu):

1. Point your domain (e.g. `ai.sandboxestates.pk`) to the VPS's IP address
   (an *A record* at your domain company).
2. Run the app on the VPS as usual (`docker compose up -d` for the database,
   then `uvicorn app.api.main:app --host 127.0.0.1 --port 8000`, ideally as a
   service so it restarts by itself).
3. Install **Caddy** (it gets the HTTPS certificate automatically) with this
   `/etc/caddy/Caddyfile`:

   ```
   ai.sandboxestates.pk {
       reverse_proxy 127.0.0.1:8000
   }
   ```

   Then `sudo systemctl reload caddy`. (Nginx + Let's Encrypt works too.)
4. Open `https://ai.sandboxestates.pk/dashboard` in a browser to confirm it works.

## Step 7 — Connect the webhook in Meta

1. In the developer site: **WhatsApp → Configuration → Webhook → Edit**.
2. **Callback URL:** `https://YOUR-DOMAIN/whatsapp/webhook`
3. **Verify token:** the same text as `GAT_WHATSAPP_VERIFY_TOKEN`.
4. Press **Verify and save**. (If it fails: the app is not reachable over
   HTTPS, WhatsApp is not switched on in `.env`, or the token differs.)
5. Under **Webhook fields**, **subscribe to `messages`**.
6. Switch the app from *Development* to **Live** mode when you are ready for
   real customers (Meta may ask for business verification first).

## Step 8 — Test it end to end

1. From your own phone, send *"Salam, DHA mein 3 bedroom chahiye"* to the
   business number.
2. On the dashboard's **Live activity** page, watch the agents work.
3. On the **Approvals** page, approve the reply.
4. The reply arrives on your phone in Roman Urdu. Try an English message too.

Quick connection test without the agents (your phone must have messaged the
business number in the last 24 hours):

```bash
python -m app.whatsapp_check --send 923001234567
```

---

## Switching it off again

Set `GAT_WHATSAPP_ENABLED=false` in `.env` and restart. The webhook address
then answers *not found*, and nothing is sent to WhatsApp.

## Troubleshooting

| What you see | Likely cause |
|---|---|
| `whatsapp_check` says *(#190) ... access token* | token wrong or expired: make a permanent System User token (Step 2) |
| `whatsapp_check` says *(#100) ...* | wrong Phone number ID, or the token has no access to that number |
| Meta: *callback URL or verify token couldn't be validated* | not reachable over HTTPS, WhatsApp off in `.env`, or verify tokens differ |
| Messages arrive in Meta but nothing on the dashboard | `messages` field not subscribed (Step 7.5), or wrong `GAT_WHATSAPP_APP_SECRET` (server log shows *401 bad signature*) |
| Approval done but reply refused with *24 hours* | the customer's last message is older than 24 hours; contact them another way |
| Reply refused with *(#131030)* | with Meta's test number: the customer's number is not in the 5 allowed test numbers |

## Where the code is (for a developer)

| File | What it does |
|---|---|
| `app/api/whatsapp.py` | the `/whatsapp/webhook` address (set-up check, signature check) |
| `app/chat/whatsapp.py` | reads Meta's deliveries and hands messages to the agents |
| `app/adapters/whatsapp_sender.py` | sends approved replies through Meta; 24-hour rule |
| `app/adapters/messaging.py` | calls the sender as the last step of an approved WhatsApp message |
| `app/whatsapp_check.py` | the check / test command |
| `tests/test_whatsapp.py` | tests with a pretend Meta (never calls the real one) |
