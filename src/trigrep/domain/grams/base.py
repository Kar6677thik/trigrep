"""The gram-scheme protocol shared by every backend."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Protocol

BackendParams = Mapping[str, str | int]


class GramScheme(Protocol):
    """How a backend turns text into index keys and literals into query keys.

    Soundness rule S2: for every literal ``t`` and every line ``d`` containing it,
    ``query_grams(t)`` is a subset of ``index_grams(d)``.
    """

    @property
    def name(self) -> str:
        """Backend name as stored in ``meta.json``."""
        ...

    @property
    def params(self) -> BackendParams:
        """The parameters stored in ``meta.json`` and in the seal record."""
        ...

    @property
    def overlap(self) -> int:
        """Bytes of a line carried across a chunk boundary (``max_len - 1``)."""
        ...

    def index_grams(self, line: bytes) -> Iterable[bytes]:
        """Every gram the index stores for one line (no LF inside)."""
        ...

    def query_grams(self, literal: bytes) -> Sequence[bytes] | None:
        """Grams a line containing ``literal`` must have; ``None`` means no constraint."""
        ...

    def key(self, gram: bytes) -> int:
        """Unsigned 64-bit lookup key of a gram."""
        ...

    def text_keys(self, text: bytes) -> set[int]:
        """Keys of every gram of every line in ``text``.

        Equivalent to the union of ``key(g)`` over ``index_grams(line)`` for each
        LF-separated line, but computed in bulk because it is the build hot path.
        """
        ...
