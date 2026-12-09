"""Vitr: model-driven architecture review against each project's own knowledge."""

__version__ = "0.0.1.dev0"


def main() -> None:
    from .cli import main as cli_main

    raise SystemExit(cli_main())
