# ADR-0002: Search a verified read-only export, trusted through an external seal

Status: accepted, M1 (13 December 2026). Implements departure D7 of
`docs/SPEC.md` §3.5, approved by the owner.

## Context

Exactness means "same output as ripgrep on the same files". That needs one
frozen file set seen identically by the index and by the reference command.
A working tree is a poor candidate: line-ending conversion, smudge filters,
ignore rules and untracked files all change what ripgrep sees, and an edit
after the build makes the index silently stale.

A digest chain inside the index directory shows that its files agree with
each other. It does not show where they came from: whoever can change a
posting list can recompute every digest beside it.

## Decision

- **Export.** Blobs are read with `git ls-tree -r -z` and
  `git cat-file --batch`, streamed in 1 MiB pieces, and written read-only
  under `<dir>/tree/`. The path domain (`domain/manifest.py`) is computed from
  the listing alone and is identical on Windows and Linux. Excluded files
  (non-regular modes, non-portable or colliding paths, NUL bytes, invalid
  UTF-8) are counted per reason in `snapshot.json` and are absent from both
  sides of every comparison. Both sides run with `--no-ignore --hidden`.
- **Digest chain.** `snapshot.json` holds the digests of `files.bin` and
  `paths.bin` and the manifest digest. Each `<backend>/meta.json` holds the
  digest of `snapshot.json` and of its own `lookup.bin` and `postings.bin`.
  The seal is the SHA-256 of `meta.json`.
- **External anchor.** `trigrep index --seal-out FILE` writes a seal record
  (seal, commit, manifest digest, format version, backend and parameters)
  outside the directory. `trigrep verify --expect FILE` is the trusted check:
  the binding to the record, the whole digest chain, no link or reparse point
  anywhere on the path, the exact set of files and directories under
  `tree/`, every blob's hash, size and `mtime_ns`, and every lookup entry and
  posting list decoded. Bare `verify` uses the local `SEAL` and prints
  `DIAGNOSTIC ONLY: internal consistency, not provenance`.
- **Reuse.** A second backend reuses an existing export only after it has
  been re-verified against `snapshot.json`.

## Alternatives

- Search the working copy and refuse a dirty tree. Rejected: ignore rules and
  line endings still differ by platform, and the check races with edits.
- Sign the seal. Nothing here has a key-management story; a record the owner
  keeps in a trusted place (committed under `results/seals/` for the two
  benchmark corpora) gives the same guarantee for this use.

## Consequences

- The export is a second copy of the corpus on disk; its size is reported
  separately.
- `files.bin` stores each exported file's `mtime_ns`, which depends on when
  the export ran. Two exports of the same commit therefore have different
  seals. A CI job that rebuilds an index verifies against the record it has
  just written, not against the committed one; only a directory restored from
  a trusted copy can be checked against a committed record.
- Exactness is claimed for a trusted session only. A single search does best
  effort (stored parameters, structural checks on what it reads, size and
  `mtime_ns` of each candidate) and documents what it cannot detect.
- Tests cover each tamper case against trusted verify, bare verify and search
  separately, including a resealed wrong posting list that bare verify accepts
  and trusted verify rejects (`tests/integration/test_trust.py`).
