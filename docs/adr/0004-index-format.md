# ADR-0004: On-disk index format, version 1

Status: accepted, M1 (13 December 2026)

## Context

The index must open fast (every query is a new process), be read without
loading it whole, be checkable structurally on every read, and be built in
bounded memory on an 8 GB machine. Cursor's post describes the shape used
here: one file of posting lists and one sorted key table that is the only
memory-mapped part.

## Decision

- All integers little-endian. Every `.bin` file starts with a 16-byte header:
  8-byte magic (`TRGFILE1`, `TRGPATH1`, `TRGLKUP1`, `TRGPOST1`), `u32`
  format version (1), `u32` reserved.
- `files.bin`: 44-byte records `path_off u32, path_len u16, pad u16,
  size u64, mtime_ns i64, blob_oid[20]`, one per document, in ripgrep's
  `--sort path` order (component-wise byte order).
- `paths.bin`: UTF-8 paths with `/` separators, back to back.
- `lookup.bin`: 24-byte entries `key u64, offset u64, n_docs u32,
  n_bytes u32`, sorted by key and binary-searched over an `mmap`.
- `postings.bin`: per key, the first document id then gaps, each an unsigned
  LEB128 varint (codec `dv1`). One positional read of `n_bytes` per list.
- Trigram keys (`be24`): `b0 << 16 | b1 << 8 | b2`, exact. Grams never
  contain LF.
- Intersection: bisect lookups when one list is at least 32 times longer than
  the other, set intersection otherwise. Fixed before any measurement.
- The writer refuses any value that would not fit its field. The reader
  checks magic, version, record alignment, path slices, lookup ranges and the
  exact decode of each list (count, byte length, strictly increasing ids in
  range) and exits 2 with `corrupt index`.
- Build: descriptors of at most 8 MiB per batch, at most `workers` batches in
  flight; 1 MiB chunks with a `max_len - 1` carry-over inside a line; at most
  200,000 distinct keys per file before a mid-file spill; sorted runs of
  1,000,000 postings (12-byte records); k-way merge with duplicate removal,
  fan-in 64, multi-pass above that.

## Alternatives

- SQLite or another embedded store. Adds a dependency and a page cache we do
  not control, and hides the read pattern we want to measure.
- Fixed-width posting ids. Simpler, but about three times larger for dense
  lists; delta plus LEB128 is the classic choice and decoding cost is visible
  in `--stats`.
- Storing a posting-list checksum per key. The seal already covers the file;
  structural checks catch damage on the lists a query reads.

## Consequences

- Another `format_version`, codec or key scheme is refused with a message to
  rebuild; there is no migration code.
- Golden vectors: the codec in `tests/unit/test_postings.py`, the trigram key
  in `tests/contract/test_gram_scheme.py`, the manifest digest in
  `tests/unit/test_manifest.py`.
- A different codec or intersection method is future work, not tuned here.
