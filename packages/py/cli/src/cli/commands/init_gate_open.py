"""Record that the init steps the app's pods read from are done (the init gate, `cli.init_gate`)."""

import asyncio

import typer

from cli.init_gate import open_gate

app = typer.Typer()


@app.command(name="init-gate-open", help=__doc__)
def main(
    revision: int = typer.Option(1, "--revision", min=1, help="The deploy this is for (the Helm release revision)."),
) -> None:
    asyncio.run(open_gate(revision))
