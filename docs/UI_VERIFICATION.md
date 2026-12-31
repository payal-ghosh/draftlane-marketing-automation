# Interface verification

Checked on 31 December 2026 after the redesign, on a developer's computer with made-up data.

## What changed

Each brief has a lane, and its draft waits at a barrier until a reviewer opens it. Changes between versions are marked in red.

## Evidence

- `python -m unittest`: 37 tests passed.
- Chromium at 1366 and 360 px: no page overflow and no script errors. Wide tables and pictures scroll inside their own frames.
- The demo recording runs through the main steps and stops if one gives the wrong result.

[Desktop](screenshots/queue-1366.png) · [Phone](screenshots/queue-360.png)

## Limits

The phone check uses a narrow browser window, not a real phone. Safari, Firefox and screen readers were not checked. The fonts need an internet connection; without one, system fonts are used.
