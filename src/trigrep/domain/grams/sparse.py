"""The sparse n-gram backend (SPEC 4.5, after Cursor's "Fast regex search").

Each adjacent byte pair gets a weight (CRC32 of the two bytes). A substring of
length ``MIN_LEN`` to ``max_len`` is *eligible* if the weights of its first and
last pairs are both strictly greater than every pair weight inside it. A 3-byte
substring has no interior, so every trigram is eligible. Eligibility depends
only on the substring's own bytes and length, which is what makes the scheme
sound: an eligible substring of a literal is an eligible substring of any line
containing that literal.

- ``index_grams`` = ``build_all``: every eligible substring of the line.
- ``query_grams`` = ``build_covering``: the eligible substrings of the literal
  that are maximal (not contained in another eligible substring of it).

Keys are BLAKE2b with an 8-byte digest, read little-endian. A collision merges
two posting lists, which widens a candidate set and cannot drop a file.
"""

from __future__ import annotations

import hashlib
import zlib
from collections.abc import Callable, Iterator, Sequence
from functools import cache

from trigrep.domain.grams.base import BackendParams

MIN_LEN = 3
SUPPORTED_MAX_LEN = (16, 8)
DEFAULT_MAX_LEN = 16
WEIGHT_ID = "crc32-bigram"
KEY_ID = "blake2b8-le"
KEY_CACHE_MAX = 1 << 21
_NEWLINE = 0x0A

Weight = Callable[[bytes], int]


def crc32_weight(pair: bytes) -> int:
    """The pair weight: CRC32 of the two bytes."""
    return zlib.crc32(pair)


@cache
def _pair_table() -> tuple[int, ...]:
    """CRC32 of every byte pair, indexed by ``b0 << 8 | b1``. Index workers only."""
    return tuple(zlib.crc32(bytes((i >> 8, i & 0xFF))) for i in range(1 << 16))


def blake2b8(gram: bytes) -> int:
    """The sparse key: BLAKE2b with an 8-byte output, little-endian."""
    return int.from_bytes(hashlib.blake2b(gram, digest_size=8).digest(), "little")


def eligible_intervals(weights: Sequence[int], n: int, max_len: int) -> Iterator[tuple[int, int]]:
    """Every eligible ``(start, end)`` of a string of ``n`` bytes with these pair weights.

    ``weights[i]`` is the weight of the pair starting at byte ``i``; weights are
    non-negative. Extending a substring only adds interior pairs, so once the
    first pair is no longer above the interior maximum no longer end can work.
    """
    for a in range(n - MIN_LEN + 1):
        first = weights[a]
        interior = -1
        for b in range(a + MIN_LEN, min(a + max_len, n) + 1):
            if b - MIN_LEN > a:
                w = weights[b - MIN_LEN]
                interior = max(interior, w)
                if first <= interior:
                    break
            if weights[b - 2] > interior:
                yield a, b


class SparseScheme:
    """Sparse n-grams with ``build_all`` at index time and a covering query."""

    def __init__(self, max_len: int = DEFAULT_MAX_LEN, weight: Weight | None = None) -> None:
        if max_len not in SUPPORTED_MAX_LEN:
            msg = f"max_len must be one of {SUPPORTED_MAX_LEN}"
            raise ValueError(msg)
        self._max_len = max_len
        self._weight = weight
        self._keys: dict[bytes, int] = {}

    @property
    def name(self) -> str:
        """Backend name."""
        return "sparse"

    @property
    def max_len(self) -> int:
        """Longest gram."""
        return self._max_len

    @property
    def params(self) -> BackendParams:
        """Stored parameters; a test-only weight is reported as such."""
        return {
            "min_len": MIN_LEN,
            "max_len": self._max_len,
            "weight": WEIGHT_ID if self._weight is None else "test-only",
            "key": KEY_ID,
        }

    @property
    def overlap(self) -> int:
        """Carry ``max_len - 1`` bytes across chunk boundaries."""
        return self._max_len - 1

    def _weights(self, s: bytes) -> list[int]:
        weight = self._weight or crc32_weight
        return [weight(s[i : i + 2]) for i in range(len(s) - 1)]

    def index_grams(self, line: bytes) -> list[bytes]:
        """``build_all``: every eligible substring of the line."""
        return [
            line[a:b] for a, b in eligible_intervals(self._weights(line), len(line), self._max_len)
        ]

    def query_grams(self, literal: bytes) -> Sequence[bytes] | None:
        """``build_covering``: the maximal eligible substrings of the literal."""
        if len(literal) < MIN_LEN:
            return None
        # ends are increasing for a fixed start, so the last one per start wins
        longest = dict(eligible_intervals(self._weights(literal), len(literal), self._max_len))
        out: list[bytes] = []
        reach = 0
        for a in sorted(longest):
            b = longest[a]
            if b > reach:
                out.append(literal[a:b])
                reach = b
        return out

    def key(self, gram: bytes) -> int:
        """Unsigned 64-bit key of a gram."""
        return blake2b8(gram)

    def text_keys(self, text: bytes) -> set[int]:
        """Keys of every eligible substring of every line of ``text`` (build hot path)."""
        keys: set[int] = set()
        cache_ = self._keys
        max_len = self._max_len
        table = _pair_table() if self._weight is None else None
        for line in text.split(b"\n"):
            n = len(line)
            if n < MIN_LEN:
                continue
            if table is not None:
                weights = [table[(line[i] << 8) | line[i + 1]] for i in range(n - 1)]
            else:
                weights = self._weights(line)
            for a, b in eligible_intervals(weights, n, max_len):
                gram = line[a:b]
                k = cache_.get(gram)
                if k is None:
                    if len(cache_) >= KEY_CACHE_MAX:
                        cache_.clear()
                    k = blake2b8(gram)
                    cache_[gram] = k
                keys.add(k)
        return keys
