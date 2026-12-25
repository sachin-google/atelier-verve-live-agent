#!/usr/bin/env python3
"""Programmatic ADK golden-dataset evaluation runner for Atelier Verve.

Runs ``evals/atelier_verve.evalset.json`` against the resumable ADK ``App``
(``app.agent.build_text_app``) using ``evals/test_config.json`` (which routes
LLM-as-a-judge scoring to ``gemini-4-hydrogen``) and writes a JSON summary to
the gitignored ``eval_results/`` directory.

Usage:
    GOOGLE_CLOUD_PROJECT=your-project GOOGLE_CLOUD_LOCATION=global \\
        GOOGLE_GENAI_USE_ENTERPRISE=true uv run python evals/run_eval.py
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
import tempfile
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _summarize_output_file(raw_path: Path) -> dict[str, Any]:
    """Extracts compact per-case and per-metric stats from ADK's CSV output file."""
    if not raw_path.exists():
        return {"cases_found": 0, "metric_averages": {}, "cases": []}
    try:
        with raw_path.open(encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
    except Exception as exc:
        return {"parse_error": type(exc).__name__}

    by_case: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    metric_scores: dict[str, list[float]] = defaultdict(list)

    for row in rows:
        eval_id = (row.get("eval_id") or "unknown").strip()
        metric_name = (row.get("metric_name") or "unknown").strip()
        raw_score = (row.get("score") or "").strip()
        raw_threshold = (row.get("threshold") or "").strip()
        status = (row.get("eval_status") or "").strip()
        score = float(raw_score) if raw_score else None
        threshold = float(raw_threshold) if raw_threshold else None
        by_case[eval_id][metric_name].append(
            {"score": score, "threshold": threshold, "status": status}
        )
        if score is not None and status != "INFORMATIONAL":
            metric_scores[metric_name].append(score)

    cases: list[dict[str, Any]] = []
    for eval_id in sorted(by_case):
        metrics: dict[str, Any] = {}
        case_passed = True
        for metric_name, entries in by_case[eval_id].items():
            scores = [e["score"] for e in entries if e["score"] is not None]
            mean_score = round(sum(scores) / len(scores), 4) if scores else None
            threshold = entries[0]["threshold"]
            statuses = [e["status"] for e in entries]
            if all(s == "INFORMATIONAL" for s in statuses):
                overall = "INFORMATIONAL"
            elif mean_score is None:
                overall = "NOT_EVALUATED"
                case_passed = False
            elif threshold is not None and mean_score >= threshold:
                overall = "PASSED"
            else:
                overall = "FAILED"
                case_passed = False
            metrics[metric_name] = {
                "score": mean_score,
                "threshold": threshold,
                "status": overall,
                "invocations": len(entries),
            }
        cases.append(
            {
                "eval_id": eval_id,
                "status": "PASSED" if case_passed else "FAILED",
                "metrics": metrics,
            }
        )

    averages = {
        name: round(sum(vals) / len(vals), 4)
        for name, vals in sorted(metric_scores.items())
        if vals
    }
    return {
        "cases_found": len(cases),
        "cases_passed": sum(1 for c in cases if c["status"] == "PASSED"),
        "metric_averages": averages,
        "cases": cases,
    }


async def _run_evaluation(args: argparse.Namespace) -> int:
    os.environ.setdefault("GOOGLE_GENAI_USE_ENTERPRISE", "true")
    os.environ.setdefault("GOOGLE_CLOUD_LOCATION", "global")
    os.environ.setdefault("STORAGE_BACKEND", "sqlite")
    os.environ.setdefault("SESSION_BACKEND", "database")
    os.environ.setdefault("MEMORY_BACKEND", "sqlite")
    os.environ.setdefault("AUTH_REQUIRED", "false")
    os.environ.setdefault("ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS", "false")
    os.environ.setdefault(
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "NO_CONTENT"
    )

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    if os.environ.get("STORAGE_BACKEND") == "sqlite" and not os.environ.get(
        "SQLITE_DB_PATH"
    ):
        tmp_ctx = tempfile.TemporaryDirectory(prefix="atelier-verve-eval-")
        tmp_dir = Path(tmp_ctx.name)
        os.environ["SQLITE_DB_PATH"] = str(tmp_dir / "atelier_eval.db")
        os.environ["DATABASE_URL"] = (
            f"sqlite+aiosqlite:///{tmp_dir / 'adk_eval_sessions.db'}"
        )

    try:
        from google.adk.evaluation.agent_evaluator import AgentEvaluator
        from google.adk.evaluation.eval_config import get_evaluation_criteria_or_default
        from google.adk.evaluation.eval_set import EvalSet

        from app.agent import build_text_app
        from app.config import APP_NAME, get_settings, reset_settings_cache
        from app.observability.logging import configure_logging, get_logger
        from app.tools.context import get_runtime, set_runtime

        reset_settings_cache()
        set_runtime(None)
        settings = get_settings()
        configure_logging(
            level=settings.log_level,
            project_id=settings.resolved_project_id,
            service_name=f"{settings.otel_service_name}-eval",
        )
        logger = get_logger("atelier_verve.eval")

        if not settings.resolved_project_id and not os.environ.get("GEMINI_API_KEY"):
            logger.error(
                "eval.missing_credentials",
                message="Set GOOGLE_CLOUD_PROJECT (with ADC) before running live ADK evals.",
            )
            return 2

        # Pre-seed the isolated runtime store before concurrent eval cases begin.
        runtime = await get_runtime()

        eval_set_path = Path(args.eval_set)
        config_path = Path(args.config)
        eval_set = EvalSet.model_validate_json(
            eval_set_path.read_text(encoding="utf-8")
        )
        if args.eval_ids:
            wanted = {item.strip() for item in args.eval_ids.split(",") if item.strip()}
            eval_set = eval_set.model_copy(
                update={
                    "eval_cases": [
                        c for c in eval_set.eval_cases if c.eval_id in wanted
                    ]
                }
            )
        eval_config = get_evaluation_criteria_or_default(str(config_path))

        output_dir = Path(args.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        raw_output = output_dir / f"adk_eval_raw_{stamp}.csv"
        summary_output = output_dir / f"adk_eval_summary_{stamp}.json"

        adk_app = build_text_app(settings)
        started = time.perf_counter()
        passed = True
        failure_message: str | None = None

        logger.info(
            "eval.started",
            eval_set_id=eval_set.eval_set_id,
            case_count=len(eval_set.eval_cases),
            num_runs=args.num_runs,
            parallelism=args.parallelism,
            fast_model=settings.fast_model_id,
            planning_model=settings.planning_model_id,
            embedding_mode=settings.embedding_mode,
        )

        try:
            await AgentEvaluator.evaluate_eval_set(
                agent_module=adk_app,
                eval_set=eval_set,
                eval_config=eval_config,
                num_runs=args.num_runs,
                print_detailed_results=not args.quiet,
                output_file=str(raw_output),
                app_name=APP_NAME,
                parallelism=args.parallelism,
            )
        except AssertionError as exc:
            passed = False
            failure_message = str(exc)
        finally:
            await runtime.store.close()
            set_runtime(None)

        duration_sec = round(time.perf_counter() - started, 2)
        summary = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "eval_set_id": eval_set.eval_set_id,
            "case_count": len(eval_set.eval_cases),
            "num_runs": args.num_runs,
            "passed": passed,
            "duration_seconds": duration_sec,
            "models": {
                "fast": settings.fast_model_id,
                "planning": settings.planning_model_id,
                "lightweight": settings.lightweight_model_id,
                "embedding": settings.embedding_model_id,
            },
            "raw_output_file": str(raw_output),
            "failure_message": failure_message,
            "results": _summarize_output_file(raw_output),
        }
        summary_output.write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
        logger.info(
            "eval.completed",
            passed=passed,
            duration_seconds=duration_sec,
            summary_file=str(summary_output),
            raw_output_file=str(raw_output),
        )
        if not passed:
            sys.stderr.write(f"\nEVAL GATE FAILED:\n{failure_message}\n")
            return 1
        return 0
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the Atelier Verve ADK golden-dataset evaluation suite."
    )
    parser.add_argument(
        "--eval-set",
        default=str(REPO_ROOT / "evals" / "atelier_verve.evalset.json"),
        help="Path to ADK EvalSet JSON file.",
    )
    parser.add_argument(
        "--config",
        default=str(REPO_ROOT / "evals" / "test_config.json"),
        help="Path to ADK EvalConfig JSON file.",
    )
    parser.add_argument(
        "--output-dir",
        default=str(REPO_ROOT / "eval_results"),
        help="Directory for gitignored JSON evaluation artifacts.",
    )
    parser.add_argument(
        "--num-runs",
        type=int,
        default=1,
        help="Number of evaluation runs per golden case (default: 1).",
    )
    parser.add_argument(
        "--parallelism",
        type=int,
        default=2,
        help="Maximum concurrent eval cases (default: 2).",
    )
    parser.add_argument(
        "--eval-ids",
        default="",
        help="Optional comma-separated subset of eval_id values to execute.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress ADK's verbose per-case console table.",
    )
    return asyncio.run(_run_evaluation(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
