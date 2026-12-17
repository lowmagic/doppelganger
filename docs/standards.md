# Standards

This personal repository follows the lowmagic [base](https://github.com/lowmagic/.github/blob/main/code-standards/README.md),
[Python](https://github.com/lowmagic/.github/blob/main/code-standards/python.md), and
[container](https://github.com/lowmagic/.github/blob/main/code-standards/containers.md) standards by reference.
The project owns application code, tests, CI, and portable packaging. The infra repository owns deployment values,
placement, image pins, and encrypted secrets.

## Overrides

- The CLI uses Typer in place of argparse. Command functions delegate planning and API orchestration.
- HTTP boundary tests use respx with real httpx clients. Reconciliation tests use Protocol fakes.
  Tests follow the upstream ban on unittest.mock and unittest.TestCase.

Models and URL functions are independent of transport and presentation. Config parses TOML and credentials.
Clients translate provider responses into domain records. Reconciliation uses Protocols and owns convergence
policy. The CLI handles presentation and process lifecycle.
