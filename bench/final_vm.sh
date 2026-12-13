#!/bin/sh
# M4 on the instabox VM (SPEC 6.4, 6.9): the host that can drop its page cache.
#  1. G1 for both backends on both corpora against the committed seal records,
#     at this commit, so the cold numbers have a gate summary from the same commit.
#  2. cold_latency on both corpora.
#  3. Three measured build repetitions per corpus into a scratch directory
#     (a fresh export, then trigram, then sparse on it), for the cold break-even.
# Run from a clean checkout: sh bench/final_vm.sh
set -eu
INDEXES=${INDEXES:-/var/tmp/trigrep/indexes}
SCRATCH=${SCRATCH:-/var/tmp/trigrep/build-reps}
HOST=instabox-vm
PY=.venv/bin/python
for c in cpython kubernetes; do
  for b in trigram sparse; do
    $PY scripts/gate.py --corpus "$c" --index "$INDEXES/$c" --backend "$b" \
      --expect "results/seals/$c-$b.json" --host-label "$HOST"
  done
done
for c in cpython kubernetes; do
  $PY bench/run.py --experiment experiments/cold_latency.toml --corpus "$c" \
    --index "$INDEXES/$c" --host-label "$HOST" --run 1
done
for rep in 1 2 3; do
  for c in cpython kubernetes; do
    $PY scripts/measure_build.py --corpus "$c" --backend trigram --out "$SCRATCH" \
      --seal-dir "$SCRATCH/seals" --host-label "$HOST" --rep "$rep" --fresh
    $PY scripts/measure_build.py --corpus "$c" --backend sparse --out "$SCRATCH" \
      --seal-dir "$SCRATCH/seals" --host-label "$HOST" --rep "$rep"
  done
done
chmod -R u+w "$SCRATCH" && rm -rf "$SCRATCH"
