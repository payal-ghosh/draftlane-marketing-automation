# Handoff

**What it is:** a local drafting and review workflow. Python, FastAPI, Pydantic, PostgreSQL. The app is live at https://payal-draftlane.vercel.app. Vercel deploys `work/serverless`, so merge `work/initial-build` into it to release a change.

**Layout:** `run.py` (commands), `src/draftlane/` with `content.py` (input shapes and copy checks), `provider.py` (prompt and mock), `service.py` (runs, review, outbox), `web.py` (API and pages), `hosted.py` (public visitors), `demo.py` (demo data), `auth.py`, `db.py`, `cli.py`, `migrations/`, `templates/`.

**Look:** road signs, with Overpass lettering. Each brief has a lane, and its draft waits at a barrier until somebody else approves it. Changes between versions are marked in red, like corrections on paper. All of it is in `style.css` and the templates. There is one colour scheme, not a dark one. Fonts load from Google Fonts, with a system font as the fallback.

**Run and test:** see the README. The local log is `var/events.log`.

**Decisions**
- A draft version is never edited. A change is a new version, and approval applies to one version and hash.
- An approval and its CSV file are saved in one transaction. The file is stored in the outbox table, because a serverless disk is temporary.
- A run finishes inside the request. When the local server restarts, interrupted runs go back in the queue with their attempts still counted.
- To add a real provider, write a class with `mode`, `model_id` and `generate(prompt, data, timeout)` that raises `ProviderError`.

**Database:** `db.py`. Each statement runs in a transaction that first selects a schema, because a pooler may use another connection next time. Never rely on session settings, and never name a schema in `service.py`. A change takes the schema's lock, so two people cannot act on the same old data.

**Public version:** `app.py` sets `app.state.public`. `hosted.py` then gives each visitor a schema, kept in `shared.visits`. A daily call to `/cleanup` deletes expired ones. The limits are constants in `hosted.py`.

**Demo page:** `docs/index.html`, `demo.mp4` and `demo.jpg`. It stands alone and belongs to this project only. GitHub Pages can serve it from the `docs` folder of `work/initial-build`; after that, every push to the branch updates it.

**Done:** A01 to A10 with the mock provider. **Open:** the list at the end of [REQUIREMENTS.md](REQUIREMENTS.md).

**Latest interface checks:** [Desktop and phone](UI_VERIFICATION.md), with updated screenshots.
