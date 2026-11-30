from collections.abc import Callable
from typing import Any, TypedDict


class Graph(TypedDict):
    title: str
    data: list[tuple[float, float, float] | list[Any]]


type RequestId = int
type RequestRecord = tuple[bool, bool, int, int | None, int | None, RequestId]
type GraphHandler = Callable[..., Graph]
