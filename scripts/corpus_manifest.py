"""Write results/corpora/<UTC>/<corpus>.json from an exported snapshot.

Counts, exclusions by reason, text bytes, the largest files and the manifest
digest. No corpus content is written, only paths and sizes.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from bench.manifest import manifest, utc_stamp

from scripts.fetch_corpus import CORPORA
from trigrep.domain.index_format import parse_file_table

TOP_N = 20


def main() -> int:
    """CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", choices=list(CORPORA), required=True)
    parser.add_argument("--index", type=Path, help="snapshot directory (default indexes/<corpus>)")
    parser.add_argument("--host-label", required=True)
    args = parser.parse_args()
    snap = args.index or ROOT / "indexes" / args.corpus
    snapshot = json.loads((snap / "snapshot.json").read_bytes())
    files = parse_file_table((snap / "files.bin").read_bytes(), (snap / "paths.bin").read_bytes())
    corpus = CORPORA[args.corpus]
    if snapshot["commit"] != corpus.commit:
        raise SystemExit(f"snapshot holds {snapshot['commit']}, pinned {corpus.commit}")
    largest = sorted(files, key=lambda f: f.size, reverse=True)[:TOP_N]
    record = {
        "corpus": corpus.name,
        "repository": corpus.url,
        "tag": corpus.tag,
        "commit": corpus.commit,
        "licence": corpus.licence,
        "manifest_digest": snapshot["manifest_digest"],
        "n_files": snapshot["n_files"],
        "text_bytes": snapshot["text_bytes"],
        "exclusions": snapshot["exclusions"],
        "largest_files": [{"path": f.path, "bytes": f.size} for f in largest],
    }
    out = ROOT / "results" / "corpora" / utc_stamp()
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{corpus.name}.json").write_text(json.dumps(record, indent=2) + "\n")
    (out / "manifest.json").write_text(json.dumps(manifest(args.host_label), indent=2) + "\n")
    (out / "command.txt").write_text(" ".join(["python", *sys.argv]) + "\n")
    print(json.dumps({k: v for k, v in record.items() if k != "largest_files"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
