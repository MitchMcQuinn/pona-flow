"""Dedicated worker pool for blocking sequence and console/MCP execution.

Keeping sequence work out of asyncio's default executor ensures a burst of long runs
cannot queue health, in-flight, or Stop work behind those runs.
"""

from __future__ import annotations

import asyncio
import functools
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, TypeVar

from . import config

T = TypeVar("T")

_POOL = ThreadPoolExecutor(
    max_workers=config.sequence_worker_count(),
    thread_name_prefix="pona-sequence",
)


async def run(func: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Run one blocking sequence operation outside the ASGI/default worker pools."""
    call = functools.partial(func, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(_POOL, call)
