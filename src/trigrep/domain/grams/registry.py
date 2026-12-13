"""Build a gram scheme from stored parameters, and only from them.

The query side must use exactly the parameters the builder used (SPEC 4.5), so
there is no other way to construct a scheme for a search.
"""

from __future__ import annotations

from collections.abc import Mapping

from trigrep.domain.errors import IncompatibleIndexError
from trigrep.domain.grams.base import GramScheme
from trigrep.domain.grams.sparse import SUPPORTED_MAX_LEN, SparseScheme
from trigrep.domain.grams.trigram import TrigramScheme


def scheme_from_params(backend: str, params: Mapping[str, object]) -> GramScheme:
    """Return the scheme for ``backend`` if ``params`` are in the supported set.

    Raises:
        IncompatibleIndexError: unknown backend, or parameters outside the set.
    """
    if backend == "trigram":
        scheme = TrigramScheme()
        if dict(params) != dict(scheme.params):
            raise IncompatibleIndexError(
                f"index parameters {dict(params)!r} are not supported for trigram; rebuild"
            )
        return scheme
    if backend == "sparse":
        max_len = params.get("max_len")
        if max_len not in SUPPORTED_MAX_LEN:
            raise IncompatibleIndexError(
                f"sparse max_len {max_len!r} is not one of {SUPPORTED_MAX_LEN}; rebuild"
            )
        assert isinstance(max_len, int)  # noqa: S101 - checked above
        sparse = SparseScheme(max_len)
        if dict(params) != dict(sparse.params):
            raise IncompatibleIndexError(
                f"index parameters {dict(params)!r} are not supported for sparse; rebuild"
            )
        return sparse
    raise IncompatibleIndexError(f"unknown backend {backend!r}; rebuild")


def build_scheme(backend: str, *, sparse_max_len: int = 16) -> GramScheme:
    """The scheme ``trigrep index`` builds with (the index side only)."""
    if backend == "trigram":
        return TrigramScheme()
    if backend == "sparse":
        return SparseScheme(sparse_max_len)
    raise IncompatibleIndexError(f"unknown backend {backend!r}")


SUPPORTED_BACKENDS = ("trigram", "sparse")
