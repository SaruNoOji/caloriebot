"""Compare AI models on real photos (scales, labels, packages, dishes).

Run from the project root (dry run prints an estimate; --yes makes PAID API calls):
    uv run python eval/run_eval.py --models gpt-6-luna:low,gpt-6-luna:medium --max-cost 1.00
    uv run python eval/run_eval.py --models gpt-6-luna:low,gpt-6-luna:medium --max-cost 1.00 --yes
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import math
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import yaml  # noqa: E402
from PIL import Image, ImageOps  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from app import db  # noqa: E402
from app.ai.client import AIClient, AIError  # noqa: E402
from app.ai.schemas import AIResult  # noqa: E402
from app.config import Settings  # noqa: E402
from app.nutrition import parse_scale  # noqa: E402

try:  # use the bot's own preprocessing once it exists
    from app.images import prepare_jpeg_b64 as prepare_image  # type: ignore[import-not-found]
except ImportError:

    def prepare_image(data: bytes) -> str:
        """Same as the bot (PROJECT §8.2): EXIF rotate, RGB, <=2048 px long side, JPEG q85 (no EXIF), base64."""
        with Image.open(io.BytesIO(data)) as src:
            im = ImageOps.exif_transpose(src).convert("RGB")
        im.thumbnail((2048, 2048))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=85)
        return base64.b64encode(buf.getvalue()).decode("ascii")


FIELDS = ["scale", "label", "name", "brand", "intent", "barcode"]
EXPECT_KEYS = {"intent", "name_contains", "brand_contains", "scale_g", "label", "barcode"}
LABEL_KEYS = {"basis", "kcal", "protein", "fat", "carbs"}
EFFORTS = {"", "none", "minimal", "low", "medium", "high", "xhigh"}
EST_TOKENS_IN, EST_TOKENS_OUT = 3000, 1500


@dataclass
class Record:
    case_id: str
    spec: str
    checks: dict[str, bool]
    error: str | None
    latency: float
    cost: float
    result: AIResult | None


# ---------- scoring ----------

def close(actual: float | None, expected: float) -> bool:
    """Within ±2% or ±0.2 absolute, whichever is larger."""
    return actual is not None and abs(actual - expected) <= max(abs(expected) * 0.02, 0.2)


def _as_list(value: object) -> list[str]:
    return [value] if isinstance(value, str) else [str(v) for v in value]  # type: ignore[union-attr]


def score(expect: dict, result: AIResult | None) -> dict[str, bool]:
    """One bool per expected field type. A failed call (result=None) misses every field."""
    item = result.items[0] if result and result.items else None
    checks: dict[str, bool] = {}
    if "scale_g" in expect:
        parsed = parse_scale(item.scale_raw) if item else None
        if expect["scale_g"] is None:  # display shows 0 / dashes / TARE: no weight may be invented
            checks["scale"] = result is not None and (parsed is None or parsed[0] == 0)
        else:
            checks["scale"] = (parsed is not None and parsed[1] == "g"
                               and abs(parsed[0] - float(expect["scale_g"])) <= 1)
    if "label" in expect:
        lab = item.label if item else None
        ok = lab is not None
        for key, want in expect["label"].items():
            if not ok:
                break
            if want is None:  # hidden/unreadable on the photo: must stay null, not be guessed
                ok = getattr(lab, key) is None
            else:
                ok = lab.basis == want if key == "basis" else close(getattr(lab, key), float(want))
        checks["label"] = ok
    if "name_contains" in expect:
        names = [item.name.lower(), item.name_en.lower()] if item else []
        checks["name"] = any(s.lower() in n for s in _as_list(expect["name_contains"]) for n in names)
    if "brand_contains" in expect:
        brand = (item.brand or "").lower() if item else ""
        checks["brand"] = bool(brand) and any(s.lower() in brand for s in _as_list(expect["brand_contains"]))
    if "intent" in expect:
        checks["intent"] = result is not None and result.intent in _as_list(expect["intent"])
    if "barcode" in expect:
        digits = "".join(c for c in (item.barcode or "") if c.isdigit()) if item else ""
        checks["barcode"] = digits == expect["barcode"]
    return checks


# ---------- input ----------

def parse_models(spec: str) -> list[tuple[str, str, str | None]]:
    """'m1:low,m2' -> [(label, model, effort|None)]. A suffix that is not an effort stays in the
    model id (OpenRouter ids like 'vendor/model:free'). Effort None = keep AI_REASONING_EFFORT from .env."""
    out = []
    for part in (p.strip() for p in spec.split(",")):
        if not part:
            continue
        model, sep, effort = part.rpartition(":")
        if sep and effort.lower() in EFFORTS:
            out.append((part, model, effort.lower()))
        else:
            out.append((part, part, None))
    if not out:
        raise SystemExit("--models is empty")
    return out


def load_cases(path: Path, photos_dir: Path) -> list[dict]:
    if not path.exists():
        raise SystemExit(f"cases file not found: {path} (copy eval/cases.example.yaml)")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    if not isinstance(raw, list):
        raise SystemExit("cases file must be a YAML list")
    errors, seen = [], set()
    for i, case in enumerate(raw, 1):
        cid = str(case.get("id") or f"#{i}") if isinstance(case, dict) else f"#{i}"
        if not isinstance(case, dict) or not case.get("id"):
            errors.append(f"{cid}: needs an id")
            continue
        if cid in seen:
            errors.append(f"{cid}: duplicate id")
        seen.add(cid)
        case["id"] = cid
        case.setdefault("photos", [])
        expect = case.get("expect") or {}
        case["expect"] = expect
        if not case["photos"] and not case.get("text"):
            errors.append(f"{cid}: needs photos or text")
        errors += [f"{cid}: photo not found: {p}" for p in case["photos"] if not (photos_dir / p).is_file()]
        errors += [f"{cid}: unknown expect key '{k}'" for k in set(expect) - EXPECT_KEYS]
        if not expect:
            errors.append(f"{cid}: empty expect")
        if "label" in expect and (not isinstance(expect["label"], dict) or set(expect["label"]) - LABEL_KEYS):
            errors.append(f"{cid}: label allows only {sorted(LABEL_KEYS)}")
        if "barcode" in expect and not (isinstance(expect["barcode"], str) and expect["barcode"].isdigit()):
            errors.append(f"{cid}: barcode must be a quoted digit string, e.g. \"4750...\"")
    if errors:
        raise SystemExit("invalid cases:\n  " + "\n  ".join(errors))
    if not raw:
        raise SystemExit("no cases")
    return raw


def make_settings(args: argparse.Namespace, model: str, effort: str | None, dummy_key: bool = False) -> Settings:
    over: dict = {
        "_env_file": args.env_file,
        "telegram_bot_token": "unused-in-eval",  # Telegram settings are irrelevant here
        "allowed_user_ids": [0],
        "owner_id": 0,
        "ai_model": model,
        "ai_monthly_budget_usd": 1e6,  # the real guard is --max-cost
    }
    if effort is not None:
        over["ai_reasoning_effort"] = effort
    if args.price_in is not None:
        over["ai_price_in_per_m"] = args.price_in
    if args.price_out is not None:
        over["ai_price_out_per_m"] = args.price_out
    if dummy_key:
        over["ai_api_key"] = "unset"
    return Settings(**over)


# ---------- report ----------

def summarize(records: list[Record], specs: list[str]) -> dict[str, dict]:
    out = {}
    for spec in specs:
        recs = [r for r in records if r.spec == spec]
        acc = {}
        for f in FIELDS:
            vals = [r.checks[f] for r in recs if f in r.checks]
            acc[f] = (sum(vals), len(vals))
        lats = sorted(r.latency for r in recs)
        cost = sum(r.cost for r in recs)
        out[spec] = {
            "calls": len(recs),
            "acc": acc,
            "json_fail": sum(r.error is not None for r in recs),
            "lat_mean": sum(lats) / len(lats) if lats else 0.0,
            "lat_p90": lats[max(0, math.ceil(0.9 * len(lats)) - 1)] if lats else 0.0,
            "cost": cost,
            "cost_per_call": cost / len(recs) if recs else 0.0,
        }
    return out


def _cell(r: Record | None) -> str:
    if r is None:
        return "—"
    if r.error:
        return "ERR"
    return " ".join(f"{k}{'✓' if v else '✗'}" for k, v in r.checks.items())


def _details(r: Record) -> str:
    if r.error:
        return f"ERROR: {r.error}"
    res = r.result
    if not res or not res.items:
        return f"intent={res.intent if res else '?'}, no items"
    it = res.items[0]
    lab = it.label
    label = f"{lab.basis} {lab.kcal}kcal P{lab.protein} F{lab.fat} C{lab.carbs}" if lab else "-"
    return (f"intent={res.intent}; name={it.name} / {it.name_en}; brand={it.brand}; "
            f"scale_raw={it.scale_raw!r}; label={label}; barcode={it.barcode}")


def render(records: list[Record], cases: list[dict], specs: list[str], summary: dict, header: list[str]) -> str:
    lines = ["# Model eval", "", *header, "", "## Per case", ""]
    lines.append("| case | " + " | ".join(specs) + " |")
    lines.append("|---" * (len(specs) + 1) + "|")
    by_key = {(r.case_id, r.spec): r for r in records}
    for c in cases:
        lines.append(f"| {c['id']} | " + " | ".join(_cell(by_key.get((c["id"], s))) for s in specs) + " |")
    lines += ["", "## Summary", ""]
    lines.append("| model | calls | " + " | ".join(FIELDS) + " | JSON fail | lat mean | lat p90 | cost | $/call |")
    lines.append("|---" * (len(FIELDS) + 7) + "|")
    for spec, s in summary.items():
        acc = [f"{h}/{n} ({100 * h / n:.0f}%)" if n else "-" for h, n in (s["acc"][f] for f in FIELDS)]
        lines.append(
            f"| {spec} | {s['calls']} | " + " | ".join(acc)
            + f" | {s['json_fail']} | {s['lat_mean']:.1f}s | {s['lat_p90']:.1f}s"
            + f" | ${s['cost']:.4f} | ${s['cost_per_call']:.4f} |"
        )
    lines += ["", "## Details", ""]
    lines += [f"- {r.case_id} / {r.spec}: {_details(r)}" for r in records]
    return "\n".join(lines) + "\n"


# ---------- main ----------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Evaluate AI models on eval/cases.yaml (paid calls only with --yes).")
    p.add_argument("--models", required=True, help="comma-separated model[:reasoning_effort]")
    p.add_argument("--max-cost", type=float, required=True, help="stop the run once spend reaches this (USD)")
    p.add_argument("--price-in", type=float, help="USD per 1M input tokens (default: .env)")
    p.add_argument("--price-out", type=float, help="USD per 1M output tokens (default: .env)")
    p.add_argument("--yes", action="store_true", help="actually call the API (costs money)")
    p.add_argument("--cases", type=Path, default=EVAL_DIR / "cases.yaml")
    p.add_argument("--photos", type=Path, default=EVAL_DIR / "photos")
    p.add_argument("--results-dir", type=Path, default=EVAL_DIR / "results")
    p.add_argument("--env-file", type=Path, default=ROOT / ".env")
    return p


async def run(argv: list[str] | None = None) -> dict | None:
    args = build_parser().parse_args(argv)
    specs = parse_models(args.models)
    cases = load_cases(args.cases, args.photos)
    images: dict[str, str] = {}
    for c in cases:  # local work only; also catches unreadable files (e.g. HEIC) before spending
        for p in c["photos"]:
            if p not in images:
                try:
                    images[p] = prepare_image((args.photos / p).read_bytes())
                except Exception as e:  # noqa: BLE001
                    raise SystemExit(f"{c['id']}: cannot read photo {p}: {e}") from None

    try:
        base = make_settings(args, specs[0][1], specs[0][2])
    except ValidationError:
        if args.yes:
            raise SystemExit("AI settings invalid (is AI_API_KEY set in .env?)") from None
        base = make_settings(args, specs[0][1], specs[0][2], dummy_key=True)
    calls = len(cases) * len(specs)
    per_call = (EST_TOKENS_IN * base.ai_price_in_per_m + EST_TOKENS_OUT * base.ai_price_out_per_m) / 1e6
    print(f"{len(cases)} cases x {len(specs)} models = {calls} calls")
    print(f"Upper-bound estimate (~{EST_TOKENS_IN} in + {EST_TOKENS_OUT} out tokens/call at "
          f"${base.ai_price_in_per_m}/${base.ai_price_out_per_m} per 1M): ${calls * per_call:.4f}")
    print(f"Validation retries can double a call. The run stops once spend >= ${args.max_cost:.2f}.")
    if not args.yes:
        print("Dry run: nothing was sent. Add --yes to make paid API calls.")
        return None

    conn = db.connect(":memory:")
    db.migrate(conn)

    def spent() -> float:
        return float(conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM ai_usage").fetchone()[0])

    context = ["Активного блюда нет", f"Сегодня: {date.today().isoformat()}"]
    records: list[Record] = []
    stopped = False
    async with httpx.AsyncClient() as http:
        clients = {label: AIClient(make_settings(args, m, e), conn, http) for label, m, e in specs}
        # cases outer, models inner: if the budget stops the run, models stay comparable
        for c in cases:
            for label, client in clients.items():
                before, t0 = spent(), time.perf_counter()
                result, error = None, None
                try:
                    result = await client.extract(
                        context_lines=context,
                        texts=[c["text"]] if c.get("text") else [],
                        images_jpeg_b64=[images[p] for p in c["photos"]],
                        user_id=None,
                    )
                except AIError as e:
                    error = str(e)[:200]
                except (httpx.HTTPError, ValueError) as e:  # e.g. non-JSON 200 body, not wrapped by AIClient
                    error = f"{type(e).__name__}: {str(e)[:200]}"
                rec = Record(c["id"], label, score(c["expect"], result), error,
                             time.perf_counter() - t0, spent() - before, result)
                records.append(rec)
                print(f"[{len(records)}/{calls}] {c['id']} | {label} | {_cell(rec)} | "
                      f"{rec.latency:.1f}s | ${rec.cost:.4f}", flush=True)
                if spent() >= args.max_cost:
                    stopped = True
                    break
            if stopped:
                break
    conn.close()

    total = sum(r.cost for r in records)
    header = [
        f"- date: {datetime.now().isoformat(timespec='seconds')}",
        f"- cases: {args.cases.name} ({len(cases)}), models: {', '.join(s[0] for s in specs)}",
        f"- prices per 1M: in ${base.ai_price_in_per_m}, out ${base.ai_price_out_per_m}",
        f"- calls: {len(records)}/{calls}, spent: ${total:.4f} (max ${args.max_cost:.2f})",
    ]
    if stopped:
        header.append(f"- **STOPPED: --max-cost ${args.max_cost:.2f} reached after {len(records)} calls**")
    labels = [s[0] for s in specs]
    summary = summarize(records, labels)
    text = render(records, cases, labels, summary, header)
    args.results_dir.mkdir(parents=True, exist_ok=True)
    report = args.results_dir / f"{datetime.now():%Y%m%d-%H%M%S}.md"
    report.write_text(text, encoding="utf-8")
    print("\n" + text + f"\nReport: {report}")
    return {"records": records, "summary": summary, "stopped": stopped, "spent": total, "report": report}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):  # Windows consoles/pipes: don't crash on ✓/Cyrillic
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(run())


if __name__ == "__main__":
    main()
