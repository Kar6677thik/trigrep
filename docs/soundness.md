# Why the index never drops a match

This is the written argument for the soundness rule of `docs/SPEC.md` §4.6,
reviewed before each backend's gate. The tests listed at the end are evidence
for it, not a proof; the exhaustive checks are exhaustive only over their
stated bounds.

## The claim

Let `M` be the manifest. For a planned query with pattern `p` and planned flags
(`-F`, `-i`, both, or none), let `T(p)` be the files in which ripgrep 16.0.0,
run as the reference command, reports a match, and `C(p)` the files trigrep
hands to ripgrep to verify.

> **Soundness.** `T(p) ⊆ C(p)`.

Because ripgrep verifies every candidate with the same flags and pattern, the
output for a sound candidate set is ripgrep's output on `T(p)`, and the
verifying run sees the files in the same order as the reference walk (doc-id
order equals `--sort path` order; ADR-0004). Error equivalence (rule E) is a
separate obligation, discharged by construction: every outcome ends in a
ripgrep run with the original flags and pattern (verify, validate on empty
input, or scan).

The argument has four links. Each states what one stage guarantees to the next.

## S1: a line with a match satisfies the literal query

ripgrep searches line by line: a reported match lies inside one line, which
never contains LF. Patterns containing LF or `\n` are never planned.

**Parsing.** The parser accepts a strict subset (§2.3) and refuses everything
it does not recognise, so a parsed AST means exactly what ripgrep's default
engine means by the same text, with two deliberate widenings: lazy and greedy
repetition are identical as languages, and zero-width assertions (`^ $ \b \B`)
are read as the empty string. Reading an assertion as empty can only add
strings to the language. A class with more than 8 scalars, a negated class,
`.` and the Perl classes are read as "any string of one scalar", which is again
a superset.

**The analysis invariant.** For every node `e` the analysis returns
`(exact, prefix, suffix, query)` such that for every string `m` in the
(widened) language of `e`:

1. if `exact` is known, `m ∈ exact`;
2. some member of `prefix` is a prefix of `m`, and some member of `suffix` is a
   suffix of `m`; if `e` can match the empty string, `b""` is in both;
3. every line containing `m` satisfies `query` (reading `Lit(s)` as "contains `s`").

Induction over the AST:

- *Scalar, class within the cap, empty, assertion.* `exact` lists every string
  the node matches. 1–3 hold trivially.
- *Wide class.* `exact` unknown, `prefix = suffix = {""}`, `query = ALL`. 2 and 3
  hold vacuously.
- *Alternation `a|b`.* A match of `a|b` is a match of `a` or of `b`. The union of
  exact sets, of prefix sets and of suffix sets keeps 1 and 2; `Or(q(a), q(b))`
  keeps 3.
- *Concatenation `ab`.* A match is `xy` with `x` matching `a` and `y` matching
  `b`. If both exact sets are known and the product fits the caps, the product
  is exactly the set of such strings. Otherwise: a member of `P(a)` is a prefix
  of `x` and hence of `xy`; if `exact(a)` is known, `x` itself is a member and a
  member of `x·P(b)` is a prefix of `xy`. The suffix side mirrors this. For the
  query, a line containing `xy` contains `x` and `y`, so it satisfies `q(a)` and
  `q(b)`; and some member `s` of `S(a)` ends `x` while some member `t` of `P(b)`
  starts `y`, so the line contains `s + t`: that is the boundary literal.
- *Repetition.* `e?` adds the empty string to a known exact set, or gives up
  (`ALL`). `e*` and `e{0,…}` give up. For `e{n,m}` with `n ≥ 1`, let
  `k = min(n, 4)`: every match is `e^j` with `j ≥ n ≥ k`, so it starts with `k`
  consecutive matches of `e`, ends with `k` of them and contains them. The
  analysis of `e^k` (by the concatenation rule) therefore gives a valid prefix
  set, suffix set and query for the whole repetition. When `n = m ≤ 4` the
  repetition *is* `e^k`, and its exact set is kept.

**Caps never shorten an exact set.** When a product or union would exceed
`SET_MAX = 64` strings or `EXACT_MAX_LEN = 64` bytes, its size is computed first
and the set is not built: the node becomes unknown and only prefix and suffix
sets carry on. A shortened exact string would not be a complete match and
could not be concatenated as one (the review's counter-example,
`[ab][ab][ab][ab][ab][ab][cd]Z` against `aaaaaacZ`). Prefix and suffix sets
may be cut to their first or last `k ≤ 32` bytes: a prefix of a prefix is a
prefix. Cutting to `k = 0` gives `{""}`, which says nothing and is always valid.

**The root.** With `exact` known, a matching line contains some member, which
is `Or(Lit(s))`. Otherwise it contains the match `m`, so it satisfies `query`,
contains a member of `prefix` and a member of `suffix`.

**`-F`** parses to a concatenation of scalars and goes through the same rules.

**`-i`.** ripgrep's case-insensitive matching uses Unicode simple case folding.
The AST is rewritten before the analysis so that its language contains every
string ripgrep would accept:

- an ASCII letter becomes the class of its two cases, plus U+212A for `k`/`K`
  and U+017F for `s`/`S`, the only non-ASCII scalars whose simple folding is an
  ASCII letter;
- every non-ASCII scalar becomes wide, whatever its category, because its fold
  class may contain scalars of other lengths (U+0345 folds with U+03B9);
- a class is expanded, closed under the first rule, and becomes wide if it has
  any non-ASCII member or more than 8 members after closing;
- ASCII non-letters fold only to themselves.

The rewritten pattern, matched case-sensitively, accepts a superset of what
ripgrep accepts with `-i`, so S1 for the rewritten AST gives S1 for `-i`.

## S2: a literal's grams are in every line that contains it

For the trigram scheme, `query_grams(t)` is every 3-byte window of `t`, and
`index_grams(d)` is every 3-byte window of every line of `d`. If `t` is a
substring of a line, each window of `t` is a window of that line. A literal
shorter than 3 bytes gives `None`, which stage 2 reads as `ALL`. Grams are byte
strings and may split a UTF-8 sequence; both sides slice the same bytes.

For the sparse scheme (ADR-0006), whether a substring is a gram depends only on
its own bytes and its length: its pair weights and the index's `max_len`, which
the query reads from the index. Every gram in the cover of `t` is a substring
of `t` with at most `max_len` bytes. If `t` occurs in a line, each of those
grams occurs in the line with the same bytes, so `build_all` of the line
contains it. The cover is therefore a subset of the line's grams. The cover is
the set of maximal grams of `t`, and the tests compare it, and `build_all`,
with brute-force lists at both caps under five weight tables (S2+).

**P-sub** (sparse candidates are within trigram candidates, for a pure literal
of at least 3 bytes, with exact keys and no shortcuts). Each 3-byte window of
`t` is a gram, so it lies inside some maximal gram of `t`, which is in the
cover. A file whose posting lists contain every cover gram has a line holding
that maximal gram, and so the window. The file therefore has every trigram of
`t`, and is a trigram candidate.

## S3: the index stores every gram of every line

The posting list of `key(g)` contains every document with a line whose grams
include `g`. The build reads each file in chunks and carries the last
`max_len − 1` bytes of an unfinished line into the next chunk, so every window
of every line is seen once; a per-file key set spills to the run buffer when it
is full, and the merge removes the resulting duplicates. Keys are exact for
trigrams (`be24`); for hashed keys a collision merges two lists, which can only
add documents. Tests compare the disk index with an in-memory oracle built line
by line (ADR-0004).

## S4: evaluation only widens

Stage 2 replaces `Lit(s)` by `And(Gram(g) for g in query_grams(s))`. Evaluation
then follows the algebra: an `And` may drop any operand (a dense gram, skipped
when its list covers more than half the files), and a dropped operand never
narrows the result; an `Or` with an `ALL` operand is `ALL`; an `And` whose
operands are all skipped is `ALL`, never empty. The only way to obtain an empty
candidate set is a key absent from the lookup table or an empty intersection of
real posting lists, and by S2 and S3 a file containing a match has every one of
those keys. Fallbacks (threshold, budget, plan-`ALL`) run the reference scan,
which is sound by definition.

## Chaining the links

A file in `T(p)` has a line containing a match. By S1 the line satisfies the
literal query; by S2 the file has every gram of every literal the query uses
along a satisfying assignment; by S3 the file is in each of those posting
lists; by S4 the evaluator keeps it. So the file is in `C(p)`.

The claim holds inside a trusted session (ADR-0002): the index and tree are the
ones the builder produced, checked by `verify --expect` before and after.

## Evidence

| Rule | Tests |
| --- | --- |
| S1 | `tests/property/test_soundness.py`: lines built to match drawn patterns (with and without `-i`), and every string of length ≤ 6 over `{a, b}` against about 200 fixed patterns with Python `re` as a second oracle; `tests/unit/test_planner.py`: the named cases and each cap at, below and above its value |
| S2 | `tests/contract/test_gram_scheme.py` for trigram, sparse-16 and sparse-8; `tests/contract/test_sparse.py`: S2+ brute-force oracles, the `abaaaaaab` witness, cross-configuration refusals, P-sub and the `2·len` posting bound |
| S3 | `tests/contract/test_index_fidelity.py` |
| S4 | `tests/property/test_soundness.py`: for each backend configuration, candidate sets contain every matching file at dense-skip fractions 0, 0.3, 0.5 and 1, with and without forced key collisions |
| E, P-end | `tests/differential/` against trigram, sparse-16 and sparse-8 indexes of corpus-mini. `test_regex_gate.py`: G2 fixtures, rule E cases and 300 drawn patterns (G3) against the pinned ripgrep; `scripts/gate.py`: G1 on the corpora |
| P-useful | `tests/differential/test_regex_gate.py`: listed patterns are planned with fewer candidates than the manifest |
