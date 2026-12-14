"""Bound CPU model concurrency and keep reranking off the embedding lane."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from typing import ParamSpec, TypeVar

_P = ParamSpec("_P")
_T = TypeVar("_T")
_embedding = ThreadPoolExecutor(max_workers=1, thread_name_prefix="regdelta-embedding")
_reranking = ThreadPoolExecutor(max_workers=1, thread_name_prefix="regdelta-reranking")


async def run_embedding(operation: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
    work = partial(operation, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(_embedding, copy_context().run, work)


async def run_reranker(operation: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
    work = partial(operation, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(_reranking, copy_context().run, work)
