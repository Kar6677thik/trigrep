from __future__ import annotations

import pytest

from trigrep.domain.errors import CorruptIndexError, IndexOverflowError
from trigrep.domain.index_format import (
    FILE_RECORD,
    HEADER_SIZE,
    LOOKUP_RECORD,
    MAGIC_FILES,
    MAGIC_LOOKUP,
    FileRecord,
    LookupEntry,
    check_header,
    check_lookup_entry,
    check_path_slice,
    pack_file_record,
    pack_header,
    pack_lookup,
    unpack_file_record,
    unpack_lookup,
)

OID = bytes(20)


def test_record_sizes() -> None:
    assert HEADER_SIZE == 16
    assert FILE_RECORD.size == 44
    assert LOOKUP_RECORD.size == 24


def test_file_record_round_trip() -> None:
    rec = FileRecord(16, 5, 123, -7, OID)
    data = pack_header(MAGIC_FILES) + pack_file_record(rec)
    check_header(data, MAGIC_FILES, FILE_RECORD.size)
    assert unpack_file_record(data, 0) == rec


@pytest.mark.parametrize(
    "rec",
    [
        FileRecord(2**32, 1, 0, 0, OID),
        FileRecord(16, 2**16, 0, 0, OID),
        FileRecord(16, 1, -1, 0, OID),
        FileRecord(16, 1, 0, 2**63, OID),
        FileRecord(16, 1, 0, 0, b"short"),
    ],
)
def test_writer_refuses_overflow(rec: FileRecord) -> None:
    with pytest.raises(IndexOverflowError):
        pack_file_record(rec)


@pytest.mark.parametrize(
    "entry",
    [
        LookupEntry(2**64, 16, 1, 1),
        LookupEntry(1, 16, 0, 1),
        LookupEntry(1, 16, 2**32, 1),
        LookupEntry(1, 16, 1, 2**32),
    ],
)
def test_lookup_refuses_overflow(entry: LookupEntry) -> None:
    with pytest.raises(IndexOverflowError):
        pack_lookup(entry)


def test_lookup_round_trip() -> None:
    entry = LookupEntry(0xABCDEF, 16, 3, 4)
    data = pack_header(MAGIC_LOOKUP) + pack_lookup(entry)
    assert unpack_lookup(data, 0) == entry


def test_header_checks() -> None:
    with pytest.raises(CorruptIndexError, match="shorter"):
        check_header(b"TRG", MAGIC_FILES)
    with pytest.raises(CorruptIndexError, match="bad magic"):
        check_header(pack_header(MAGIC_LOOKUP), MAGIC_FILES)
    wrong_version = MAGIC_FILES + (2).to_bytes(4, "little") + bytes(4)
    with pytest.raises(CorruptIndexError, match="format version 2"):
        check_header(wrong_version, MAGIC_FILES)
    with pytest.raises(CorruptIndexError, match="whole records"):
        check_header(pack_header(MAGIC_FILES) + b"x", MAGIC_FILES, FILE_RECORD.size)


def test_structural_checks() -> None:
    with pytest.raises(CorruptIndexError):
        check_path_slice(FileRecord(8, 2, 0, 0, OID), 100)  # inside the header
    with pytest.raises(CorruptIndexError):
        check_path_slice(FileRecord(90, 20, 0, 0, OID), 100)  # past the end
    check_path_slice(FileRecord(16, 84, 0, 0, OID), 100)
    with pytest.raises(CorruptIndexError):
        check_lookup_entry(LookupEntry(1, 8, 1, 1), 100, 5)
    with pytest.raises(CorruptIndexError):
        check_lookup_entry(LookupEntry(1, 99, 1, 2), 100, 5)
    with pytest.raises(CorruptIndexError):
        check_lookup_entry(LookupEntry(1, 16, 6, 6), 100, 5)
    with pytest.raises(CorruptIndexError):
        check_lookup_entry(LookupEntry(1, 16, 3, 2), 100, 5)
    check_lookup_entry(LookupEntry(1, 16, 5, 84), 100, 5)
