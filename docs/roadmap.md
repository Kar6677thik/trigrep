# Roadmap

Milestones from `docs/SPEC.md` §8. One branch and one pull request each.

| # | Branch | Status |
| --- | --- | --- |
| M1 Reference and bounded trigram build | `feat/m1-reference-trigram-build` | in review |
| M2 Planner and trigram gate | `feat/m2-planner-trigram-gate` | next |
| M3 Sparse backend and second gate | `feat/m3-sparse-gate` | planned |
| M4 Final comparison and ship | `exp/m4-comparison` | planned |

## M1: done

- Repository tooling: uv, ruff, `mypy --strict`, pytest with hypothesis,
  pre-commit, commit-msg hook, CI on Ubuntu and Windows with a coverage gate
  and `pip-audit`.
- `tools/ripgrep.lock` with archive and executable hashes for Linux and
  Windows; `scripts/fetch_ripgrep.py`.
- Path domain, streaming export, trigram build in bounded memory, `mmap`
  reader, seal records, trusted and diagnostic `verify`.
- `search -F` planned through the index; every other accepted flag runs the
  reference scan; empty candidate sets validate the pattern with ripgrep.
- ADR-0001 to ADR-0004.
- Corpus manifests, capacity pilot, import-time comparison and both trigram
  builds, measured on the instabox VM.

## M1: open, carried forward

- **Benchmark host.** The home server is still being reinstalled. The M1
  builds ran on the instabox VM and are labelled that way. The Kubernetes
  memory gate must be re-run on the benchmark host before M4, together with
  the cgroup `memory.peak` cross-check of spec §4.4, which the VM run did not
  include.
- Path and invocation fixtures run in CI on both platforms. The test that
  needs a file symlink is skipped on Windows when the account lacks the
  privilege to create one; it runs on Linux.

- The capacity pilot's first estimator (byte-scaling the whole subset)
  projected 5 to 7 times too few postings. It was replaced by a stratified
  estimator before the committed run, which lands within 18%. Its time
  projections are still unreliable; they are not used for decisions.
- The search path imports in 65 ms against an 11.6 ms interpreter floor.
  M2 checks with `-X importtime` whether build-only modules
  (`concurrent.futures`, the writer) are imported on the search path.

## M2: next

Subset regex parser with budgets, literal analysis, query algebra and
simplifier, evaluator, all four query outcomes, `--stats`; workload A drawn,
screened and frozen; `docs/soundness.md`; `-i` and ADR-0005 if time allows.
Exit criterion: the trigram gate (0 mismatches on G1–G4) in CI and on
Kubernetes.

## Future work (not scheduled)

- A persistent query process, to remove interpreter start-up from every query.
- Another posting codec or intersection method.
- Workload B (agent-informed pattern mix), spec §7.2.
