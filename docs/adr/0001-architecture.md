# ADR-0001: Layered architecture with a single composition root

Status: accepted, M1 (13 December 2026)

## Context

Trigrep has two backends (trigram, then sparse n-grams) that must share
everything that is hard to get right: the path domain, the snapshot export,
the posting codec, query planning and the trust checks. It also has three
kinds of collaborator that are awkward in tests: git, the filesystem and the
pinned ripgrep binary. `AGENTS.md` §3 asks for clean architecture with ports
and constructor injection.

## Decision

- Four layers under `src/trigrep/`, inner never importing outer:
  - `domain/`: pure values and policies (manifest rules, file and index record
    formats, posting codec and set operations, gram schemes, seal records,
    the error hierarchy). Stdlib only; no `os`, `subprocess`, `mmap` or
    `pathlib`.
  - `application/`: use cases (`ExportSnapshot`, `BuildIndex`, `VerifyIndex`,
    `Search`) and the ports they depend on (`typing.Protocol`).
  - `adapters/`: git (`ls-tree`, `cat-file --batch`), the read-only tree
    store, the snapshot directory, run files and the disk index writer, the
    `mmap` index reader, the in-memory oracle index, and ripgrep.
  - `entrypoints/cli.py`: `argparse` only. It parses, calls a use case and
    writes bytes.
- `bootstrap.py` is the only module that constructs adapters.
- `tests/unit/test_layering.py` parses every module and fails on an import
  that crosses a layer the wrong way, or on an I/O module in `domain/`.
- A backend is a `GramScheme` strategy (`domain/grams/`) chosen from the
  parameters stored in the index, through `scheme_from_params`. Adding the
  sparse backend adds a scheme; it does not edit `Search` or the builder.

## Alternatives

- A single module per command. Simpler at first, but the sparse backend would
  duplicate the export and the trust checks, and tests would need a real
  ripgrep and a git repository for every case.
- Abstract base classes instead of protocols. They add inheritance without
  benefit; structural typing is enough and keeps adapters independent.

## Consequences

- Every use case is testable with fakes, and `MemoryIndex` serves as the
  oracle for the disk index (rule S3).
- A few ports have exactly one production adapter. They exist because the
  tests need a second implementation (`MemoryIndex`, tiny-cap builders), which
  `AGENTS.md` §3 allows.
- The composition root is the one place that reads settings. A search builds
  its gram scheme from `meta.json` there, never from a flag or a constant.
