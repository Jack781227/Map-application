"""The database shutdown hook runs after every other shutdown hook in the app (MW-304).

`lifespan/shutdown/database.py` disposes the engine, so every other shutdown hook, and the
background work it stops (admin-sync's outbox loop, the admin KPI loop), must finish with Postgres
first: disposed earlier, the engine opens a fresh pool that nothing closes. The order is read from
the app's own `FastAPIHooks.discover()`, the catalog `FastAPIHooks.shutdown` awaits in reverse, so
the check covers every shutdown hook the app's capabilities compose and the runtime's own `order`
rules.
"""

from mistralai_capabilities.fastapi.hooks import FastAPIHooks


def test_the_database_shutdown_hook_runs_after_every_other_shutdown_hook() -> None:
    shutdown_order = [name for name, _ in reversed(FastAPIHooks.discover().shutdown_hooks)]

    assert shutdown_order[-1] == "database", shutdown_order
