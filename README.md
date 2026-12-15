# BriefReady (Round 2 prototype)

Paste a customer's message or email. BriefReady fills a predefined checklist for that project type, shows what is
**confirmed, unclear or missing**, drafts a **confirmation email**, reads the customer's **reply**, and repeats until the
brief is complete. It follows the Round 1 flowchart step by step.

## Quick start

```bash
python -m venv venv
source venv/bin/activate            # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                # Windows: copy .env.example .env
# open .env and paste your key:  GROQ_API_KEY=...
uvicorn app.main:app --reload
```
Open http://localhost:8000

## The .env file (all the blanks you may need to fill)

| Setting | Needed? | What it is |
|---|---|---|
| `GROQ_API_KEY` | Yes | Key from https://console.groq.com/keys |
| `GROQ_MODEL` | No | Defaults to `openai/gpt-oss-120b` |
| `DATABASE_URL` | No | Blank = local SQLite file. For PostgreSQL: `postgresql+psycopg2://USER:PASS@HOST:5432/DB` (also `pip install psycopg2-binary`) |
| `TEAM_PASSWORD` | No | One shared password. Blank = no login |
| `SMTP_*` | No | Turns on the **Send email** button (587 = STARTTLS, 465 = SSL) |
| `IMAP_*` | No | Turns on the **Check for reply** button. Blank `IMAP_USER`/`IMAP_PASSWORD` reuse the SMTP ones |
| `LANGSMITH_API_KEY` | No | Optional tracing |

## How the flowchart maps to the code

| Flowchart step | Where it happens |
|---|---|
| Team creates a project, picks type, predefined fields load | `app/templates_data.py`, `pipeline.create_project` |
| Team pastes the customer's message | web page, `POST /api/projects/{id}/messages` |
| LLM parses the message into fields (value, quote, status) | `app/extraction.py` (**LangChain + Groq**, structured output) |
| Code verifies every quote | `app/verify.py`, used in `pipeline.process_message` |
| Fields marked Confirmed / Unclear / Missing; checklist updates | `pipeline.process_message`, `pipeline.summarize` |
| App drafts the confirmation email | `app/crews.py` **CrewAI** crew (Gap Analyst + Email Writer), `pipeline.draft_email` |
| Customer replies, team pastes the reply | same paste box (auto-detected as a reply) |
| Ambiguous answers go to the team | **CrewAI** Reply Reviewer + the "Needs your approval" list |
| Repeat until all required fields are confirmed | `summarize()["ready"]` |
| Brief ready | "Copy brief" button, `GET /api/projects/{id}/brief` |

Safeguards: quotes are checked in code, so an invented value is dropped; a new value that disagrees with a confirmed one
is never applied silently; a general "ok sure" never confirms anything; every change is stored in the change history.
If the CrewAI step fails, the email falls back to a plain template so the app keeps working.

## Optional: automatic email

Fill the `SMTP_*` and `IMAP_*` values (for Gmail use `smtp.gmail.com` / `imap.gmail.com` and an App Password), add the
customer's email address on the project, then:

1. **Send email** sends the confirmation email. The subject gets a tag like `[BR-3]`; keep it when the customer replies.
2. **Check for reply** reads the inbox for that tag, takes only the customer's new text (quoted history is removed),
   and runs it through the same parsing and approval steps as a pasted reply. A reply is never read twice.

Without these settings, copy the email and paste the reply by hand. Everything else works the same.

## Try the interface without a Groq key

```bash
python tests/demo_server.py          # then open http://localhost:8000
```
This uses a tiny rule-based fake instead of the AI, only so you can click through the screens. It is not the real extraction.

## Tests

`tests/ui_test.js` runs the real page in a simulated browser (jsdom) against the demo server: create a project, paste a
request, check the fields fill, draft the email, mark it sent, paste a reply, approve a conflict.
```bash
python tests/demo_server.py 8766 &   # in one terminal
cd tests && npm install jsdom && node ui_test.js
```

Python tests:

```bash
pytest -q
```
The tests replace the AI calls with fakes, so they run without a key. They cover the whole flow, including invented
quotes, conflicts, approvals, the email cycle and the fallback.

## Running the accuracy test

`tests/accuracy/requests.json` holds 25 varied client requests (websites, mobile apps, online stores, plus Hinglish and vague-time cases) with proposed field labels (`confirmed`, `unclear`, `missing`). Run the parser pipeline across all 25 requests and write `docs/accuracy_report.md`:

```bash
python tests/accuracy/run.py
```

- When `GROQ_API_KEY` is set in `.env`, `run.py` uses the live Groq model and compares the results against `docs/accuracy_baseline.md`.
- Without an API key (or with `--mock`), it falls back to a mocked parser so the script still runs offline:

```bash
python tests/accuracy/run.py --mock
```

A fixed 5-case subset also runs inside `pytest -q` with mocked AI (`tests/test_accuracy.py`).

## Not done yet (honest list)

- The email send/read code is tested with mocks only, not against a real mail server.
- The web page was syntax-checked and served, but not clicked through in a browser.
- One shared team password, not individual accounts or roles.
- The live Groq calls need your key; they were not run during development, only the surrounding code and fakes were tested.
