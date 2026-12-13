"""Draw workload A for one corpus (SPEC 6.3): synthetic, balanced, seeded.

Queries come from the corpus's own identifiers and from fixed templates. Every
query is measured with the pinned ripgrep (match files, reference output size)
and screened against the 64 MiB spool cap before it is kept. Selection uses
ripgrep and trigram statistics only, never the sparse backend.

Writes ``workloads/A/<corpus>.jsonl`` and updates ``workloads/A/MANIFEST.json``
and ``workloads/A/cold_ids.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import string
import sys
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from scripts.fetch_corpus import CORPORA
from trigrep.adapters.mmap_index_reader import MmapIndexReader
from trigrep.adapters.snapshot_dir import SnapshotDir
from trigrep.bootstrap import checked_engine
from trigrep.domain import query as q
from trigrep.domain.grams.trigram import TrigramScheme
from trigrep.domain.planner import BudgetExceeded, Unsupported, gram_query, plan_literals
from trigrep.settings import Settings

SEED = 1729
PER_STRATUM = 30
HALF = 15
SPOOL_CAP = 64 << 20
MAX_ATTEMPTS = 400
COLD_PER_STRATUM = 5
STRATA = ["S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8"]
_IDENT = re.compile(rb"[A-Za-z_][A-Za-z0-9_]{2,47}")
_LINE_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{3,40}")


def selectivity_bin(fraction: float) -> str:
    """Disjoint bins of the measured match-file fraction."""
    if fraction == 0:
        return "0"
    if fraction <= 0.001:
        return "(0,0.1%]"
    if fraction <= 0.01:
        return "(0.1%,1%]"
    if fraction <= 0.1:
        return "(1%,10%]"
    return "(10%,100%]"


class Corpus:
    """Identifier statistics, the trigram index and the pinned ripgrep."""

    def __init__(self, snap: Path, settings: Settings) -> None:
        self.store = SnapshotDir(snap)
        self.reader = MmapIndexReader(self.store, "trigram")
        self.engine = checked_engine(settings, self.store.tree().root, capture=True)
        self.n = self.reader.n_files
        self.paths = [self.reader.file(i).path for i in range(self.n)]
        self.df: Counter[str] = Counter()
        for path in self.paths:
            data = (self.store.tree().root / path).read_bytes()
            self.df.update({m.decode() for m in _IDENT.findall(data)})
        self.scheme = TrigramScheme()

    def measure(self, pattern: str, flags: list[str]) -> dict[str, Any] | None:
        """Match files and reference output size; ``None`` if over the spool cap."""
        listed = self.engine.scan_all([*flags, "-l"], pattern, ordered=False)
        if listed.exit_code not in (0, 1):
            return None
        files = len([p for p in listed.stdout.split(b"\n") if p])
        ref = self.engine.scan_all(flags, pattern, ordered=True)
        if len(ref.stdout) > SPOOL_CAP or ref.exit_code != listed.exit_code:
            return None
        fraction = files / self.n
        return {
            "match_files": files,
            "match_fraction": fraction,
            "bin": selectivity_bin(fraction),
            "ref_bytes": len(ref.stdout),
            "ref_exit": ref.exit_code,
        }

    def trigram_present(self, text: str) -> list[bool]:
        """For each trigram of ``text``: does it occur anywhere in the corpus?"""
        raw = text.encode()
        return [
            self.reader.lookup(self.scheme.key(raw[i : i + 3])) is not None
            for i in range(len(raw) - 2)
        ]

    def random_line_idents(self, rng: random.Random) -> list[str]:
        """Identifiers of one random line of one random file, in order."""
        for _ in range(50):
            path = self.paths[rng.randrange(self.n)]
            lines = (self.store.tree().root / path).read_text(encoding="utf-8").split("\n")
            line = lines[rng.randrange(len(lines))]
            idents = _LINE_IDENT.findall(line)
            if len(idents) >= 2:
                return idents
        return []


def _pool(corpus: Corpus, keep: Callable[[str, int], bool]) -> list[str]:
    return sorted(w for w, df in corpus.df.items() if keep(w, df))


def _draw(
    corpus: Corpus,
    proposals: Iterable[tuple[str, list[str]]],
    accept: Callable[[dict[str, Any]], bool],
    want: int,
    used: set[str],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for attempt, (pattern, flags) in enumerate(proposals):
        if len(out) >= want or attempt >= MAX_ATTEMPTS:
            break
        key = pattern + "\0" + " ".join(flags)
        if pattern in used or key in used:
            continue
        stats = corpus.measure(pattern, flags)
        if stats is None or not accept(stats):
            continue
        used.add(pattern)
        out.append({"pattern": pattern, "flags": flags, **stats})
    return out


def _shuffled(items: list[str], rng: random.Random) -> list[str]:
    items = list(items)
    rng.shuffle(items)
    return items


def _plans_all(pattern: str, *, fixed: bool = False) -> bool:
    try:
        lq = plan_literals(pattern, fixed=fixed, ignore_case=False)
    except (Unsupported, BudgetExceeded):
        return False
    return isinstance(gram_query(lq, TrigramScheme()), q.All)


def build(corpus: Corpus, rng: random.Random) -> dict[str, list[dict[str, Any]]]:  # noqa: PLR0915
    """Every stratum's queries, in seeded order."""
    n = corpus.n
    used: set[str] = set()
    rare_pool = _shuffled(_pool(corpus, lambda w, df: len(w) >= 8 and df <= max(1, n // 1000)), rng)
    common_pool = _shuffled(_pool(corpus, lambda w, df: len(w) >= 5 and df > n // 20), rng)
    short_pool = _shuffled(_pool(corpus, lambda w, _df: 3 <= len(w) <= 4), rng)
    any_pool = _shuffled(_pool(corpus, lambda w, _df: len(w) >= 5), rng)

    def fixed(pool: list[str]) -> Iterable[tuple[str, list[str]]]:
        return ((w, ["-F"]) for w in pool)

    strata: dict[str, list[dict[str, Any]]] = {}
    rare = _draw(
        corpus,
        fixed(rare_pool),
        lambda s: 0 < s["match_fraction"] <= 0.001,
        PER_STRATUM + HALF,
        used,
    )
    common = _draw(
        corpus, fixed(common_pool), lambda s: s["match_fraction"] > 0.05, PER_STRATUM + HALF, used
    )
    strata["S1"], spare_rare = rare[:PER_STRATUM], rare[PER_STRATUM:]
    strata["S2"], spare_common = common[:PER_STRATUM], common[PER_STRATUM:]
    strata["S3"] = _draw(
        corpus, fixed(short_pool), lambda s: s["match_files"] > 0, PER_STRATUM, used
    )

    def trivial_misses() -> Iterable[tuple[str, list[str]]]:
        for w in any_pool:
            for _ in range(5):
                junk = "".join(rng.choice(string.ascii_lowercase) for _ in range(3))
                cand = f"{w}_{junk}"
                if not all(corpus.trigram_present(cand)):
                    yield cand, ["-F"]
                    break

    def survivor_misses() -> Iterable[tuple[str, list[str]]]:
        for a, b in zip(common_pool, reversed(common_pool), strict=False):
            cand = f"{a}{b}"
            if all(corpus.trigram_present(cand)):
                yield cand, ["-F"]

    s4a = _draw(corpus, trivial_misses(), lambda s: s["match_files"] == 0, HALF, used)
    s4b = _draw(corpus, survivor_misses(), lambda s: s["match_files"] == 0, HALF, used)
    for item in s4a:
        item["half"] = "S4a"
    for item in s4b:
        item["half"] = "S4b"
    strata["S4"] = s4a + s4b

    def alternations() -> Iterable[tuple[str, list[str]]]:
        while True:
            k = rng.randint(2, 4)
            yield "|".join(rng.sample(any_pool[:5000], k)), []

    strata["S5"] = _draw(corpus, alternations(), lambda _s: True, PER_STRATUM, used)

    templates: list[Callable[[list[str]], str]] = [
        lambda ids: f"{ids[0]}.*{ids[1]}",
        lambda ids: f"{ids[0]}\\w*\\(",
        lambda ids: f"\\b{ids[0]}\\b",
        lambda ids: f"{ids[0]}\\s*=",
        lambda ids: f"[{ids[0][0].lower()}{ids[0][0].upper()}]{ids[0][1:]}",
        lambda ids: f"{ids[0]}\\.{ids[1]}",
    ]

    def wildcards() -> Iterable[tuple[str, list[str]]]:
        while True:
            ids = corpus.random_line_idents(rng)
            if ids:
                yield rng.choice(templates)(ids), []

    strata["S6"] = _draw(corpus, wildcards(), lambda s: s["match_files"] > 0, PER_STRATUM, used)

    s7: list[dict[str, Any]] = []
    for i, item in enumerate(spare_rare + spare_common):
        flags = ["-F", "-i"] if i % 2 == 0 else ["-i"]
        used.discard(item["pattern"])
        s7 += _draw(corpus, [(item["pattern"], flags)], lambda _s: True, 1, used)
    strata["S7"] = s7

    def scans() -> Iterable[tuple[str, list[str]]]:
        bigrams = ["zq", "qj", "jx", "vq", "xz", "Qz", "kq", "wx"]
        fixed_templates = ["\\d{4}-\\d\\d-\\d\\d", "\\w+\\d", "[A-Z]{3}\\d{3}"]
        for t in fixed_templates:
            yield t, []
        while True:
            w = rng.choice(rare_pool)
            bi = rng.choice(bigrams)
            yield rng.choice([f"{w}|{bi}", f"{bi}.{bi[::-1]}", f"{bi}\\d+", f"{w[:2]}.*{bi}"]), []

    strata["S8"] = _draw(
        corpus,
        ((p, f) for p, f in scans() if _plans_all(p)),
        lambda s: s["ref_bytes"] <= SPOOL_CAP,
        PER_STRATUM,
        used,
    )
    return strata


def cold_ids(rows: list[dict[str, Any]]) -> list[str]:
    """First 5 per stratum in seeded order; S4: first 3 of S4a and first 2 of S4b."""
    out: list[str] = []
    for stratum in STRATA:
        members = [r for r in rows if r["stratum"] == stratum]
        if stratum == "S4":
            out += [r["id"] for r in members if r.get("half") == "S4a"][:3]
            out += [r["id"] for r in members if r.get("half") == "S4b"][:2]
        else:
            out += [r["id"] for r in members][:COLD_PER_STRATUM]
    return out


def main() -> int:
    """CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", choices=list(CORPORA), required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--out", type=Path, default=ROOT / "workloads" / "A")
    args = parser.parse_args()
    corpus = Corpus(args.index, Settings.from_env())
    snapshot = json.loads((args.index / "snapshot.json").read_bytes())
    strata = build(corpus, random.Random(args.seed))
    rows: list[dict[str, Any]] = []
    for stratum in STRATA:
        for i, item in enumerate(strata[stratum]):
            rows.append({"id": f"{args.corpus}-{stratum}-{i:02d}", "stratum": stratum, **item})
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{args.corpus}.jsonl"
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")

    manifest_path = args.out / "MANIFEST.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    counts = Counter(r["stratum"] for r in rows)
    manifest[args.corpus] = {
        "file": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "seed": args.seed,
        "commit": snapshot["commit"],
        "manifest_digest": snapshot["manifest_digest"],
        "n_files": corpus.n,
        "counts": {s: counts.get(s, 0) for s in STRATA},
        "shortfall": {
            s: PER_STRATUM - counts.get(s, 0) for s in STRATA if counts.get(s, 0) < PER_STRATUM
        },
        "synthetic": True,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    cold_path = args.out / "cold_ids.json"
    cold = json.loads(cold_path.read_text()) if cold_path.exists() else {}
    cold[args.corpus] = cold_ids(rows)
    cold_path.write_text(json.dumps(cold, indent=2, sort_keys=True) + "\n")
    print(json.dumps(manifest[args.corpus], indent=2))
    corpus.reader.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
