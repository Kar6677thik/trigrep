"""Build a gram scheme from stored parameters, and only from them.

The query side must use exactly the parameters the builder used (SPEC 4.5), so
there is no other way to construct a scheme for a search.
"""

from __future__ import annotations

from collections.abc import Mapping

from trigrep.domain.errors import IncompatibleIndexError
from trigrep.domain.grams.base import GramScheme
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
    raise IncompatibleIndexError(f"unknown backend {backend!r}; rebuild")


SUPPORTED_BACKENDS = ("trigram",)
