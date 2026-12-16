# BriefReady

BriefReady turns messy customer emails and messages into a structured, verified requirements checklist (`confirmed`, `unclear`, or `missing`).
It drafts follow-up confirmation emails, routes ambiguous or conflicting replies to a team approval queue, and tracks every change in an audit history.
Teams can also share a no-login customer confirmation link (`/c/{token}`) so clients can review what was understood, confirm the brief, or request changes.

> **Live demo:** https://brief-ready-potb.onrender.com 

## Requirements

- **Python 3.12+** (tested on Python 3.12 and 3.13; see `.python-version`)

## Quick setup (5 commands)

```bash
python -m venv venv
source venv/bin/activate        # Windows PowerShell: .\venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env            # Windows: copy .env.example .env
uvicorn app.main:app --reload
```

Open `http://localhost:8000` in your browser.
Without `GROQ_API_KEY` set, the app still starts using SQLite and displays a clear banner explaining that AI extraction is disabled until you add a key.
If you to use it with a api key use the api key given in the round 3 submission document (It will auto expire after 7 days)

## `.env` settings

| Variable | Default | Description |
|---|---|---|
| `GROQ_API_KEY` | *(empty)* | Groq API key from `https://console.groq.com/keys` for AI extraction and drafting. |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Groq model identifier used for extraction and CrewAI agents. |
| `DATABASE_URL` | `sqlite:///./briefready.db` | Database connection URL; leave blank to use local SQLite. |
| `DISABLE_AUTH` | `false` | Set to `true` only to disable team login for local automated tests. |
| `JWT_SECRET` | *(dev placeholder)* | Secret used to sign session JWT cookies; set a strong random value in production. |
| `JWT_EXPIRY_HOURS` | `168` | Session cookie lifetime in hours (defaults to 7 days). |
| `TEAM_PASSWORD` | *(empty)* | Optional legacy shared password accepted via `X-Team-Password` header. |
| `SMTP_HOST` | `smtp.gmail.com` *(if `SMTP_USER` set)* | Outbound SMTP server hostname for sending confirmation emails. |
| `SMTP_PORT` | `587` | Outbound SMTP port (`587` for STARTTLS, `465` for SSL). |
| `SMTP_USER` | *(empty)* | SMTP username (e.g. Gmail address) to enable **Send Confirmation Email**. |
| `SMTP_PASSWORD` | *(empty)* | SMTP password or 16-character Gmail App Password. |
| `SMTP_FROM` | `SMTP_USER` | Optional sender address override for outbound emails. |
| `IMAP_HOST` | `imap.gmail.com` *(if `IMAP_USER` set)* | Inbound IMAP server hostname for checking customer replies. |
| `IMAP_PORT` | `993` | Inbound IMAP SSL port. |
| `IMAP_USER` | `SMTP_USER` | Inbound IMAP username; defaults to `SMTP_USER` if blank. |
| `IMAP_PASSWORD` | `SMTP_PASSWORD` | Inbound IMAP password; defaults to `SMTP_PASSWORD` if blank. |
| `LANGSMITH_API_KEY` | *(empty)* | Optional LangSmith API key for tracing LangChain runs. |

## Running the app, demo login, tests, and accuracy script

- **Run the app (with Groq key in `.env`):**
  ```bash
  uvicorn app.main:app --reload
  ```
- **Run the demo server (no Groq key needed):**
  ```bash
  python tests/demo_server.py
  ```
  Uses a lightweight rule-based fake instead of Groq so you can click through the UI at `http://localhost:8000`.
- **Demo login:**
  On the sign-in screen, click **1-Click Judge Demo Login** to sign in as `Atharv (Demo Lead)` (`demo@briefready.app`) and auto-seed the sample **Gym booking app** project.
- **Run Python tests (mocked AI, no key required):**
  ```bash
  pytest -q
  ```
- **Run UI test (against `demo_server.py`):**
  ```bash
  python tests/demo_server.py 8766
  cd tests && npm install jsdom && node ui_test.js
  ```
- **Run the accuracy benchmark (25 client requests):**
  ```bash
  python tests/accuracy/run.py          # uses live Groq if GROQ_API_KEY is set, else mocked
  python tests/accuracy/run.py --mock   # force offline mocked run
  ```

## Project structure

```text
briefready/
├── app/
│   ├── auth.py            # JWT cookie auth, bcrypt passwords, demo user & project seeding
│   ├── config.py          # Environment configuration and defaults
│   ├── crews.py           # CrewAI email writer & reply reviewer agents
│   ├── db.py              # SQLAlchemy models (User, Project, Field, ShareLink, Change, etc.) & migrations
│   ├── extraction.py      # LangChain + Groq structured field extraction
│   ├── llm.py             # Groq LLM initialization & availability check
│   ├── mailer.py          # Optional SMTP/IMAP email send & reply polling
│   ├── main.py            # FastAPI routes (team API + public /c/{token} confirmation page)
│   ├── pipeline.py        # Core workflow: extraction, verification, approvals, share links
│   ├── schemas.py         # Pydantic schemas for structured LLM output
│   ├── templates_data.py  # Predefined project checklists (website, mobile_app, online_store)
│   └── verify.py          # Quote verification to prevent hallucinated values
├── static/
│   ├── index.html         # Team dashboard & project workspace UI
│   └── confirm.html       # Legacy client confirmation UI
├── tests/
│   ├── accuracy/          # 25-case accuracy dataset and runner (run.py)
│   ├── demo_server.py     # Offline demo server with rule-based extraction fake
│   ├── test_auth.py       # Auth, ownership, role rules, and cookie security tests
│   ├── test_confirm.py    # Public /c/{token} confirmation, revocation, and migration tests
│   ├── test_pipeline.py   # End-to-end pipeline and fallback tests
│   └── ui_test.js         # jsdom browser UI test
├── docs/                  # Accuracy baseline and generated reports
├── .env.example           # Environment variable template
├── .gitignore
├── .python-version
└── requirements.txt       # Pinned Python dependencies
```

## Known limitations

- **Real email not verified:** SMTP/IMAP sending and reply polling are tested with mocks only and have not been verified against a live mail server.
- **Roles are for demonstration:** Role selection (`lead`, `member`, `reviewer`) during registration is for demonstration purposes.
- **Shared demo login:** The 1-Click Judge Demo Login uses a single shared demo account (`demo@briefready.app`).
