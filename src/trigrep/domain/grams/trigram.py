"""The trigram backend: every 3-byte window, keyed exactly (``be24``)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from trigrep.domain.grams.base import BackendParams

TRIGRAM_LEN = 3
_NEWLINE = 0x0A


class TrigramScheme:
    """Classic trigram index after Cox (2012)."""

    @property
    def name(self) -> str:
        """Backend name."""
        return "trigram"

    @property
    def params(self) -> BackendParams:
        """Stored parameters."""
        return {"len": TRIGRAM_LEN, "key": "be24"}

    @property
    def overlap(self) -> int:
        """Carry two bytes across chunk boundaries."""
        return TRIGRAM_LEN - 1

    def index_grams(self, line: bytes) -> Iterable[bytes]:
        """Every 3-byte window of the line."""
        return (line[i : i + TRIGRAM_LEN] for i in range(len(line) - TRIGRAM_LEN + 1))

    def query_grams(self, literal: bytes) -> Sequence[bytes] | None:
        """Every 3-byte window of the literal; no constraint if it is shorter."""
        if len(literal) < TRIGRAM_LEN:
            return None
        return [literal[i : i + TRIGRAM_LEN] for i in range(len(literal) - TRIGRAM_LEN + 1)]

    def key(self, gram: bytes) -> int:
        """``b0 << 16 | b1 << 8 | b2``: exact, no collisions."""
        if len(gram) != TRIGRAM_LEN:
            raise ValueError("a trigram key needs exactly 3 bytes")
        return (gram[0] << 16) | (gram[1] << 8) | gram[2]

    def text_keys(self, text: bytes) -> set[int]:
        """Keys of all windows of ``text`` that do not contain LF."""
        if len(text) < TRIGRAM_LEN:
            return set()
        # Distinct windows first: far fewer than positions, and slicing is C-speed.
        windows = {text[i : i + TRIGRAM_LEN] for i in range(len(text) - TRIGRAM_LEN + 1)}
        return {(w[0] << 16) | (w[1] << 8) | w[2] for w in windows if _NEWLINE not in w}
