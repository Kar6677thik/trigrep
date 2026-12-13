"""The digest chain and the seal record (SPEC sections 4.2 and 4.7).

``snapshot.json`` holds the digests of ``files.bin`` and ``paths.bin``; a backend's
``meta.json`` holds the digest of ``snapshot.json`` and of its own two ``.bin``
files. The SHA-256 of ``meta.json`` is the seal. The chain proves consistency;
only a seal record kept outside the directory proves provenance.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from trigrep.domain.errors import TrustError

JsonObject = dict[str, Any]


def canonical_json(obj: Mapping[str, Any]) -> bytes:
    """Deterministic JSON bytes, so equal content always has an equal digest."""
    return (
        json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"
    ).encode("ascii")


def sha256_hex(data: bytes) -> str:
    """Hex SHA-256 of a byte string."""
    return hashlib.sha256(data).hexdigest()


def file_digest(data: bytes) -> JsonObject:
    """Digest entry stored for one index file."""
    return {"sha256": sha256_hex(data), "len": len(data)}


SEAL_BINDING_FIELDS = ("commit", "manifest_digest", "format_version", "backend", "backend_params")


def seal_record(
    *,
    seal: str,
    snapshot: Mapping[str, Any],
    meta: Mapping[str, Any],
    trigrep_version: str,
    built_utc: str,
) -> JsonObject:
    """The record written outside the index directory at build time."""
    return {
        "seal": seal,
        "commit": snapshot["commit"],
        "manifest_digest": snapshot["manifest_digest"],
        "format_version": meta["format_version"],
        "backend": meta["backend"],
        "backend_params": dict(meta["backend_params"]),
        "trigrep_version": trigrep_version,
        "built_utc": built_utc,
    }


def check_seal_binding(
    record: Mapping[str, Any],
    *,
    meta_bytes: bytes,
    snapshot: Mapping[str, Any],
    meta: Mapping[str, Any],
) -> None:
    """Check a seal record against the directory's ``meta.json`` and ``snapshot.json``.

    Raises:
        TrustError: the seal or any bound field differs.
    """
    if record.get("seal") != sha256_hex(meta_bytes):
        raise TrustError("trusted verification failed: meta.json does not match the seal record")
    expected = {
        "commit": snapshot.get("commit"),
        "manifest_digest": snapshot.get("manifest_digest"),
        "format_version": meta.get("format_version"),
        "backend": meta.get("backend"),
        "backend_params": meta.get("backend_params"),
    }
    for field in SEAL_BINDING_FIELDS:
        if record.get(field) != expected[field]:
            raise TrustError(
                f"trusted verification failed: seal record field {field!r} does not match the index"
            )
