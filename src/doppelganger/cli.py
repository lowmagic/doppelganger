import os
import signal
from contextlib import ExitStack
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import Event
from types import FrameType
from typing import Annotated

import typer

from doppelganger import output
from doppelganger.config import (
    AppConfig,
    Credentials,
    duration,
    eligible,
    load_config,
    load_credentials,
    repo_filter,
)
from doppelganger.forgejo import ForgejoClient
from doppelganger.github import GitHubClient
from doppelganger.lock import run_lock
from doppelganger.models import (
    ApiError,
    AuthError,
    ConfigError,
    FindingKind,
    InventoryIncompleteError,
    LockError,
)
from doppelganger.reconcile import apply_plan, inspect, sync_mirrors, validate_setup

app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_enable=False)
ConfigPath = Annotated[
    Path, typer.Option("--config", envvar="MIRRORCTL_CONFIG", help="TOML configuration path.")
]
Repo = Annotated[str | None, typer.Option("--repo", help="Limit reconciliation to a GitHub OWNER/NAME.")]
Json = Annotated[bool, typer.Option("--json", help="Emit JSON on stdout.")]
Verbose = Annotated[bool, typer.Option("--verbose", help="Show progress on stderr.")]


class Command(StrEnum):
    DISCOVER = "discover"
    PLAN = "plan"
    APPLY = "apply"
    STATUS = "status"
    SYNC = "sync"
    VALIDATE = "validate"


@dataclass(frozen=True)
class Run:
    config: AppConfig
    credentials: Credentials
    only: str | None
    json_output: bool
    verbose: bool

    def log(self, message: str) -> None:
        if self.verbose:
            output.diagnostic(message, self.credentials.secrets)


def _once(command: Command, run: Run) -> int:
    config, credentials = run.config, run.credentials
    secrets = credentials.secrets
    with run_lock(config.reconcile.lock_path), ExitStack() as clients:
        run.log(f"{command}: reading repository inventories")
        github = GitHubClient(config, credentials, run.log)
        clients.callback(github.close)
        if command == Command.DISCOVER:
            repos = tuple(repo for repo in github.inventory() if eligible(config.github, repo, only=run.only))
            output.discovery(repos, secrets, json_output=run.json_output)
            return 0
        forgejo = ForgejoClient(config, credentials, run.log)
        clients.callback(forgejo.close)
        if command == Command.VALIDATE:
            output.validation(validate_setup(github, forgejo), secrets, json_output=run.json_output)
            return 0
        plan, upstreams = inspect(config, github, forgejo, only=run.only)
        if command == Command.APPLY:
            results = apply_plan(config, forgejo, plan)
        elif command == Command.SYNC:
            results = sync_mirrors(config, forgejo, plan, upstreams, only=run.only)
        else:
            results = ()
        output.reconciliation(plan, results, secrets, json_output=run.json_output)
        if any(result.fatal for result in results):
            return 2
        if any(result.error and not result.collision for result in results):
            return 1
        if any(result.collision for result in results) or any(
            finding.kind != FindingKind.CONFIG_DRIFT or finding.expected_target is not None
            for finding in plan.findings
        ):
            return 4
        return 0


def _guarded(command: Command, run: Run) -> int:
    try:
        return _once(command, run)
    except LockError as error:
        output.diagnostic(str(error), run.credentials.secrets)
        return 3
    except (ConfigError, ApiError, AuthError, InventoryIncompleteError, ValueError) as error:
        output.diagnostic(str(error), run.credentials.secrets)
        return 2


def _setup(
    config: Path, repo: str | None, *, json_output: bool, verbose: bool, require_forgejo: bool = True
) -> Run:
    try:
        return Run(
            load_config(config),
            load_credentials(require_forgejo=require_forgejo),
            repo_filter(repo),
            json_output,
            verbose,
        )
    except (ConfigError, ValueError) as error:
        output.diagnostic(str(error), (os.getenv("GITHUB_TOKEN", ""), os.getenv("FORGEJO_TOKEN", "")))
        raise typer.Exit(2) from None


def _command(command: Command, config: Path, repo: str | None, *, json_output: bool, verbose: bool) -> None:
    run = _setup(
        config, repo, json_output=json_output, verbose=verbose, require_forgejo=command != Command.DISCOVER
    )
    raise typer.Exit(_guarded(command, run))


@app.command()
def discover(
    config: ConfigPath = Path("config.toml"),
    repo: Repo = None,
    json_output: Json = False,
    verbose: Verbose = False,
) -> None:
    """List eligible GitHub repositories."""
    _command(Command.DISCOVER, config, repo, json_output=json_output, verbose=verbose)


@app.command()
def plan(
    config: ConfigPath = Path("config.toml"),
    repo: Repo = None,
    json_output: Json = False,
    verbose: Verbose = False,
) -> None:
    """Show proposed mirror changes and findings."""
    _command(Command.PLAN, config, repo, json_output=json_output, verbose=verbose)


@app.command()
def apply(
    config: ConfigPath = Path("config.toml"),
    repo: Repo = None,
    json_output: Json = False,
    verbose: Verbose = False,
) -> None:
    """Create mirrors and reconcile their settings."""
    _command(Command.APPLY, config, repo, json_output=json_output, verbose=verbose)


@app.command()
def status(
    config: ConfigPath = Path("config.toml"),
    repo: Repo = None,
    json_output: Json = False,
    verbose: Verbose = False,
) -> None:
    """Report mirror health and drift."""
    _command(Command.STATUS, config, repo, json_output=json_output, verbose=verbose)


@app.command()
def sync(
    config: ConfigPath = Path("config.toml"),
    repo: Repo = None,
    json_output: Json = False,
    verbose: Verbose = False,
) -> None:
    """Queue a sync for eligible existing mirrors."""
    _command(Command.SYNC, config, repo, json_output=json_output, verbose=verbose)


@app.command()
def validate(
    config: ConfigPath = Path("config.toml"), json_output: Json = False, verbose: Verbose = False
) -> None:
    """Check API compatibility, credentials, and inventory access."""
    _command(Command.VALIDATE, config, None, json_output=json_output, verbose=verbose)


@app.command()
def daemon(
    config: ConfigPath = Path("config.toml"),
    interval: Annotated[str | None, typer.Option("--interval", help="Time between runs, e.g. 24h.")] = None,
    json_output: Json = False,
    verbose: Verbose = False,
) -> None:
    """Apply immediately, then repeat until stopped."""
    run = _setup(config, None, json_output=json_output, verbose=verbose)
    try:
        seconds = duration(run.config.reconcile.daemon_interval if interval is None else interval)
    except ValueError as error:
        output.diagnostic(str(error), run.credentials.secrets)
        raise typer.Exit(2) from None
    stop = Event()

    def request_stop(_signum: int, _frame: FrameType | None) -> None:
        stop.set()

    previous = {kind: signal.signal(kind, request_stop) for kind in (signal.SIGINT, signal.SIGTERM)}
    try:
        while not stop.is_set():
            code = _guarded(Command.APPLY, run)
            if code:
                output.diagnostic(f"apply finished with exit code {code}", run.credentials.secrets)
            stop.wait(seconds)
    finally:
        for kind, handler in previous.items():
            signal.signal(kind, handler)
