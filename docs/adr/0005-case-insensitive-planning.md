# ADR-0005: Plan `-i` by widening the query, not by folding the index

Status: accepted, M2 (13 December 2026)

## Context

`-i` is common in agent searches. ripgrep's case-insensitive matching uses
Unicode simple case folding, under which some non-ASCII scalars fold to ASCII
letters (U+212A KELVIN SIGN to `k`, U+017F LATIN SMALL LETTER LONG S to `s`)
and some fold to scalars of a different UTF-8 length (U+0345 with U+03B9). An
index built on folded text would have to reproduce that folding exactly at
build time, for every scalar, to stay sound.

## Decision

The index stays case-sensitive. Before the literal analysis the AST is
rewritten (`domain/regex/literals.py::fold_case`):

- an ASCII letter becomes the class of its lower and upper forms, plus U+212A
  for `k`/`K` and U+017F for `s`/`S`;
- every non-ASCII scalar becomes wide (no constraint);
- a class is expanded, closed under the first rule, then compared with
  `CLASS_MAX = 8`; a class with any non-ASCII member is wide;
- ASCII non-letters are unchanged.

The rewritten pattern accepts a superset of what ripgrep accepts with `-i`
(`docs/soundness.md`). The gate cases of SPEC §5.4 assert the pre-fallback
candidate set for `-F -i foo`, `-i [K]at` and `-F -i sat`: each must be planned,
keep its target file and have fewer candidates than the manifest.

## Alternatives

- **Fold keys at index time.** Smaller candidate sets for long `-i` literals,
  but the folding table becomes part of the soundness argument, and a second
  index per backend or a folded-only index would change every other query.
  Recorded here, not built.
- **Scan every `-i` query.** Always sound, but S7 would measure nothing.

## Consequences

- A literal of `n` ASCII letters has `2^n` case variants, so exact sets hit
  `SET_MAX = 64` after six letters; longer literals keep only prefix, suffix and
  boundary information of at most 64 strings each. Selectivity under `-i` is
  therefore lower than without it, more so for longer grams. This is measured
  as stratum S7, not hidden.
- Any non-ASCII scalar in a `-i` pattern contributes no grams.
