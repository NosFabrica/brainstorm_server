"""Tells this process's Scheduler that a run succeeded, so it can admit the next one
now rather than at its next minute."""

import asyncio

run_ended = asyncio.Event()


def wake_scheduler() -> None:
    run_ended.set()
