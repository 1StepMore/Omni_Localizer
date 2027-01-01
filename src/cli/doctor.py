"""ol doctor — Validate the OL configuration (5-check checklist).

Companion to `ol init`: after bootstrapping config/local.yaml, run
`ol doctor` to verify the file exists, parses, loads through the
schema, has >=2 models per role, and every configured role has at
least one model whose ${ENV_VAR} refs all resolve. A FAIL of the config
checks (exists / parses / loads) prints a hint to run `ol init`; an
env-only FAIL names the variables to export instead. Any FAIL exits 1.
"""
from __future__ import annotations

import json
import os
import re
from typing import Optional

import typer

from cli._shared import ExitCode, hint_init_suggestion
from ol_config.resolver import resolve_config_path
from ol_logging.core import get_logger

logger = get_logger("cli")

# Human-readable checklist names (display order).
_CHECK_NAMES: tuple[str, ...] = (
    "config file exists",
    "yaml parses",
    "load_config succeeds",
    "min models per role",
    "env vars resolve",
)

# Machine-readable JSON keys (same order as _CHECK_NAMES).
_JSON_KEYS: tuple[str, ...] = (
    "config_file_exists",
    "yaml_parses",
    "load_config_succeeds",
    "min_models_per_role",
    "env_vars_resolve",
)

_ENV_VAR_RE = re.compile(r"\$\{([^}]+)\}")

# Roles whose entries can starve a role, and the fields that may carry ${VAR}.
_POOL_ROLES: tuple[str, ...] = ("translation", "judging", "restoration", "profiling")
_ENV_FIELDS: tuple[str, ...] = ("model", "api_key", "base_url")


def _raw_pool(raw_config) -> dict:
    """The raw YAML ``llm_pool`` mapping, or {} for any malformed shape."""
    if not isinstance(raw_config, dict):
        return {}
    pool = raw_config.get("llm_pool")
    return pool if isinstance(pool, dict) else {}


def _unresolved_refs(entry) -> list[str]:
    """Names of ${VAR} refs in one pool entry that os.environ cannot resolve.

    Accepts a raw YAML mapping (the authoritative source, OL#243) or a
    loaded model object (kept for callers/tests that pass one).
    """
    missing: list[str] = []
    for field in _ENV_FIELDS:
        value = entry.get(field) if isinstance(entry, dict) else getattr(entry, field, None)
        if not isinstance(value, str):
            continue
        for var in _ENV_VAR_RE.findall(value):
            if not os.environ.get(var) and var not in missing:
                missing.append(var)
    return missing


def _all_unresolved_refs(raw_config) -> list[str]:
    """Every unset ``${VAR}`` reference across all configured models, in order.

    Used by the doctor's failure output so the reader gets variable *names*
    (never values) plus one copy-pasteable ``export`` line.
    """
    missing: list[str] = []
    pool = _raw_pool(raw_config)
    for role in _POOL_ROLES:
        for entry in pool.get(role) or []:
            if not isinstance(entry, dict):
                continue
            for var in _unresolved_refs(entry):
                if var not in missing:
                    missing.append(var)
    return missing


def _missing_env_refs(raw_config) -> list[str]:
    """Return the decorated refs of models that starve a role.

    Mirrors ``router.partition_usable_models`` + the ``ModelPool``
    fail-closed rule (router.py:320-347 / 418-443): a model is unusable
    when any of its ``${VAR}`` refs is unset, and a role is starved only
    when it is configured with >=1 model but every one of them is
    unusable. A role that still has a usable fallback is fine (BYOK —
    one provider key is enough), and a role with no configured models
    cannot starve. Starved roles alone are reported; unset fallbacks in
    otherwise-usable roles are not.

    Judged on the RAW YAML entries (OL#243): ``load_config`` may already
    have expanded or stripped ``${VAR}``, so a loaded model object can no
    longer tell an unset variable from a literal value.
    """
    starved: set[str] = set()
    pool = _raw_pool(raw_config)
    for role in _POOL_ROLES:
        entries = [e for e in (pool.get(role) or []) if isinstance(e, dict)]
        if not entries:
            continue
        if any(not _unresolved_refs(entry) for entry in entries):
            continue
        for entry in entries:
            model_name = entry.get("model", "?")
            for field in _ENV_FIELDS:
                value = entry.get(field)
                if not isinstance(value, str):
                    continue
                for var in _ENV_VAR_RE.findall(value):
                    if not os.environ.get(var):
                        starved.add(f"{role}/{model_name}/{field}:${{{var}}}")
    return sorted(starved)


def doctor(
    config_path: Optional[str] = typer.Option(
        None, "--config", "-c",
        help="Config to validate (default: config/local.yaml → OL_CONFIG_PATH → config/default.yaml)",
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Machine-readable JSON output"
    ),
) -> None:
    """Validate the OL config with a 5-check checklist."""
    import yaml
    from ol_config.loader import SecurityError, load_config

    target = resolve_config_path(config_path)

    results: dict[str, bool] = {key: False for key in _JSON_KEYS}

    # 1. config file exists
    results["config_file_exists"] = target.is_file()

    # 2. YAML parses (keep the raw mapping: check 5 must judge the ${VAR}
    #    refs as written, not what load_config made of them)
    raw_config = None
    if results["config_file_exists"]:
        try:
            with open(target, encoding="utf-8") as f:
                raw_config = yaml.safe_load(f)
            results["yaml_parses"] = True
        except Exception as exc:
            # Deliberate swallow: reported via results["yaml_parses"]; logged for auditability.
            logger.debug("doctor: YAML parse failed: %s", exc)
            results["yaml_parses"] = False

    # 3. load_config succeeds (schema validation incl. min-models-per-role)
    config = None
    if results["yaml_parses"]:
        try:
            config, _ = load_config(str(target))
            results["load_config_succeeds"] = True
        except (FileNotFoundError, ValueError, SecurityError) as exc:
            # Deliberate swallow: reported via results["load_config_succeeds"]; logged for auditability.
            logger.debug("doctor: load_config failed: %s", exc)
            results["load_config_succeeds"] = False

    # 4. per-role model count >= 2 (translation/judging/restoration)
    if results["load_config_succeeds"]:
        pool = config.llm_pool
        counts = {
            "translation": len(pool.translation),
            "judging": len(pool.judging),
            "restoration": len(pool.restoration),
        }
        results["min_models_per_role"] = all(c >= 2 for c in counts.values())

    # 5. every configured role has >=1 usable model (all its ${VAR} refs
    # resolve) — the router's real fail-closed rule, not "every var set".
    # Under engine=agent (BYOM, the default) the harness writes the answers
    # and no product key is needed (OL#341), so this check is n/a.
    starved_refs: list[str] = []
    agent_engine = False
    if results["load_config_succeeds"]:
        from ol_pool.byom import is_agent_engine

        agent_engine = is_agent_engine()
        if agent_engine:
            results["env_vars_resolve"] = True
        else:
            starved_refs = _missing_env_refs(raw_config)
            results["env_vars_resolve"] = not starved_refs

    ok = all(results.values())

    unresolved: list[str] = []
    if results["load_config_succeeds"] and not results["env_vars_resolve"]:
        unresolved = _all_unresolved_refs(raw_config)

    if json_output:
        typer.echo(json.dumps(
            {"ok": ok, "checks": results, "unresolved_env": unresolved},
            ensure_ascii=False,
        ))
    else:
        for name, key in zip(_CHECK_NAMES, _JSON_KEYS):
            suffix = ""
            if key == "env_vars_resolve" and agent_engine:
                suffix = " — n/a (agent engine — no key needed)"
            typer.echo(f"[{'PASS' if results[key] else 'FAIL'}] {name}{suffix}")
        if unresolved:
            # The FAIL line alone says "something did not resolve" and leaves
            # the reader to dig the names out of the warning stream.  Say what
            # to set, and how to regenerate a config that fits this machine.
            typer.echo(
                "  fix: export " + " ".join(f"{var}=<value>" for var in unresolved),
                err=True,
            )
            typer.echo(
                "  hint: or run `ol init --non-interactive true --force` to write a "
                "config whose keys match this machine",
                err=True,
            )

    if not ok:
        if results["load_config_succeeds"]:
            for detail in starved_refs:
                typer.echo(f"  env: {detail}", err=True)
        # Only a broken config warrants "run ol init".  An env-only FAIL has
        # already printed `fix: export …`, and the init hint next to it reads
        # as "config/local.yaml is missing" (OL#293).
        config_broken = not (
            results["config_file_exists"]
            and results["yaml_parses"]
            and results["load_config_succeeds"]
        )
        if config_broken:
            hint_init_suggestion()
        raise typer.Exit(code=ExitCode.PIPELINE_ERROR)

    raise typer.Exit(code=ExitCode.SUCCESS)
