"""Python bindings for ZAR archive operations."""

from ._pyzarlib import (
    CompressedStream,
    add_archive,
    check_archive,
    change_encryption_for_commits,
    combine_archives,
    create_archive,
    create_archive_from_streams,
    create_overlay_archive,
    cross_commit_references,
    decrypt_archive_commits,
    diff_archive,
    encrypt_archive_commits,
    extract_archive,
    extract_archive_to_memory,
    extract_file_to_stream,
    grep_archive,
    info_archive,
    join_archive,
    list_archive,
    list_archive_with_overlay,
    remove_archive,
    remove_archive_commits,
    remove_overlay_entries,
    rename_archive_entries,
    read_custom_metadata,
    receive_recoverable_stream,
    send_recoverable_stream,
    save_overlay_archive,
    undo_archive,
    update_custom_metadata,
    update_commit_details,
)

__all__ = [
    "CompressedStream",
    "add_archive",
    "check_archive",
    "change_encryption_for_commits",
    "combine_archives",
    "create_archive",
    "create_archive_from_streams",
    "create_overlay_archive",
    "cross_commit_references",
    "decrypt_archive_commits",
    "diff_archive",
    "encrypt_archive_commits",
    "extract_archive",
    "extract_archive_to_memory",
    "extract_file_to_stream",
    "grep_archive",
    "info_archive",
    "join_archive",
    "list_archive",
    "list_archive_with_overlay",
    "remove_archive",
    "remove_archive_commits",
    "remove_overlay_entries",
    "rename_archive_entries",
    "read_custom_metadata",
    "receive_recoverable_stream",
    "send_recoverable_stream",
    "save_overlay_archive",
    "undo_archive",
    "update_custom_metadata",
    "update_commit_details",
    "add_overlay",
    "read_custom_metadata_with_overlay",
    "update_overlay_custom_metadata",
]


def add_overlay(base, overlay, paths, **options):
    return add_archive(overlay, paths, base=base, **options)


def read_custom_metadata_with_overlay(base, overlay):
    return read_custom_metadata(overlay, base=base)


def update_overlay_custom_metadata(base, overlay, *, set=None, remove=None):
    return update_custom_metadata(overlay, base=base, set=set, remove=remove)
