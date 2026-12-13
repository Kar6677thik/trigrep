"""Install the pinned ripgrep into tools/bin, checking both hashes from tools/ripgrep.lock.

The archive hash is checked against the committed lock (not against a checksum
downloaded next to it), then the extracted executable's hash is checked too.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import stat
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from trigrep.adapters.ripgrep import RipgrepPin

ROOT = Path(__file__).resolve().parents[1]
RELEASE_URL = "https://github.com/BurntSushi/ripgrep/releases/download/{version}/{archive}"
TIMEOUT_S = 120


def _download(url: str, cache: Path) -> bytes:
    if cache.is_file():
        return cache.read_bytes()
    with urllib.request.urlopen(url, timeout=TIMEOUT_S) as resp:  # noqa: S310 - fixed https URL
        data: bytes = resp.read()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(data)
    return data


def _extract(archive: str, data: bytes, executable: str) -> bytes:
    if archive.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            name = next(n for n in zf.namelist() if n.endswith("/" + executable))
            return zf.read(name)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        member = next(m for m in tf.getmembers() if m.name.endswith("/" + executable))
        fh = tf.extractfile(member)
        if fh is None:
            raise SystemExit(f"{executable} is not a regular file in {archive}")
        return fh.read()


def main() -> int:
    """Download, check and install; exit non-zero on any mismatch."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--triple", help="platform triple (default: this machine)")
    parser.add_argument("--dest", type=Path, default=ROOT / "tools" / "bin")
    args = parser.parse_args()

    pin = RipgrepPin.load(ROOT / "tools" / "ripgrep.lock", args.triple)
    url = RELEASE_URL.format(version=pin.version, archive=pin.archive)
    data = _download(url, ROOT / "tools" / "downloads" / pin.archive)
    if hashlib.sha256(data).hexdigest() != pin.archive_sha256:
        print(f"archive hash mismatch for {pin.archive}", file=sys.stderr)
        return 1
    exe = _extract(pin.archive, data, pin.executable)
    if hashlib.sha256(exe).hexdigest() != pin.executable_sha256:
        print(f"executable hash mismatch for {pin.executable}", file=sys.stderr)
        return 1
    args.dest.mkdir(parents=True, exist_ok=True)
    target = args.dest / pin.executable
    if target.exists():
        os.chmod(target, stat.S_IWUSR | stat.S_IRUSR)
        target.unlink()
    target.write_bytes(exe)
    os.chmod(target, stat.S_IRUSR | stat.S_IXUSR)
    print(f"installed ripgrep {pin.version} at {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
