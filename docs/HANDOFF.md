# Handoff

**What it is:** a local drafting and review workflow. Python, FastAPI, Pydantic, SQLite. The app is live at https://payal-draftlane.vercel.app, from the `work/serverless` branch.

**Layout:** `run.py` (commands), `src/draftlane/` with `content.py` (input shapes and copy checks), `provider.py` (prompt and mock), `service.py` (runs, review, outbox), `web.py` (API and pages), `auth.py`, `db.py`, `cli.py`, `migrations/`, `templates/`.

**Look:** neutral surfaces, thin borders and tinted status labels, modelled on the ReUI component library (reui.io). None of its code is used. Light and dark follow the system setting.

**Run and test:** see the README. Local data, `outbox/` and `events.log` are in `var/`.

**Decisions**
- A draft version is never edited. A change is a new version, and approval applies to one version and hash.
- An approval and its outbox row are saved together; the file is written afterwards and checked against the stored hash.
- After a restart, interrupted runs go back in the queue with their attempts still counted.
- To add a real provider, write a class with `mode`, `model_id` and `generate(prompt, data, timeout)` that raises `ProviderError`.

**Public version:** `run.py host` seeds a template database and sets `app.state.visits` (`hosted.py`), which gives each visitor a copy. It is `None` locally. The limits are constants in `hosted.py`; they count in memory, so run one process only.

**Demo page:** `docs/index.html`, `demo.mp4` and `demo.jpg`. It stands alone and belongs to this project only. GitHub Pages can serve it from the `docs` folder of `work/initial-build`; after that, every push to the branch updates it.

**Done:** A01 to A10 with the mock provider. **Open:** the list at the end of [REQUIREMENTS.md](REQUIREMENTS.md).

**Latest interface checks:** [Desktop, phone and dark mode](UI_VERIFICATION.md), with updated screenshots.
