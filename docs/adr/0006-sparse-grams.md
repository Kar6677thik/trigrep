# ADR-0006: Sparse n-grams: definition, covering query and stored parameters

Status: accepted, M3 (13 December 2026)

## Context

Cursor's "Fast regex search" describes sparse n-grams. Each adjacent pair of
bytes gets a deterministic weight. A gram is any substring whose two end
weights are strictly greater than every weight inside it. The index stores all
of them (`build_all`); a query looks up a covering subset (`build_covering`),
which needs fewer and longer, so rarer, keys than a trigram query. The post
does not fix a weight function, a length cap, a cover or a key format. Those
choices decide soundness: build and query must agree on what a gram is.

## Decision

- **Weight.** `zlib.crc32` of the two bytes, as an unsigned 32-bit value. Index
  workers read it from a 65,536-entry table; a query computes only its
  literal's pair weights.
- **Eligibility.** For `min_len = 3` and the index's `max_len`, a substring of
  length 3 to `max_len` is a gram when its first and last pair weights are both
  strictly greater than every interior pair weight. Ties never qualify. Every
  trigram is a gram, since a 3-byte substring has no interior.
- **`build_all`** (`index_grams`): every eligible substring of a line. Scanning
  ends from each start, the search stops as soon as the first pair is no longer
  above the interior maximum, since a longer end only adds interior pairs.
- **Cover** (`query_grams`): the maximal eligible substrings of the literal,
  those not contained in another eligible substring. It keeps the longest
  eligible end for each start, then keeps a start only if its end reaches past
  every earlier one. `None` for literals shorter than 3 bytes.
- **Keys.** `blake2b(gram, digest_size=8)` read little-endian. A collision merges
  two posting lists, which can only widen a candidate set.
- **Cap.** `max_len` is 16 by default and 8 as the fallback of the capacity
  rule (SPEC 4.4). Both are tested everywhere.
- **Stored parameters.** `{min_len: 3, max_len, weight: "crc32-bigram", key:
  "blake2b8-le"}` go into `meta.json` and the seal record. A search builds its
  scheme only from them and refuses any other configuration with exit code 2.
  There is no query-side flag for the cap.

The parameters must be stored because maximality depends on the cap. For
`abaaaaaab` the end pairs `ab` outweigh `ba` and `aa`. At cap 16 the only
maximal interval is the whole literal; an index built at cap 8 never stored
it. A reader that assumed the wrong cap would report a clean miss on a
matching file. A test pins this case.

## Alternatives

- **A minimum-size cover** (fewest grams covering the literal's bytes). It
  needs a search per query, and byte coverage alone does not imply that sparse
  candidates are a subset of trigram candidates (P-sub). Keeping every maximal
  interval makes the subset argument a short one (`docs/soundness.md`) and is
  checked against brute force.
- **A cap given at query time.** Rejected: see the witness above.
- **Folding case at index time** for `-i`. Rejected in ADR-0005, for both
  backends.
- **Native code for `build_all`.** Not before a profile shows the pure-Python
  build is too slow, as the engineering rules require. The build cost is
  measured and published.

## Consequences

- The sparse index holds far more distinct keys than the trigram index (one
  24-byte lookup entry each), and up to `2·len` postings per line, which a
  property test bounds.
- Long literals under `-i` widen into many case variants per gram and hit the
  literal caps sooner than with trigrams. Stratum S7 measures this.
- Sparse and trigram indexes can sit side by side on one export. `--backend`
  then becomes required for `search` and `verify`.
