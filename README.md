# CalorieBot

English · [Русский](README.ru.md)

![tests](https://github.com/SaruNoOji/caloriebot/actions/workflows/tests.yml/badge.svg)

A self-hosted Telegram bot for tracking calories and macros from **text, photos and voice**: kitchen scales, nutrition labels, packages, barcodes and home-cooked dishes shared between people.

Built for a household of two who cook and eat together; it also works for one person. It is a personal tool, not a SaaS. The bot speaks **English or Russian** (`BOT_LANGUAGE`, one per deployment) and understands messages and packaging in English, Russian and Latvian.

<table>
<tr>
<td><img src="docs/screenshots/start.png" width="260" alt="/start: what the bot understands"></td>
<td><img src="docs/screenshots/asks-weight.png" width="260" alt="No weight given: the bot asks instead of guessing"></td>
<td><img src="docs/screenshots/scale-correction.png" width="260" alt="Photo of a scale, then a one-line correction by reply"></td>
</tr>
<tr>
<td align="center"><code>/start</code>: plain-language input</td>
<td align="center">No weight → the bot asks, never guesses</td>
<td align="center">Scale photo misread (184 vs 134 g) → fixed with a reply</td>
</tr>
</table>

## What it does

- "ate a banana 130 g", a photo of food on a scale, a photo of a nutrition label → diary entry with kcal / protein / fat / carbs.
- Several products in one message or a voice note: everything with enough data is logged at once; the bot asks about the rest one by one.
- **Cooking:** "starting to cook pasta" → ingredients → "done, total weight 1450 g" → per-100 g values; portions are logged by weight. "Cook again" reuses a recipe.
- **Corrections** by replying to the bot's message ("not 150, 180", "it was turkey"), an undo button under every answer, per-item edit/delete.
- Separate diaries, goals and day boundaries per user; shared product base and dishes.
- Daily SQLite backups, also sent to the owner in Telegram; `/status` with uptime, AI spend and last error.

## How it works

```mermaid
flowchart LR
    U[Telegram: text / photo / voice] --> B[aiogram bot<br/>allowlist, dedup inbox]
    B --> I[images.py<br/>resize, barcode zxing-cpp]
    B --> AI[LLM: extract only<br/>Pydantic-validated JSON]
    AI --> R[resolver<br/>label > barcode > local DB > USDA > ask]
    R --> N[nutrition.py<br/>pure deterministic math]
    N --> DB[(SQLite: snapshots,<br/>soft delete, action log)]
    DB --> B
```

### Key design decisions

| Decision | Why |
|---|---|
| **The LLM only extracts data and classifies intent; all arithmetic is plain Python** (`app/nutrition.py`, pure functions) | LLMs make arithmetic errors; deterministic math is testable and cheaper in tokens |
| Every model response is validated against a Pydantic schema; only actions from a closed `intent` list are executed | Model output is never executed, never reaches SQL or file paths |
| Lookup order with `source` + `trust` on every product: label in the message > barcode (local DB, then Open Food Facts) > local DB by name (fuzzy) > USDA, where the model only *picks* a candidate `fdcId` and never invents numbers > ask for a label or an explicit "≈" AI estimate | Weights and nutrition are never silently invented |
| Barcodes decoded locally and checked with the GTIN check digit | The eval showed the model sometimes misreads digits; invalid codes are discarded |
| Diary and dishes store **snapshots** of nutrition values; soft delete + `action_log` | Editing a product never rewrites history; every change can be undone |
| Each Telegram message processed exactly once (`UNIQUE(chat_id, message_id)`) | Safe against retries and restarts |
| Monthly AI budget enforced by the bot itself (`ai_usage`) | Running cost stays predictable (a few dollars a month) |
| Messages are keyed by their Russian source text (`tr("…")`, gettext-style) with an English catalog; a test checks every key has a translation with the same placeholders | No i18n dependency; a missing translation fails CI instead of showing up in production |
| One process, one SQLite file, no ORM, raw parameterized SQL with numbered migrations | Smallest thing that works for 2 users; nothing to operate |
| Hardened container: non-root, read-only FS, `cap_drop: ALL`, no ports, memory/CPU limits | Can live next to other services on a small VPS |

### Evaluation

The photo-recognition step is measured on a private set of 46 real photos (scales, labels, packages, barcodes) with `eval/run_eval.py` (photos are not published; see [eval/README.md](eval/README.md)).
Run on 2026-11-28, `reasoning_effort=medium`: labels 15/15, product names 29/29, brands 17/18, scales 9/11, barcodes 6/9 (all wrong barcodes rejected by the check-digit validation), 0 invalid JSON, ≈ $0.0008 per call.
Known weak spot: hard scale photos (upside-down display, "0" on the display). Mitigation: the bot always shows the grams it used and a reply fixes them.

### Tests

335 tests (`uv run pytest`): nutrition math, services on a temporary SQLite, AI response validation, deduplication, separate diaries, lookup clients with mocked HTTP, completeness of the English message catalog. No network or API keys needed.

## Quick start

You need: a Telegram bot token (`@BotFather` → `/newbot`), the numeric Telegram IDs of the users (e.g. via `@userinfobot`), an OpenAI-compatible API key, optionally a free [USDA API key](https://api.data.gov/signup) (`DEMO_KEY` works for a start).

```bash
git clone https://github.com/SaruNoOji/caloriebot.git && cd caloriebot
cp .env.example .env          # fill in TELEGRAM_BOT_TOKEN, ALLOWED_USER_IDS, OWNER_ID, AI_API_KEY; BOT_LANGUAGE=en
```

**Docker (recommended):**
```bash
mkdir -p data && sudo chown 10001:10001 data   # the container runs as uid 10001
docker compose up -d --build
docker compose logs -f --tail=50               # expect "database ready" and "Start polling"
```

**Locally** (Python 3.13 + [uv](https://docs.astral.sh/uv/)):
```bash
uv sync
uv run pytest -q
uv run python -m app.main
```

Then send `/start` to the bot. Main commands: `/help`, `/today`, `/week`, `/day`, `/dishes`, `/products`, `/goals`, `/daystart`; owner only: `/status`, `/backup`.

Important settings in `.env`: `BOT_LANGUAGE` (`en` or `ru`: replies, buttons, product names), `AI_MODEL` and its prices `AI_PRICE_IN_PER_M` / `AI_PRICE_OUT_PER_M` (for cost accounting), `AI_MONTHLY_BUDGET_USD`, `TIMEZONE`, `OFF_USER_AGENT` (Open Food Facts asks for your app name and a contact). Voice transcription uses the OpenAI `/audio/transcriptions` endpoint.

Operations (updates, backups, restore with `scripts/restore.sh`, troubleshooting) are described in detail in [README.ru.md](README.ru.md) §4–7.

## Limitations

- One language per deployment: product names in the shared base are written in that language, so switching later leaves older names in the previous one.
- The photo eval was run on Russian/Latvian packaging with the Russian prompt; English mode is covered by tests but not yet measured on real photos.
- Designed for a few trusted users: any allowed user can finish a shared dish; database work is serialized with one lock.
- Accuracy depends on the model; approximate values are always marked "≈".
- Not medical or dietary advice.

## How it was built

Developed with an AI-native workflow (Claude Code, OpenAI Codex): requirements and a decision log first ([docs/PROJECT.md](docs/PROJECT.md), in Russian), explicit invariants for the coding agents ([CLAUDE.md](CLAUDE.md)), tests for every rule, independent agent review, a measured eval before choosing the model, and manual checks in the real bot. Status and verified integrations: [docs/IMPLEMENTATION.md](docs/IMPLEMENTATION.md).

## License and data

Code: [MIT](LICENSE).
Nutrition data: [Open Food Facts](https://world.openfoodfacts.org) — database available under the [Open Database License (ODbL)](https://opendatacommons.org/licenses/odbl/1-0/), © Open Food Facts contributors; [USDA FoodData Central](https://fdc.nal.usda.gov) — public domain.
