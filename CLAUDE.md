# CodeMatch: instructions for Claude

Local Flask app that audits and builds SportyBet booking codes. Read ARCHITECTURE.md first. The nine layers run in order;
Groq is layer 8 and decides last. The code in `app/analysis/llm.py` is the safety net; the markdown in `app/agent/` only steers.

## Rules when changing this project

- Run the whole suite (`python -m pytest -q`, about two minutes) before saying anything is done. Report the real count.
- Never claim it was tested against live SportyBet or live Groq unless it was. Tests mock the network.
- Keep a file's line endings. Several files are CRLF (`app/db.py`, `app/templates/imports/index.html`); edit them in bytes, not with text mode that converts them.
- Never write an API key into code, tests, docs or the zip. Keys live in Settings or the `GROQ_API_KEY` variable. Never repeat one in a reply.
- A new output that shows or builds picks must pass through `analysis/supervisor.py`. A new route that makes booking codes must call `supervisor.vet_selections`.
- Groq may only choose among options the engine already priced and gated. Do not give it a way to add a pick or change a number.
- Anything unreviewed is shown as "Not reviewed", never as approved.
- No outside reference odds source. The user ruled that out.
- Honest limits over polish: if a layer is starved of data (no stats, no results), say so on the page and in the reply.

## Writing style for the user

Direct, short, plain words, no jargon. No dashes as separators in writing or interface copy. Avoid the words "sure" and "banker". Equations on their own lines.

## Delivering

Build `codematch.zip` without `data`, `venv`, `.git`, `.pytest_cache` and `__pycache__`. Unzip it fresh and run the tests there. Tell the user to copy their own `data` folder over.

## Decision rules added in December 2026

- One decision per game. Never show two different odds for a game and say one is better. Groq's swap is applied, not offered. Check a code and Batch Surgeon are the only places that suggest swaps, because they work on pulled codes.
- Stats come first. A game is decided only when its stats are in (setting `need_stats`); the automatic review also waits for stats.
- Unreviewed games are retried by themselves when Groq's rest ends. Never loop on a rate limit: honour `groq_pause_until`.
- Value Singles is a full list view, reached from Today, not a separate decision path. It must use the same rules.

Two supervisors: Groq and the first OpenRouter model each review, read each other where they differ, and must agree (or a
referee, the second model, breaks the tie two of three); otherwise the game is left out. This is `analysis/council.py`, called at
the end of `llm.judge`. They only choose among options already priced and gated, and the app stays under 45 free requests a day.
Reset fetch (`POST /bridge/reset`, `bridge.clear_leftovers`) empties the fetch queue; every new fetch also drops stats left by an earlier one.
The OpenRouter key lives in `.env` or Settings, never in code, tests or the zip.
