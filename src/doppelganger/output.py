import json
import sys
from dataclasses import asdict

from doppelganger.models import MutationResult, Plan, Upstream
from doppelganger.urls import redact


def diagnostic(message: str, secrets: tuple[str, ...]) -> None:
    print(" ".join(redact(message, secrets).splitlines()), file=sys.stderr)


def _clean(value: object, secrets: tuple[str, ...]) -> object:
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, dict):
        return {key: _clean(item, secrets) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_clean(item, secrets) for item in value]
    return value


def _emit(data: object, lines: list[str], secrets: tuple[str, ...], *, json_output: bool) -> None:
    if json_output:
        print(json.dumps(_clean(data, secrets), sort_keys=True, ensure_ascii=True))
    else:
        for line in lines:
            print(" ".join(redact(line, secrets).splitlines()))


def discovery(repos: tuple[Upstream, ...], secrets: tuple[str, ...], *, json_output: bool) -> None:
    ordered = sorted(repos, key=lambda repo: repo.full_name.lower())
    _emit(
        {"repositories": [asdict(repo) for repo in ordered]},
        [f"{len(ordered)} repositories", *(repo.full_name for repo in ordered)],
        secrets,
        json_output=json_output,
    )


def validation(result: dict[str, str | int | bool], secrets: tuple[str, ...], *, json_output: bool) -> None:
    _emit(result, [f"{key}: {value}" for key, value in result.items()], secrets, json_output=json_output)


def reconciliation(
    plan: Plan,
    results: tuple[MutationResult, ...],
    secrets: tuple[str, ...],
    *,
    json_output: bool,
) -> None:
    data = asdict(plan)
    data["results"] = [asdict(result) for result in results]
    lines = [
        f"{len(plan.actions)} actions  {len(plan.findings)} findings  {len(plan.mirrors)} mirrors  {len(results)} results"
    ]
    lines.extend(
        f"{action.kind:22} {action.target.full_name} <- {action.upstream.full_name}"
        for action in plan.actions
    )
    for finding in plan.findings:
        detail = finding.detail or (f"moved to {finding.moved_to}" if finding.moved_to else "")
        lines.append(f"{finding.kind:22} {finding.target.full_name} <- {finding.upstream} {detail}".rstrip())
    lines.extend(f"{mirror.health:22} {mirror.target.full_name}" for mirror in plan.mirrors)
    lines.extend(f"{result.kind:22} {result.target.full_name}: {result.error or 'ok'}" for result in results)
    _emit(data, lines, secrets, json_output=json_output)
