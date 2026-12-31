# DraftLane

[Try DraftLane](https://payal-draftlane.vercel.app) or [watch the DraftLane demo](https://payal-ghosh.github.io/draftlane-marketing-automation/)

DraftLane turns a campaign brief into draft copy that a second person must approve. It keeps every version, checks numbers and banned terms against the brief, and saves approved copy as a file to download. It never posts or sends anything.

**Status:** working local prototype. Drafts come from a **mock provider** that rearranges the approved facts; no AI model is connected, so this is not yet AI-assisted writing. The n8n workflow in the original specification has not been built.

![Draft beside its brief](docs/screenshots/draft-1366.png)

## Set up (Windows PowerShell, Python 3.12, Docker)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.lock
docker compose up -d --wait
```

The last command starts a PostgreSQL server that only this computer can reach. To use another server, set `DRAFTLANE_DATABASE_URL`. Installation needs the internet. Everything after it runs offline.

## Try the demo

```powershell
python run.py demo
python run.py serve
```

`demo` replaces the local demo data, then prints a password for four users. Open http://127.0.0.1:8604.

| User | Can |
|---|---|
| `editor` | Write briefs, create and edit drafts |
| `reviewer` | Approve or reject a version |
| `operator` | Retry failed runs |
| `lead` | Edit and review, but never review their own work |

1. As reviewer, open the waiting draft in one window.
2. As editor, in a second (private) window, edit the same draft.
3. Approve in the first window. It is refused, because the text changed.
4. Reload, approve the new version, and download the file from the Outbox page.

To see failures and retries, start with `python run.py serve --fail 503 503 503`, create a draft, then retry it as operator.

## How it works

```mermaid
flowchart LR
    B[Brief] -->|validated| Q[Queued run]
    Q --> P[Mock provider]
    P -->|text only| C{Checks}
    C -->|fail| F[Failed run]
    C -->|pass| R[Pending review]
    R -->|edit| R
    R -->|rejected| N[New version needed]
    N --> R
    R -->|approved by someone else| O[Outbox file]
```

- The provider receives text and returns text. It has no tools, database access or say in the workflow, so instructions hidden in a brief have nothing to act on.
- A draft is stopped if it uses a prohibited term, or a number that is not in the facts it cites. The reviewer must still confirm the meaning: these checks compare words, not truth.
- Performance figures are calculated by code from a [CampaignLens](https://github.com/payal-ghosh/campaignlens-marketing-analytics) summary. Without one, no results are claimed.
- Timeouts, 429 and 5xx errors are tried up to three times in total. Other errors stop at once.

## API

Sign in at `/login`, then send the token from `GET /me` as `X-CSRF-Token` with each POST.

| Call | Notes |
|---|---|
| `POST /briefs` | Needs an `Idempotency-Key` header |
| `POST /briefs/{id}/generate` | Needs an `Idempotency-Key`; returns 202 and a run ID when the run has finished |
| `GET /runs/{id}`, `POST /runs/{id}/retry` | Retry is for operators |
| `GET /drafts/{id}`, `POST /drafts/{id}/versions` | Read the latest version, or save an edit |
| `POST /drafts/{id}/review` | Needs the exact version and content hash |
| `GET /outbox`, `GET /outbox/{id}/{version}.csv` | Approved items, and the file for one |

Errors are 401 (not signed in), 403 (wrong role), 409 (stale or repeated) and 422 (invalid input).

## Tests

```powershell
python -m unittest
python -m tests.evaluate
```

[docs/EVALUATION.md](docs/EVALUATION.md) shows 15 briefs run through the workflow. [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) links each requirement to its test and lists what is unverified.

## Host a public demo

`vercel.json` and `app.py` run a version meant for strangers on Vercel, with the data in Supabase. Visitors choose a role instead of typing a password. Each one gets a separate copy of the made-up data in its own database schema, deleted after an hour away. Cookies need HTTPS, and there are limits on visitors, changes and stored data. To preview it on this computer, run `python run.py serve --public`.

1. In Supabase, create a project. `vercel.json` runs the app in Sydney (`syd1`), next to this demo's database; change it if yours is elsewhere. Turn its Data API off; the app does not use it.
2. In Vercel, import this repository and add two environment variables: `DRAFTLANE_DATABASE_URL`, the *transaction pooler* connection string, and `CRON_SECRET`, a random string of at least 16 characters.
3. Deploy. The first visitor creates the tables.

Supabase pauses a free project after a week without activity. This setup runs at https://payal-draftlane.vercel.app.

## Limitations

- Mock copy is repetitive by design and is not a sample of model quality.
- A false statement without numbers or banned words passes the checks. Only the reviewer can catch it.
- Drafting happens while the page loads. That suits the instant mock provider, but a slow real model would need a job queue.
- `serve` has no sign-in rate limit and sends cookies over plain HTTP. Do not expose it beyond this computer; the public version above is for that.

**Latest interface checks:** [Desktop, phone and dark mode](docs/UI_VERIFICATION.md), with updated screenshots.
