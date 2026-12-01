# Connect a Gmail account (real emails for the demo)

By default the system never sends anything: every "sent" message is only saved in the
database. These steps switch on **real email through your new Gmail account**. Only
messages whose channel is `email` are sent this way, and only **after** the Claim Checker
has checked the facts and a staff member has clicked **Approve** on the queue page.
WhatsApp and SMS stay pretend.

It takes about 10 minutes. You need: the new Gmail account, your phone (for Google's
2-Step Verification) and the project folder `D:\FYP\real-e-state_agentic_systems`.

> **Never paste the password into a chat, an email, or the code.** It goes only into the
> `.env` file on your own PC. Git ignores `.env`, so it is never uploaded to GitHub.

---

## Part A: in your Gmail account (Google's side)

**Step 1. Sign in.** Open <https://myaccount.google.com> in your browser and sign in with
the **new** Gmail account (check the picture at the top right is the new one).

**Step 2. Turn on 2-Step Verification.** Google only gives App Passwords to accounts with
2-Step Verification.
1. Click **Security** on the left (on a phone: "Security & sign-in").
2. Under "How you sign in to Google", click **2-Step Verification**.
3. Click **Turn on** and follow the steps (Google sends a code to your phone).

**Step 3. Make an App Password.** This is a separate 16-letter password just for this
project. Your normal Gmail password is never used, and you can delete this one any time.
1. Open <https://myaccount.google.com/apppasswords>
   (or search "App passwords" in the search box at the top of your Google Account page).
2. In "App name" type something like `FYP real estate` and click **Create**.
3. Google shows a yellow box with 16 letters, like `abcd efgh ijkl mnop`.
   **Copy it now**: Google shows it only once. (If you lose it, delete it and make a new one.)

> "App passwords" missing? Usually 2-Step Verification is not on yet (Step 2), or the account
> is a school/work account whose admin has blocked it. Use a normal personal @gmail.com account.

---

## Part B: on your PC (the project's side)

**Step 4. Open the `.env` file.** In the project folder `D:\FYP\real-e-state_agentic_systems`,
open `.env` with Notepad or VS Code. (No `.env` yet? Copy `.env.example` and rename the copy
to `.env`.)

**Step 5. Add these lines at the bottom** and fill in your own details:

```
# --- Real email (Gmail) ---
GAT_EMAIL_PROVIDER=gmail
GAT_EMAIL_ADDRESS=your.new.account@gmail.com
GAT_EMAIL_PASSWORD=abcd efgh ijkl mnop
GAT_EMAIL_FROM_NAME=Sandbox Estates
GAT_EMAIL_TEST_RECIPIENT=your.own.inbox@gmail.com
```

What each line means:

| Line | Meaning |
|---|---|
| `GAT_EMAIL_PROVIDER=gmail` | Switch real email on. `sandbox` (or deleting the line) switches it off again. |
| `GAT_EMAIL_ADDRESS` | The new Gmail address that sends the emails. |
| `GAT_EMAIL_PASSWORD` | The 16-letter App Password from Step 3 (with or without the spaces, both work). Not your normal password. |
| `GAT_EMAIL_FROM_NAME` | The name customers see next to the address. |
| `GAT_EMAIL_TEST_RECIPIENT` | **Demo safety switch.** Every email goes to this one inbox instead of the customer, with a line at the top saying who it was meant for. Put your own (or your supervisor's) address here for the FYP demo. |

Save the file.

**Step 6. Check the settings.** Open PowerShell in the project folder, turn on the virtual
environment as usual (`.venv\Scripts\activate`), then run:

```
python -m app.email_check
```

It shows what it found (the password only as "set (hidden)") and says `Settings look
complete.` If it says `PROBLEM: ...`, fix that line in `.env` and run it again.

**Step 7. Send yourself one test email:**

```
python -m app.email_check --send
```

It should say `Sent!`. Look in the inbox of `GAT_EMAIL_TEST_RECIPIENT` (and the **Spam**
folder: the first email from a new account often lands there; mark it "Not spam").

---

## Part C: see it work in the app

1. Start the app as usual (`uvicorn app.api.main:app --reload`).
2. Ask the Responder to answer a customer who writes by email. Saima Rehman (`L-0008`) in
   the pretend agency contacts us by email. In <http://localhost:8000/docs>, open
   **POST /replies**, click **Try it out**, and send:
   ```json
   {"lead_id": "L-0008", "message": "Is P-008 still available?"}
   ```
3. The Claim Checker checks the draft. Open <http://localhost:8000/queue>, log in as the
   sales manager (`S-02`, password `demo1234`) and click **Approve**.
4. The email arrives in your test inbox, starting with
   `[Demo: this email was meant for saima@example.com]`.

If you leave `GAT_EMAIL_TEST_RECIPIENT` empty, emails go to the customers' own addresses.
The pretend customers have made-up `@example.com` addresses, so the system refuses those
(before anyone is asked to approve) instead of emailing nobody. To email a real customer,
create the enquiry with their real address (`POST /enquiries` with `"email"` and
`"channel": "email"`).

---

## If something goes wrong

| Message | What to do |
|---|---|
| `Gmail refused the login` | The address or App Password in `.env` is wrong. Make a new App Password (Step 3) and paste it again. Your normal Gmail password does not work here. |
| `GAT_EMAIL_PASSWORD is empty` | The line is missing, misspelled, or has `#` in front of it. |
| `unknown GAT_EMAIL_PROVIDER` | Spelling: it must be exactly `gmail` or `sandbox`. |
| `made-up sandbox address` | Set `GAT_EMAIL_TEST_RECIPIENT` (Step 5), or use a lead with a real address. |
| `this customer has no email address` | That lead has only a phone number. Pick a lead with an email, or send by WhatsApp. |
| `TimeoutError` / `OSError` | No internet, or the network blocks port 465 (some university Wi-Fi does). Try a phone hotspot. |
| Email went to Spam | Normal for a brand-new account. Open it and click "Not spam". |

**To switch real email off:** change the line to `GAT_EMAIL_PROVIDER=sandbox` and restart the app.

**To stop the app's access completely:** delete the App Password at
<https://myaccount.google.com/apppasswords>. Nothing else in your Gmail changes.

---

## Later: the company's own email

When the system is sold, the company sends from its own domain (for example
`bookings@theiragency.pk`). Only `.env` changes, not the code:

- **Google Workspace** on their domain: same steps, with their address and an App Password
  of that account (their admin must allow App Passwords).
- **Another mail service** (Microsoft 365, Zoho, Brevo...): set `GAT_EMAIL_SMTP_HOST` and
  `GAT_EMAIL_SMTP_PORT` to that service's SMTP server (it must support SSL on port 465),
  and use their address and SMTP password.
- Remove `GAT_EMAIL_TEST_RECIPIENT` so the customers really get the emails.
- Ask their IT person to set up SPF and DKIM for the domain, so emails do not land in Spam.

Code: `app/adapters/email_sender.py` (does the sending), `app/adapters/messaging.py` (calls it
as the last step of an approved email), `app/email_check.py` (the check command),
`tests/test_email_gmail.py` (tests, using a pretend Gmail server).
