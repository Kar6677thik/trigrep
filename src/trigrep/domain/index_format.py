"""On-disk record layouts and their structural checks (SPEC section 4.2).

Pure byte packing and validation; the adapters do the file I/O. All integers are
little-endian and every ``.bin`` file starts with a 16-byte header.
"""

from __future__ import annotations

import struct
from collections.abc import Buffer
from dataclasses import dataclass

from trigrep.domain.errors import CorruptIndexError, IndexOverflowError
from trigrep.domain.manifest import BLOB_OID_LEN, FileEntry
from trigrep.domain.snapshot import FORMAT_VERSION

HEADER = struct.Struct("<8sII")
HEADER_SIZE = HEADER.size  # 16

MAGIC_FILES = b"TRGFILE1"
MAGIC_PATHS = b"TRGPATH1"
MAGIC_LOOKUP = b"TRGLKUP1"
MAGIC_POSTINGS = b"TRGPOST1"

FILE_RECORD = struct.Struct("<IHHQq20s")  # 44 bytes
LOOKUP_RECORD = struct.Struct("<QQII")  # 24 bytes

U16_MAX = 0xFFFF
U32_MAX = 0xFFFF_FFFF
U64_MAX = 0xFFFF_FFFF_FFFF_FFFF
I64_MIN = -(1 << 63)
I64_MAX = (1 << 63) - 1


@dataclass(frozen=True, slots=True)
class FileRecord:
    """One row of ``files.bin``."""

    path_off: int
    path_len: int
    size: int
    mtime_ns: int
    oid: bytes


@dataclass(frozen=True, slots=True)
class LookupEntry:
    """One row of ``lookup.bin``."""

    key: int
    offset: int
    n_docs: int
    n_bytes: int


def pack_header(magic: bytes) -> bytes:
    """Header for a new file of the current format version."""
    return HEADER.pack(magic, FORMAT_VERSION, 0)


def check_header(data: Buffer, magic: bytes, record_size: int = 0) -> None:
    """Validate magic, version and, for record files, whole-record length."""
    size = memoryview(data).nbytes
    if size < HEADER_SIZE:
        raise CorruptIndexError(f"corrupt index: {magic.decode()} file shorter than its header")
    found, version, _reserved = HEADER.unpack_from(data, 0)
    if found != magic:
        raise CorruptIndexError(f"corrupt index: bad magic, expected {magic.decode()}")
    if version != FORMAT_VERSION:
        raise CorruptIndexError(
            f"corrupt index: format version {version}, this reader needs {FORMAT_VERSION}; rebuild"
        )
    if record_size and (size - HEADER_SIZE) % record_size:
        raise CorruptIndexError(f"corrupt index: {magic.decode()} length is not whole records")


def pack_file_record(rec: FileRecord) -> bytes:
    """Pack a file-table row, refusing any value that would not fit."""
    _check_range("path offset", rec.path_off, 0, U32_MAX)
    _check_range("path length", rec.path_len, 0, U16_MAX)
    _check_range("file size", rec.size, 0, U64_MAX)
    _check_range("mtime_ns", rec.mtime_ns, I64_MIN, I64_MAX)
    if len(rec.oid) != BLOB_OID_LEN:
        raise IndexOverflowError("blob id must be 20 bytes")
    return FILE_RECORD.pack(rec.path_off, rec.path_len, 0, rec.size, rec.mtime_ns, rec.oid)


def unpack_file_record(data: Buffer, doc_id: int) -> FileRecord:
    """Read row ``doc_id`` of a validated ``files.bin`` image."""
    path_off, path_len, _pad, size, mtime_ns, oid = FILE_RECORD.unpack_from(
        data, HEADER_SIZE + doc_id * FILE_RECORD.size
    )
    return FileRecord(path_off, path_len, size, mtime_ns, bytes(oid))


def check_path_slice(rec: FileRecord, paths_len: int) -> None:
    """A path must lie inside the payload of ``paths.bin``."""
    if rec.path_off < HEADER_SIZE or rec.path_off + rec.path_len > paths_len:
        raise CorruptIndexError("corrupt index: path slice outside paths.bin")


def pack_lookup(entry: LookupEntry) -> bytes:
    """Pack a lookup row, refusing any value that would not fit."""
    _check_range("key", entry.key, 0, U64_MAX)
    _check_range("posting offset", entry.offset, 0, U64_MAX)
    _check_range("posting count", entry.n_docs, 1, U32_MAX)
    _check_range("posting bytes", entry.n_bytes, 1, U32_MAX)
    return LOOKUP_RECORD.pack(entry.key, entry.offset, entry.n_docs, entry.n_bytes)


def unpack_lookup(data: Buffer, index: int) -> LookupEntry:
    """Read row ``index`` of a validated ``lookup.bin`` image."""
    key, offset, n_docs, n_bytes = LOOKUP_RECORD.unpack_from(
        data, HEADER_SIZE + index * LOOKUP_RECORD.size
    )
    return LookupEntry(key, offset, n_docs, n_bytes)


def check_lookup_entry(entry: LookupEntry, postings_len: int, n_files: int) -> None:
    """Structural check of one lookup row against the postings file and file table."""
    if entry.offset < HEADER_SIZE or entry.offset + entry.n_bytes > postings_len:
        raise CorruptIndexError("corrupt index: posting offset outside postings.bin")
    if entry.n_docs == 0 or entry.n_docs > n_files:
        raise CorruptIndexError("corrupt index: posting count out of range")
    if entry.n_bytes < entry.n_docs:
        raise CorruptIndexError("corrupt index: posting list shorter than its count")


def parse_file_table(files_bin: bytes, paths_bin: bytes) -> list[FileEntry]:
    """Every row of a file table, structurally checked, in doc-id order."""
    check_header(files_bin, MAGIC_FILES, FILE_RECORD.size)
    check_header(paths_bin, MAGIC_PATHS)
    n_files = (len(files_bin) - HEADER_SIZE) // FILE_RECORD.size
    entries: list[FileEntry] = []
    for doc_id in range(n_files):
        rec = unpack_file_record(files_bin, doc_id)
        check_path_slice(rec, len(paths_bin))
        try:
            path = paths_bin[rec.path_off : rec.path_off + rec.path_len].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CorruptIndexError("corrupt index: path is not UTF-8") from exc
        entries.append(FileEntry(path=path, size=rec.size, mtime_ns=rec.mtime_ns, oid=rec.oid))
    return entries


def _check_range(what: str, value: int, low: int, high: int) -> None:
    if not low <= value <= high:
        raise IndexOverflowError(f"{what} {value} does not fit its on-disk field")
