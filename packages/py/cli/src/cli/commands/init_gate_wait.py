"""Block until init-gate-open has run for this revision or a later one (the init gate, `cli.init_gate`)."""

import asyncio

import typer

from cli.init_gate import wait_for_gate

app = typer.Typer()


@app.command(name="init-gate-wait", help=__doc__)
def main(
    revision: int = typer.Option(1, "--revision", min=1, help="The deploy this is for (the Helm release revision)."),
) -> None:
    asyncio.run(wait_for_gate(revision))
