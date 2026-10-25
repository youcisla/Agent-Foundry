"""Agent Foundry CLI (Click).

Fast commands keep the import path light: config, indexer, logging, and
reporting modules are imported inside the command that needs them so `--help`
and argument errors do not pay for pydantic (N14). Failures from the daemon are
raised as CliFailure with the documented exit code from agent_foundry.errors
(N08) instead of printing a body and exiting 0.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

from . import errors

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .config import Config


class CliFailure(click.ClickException):
    """A failed outcome that carries its documented exit code."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = 1,
        failure_kind: str | None = None,
        status: int | None = None,
        retryable: bool = False,
    ):
        super().__init__(message)
        # click.ClickException declares exit_code as a class default; the
        # documented per-failure value is per instance.
        self.exit_code = exit_code  # type: ignore[misc]
        self.failure_kind = failure_kind
        self.status = status
        self.retryable = retryable


def _config() -> Config:
    """Load config lazily (importing agent_foundry.config is cheap, but keep it local)."""
    from .config import Config

    return Config.load()


def _content_state(cfg: Config) -> dict[str, Any]:
    """Content truth for init/index/doctor/status: is any real skill indexed?"""
    from .indexer import read_index

    state: dict[str, Any] = {
        "index_present": False,
        "index_readable": False,
        "skill_count": 0,
        "real_skill_count": 0,
        "fallback_only": False,
        "content_state": "no_index",
        "install_command": INSTALL_COMMAND,
    }
    idx_path = Path(cfg.core.index_path).expanduser()
    state["index_present"] = idx_path.exists()
    idx = read_index(idx_path) if idx_path.exists() else None
    if idx is not None:
        real = [s for s in idx.skills if not s.is_fallback]
        state["index_readable"] = True
        state["skill_count"] = len(idx.skills)
        state["real_skill_count"] = len(real)
        state["fallback_only"] = not real
        state["content_state"] = "ready" if real else "missing"
    return state


INSTALL_COMMAND = "npx --yes --package @youcisla/agent-foundry agent-foundry-install"
CONTENT_MISSING_HINT = (
    "The runtime is content-free: the skill index contains only the virtual "
    "fallback. Install skill content, then rebuild the index:\n"
    f"  {INSTALL_COMMAND}\n"
    "  agent-foundry-runtime index"
)


def _daemon_identity(cfg: Config) -> dict | None:
    """Return the /health body when an Agent Foundry daemon answers."""
    try:
        import httpx

        url = f"http://127.0.0.1:{cfg.core.daemon_port}/health"
        r = httpx.get(url, timeout=0.5)
        if r.status_code != 200:
            return None
        body = r.json()
        if body.get("service") != "agent-foundry":
            return None
        return body
    except Exception:
        return None


def _ensure_daemon(cfg: Config) -> bool:
    """Best-effort daemon health check (lazy start is run elsewhere)."""
    return _daemon_identity(cfg) is not None


def _start_daemon(cfg: Config) -> bool:
    """Spawn the daemon in background and wait for /health. Returns True if started."""
    import subprocess
    import time as _t

    log_path = Path.home() / ".config" / "agent-foundry" / "daemon.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = log_path.open("ab")
    pid_file = Path.home() / ".config" / "agent-foundry" / "daemon.pid"
    from .local_auth import ensure_token

    ensure_token(cfg)
    try:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "agent_foundry.cli",
                "serve",
                "--config",
                str(cfg.config_path),
                "--port",
                str(cfg.core.daemon_port),
                "--detach",
            ],
            stdout=log_file,
            stderr=log_file,
            start_new_session=True,
        )
        pid_file.write_text(str(proc.pid))
    except Exception:
        return False

    for _ in range(50):
        if _ensure_daemon(cfg):
            return True
        _t.sleep(0.1)
    return False


def _client_timeout(cfg: Config) -> float:
    """Bound the wait by the provider's worst case plus margin.

    A timeout does not cancel remote inference; the message says so rather
    than inviting a blind paid retry.
    """
    attempts = max(1, cfg.core.executor_retries + 1)
    return float(max(30.0, cfg.core.executor_timeout_seconds * attempts + 15))


def _daemon_failure(response, cfg: Config) -> CliFailure:
    """Map a non-2xx daemon response to its documented CLI exit code."""
    try:
        body = response.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    kind = body.get("failure_kind")
    if not kind:
        kind = errors.kind_for_status(response.status_code)
    message = body.get("error") or body.get("detail") or response.text[:300]
    if response.status_code == 401:
        message = (
            "Daemon rejected the local token. Delete "
            f"{cfg.core.daemon_token_path} and run `agent-foundry serve` again."
        )
    return CliFailure(
        f"{kind} ({response.status_code}): {message}",
        exit_code=errors.exit_code_for(kind, status=response.status_code),
        failure_kind=kind,
        status=response.status_code,
        retryable=bool(body.get("retryable")) or errors.retryable_for(kind),
    )


def _call_or_daemon(
    cfg: Config, method: str, path: str, payload: dict, timeout: float | None = None
) -> dict:
    """POST/GET via daemon (lazy-start if needed). Raises CliFailure on failure."""
    import httpx

    from .local_auth import config_fingerprint, ensure_token

    base = f"http://127.0.0.1:{cfg.core.daemon_port}"
    identity = _daemon_identity(cfg)
    if identity is None:
        if not _start_daemon(cfg):
            raise CliFailure(
                f"Could not start daemon on port {cfg.core.daemon_port}",
                exit_code=errors.TRANSPORT_EXIT_CODE,
            )
        identity = _daemon_identity(cfg) or {}
    if identity.get("config_id") and identity["config_id"] != config_fingerprint(cfg):
        raise CliFailure(
            "A daemon is running with a different configuration. Stop it and "
            "run `agent-foundry serve` again so the client and daemon agree.",
            exit_code=errors.TRANSPORT_EXIT_CODE,
        )

    url = f"{base}{path}"
    headers = {"Authorization": f"Bearer {ensure_token(cfg)}"}
    limit = timeout if timeout is not None else _client_timeout(cfg)
    try:
        if method == "GET":
            r = httpx.get(url, headers=headers, timeout=limit)
        else:
            r = httpx.post(url, json=payload, headers=headers, timeout=limit)
    except httpx.TimeoutException as exc:
        raise CliFailure(
            f"Daemon did not answer within {limit:.0f}s. The request may still "
            "be running remotely; check `agent-foundry status` before retrying, "
            "because a retry can spend provider tokens again.",
            exit_code=errors.TRANSPORT_EXIT_CODE,
            failure_kind="timeout",
            retryable=True,
        ) from exc
    except Exception as e:
        raise CliFailure(f"HTTP error: {e}", exit_code=errors.TRANSPORT_EXIT_CODE) from e
    if r.status_code >= 400:
        raise _daemon_failure(r, cfg)
    try:
        data = r.json()
    except Exception:
        return {}
    if isinstance(data, dict) and data.get("success") is False:
        # Defensive: a daemon that predates the status map still fails the CLI.
        kind = data.get("failure_kind") or "internal"
        raise CliFailure(
            f"{kind}: {data.get('error') or 'request failed'}",
            exit_code=errors.exit_code_for(kind),
            failure_kind=kind,
            retryable=bool(data.get("retryable")),
        )
    return data if isinstance(data, dict) else {}


@click.group()
@click.option(
    "--config",
    "config_path",
    type=click.Path(exists=False),
    default=None,
    help="Path to config.toml",
)
@click.pass_context
def cli(ctx, config_path):
    """Agent Foundry — orchestrate skills for Claude Code."""
    ctx.ensure_object(dict)
    from .config import Config as _Cfg

    try:
        cfg = _Cfg.load(Path(config_path)) if config_path else _Cfg.load()
        ctx.obj["cfg"] = cfg
        ctx.obj["config_error"] = None
    except ValueError as exc:
        # Strict config refusals are outcomes, not tracebacks. `doctor` still
        # runs so it can report the failure and exit nonzero (with --json).
        if ctx.invoked_subcommand != "doctor":
            raise CliFailure(
                f"invalid config: {exc}",
                exit_code=errors.exit_code_for("invalid_request"),
                failure_kind="invalid_request",
            ) from exc
        ctx.obj["cfg"] = None
        ctx.obj["config_error"] = str(exc)


@cli.command("init")
@click.option("--force", is_flag=True, help="Overwrite existing config")
@click.option("--skills-dir", default=None, help="Override skills directory")
@click.pass_context
def cmd_init(ctx, force, skills_dir):
    """Create config.toml and build the initial skill index."""
    cfg = ctx.obj["cfg"]
    if skills_dir:
        # Config is frozen — derive a new instance with the override
        cfg = dataclasses.replace(cfg, core=dataclasses.replace(cfg.core, skills_dir=skills_dir))
    if force or not cfg.config_path.exists():
        cfg.save()
        click.echo(f"Wrote config: {cfg.config_path}")
    else:
        click.echo(f"Config already exists: {cfg.config_path} (use --force to overwrite)")

    from .indexer import build_index, invalidate_cache, write_index

    skills_dir_path = Path(cfg.core.skills_dir).expanduser()
    skills_dir_path.mkdir(parents=True, exist_ok=True)
    click.echo(f"Skills dir: {skills_dir_path}")
    idx = build_index(skills_dir_path)
    out = Path(cfg.core.index_path).expanduser()
    write_index(idx, out)
    invalidate_cache(out)
    real = [s for s in idx.skills if not s.is_fallback]
    click.echo(f"Indexed {len(idx.skills)} skills (incl. virtual fallback) -> {out}")
    if not real:
        click.echo(
            "WARN: 0 real skills indexed. This runtime is content-free until you "
            "install skill content (the index has only the virtual fallback).",
            err=True,
        )
        click.echo(f"  {INSTALL_COMMAND}", err=True)
        click.echo("  agent-foundry-runtime index", err=True)
    else:
        click.echo(f"Real skills indexed: {len(real)}")


@cli.command("index")
@click.option("--strict", is_flag=True, help="Fail on malformed, unreadable, or duplicate skills")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@click.pass_context
def cmd_index(ctx, strict, as_json):
    """Rebuild the skill index from disk."""
    from .indexer import build_index, invalidate_cache, write_index

    cfg = ctx.obj["cfg"]
    skills_dir = Path(cfg.core.skills_dir).expanduser()
    if not skills_dir.exists():
        raise CliFailure(
            f"skills_dir does not exist: {skills_dir}",
            exit_code=errors.exit_code_for("invalid_request"),
            failure_kind="invalid_request",
        )
    try:
        idx = build_index(skills_dir, strict=strict)
    except ValueError as exc:
        raise CliFailure(
            str(exc),
            exit_code=errors.exit_code_for("invalid_request"),
            failure_kind="invalid_request",
        ) from exc
    for warning in idx.warnings:
        click.echo(f"WARN: {warning}", err=True)
    out = Path(cfg.core.index_path).expanduser()
    write_index(idx, out)
    invalidate_cache(out)
    real = [s for s in idx.skills if not s.is_fallback]
    if as_json:
        click.echo(
            json.dumps(
                {
                    "index_path": str(out),
                    "total_skills": len(idx.skills),
                    "real_skills": len(real),
                    "fallback_only": not real,
                    "warnings": list(idx.warnings),
                    "install_command": INSTALL_COMMAND if not real else None,
                },
                indent=2,
            )
        )
        return
    if not real:
        click.echo(
            "WARN: 0 real skills indexed; the runtime is content-free. "
            f"Install content with: {INSTALL_COMMAND}",
            err=True,
        )
    click.echo(f"Indexed {len(idx.skills)} skills ({len(real)} real) -> {out}")


def _print_actual_spend(
    db_path: Path, *, since: str | None, skill_id: str | None, as_json: bool
) -> None:
    """Render the read-only actual-spend report (N12)."""
    from .reporting import actual_spend_report

    try:
        report = actual_spend_report(db_path, since=since, skill_id=skill_id)
    except ValueError as exc:
        raise CliFailure(str(exc), exit_code=2, failure_kind="invalid_request") from exc
    if as_json:
        click.echo(json.dumps(report, indent=2, sort_keys=True))
        return

    totals = report["totals"]
    click.echo("=== Agent Foundry actual spend ===")
    click.echo(f"log: {report['db']}")
    window = f"since {report['since']}" if report["since"] else "all recorded runs"
    if report["skill"]:
        window += f" | skill {report['skill']}"
    click.echo(f"window: {window}")
    if not report["db_exists"]:
        click.echo("No execution log yet: nothing has been run through this installation.")
        return
    if not report["db_readable"]:
        click.echo("Execution log exists but has no readable executions table (no runs recorded).")
        return
    click.echo(
        f"executions: {totals['executions']}  successful: {totals['successes']}  "
        f"failed: {totals['failures']}  provider calls: {totals['calls']}"
    )
    status_counts = totals["cost_status_counts"]
    click.echo(
        "known cost: "
        f"${totals['known_cost_usd']:.6f} "
        f"({status_counts['reported']} reported, "
        f"{status_counts['estimated']} estimated; "
        f"{totals['unknown_cost_calls']} call(s) without usage)"
    )
    if totals["unknown_cost_executions"]:
        click.echo(
            f"unknown cost: {totals['unknown_cost_executions']} execution(s) — "
            "provenance missing, so they are NOT counted as $0 and no price is invented"
        )
    else:
        click.echo("unknown cost: 0 executions")

    for title, key, label in (
        ("By model", "by_model", "model"),
        ("By skill", "by_skill", "skill_id"),
        ("By day", "by_day", "day"),
    ):
        rows = report[key]
        if not rows:
            continue
        click.echo("")
        click.echo(f"{title}:")
        click.echo(
            f"  {label:<28} {'runs':>5} {'ok':>5} {'fail':>5} {'known $':>12} {'unknown':>8}"
        )
        for row in rows:
            click.echo(
                f"  {str(row[label])[:28]:<28} {row['executions']:>5} "
                f"{row['successes']:>5} {row['failures']:>5} "
                f"{row['known_cost_usd']:>12.6f} "
                f"{row['unknown_cost_executions']:>8}"
            )
    click.echo("")
    failures = report["reliability"]["failure_kind_counts"]
    click.echo("failure kinds: " + (", ".join(f"{k}={v}" for k, v in failures.items()) or "none"))
    judges = report["reliability"]["judge_status_counts"]
    click.echo("judge status: " + (", ".join(f"{k}={v}" for k, v in judges.items()) or "none"))


@cli.command("cost-report")
@click.option("--cheapest", type=int, default=None, help="Top N cheapest")
@click.option("--core", "only_core", is_flag=True)
@click.option("--optional", "only_optional", is_flag=True)
@click.option("--actual", is_flag=True, help="Aggregate actual spend from the local execution log")
@click.option("--since", default=None, help="Only runs at/after this date (YYYY-MM-DD or ISO 8601)")
@click.option("--skill", "skill_id", default=None, help="Only runs for one skill")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@click.pass_context
def cmd_cost_report(ctx, cheapest, only_core, only_optional, actual, since, skill_id, as_json):
    """Print static skill cost estimates, or actual spend with --actual."""
    from .config import LOG_DB_PATH

    if actual:
        if only_core or only_optional or cheapest:
            raise CliFailure(
                "--core/--optional/--cheapest filter skill estimates; they do not "
                "combine with --actual (use --skill)",
                exit_code=2,
                failure_kind="invalid_request",
            )
        _print_actual_spend(LOG_DB_PATH, since=since, skill_id=skill_id, as_json=as_json)
        return
    if since or skill_id:
        raise CliFailure(
            "--since and --skill require --actual",
            exit_code=2,
            failure_kind="invalid_request",
        )

    from .indexer import get_index_cached, read_index

    cfg = ctx.obj["cfg"]
    idx = get_index_cached(
        Path(cfg.core.index_path).expanduser(),
        ttl_seconds=cfg.core.index_cache_ttl_seconds,
    )
    if idx is None:
        idx = read_index(Path(cfg.core.index_path).expanduser())
    if idx is None:
        raise CliFailure(
            "No index. Run `agent-foundry init` first (static estimates need the index).",
            exit_code=errors.exit_code_for("index_missing"),
            failure_kind="index_missing",
        )

    skills = idx.skills
    if only_core:
        skills = [s for s in skills if s.category == "core"]
    if only_optional:
        skills = [s for s in skills if s.category == "optional"]

    def cost(s):
        c = s.estimated_token_cost or {}
        return int(c.get("input", 0)) + int(c.get("output", 0))

    if cheapest:
        skills = sorted(skills, key=cost)[:cheapest]

    click.echo(f"{'Skill':<32} {'In':>6} {'Out':>6} {'Total':>7} {'Sec':>5}  Cat")
    click.echo(f"{'-' * 32} {'-' * 6} {'-' * 6} {'-' * 7} {'-' * 5}  {'-' * 4}")
    ti = to = tt = 0
    for s in skills:
        c = s.estimated_token_cost or {}
        ii = int(c.get("input", 0))
        oo = int(c.get("output", 0))
        ti += ii
        to += oo
        tt += ii + oo
        category = s.category[:1]
        click.echo(
            f"{s.id:<32} {ii:>6} {oo:>6} {ii + oo:>7} {s.estimated_time_seconds:>5}  {category}"
        )
    click.echo(f"{'-' * 32} {'-' * 6} {'-' * 6} {'-' * 7} {'-' * 5}")
    click.echo(f"{'TOTAL (' + str(len(skills)) + ')':<32} {ti:>6} {to:>6} {tt:>7}")


@cli.command("plan")
@click.argument("prompt")
@click.option("--max", "max_results", type=click.IntRange(1, 1000), default=None, help="Top N")
@click.pass_context
def cmd_plan(ctx, prompt, max_results):
    """Rank skills for a prompt."""
    cfg = ctx.obj["cfg"]
    payload = {
        "prompt": prompt,
        "max_results": (max_results if max_results is not None else cfg.planner.max_results),
    }
    data = _call_or_daemon(cfg, "POST", "/plan", payload)
    results = data.get("results", [])
    if not results:
        click.echo(f"No skills matched. (Total available: {data.get('total_available', 0)})")
        return
    for i, r in enumerate(results, 1):
        c = r.get("estimated_cost", {})
        click.echo(
            f"{i}. {r['skill_id']}  score={r['score']:.3f}  "
            f"cost={c.get('total', 0)} tok  ({c.get('input', 0)}in/{c.get('output', 0)}out)"
        )
        if r.get("matched_patterns"):
            click.echo(f"   matched: {r['matched_patterns']}")


@cli.command("execute")
@click.argument("skill_id")
@click.argument("prompt")
@click.option("--model", default=None)
@click.option("--seed", type=int, default=None, help="Sampling seed forwarded to the provider")
@click.option("--temperature", type=float, default=None)
@click.option("--force", is_flag=True, help="Skip budget confirmation")
@click.pass_context
def cmd_execute(ctx, skill_id, prompt, model, seed, temperature, force):
    """Run a specific skill on a prompt."""
    cfg = ctx.obj["cfg"]
    payload = {
        "skill_id": skill_id,
        "prompt": prompt,
        "force": force,
        "model": model,
        "seed": seed,
        "temperature": temperature,
    }
    data = _call_or_daemon(cfg, "POST", "/execute", payload)

    if data.get("requires_confirmation"):
        c = data.get("estimated_cost", {})
        click.echo(
            f"Estimated cost: {c.get('total', 0)} tokens "
            f"(input {c.get('input')}, output {c.get('output')})."
        )
        if force or not sys.stdin.isatty():
            click.echo("Non-TTY or --force set; declining to avoid hanging.")
            return
        if not click.confirm("Proceed? [y/N]", default=False):
            click.echo("Aborted — no tokens spent.")
            return
        payload["force"] = True
        data = _call_or_daemon(cfg, "POST", "/execute", payload)

    click.echo(data.get("output", ""))
    if data.get("error"):
        click.echo(f"\n[error] {data['error']}", err=True)
        sys.exit(1)
    click.echo(
        f"\n[tokens={data.get('tokens_used', 0)}  time={data.get('duration_seconds', 0):.2f}s]",
        err=True,
    )


@cli.command("run")
@click.argument("prompt")
@click.option("--model", default=None)
@click.option("--budget", type=int, default=None)
@click.option("--seed", type=int, default=None)
@click.option("--temperature", type=float, default=None)
@click.option("--force", is_flag=True, help="Skip budget confirmation prompt")
@click.option("--judge", is_flag=True, help="Score output via af-critic after execution")
@click.pass_context
def cmd_run(ctx, prompt, model, budget, seed, temperature, force, judge):
    """Plan + execute the top-ranked skill."""
    cfg = ctx.obj["cfg"]
    payload = {
        "prompt": prompt,
        "force": force,
        "model": model,
        "budget": budget,
        "judge": judge,
        "seed": seed,
        "temperature": temperature,
    }

    def call(req):
        return _call_or_daemon(cfg, "POST", "/loop", req)

    data = call(payload)
    if data.get("requires_confirmation"):
        c = data.get("estimated_cost", {})
        click.echo(
            f"Estimated cost: {c.get('total', 0)} tokens "
            f"(input {c.get('input')}, output {c.get('output')}, budget "
            f"{budget or cfg.core.token_budget})."
        )
        click.echo(
            f"Selected skill: {data.get('skill_id')} "
            f"(plan: {[p['skill_id'] for p in data.get('plan', [])]})"
        )
        if not force and sys.stdin.isatty() and click.confirm("Proceed? [y/N]", default=False):
            payload["force"] = True
            data = call(payload)
        else:
            if not force and not sys.stdin.isatty():
                click.echo("Non-TTY input; declining without --force.")
            else:
                click.echo("Aborted — no tokens spent.")
            return

    fb = " [FALLBACK]" if data.get("was_fallback") else ""
    plan_skills = [p["skill_id"] for p in data.get("plan", [])]
    click.echo(f"--> Skill: {data.get('skill_id')}{fb}   Plan: {plan_skills}")
    if data.get("session_id"):
        click.echo(
            f"    session {data['session_id']} — continue with: "
            f'agent-foundry resume {data["session_id"]} "..."',
            err=True,
        )
    click.echo("---")
    click.echo(data.get("output", ""))
    if data.get("error"):
        click.echo(f"\n[error] {data['error']}", err=True)
        sys.exit(1)
    click.echo(
        f"\n[tokens={data.get('tokens_used', 0)}  time={data.get('duration_seconds', 0):.2f}s]",
        err=True,
    )
    if data.get("judged") and data.get("judge_score"):
        click.echo(
            f"\nJudge (af-critic): {json.dumps(data['judge_score'], indent=2)}",
            err=True,
        )


@cli.command("resume")
@click.argument("session_id", type=int)
@click.argument("prompt")
@click.option("--model", default=None)
@click.option("--seed", type=int, default=None)
@click.option("--temperature", type=float, default=None)
@click.pass_context
def cmd_resume(ctx, session_id, prompt, model, seed, temperature):
    """Continue a loop session with a follow-up prompt."""
    cfg = ctx.obj["cfg"]
    data = _call_or_daemon(
        cfg,
        "POST",
        "/loop/resume",
        {
            "session_id": session_id,
            "prompt": prompt,
            "model": model,
            "seed": seed,
            "temperature": temperature,
        },
        timeout=max(60.0, float(cfg.core.executor_timeout_seconds) + 15.0),
    )
    click.echo(f"--> Session: {data.get('session_id')}  Skill: {data.get('skill_id')}")
    click.echo("---")
    click.echo(data.get("output", ""))
    if data.get("error"):
        click.echo(f"\n[error] {data['error']}", err=True)
        sys.exit(1)
    click.echo(
        f"\n[tokens={data.get('tokens_used', 0)}  "
        f"time={data.get('duration_seconds', 0):.2f}s  "
        f"cost=${data.get('cost_usd', 0.0):.6f}]",
        err=True,
    )


@cli.command("session")
@click.argument("session_id", type=int)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output (default)")
@click.pass_context
def cmd_session(ctx, session_id, as_json):
    """Show a stored loop session."""
    cfg = ctx.obj["cfg"]
    data = _call_or_daemon(cfg, "GET", f"/loop/{session_id}", {})
    click.echo(json.dumps(data, indent=2, ensure_ascii=False))


@cli.command("doctor")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@click.pass_context
def cmd_doctor(ctx, as_json):
    """Health-check: config, content/index, API key, daemon. Exits nonzero on failure."""
    from .config import LOG_DB_PATH
    from .config import Config as _Cfg
    from .logging_db import get_skill_weights

    obj = ctx.obj or {}
    cfg = obj.get("cfg")
    config_error = obj.get("config_error")
    if cfg is None:
        cfg = _Cfg()

    checks: list[dict[str, Any]] = []

    def add(
        name: str,
        ok: bool,
        detail: str,
        *,
        required: bool = True,
        warn: bool = False,
    ) -> None:
        checks.append(
            {
                "name": name,
                "status": "pass" if ok else ("warn" if warn else "fail"),
                "detail": detail,
                "required": required,
            }
        )

    if config_error:
        add("config", False, f"invalid config: {config_error}")
    elif cfg.config_path.exists():
        add("config", True, str(cfg.config_path))
    else:
        add("config", False, f"config not found: {cfg.config_path} (run init)")

    content = _content_state(cfg)
    idx_path = Path(cfg.core.index_path).expanduser()
    if not content["index_present"]:
        add("index", False, f"index not found: {idx_path} (run init)")
    elif not content["index_readable"]:
        add("index", False, f"index unreadable: {idx_path}")
    else:
        add("index", True, f"{content['skill_count']} entries at {idx_path}")

    if content["content_state"] == "ready":
        add("content", True, f"{content['real_skill_count']} real skills indexed")
    else:
        detail = (
            "0 real skills (virtual fallback only). "
            if content["index_present"]
            else "no index yet. "
        )
        add("content", False, detail + CONTENT_MISSING_HINT.replace("\n", " "))

    weights = get_skill_weights(LOG_DB_PATH)
    if weights:
        add(
            "learning",
            True,
            f"{len(weights)} learned skill weights",
            required=False,
        )

    identity = _daemon_identity(cfg)
    if identity:
        add(
            "daemon",
            True,
            f"reachable on port {cfg.core.daemon_port} "
            f"(content {identity.get('content_state', '?')}, "
            f"{identity.get('skills_indexed', 0)} skills)",
            required=False,
        )
    else:
        add(
            "daemon",
            False,
            "not reachable (lazy-start on next command)",
            required=False,
            warn=True,
        )

    import os as _os

    api_key = _os.environ.get("ANTHROPIC_API_KEY") or _os.environ.get("OPENAI_API_KEY")
    add(
        "api_key",
        bool(api_key),
        "set (value redacted)" if api_key else "no ANTHROPIC_API_KEY / OPENAI_API_KEY",
    )

    ok = all(check["status"] == "pass" for check in checks if check["required"])
    content_ok = any(check["name"] == "content" and check["status"] == "pass" for check in checks)
    report = {
        "ok": ok,
        "config_path": str(cfg.config_path),
        "checks": checks,
        "content": content,
        "exit_code": 0 if ok else 1,
    }
    if as_json:
        click.echo(json.dumps(report, indent=2, sort_keys=True))
    else:
        click.echo("=== Agent Foundry Doctor ===")
        for check in checks:
            click.echo(f"[{check['status'].upper()}] {check['name']}: {check['detail']}")
        if not content_ok:
            click.echo("", err=True)
            click.echo(CONTENT_MISSING_HINT, err=True)
        click.echo(
            "\nResult: "
            + ("All checks passed." if ok else "Some required checks failed — see above.")
        )
    ctx.exit(0 if ok else 1)


@cli.command("status")
@click.option("--markdown", is_flag=True, help="Output in portable markdown")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@click.pass_context
def cmd_status(ctx, markdown, as_json):
    """Show routing, fallback, failure-kind, and cost-status distributions."""
    from .config import LOG_DB_PATH
    from .config import Config as _Cfg
    from .logging_db import get_stats
    from .reporting import reliability_distributions

    obj = ctx.obj or {}
    cfg = obj.get("cfg")
    if cfg is None:
        cfg = _Cfg()
    stats = get_stats(LOG_DB_PATH)
    distributions = reliability_distributions(LOG_DB_PATH)
    content = _content_state(cfg)
    payload = {
        "stats": stats,
        "distributions": distributions,
        "content": content,
    }
    if as_json:
        click.echo(json.dumps(payload, indent=2, sort_keys=True))
        return
    if markdown:
        click.echo("## Agent Foundry Status\n")
        click.echo("| Metric | Value |\n|--------|-------|")
        for key, value in stats.items():
            click.echo(f"| {key} | {value} |")
        click.echo("\n| Distribution | Bucket | Count |\n|---|---|---|")
        for group_name, buckets in (
            ("failure_kind", distributions["failure_kind"]),
            ("cost_status", distributions["cost_status"]),
            ("judge_status", distributions["judge_status"]),
        ):
            for bucket, count in buckets.items():
                click.echo(f"| {group_name} | {bucket} | {count} |")
        click.echo(f"| content | {content['content_state']} | {content['real_skill_count']} |")
        return
    click.echo("=== Agent Foundry Status ===")
    for key, value in stats.items():
        click.echo(f"  {key}: {value}")
    click.echo(f"  content: {content['content_state']} ({content['real_skill_count']} real skills)")
    for label, buckets in (
        ("failure_kind", distributions["failure_kind"]),
        ("cost_status", distributions["cost_status"]),
        ("judge_status", distributions["judge_status"]),
    ):
        rendered = ", ".join(f"{bucket}={count}" for bucket, count in buckets.items())
        click.echo(f"  {label}: {rendered or 'none'}")
    if distributions["unknown_cost_executions"]:
        click.echo(
            f"  unknown cost: {distributions['unknown_cost_executions']} execution(s) "
            "(not counted as $0)"
        )


@cli.command("consult")
@click.argument("need")
@click.pass_context
def cmd_consult(ctx, need):
    """Recommend components to install or enable for a need."""
    from pathlib import Path

    from agent_foundry.indexer import read_index
    from agent_foundry.models import PlanRequest
    from agent_foundry.planner import plan

    cfg = ctx.obj["cfg"]
    idx = read_index(Path(cfg.core.index_path).expanduser())
    if not idx:
        raise CliFailure(
            "No index found. Run 'agent-foundry init' first.",
            exit_code=errors.exit_code_for("index_missing"),
            failure_kind="index_missing",
        )
    content = _content_state(cfg)
    if content["fallback_only"]:
        raise CliFailure(
            CONTENT_MISSING_HINT,
            exit_code=errors.exit_code_for("content_missing"),
            failure_kind="content_missing",
        )
    req = PlanRequest(prompt=need)
    resp = plan(req, idx, cfg.planner)
    click.echo(f"Components recommended for: {need}\n")
    for r in resp.results[:5]:
        click.echo(f"  {r.skill_id}  (score {r.score})")
        click.echo(f"    {r.description[:100]}")
    click.echo(f"\nSelected: {r.skill_id}")
    click.echo(
        "Execute it with: agent-foundry execute --skill "
        f'{r.skill_id} "<prompt>"  (skills must be installed first; '
        "see INSTALL.md)"
    )


@cli.command("serve")
@click.option("--port", type=int, default=None, help="Override daemon port")
@click.option("--host", default="127.0.0.1", help="Bind host")
@click.option("--detach", is_flag=True, help="Detach mode (used by lazy-start)")
@click.pass_context
def cmd_serve(ctx, port, host, detach):
    """Run the daemon (foreground by default)."""
    import uvicorn

    from .config import Config as _Cfg
    from .local_auth import ensure_token, host_allowed

    cfg = ctx.obj.get("cfg") if ctx.obj else None
    if cfg is None:
        cfg = _Cfg.load()
    if port:
        # Config is frozen — derive a new instance with the override
        cfg = dataclasses.replace(cfg, core=dataclasses.replace(cfg.core, daemon_port=port))

    if not host_allowed(host, cfg):
        raise click.ClickException(
            f"Refusing to bind non-loopback host {host!r}. Set "
            "daemon_allow_remote = true in config.toml only if you have "
            "verified the surrounding network protections."
        )
    if not cfg.config_path.exists():
        Path(cfg.config_path).parent.mkdir(parents=True, exist_ok=True)
        cfg.save()
    ensure_token(cfg)

    from .daemon import create_app

    app = create_app(cfg)

    if detach:
        config = uvicorn.Config(app, host=host, port=cfg.core.daemon_port, log_level="warning")
        server = uvicorn.Server(config)
        server.run()
    else:
        click.echo(f"Agent Foundry daemon listening on http://{host}:{cfg.core.daemon_port}")
        uvicorn.run(app, host=host, port=cfg.core.daemon_port)


@cli.command("rejudge")
@click.argument("execution_id", type=int)
@click.option("--model", default=None, help="Judge model override")
@click.pass_context
def cmd_rejudge(ctx, execution_id, model):
    """Re-score a stored execution without re-running the completion."""
    cfg = ctx.obj["cfg"]
    from .config import LOG_DB_PATH
    from .indexer import read_index
    from .judge import judge_output
    from .logging_db import get_execution, update_execution_judge
    from .spill import read_output

    row = get_execution(LOG_DB_PATH, execution_id)
    if row is None:
        raise click.ClickException(f"execution not found: {execution_id}")
    text = read_output(row.get("output_ref")) or row.get("output") or ""
    if not text:
        raise click.ClickException("execution has no stored output to judge")
    idx = read_index(Path(cfg.core.index_path).expanduser())
    skill_paths = idx.skill_paths if idx else {}
    result = judge_output(
        task=row.get("prompt") or "",
        output=text,
        model=model or cfg.core.default_llm,
        skill_paths=skill_paths,
        fallback_prompt=cfg.fallback_system_prompt,
        timeout_seconds=cfg.core.judge_timeout_seconds,
        retries=cfg.core.judge_retries,
    )
    update_execution_judge(
        LOG_DB_PATH,
        execution_id,
        scores=result.scores,
        status=result.status,
        model=result.model,
    )
    click.echo(
        json.dumps(
            {
                "execution_id": execution_id,
                "judge_status": result.status,
                "scores": result.scores,
                "error": result.error,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    if not result.ok:
        ctx.exit(1)


@cli.command("prune")
@click.option(
    "--older-than-days",
    type=int,
    default=None,
    help="Delete rows older than this many days (default: core.retention_days)",
)
@click.option("--executions-days", type=int, default=None)
@click.option("--observations-days", type=int, default=None)
@click.option("--policy-days", type=int, default=None)
@click.option("--perf-days", type=int, default=None)
@click.option("--sessions-days", type=int, default=None)
@click.option("--attempts-days", type=int, default=None)
@click.option("--instincts-days", type=int, default=None)
@click.option("--dry-run", is_flag=True, help="Report counts without deleting")
@click.option("--yes", is_flag=True, help="Skip the confirmation prompt")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@click.pass_context
def cmd_prune(
    ctx,
    older_than_days,
    executions_days,
    observations_days,
    policy_days,
    perf_days,
    sessions_days,
    attempts_days,
    instincts_days,
    dry_run,
    yes,
    as_json,
):
    """Delete old execution, session, learning, and artifact content."""
    from .config import LOG_DB_PATH
    from .logging_db import prune_db

    cfg = ctx.obj.get("cfg") if ctx.obj else None
    if older_than_days is None:
        # Config truth: core.retention_days is the documented default window.
        older_than_days = int(getattr(cfg.core, "retention_days", 0) or 0) if cfg else 0
        if older_than_days <= 0:
            raise CliFailure(
                "--older-than-days is required when core.retention_days is 0 "
                "(config sets no retention window)",
                exit_code=2,
                failure_kind="invalid_request",
            )
    if older_than_days <= 0:
        raise CliFailure(
            "--older-than-days must be > 0",
            exit_code=2,
            failure_kind="invalid_request",
        )
    class_days = {
        key: value
        for key, value in {
            "executions": executions_days,
            "observations": observations_days,
            "policy_decisions": policy_days,
            "perf_stats": perf_days,
            "loop_sessions": sessions_days,
            "attempts": attempts_days,
            "instincts": instincts_days,
        }.items()
        if value is not None
    }
    if not dry_run and not yes:
        if not sys.stdin.isatty():
            raise click.ClickException("non-interactive prune requires --yes")
        if not click.confirm(
            f"Delete rows older than {older_than_days} days from {LOG_DB_PATH}?",
            default=False,
        ):
            click.echo("Aborted — nothing deleted.")
            return
    counts = prune_db(
        LOG_DB_PATH,
        older_than_days=older_than_days,
        dry_run=dry_run,
        class_days=class_days,
        spill_root=(
            Path(cfg.core.spill_root).expanduser() if cfg and cfg.core.spill_root else None
        ),
    )
    payload = {
        "dry_run": dry_run,
        "older_than_days": older_than_days,
        "counts": counts,
    }
    if as_json:
        click.echo(json.dumps(payload, indent=2, sort_keys=True))
        return
    click.echo(json.dumps(payload, indent=2))


@cli.command("calibrate")
@click.option("--bins", type=int, default=5, show_default=True)
@click.pass_context
def cmd_calibrate(ctx, bins):
    """Compare stored judge scores with human feedback."""
    from .calibration import calibration_report
    from .config import LOG_DB_PATH

    report = calibration_report(LOG_DB_PATH, bins=max(1, bins))
    click.echo(json.dumps(report, indent=2))


@cli.command("feedback")
@click.argument("execution_id", type=int)
@click.argument("score", type=int)
@click.pass_context
def cmd_feedback(ctx, execution_id, score):
    """Rate an execution: 1 = thumbs_up, -1 = thumbs_down."""
    if score not in (1, -1):
        click.echo("Score must be 1 (up) or -1 (down)", err=True)
        ctx.exit(1)
    from .config import LOG_DB_PATH
    from .logging_db import set_feedback

    ok = set_feedback(LOG_DB_PATH, execution_id, score)
    click.echo("✓ Feedback recorded" if ok else "✗ Execution not found")


@cli.command("learn")
@click.option(
    "--scope",
    type=click.Choice(["project", "global"]),
    default=None,
    help="Use the observation ledger with this scope",
)
@click.option("--project-id", default=None, help="Override the project key")
@click.pass_context
def cmd_learn(ctx, scope, project_id):
    """Analyze execution log and generate trigger-pattern instincts."""
    from .config import LOG_DB_PATH
    from .logging_db import learn, learn_scoped

    if scope:
        result = learn_scoped(LOG_DB_PATH, scope=scope, project_id=project_id)
        click.echo(f"Scope: {result['scope']} ({result.get('project_id') or 'all projects'})")
    else:
        result = learn(LOG_DB_PATH)
    click.echo(f"New instincts: {result['new_instincts']}")
    click.echo(f"Updated: {result['updated_instincts']}")
    click.echo(f"Skill weights updated: {result.get('weights_updated', 0)}")
    for p in result["patterns_found"]:
        click.echo(f'  {p["skill"]} → "{p["pattern"]}"')


@cli.command("instincts")
@click.option("--approved", is_flag=True, help="Show approved only")
@click.option(
    "--explain",
    "explain_id",
    type=int,
    default=None,
    help="Show supporting observations for one instinct",
)
@click.option("--proposals", is_flag=True, help="Cluster instincts into reviewable proposals")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@click.pass_context
def cmd_instincts(ctx, approved, explain_id, proposals, as_json):
    """List learned trigger-pattern instincts."""
    from .config import LOG_DB_PATH
    from .logging_db import (
        cluster_instincts,
        explain_instinct,
        list_instincts,
        write_proposals,
    )

    if explain_id is not None:
        detail = explain_instinct(LOG_DB_PATH, explain_id)
        if detail is None:
            raise CliFailure(
                f"instinct not found: {explain_id}",
                exit_code=errors.exit_code_for("not_found"),
                failure_kind="not_found",
            )
        click.echo(json.dumps(detail, indent=2, ensure_ascii=False))
        return
    if proposals:
        groups = cluster_instincts(LOG_DB_PATH)
        out_dir = Path.home() / ".config" / "agent-foundry" / "proposals"
        paths = write_proposals(groups, out_dir)
        if as_json:
            click.echo(
                json.dumps(
                    {"proposals": len(paths), "paths": [str(path) for path in paths]},
                    indent=2,
                )
            )
            return
        click.echo(f"Proposals: {len(paths)}")
        for path in paths:
            click.echo(f"  {path}")
        return
    instincts = list_instincts(LOG_DB_PATH, approved_only=approved)
    if as_json:
        click.echo(json.dumps({"instincts": instincts, "count": len(instincts)}, indent=2))
        return
    for inst in instincts:
        flag = "✓" if inst["approved"] else "○"
        scope = inst.get("scope") or "global"
        click.echo(
            f'  {flag} #{inst["id"]} [{inst["skill"]}] "{inst["pattern"]}" '
            f"conf={inst['confidence']:.2f} ({inst['samples']} samples, "
            f"{inst.get('successes', 0)}+/{inst.get('failures', 0)}-, {scope})"
        )


@cli.command("instinct-approve")
@click.argument("instinct_id", type=int)
@click.pass_context
def cmd_instinct_approve(ctx, instinct_id):
    """Approve a suggested instinct."""
    from .config import LOG_DB_PATH
    from .logging_db import approve_instinct

    ok = approve_instinct(LOG_DB_PATH, instinct_id)
    click.echo("✓ Approved" if ok else "✗ Not found")


@cli.command("attest")
@click.option(
    "--root",
    type=click.Path(),
    default=None,
    help="Installed skills root (default: cfg.core.skills_dir)",
)
@click.pass_context
def cmd_attest(ctx, root):
    """Sign the installed skill manifest with a local key."""
    from .attest import MANIFEST_NAME, attest_root

    cfg = ctx.obj["cfg"]
    root_path = Path(root).expanduser() if root else Path(cfg.core.skills_dir).expanduser()
    manifest = root_path / MANIFEST_NAME
    result = attest_root(root_path, manifest, Path(cfg.core.attest_key_path).expanduser())
    click.echo(f"attested {len(result['entries'])} skills -> {manifest}")


@cli.command("verify")
@click.option(
    "--root",
    type=click.Path(),
    default=None,
    help="Installed skills root (default: cfg.core.skills_dir)",
)
@click.option(
    "--strict",
    is_flag=True,
    help="Fail on missing or unsigned skills as well as tampering",
)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@click.pass_context
def cmd_verify(ctx, root, strict, as_json):
    """Verify the installed manifest, signature, and skill hashes."""
    from .attest import MANIFEST_NAME, verify_manifest

    cfg = ctx.obj["cfg"]
    root_path = Path(root).expanduser() if root else Path(cfg.core.skills_dir).expanduser()
    result = verify_manifest(
        root_path / MANIFEST_NAME,
        Path(cfg.core.attest_key_path).expanduser(),
        root=root_path,
    )
    if as_json:
        click.echo(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        click.echo(f"checked: {result.checked}")
        for label, values in (
            ("missing", result.missing),
            ("mismatched", result.mismatched),
            ("unsigned", result.unsigned),
            ("errors", result.errors),
        ):
            if values:
                click.echo(f"{label}: {', '.join(map(str, values))}")
        click.echo("ok" if result.ok else "not ok")

    hard_fail = bool(result.errors or result.mismatched)
    if strict:
        hard_fail = hard_fail or bool(result.missing or result.unsigned)
    if hard_fail:
        sys.exit(1)


@cli.command("gate")
@click.option(
    "--kind",
    type=click.Choice(["shell", "file_write", "text", "network"]),
    default="shell",
)
@click.option("--value", default=None, help="Action value (command, path, or URL)")
@click.option("--text", default=None, help="Text to scan instead of --value")
@click.option("--direction", type=click.Choice(["inbound", "outbound"]), default="inbound")
@click.option("--workspace", default=".", help="Workspace root for file_write checks")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
def cmd_gate(kind, value, text, direction, workspace, as_json):
    """Classify one action against the local policy rules."""
    from .policy import PolicyAction, evaluate

    if text is not None:
        action = PolicyAction("text", text, {"direction": direction})
    elif value is not None:
        action = PolicyAction(kind, value, {"workspace": workspace})
    else:
        raise click.ClickException("--value or --text is required")
    decision = evaluate(action)
    if as_json:
        click.echo(json.dumps(decision.to_dict(), indent=2, ensure_ascii=False))
    else:
        click.echo(f"{decision.decision}: {decision.rule_id or 'no-rule'} ({decision.reason})")
    sys.exit({"allow": 0, "confirm": 2, "deny": 1}[decision.decision])


@cli.command("mcp")
@click.pass_context
def cmd_mcp(ctx):
    """Run the MCP stdio server (ten tools; see `agent_foundry.mcp_server`)."""
    from .mcp_server import run_stdio

    run_stdio(ctx.obj.get("cfg"))


@cli.command("browse")
@click.option("--search", default="", help="Filter by id, name, description, or tag")
@click.option("--read", "read_id", default=None, help="Print one skill's SKILL.md")
@click.pass_context
def cmd_browse(ctx, search, read_id):
    """Browse the skill catalog without leaving the terminal."""
    from .indexer import read_index

    cfg = ctx.obj["cfg"]
    idx = read_index(Path(cfg.core.index_path).expanduser())
    if idx is None:
        raise CliFailure(
            "No index. Run `agent-foundry index` first.",
            exit_code=errors.exit_code_for("index_missing"),
            failure_kind="index_missing",
        )

    if read_id:
        path = idx.skill_paths.get(read_id)
        if not path or path.startswith("__virtual__:"):
            raise CliFailure(
                f"Unknown skill: {read_id}",
                exit_code=errors.exit_code_for("unknown_skill"),
                failure_kind="unknown_skill",
            )
        click.echo(Path(path).read_text(encoding="utf-8"))
        return

    q = search.lower().strip()
    shown = 0
    for s in idx.skills:
        if s.is_fallback:
            continue
        haystack = " ".join([s.id, s.name, s.description, " ".join(s.tags)]).lower()
        if q and q not in haystack:
            continue
        click.echo(f"{s.id:<28} [{s.category:<8}] {s.description[:90]}")
        shown += 1
    click.echo(f"\n{shown} skill(s). Use --read <id> to print one.")


def _render_eval_result(result: dict) -> None:
    """Render the honest paired-eval shape without inventing a lift number."""
    status = result.get("status")
    reasons = result.get("reasons") or []
    click.echo(f"=== Agent Foundry eval ({result.get('run_id')}) ===")
    click.echo(f"evidence: {status}")
    if reasons:
        click.echo("reasons: " + ", ".join(reasons))
    if status == "valid":
        click.echo(f"skill lift: {result.get('skill_lift')} (with minus without over paired tasks)")
    else:
        click.echo("skill lift: not reported - evidence is insufficient; no number is invented")
    counters = result.get("counters") or {}
    for arm in ("with_skill", "no_skill"):
        arm_counters = counters.get(arm) or {}
        total = sum(int(value or 0) for value in arm_counters.values())
        click.echo(
            f"{arm}: total={total} pass={arm_counters.get('pass', 0)} "
            f"fail={arm_counters.get('fail', 0)} "
            f"unscored={arm_counters.get('unscored', 0)} "
            f"provider_failure={arm_counters.get('provider_failure', 0)}"
        )
    pairs = result.get("pairs") or {}
    click.echo(
        f"paired tasks: {result.get('scored', 0)}  "
        f"both_pass={pairs.get('both_pass', 0)} "
        f"both_fail={pairs.get('both_fail', 0)} "
        f"with_only={pairs.get('with_only', 0)} "
        f"without_only={pairs.get('without_only', 0)}"
    )
    click.echo(
        f"rates: with={result.get('with_skill_pass_rate')} "
        f"without={result.get('no_skill_pass_rate')}"
    )
    cost = result.get("cost") or {}
    click.echo(
        "cost: $"
        + f"{result.get('total_cost_usd', 0.0):.6f}"
        + f" (provenance {cost.get('cost_status', 'unknown')})"
    )
    click.echo("")
    click.echo(f"{'Task':<30} {'with':<10} {'without':<10} order")
    for task in result.get("tasks") or []:
        with_state = (task.get("with_skill") or {}).get("state")
        without_state = (task.get("no_skill") or {}).get("state")
        if with_state is None:
            with_state = "scored" if task.get("with_skill_pass") is not None else "unscored"
        if without_state is None:
            without_state = "scored" if task.get("no_skill_pass") is not None else "unscored"
        click.echo(
            f"{task.get('id', ''):<30} {with_state!s:<10} "
            f"{without_state!s:<10} {','.join(task.get('order') or [])}"
        )
    artifact = result.get("artifact_path")
    click.echo("")
    if artifact:
        click.echo(f"artifact: {artifact}")
        click.echo(
            "  (generated evidence; data/evals is gitignored — force-add only for "
            "a deliberate study run)"
        )
    else:
        click.echo("artifact: not written (--no-artifact)")


@cli.command("eval")
@click.option(
    "--tasks",
    "tasks_path",
    required=True,
    type=click.Path(exists=True),
    help="JSON task file: [{id,prompt,skill,expect}]",
)
@click.option("--model", default=None)
@click.option("--json", "as_json", is_flag=True, help="Print raw JSON result")
@click.option(
    "--allow-shell",
    is_flag=True,
    help="Run verifier commands with shell syntax; only for trusted task files",
)
@click.option(
    "--min-paired-sample",
    type=click.IntRange(1, 100000),
    default=None,
    help="Minimum paired tasks before a lift is reported (default 8)",
)
@click.option(
    "--artifact-dir",
    type=click.Path(),
    default=None,
    help="Directory for the generated evidence artifact (default data/evals)",
)
@click.option("--seed", type=int, default=None, help="Sampling seed for both arms")
@click.option("--temperature", type=float, default=None)
@click.option(
    "--policy-mode",
    type=click.Choice(["off", "warn", "enforce"]),
    default=None,
    help="Override core.policy_mode for both arms",
)
@click.option("--no-artifact", is_flag=True, help="Do not write the generated evidence artifact")
@click.option(
    "--require-valid",
    is_flag=True,
    help="Exit nonzero when the evidence is insufficient",
)
@click.pass_context
def cmd_eval(
    ctx,
    tasks_path,
    model,
    as_json,
    allow_shell,
    min_paired_sample,
    artifact_dir,
    seed,
    temperature,
    policy_mode,
    no_artifact,
    require_valid,
):
    """Run a paired skill eval (with vs without skill) and report honest evidence."""
    from .config import LOG_DB_PATH
    from .eval import DEFAULT_MIN_PAIRED_SAMPLE, run_eval

    cfg = ctx.obj["cfg"]
    if policy_mode:
        cfg = dataclasses.replace(cfg, core=dataclasses.replace(cfg.core, policy_mode=policy_mode))
    result = run_eval(
        Path(tasks_path),
        cfg=cfg,
        model=model,
        db_path=LOG_DB_PATH,
        allow_shell=allow_shell,
        min_paired_sample=(
            min_paired_sample if min_paired_sample is not None else DEFAULT_MIN_PAIRED_SAMPLE
        ),
        seed=seed,
        temperature=temperature,
        artifact_dir=Path(artifact_dir) if artifact_dir else None,
        write_artifact=not no_artifact,
    )
    if as_json:
        click.echo(json.dumps(result, indent=2, sort_keys=True))
    else:
        _render_eval_result(result)
    if require_valid and result.get("status") != "valid":
        ctx.exit(1)


def main():
    cli(obj={})


if __name__ == "__main__":
    main()
