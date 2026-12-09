"""Command-line interface for the authenticated zarserver client."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Optional, Union

from .client import Client, Config, archive_passwords, read_password_file
from .transfers import build_upload_archive, download_archive, upload_archive

_OPERATION_ID = re.compile(r"[0-9a-f]{32}\Z")
_INTEGER = re.compile(r"[+-]?[0-9]+\Z")
_FLOAT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")


def _selection(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--namespace", required=True, choices=("public", "user"))
    parser.add_argument("--archive")
    parser.add_argument("--from", dest="from_commit")
    parser.add_argument("--to", dest="to_commit")
    parser.add_argument("--last-name")
    parser.add_argument("--commit-name", dest="commit_names", action="append", default=[])
    parser.add_argument("--archive-password-file", type=Path)
    parser.add_argument("--password-for", action="append", default=[], metavar="COMMIT_ID=FILE")


def _operation_id(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--operation-id", required=True)


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Access ZAR archives over authenticated TLS")
    parser.add_argument("--config", type=Path, default=Path("zarclient.json"))
    parser.add_argument("--address")
    parser.add_argument("--tls-ca", type=Path)
    parser.add_argument("--tls-server-name")
    parser.add_argument("--username")
    parser.add_argument("--password-file", type=Path)
    parser.add_argument("--timeout-seconds", type=int)
    parser.add_argument("--retry-count", type=int)
    parser.add_argument("--retry-delay-ms", type=int)
    subcommands = parser.add_subparsers(dest="command", required=True)

    subcommands.add_parser("info")

    archives = subcommands.add_parser("list-archives")
    archives.add_argument("--namespace", required=True, choices=("public", "user"))

    commits = subcommands.add_parser("list-commits")
    commits.add_argument("--namespace", required=True, choices=("public", "user"))
    commits.add_argument("--archive")

    entries = subcommands.add_parser("list-entries")
    _selection(entries)
    entries.add_argument("--pattern", dest="patterns", action="append", default=[])

    metadata = subcommands.add_parser("read-metadata")
    _selection(metadata)

    download = subcommands.add_parser("download")
    _selection(download)
    download.add_argument("--pattern", dest="patterns", action="append", default=[])
    download.add_argument("--include-metadata", "--metadata", action="store_true")
    download.add_argument("--destination", type=Path, required=True)
    download.add_argument("--directory", action="store_true")
    download.add_argument("--overwrite", action="store_true")
    download.add_argument("--append", action="store_true")
    download.add_argument("--new-commit-name")
    download.add_argument("--new-commit-description")
    download.add_argument("--new-commit-password-file", type=Path)
    download.add_argument("--local-archive-password-file", type=Path)
    download.add_argument("--local-password-for", action="append", default=[], metavar="COMMIT_ID=FILE")

    upload = subcommands.add_parser("upload", aliases=["upload-archive"])
    upload.add_argument("--namespace", required=True, choices=("public", "user"))
    upload.add_argument("--archive")
    upload.add_argument("--source", type=Path, required=True)
    _operation_id(upload)
    upload.add_argument("--include-metadata", action="store_true")
    upload.add_argument("--append", action="store_true")
    upload.add_argument("--pattern", dest="patterns", action="append", default=[])
    upload.add_argument("--commit-name")
    upload.add_argument("--commit-description")
    upload.add_argument("--new-commit-password-file", type=Path)
    upload.add_argument("--archive-password-file", type=Path)
    upload.add_argument("--password-for", action="append", default=[], metavar="COMMIT_ID=FILE")

    delete_archive = subcommands.add_parser("delete-archive")
    delete_archive.add_argument("--namespace", required=True, choices=("public", "user"))
    delete_archive.add_argument("--archive")
    _operation_id(delete_archive)
    delete_archive.add_argument("--yes", action="store_true", required=True)

    rename_archive = subcommands.add_parser("rename-archive")
    rename_archive.add_argument("--namespace", required=True, choices=("public", "user"))
    rename_archive.add_argument("--archive")
    rename_archive.add_argument("--destination", required=True)
    _operation_id(rename_archive)
    rename_archive.add_argument("--yes", action="store_true", required=True)

    delete_entries = subcommands.add_parser("delete-entries")
    delete_entries.add_argument("--namespace", required=True, choices=("public", "user"))
    delete_entries.add_argument("--archive")
    _operation_id(delete_entries)
    delete_entries.add_argument("--path", dest="paths", action="append", required=True)
    delete_entries.add_argument("--archive-password-file", type=Path)
    delete_entries.add_argument("--password-for", action="append", default=[], metavar="COMMIT_ID=FILE")
    delete_entries.add_argument("--new-commit-password-file", type=Path)
    delete_entries.add_argument("--yes", action="store_true", required=True)

    rename_entry = subcommands.add_parser("rename-entry")
    rename_entry.add_argument("--namespace", required=True, choices=("public", "user"))
    rename_entry.add_argument("--archive")
    _operation_id(rename_entry)
    rename_entry.add_argument("--from", dest="from_path", required=True)
    rename_entry.add_argument("--to", dest="to_path", required=True)
    rename_entry.add_argument("--archive-password-file", type=Path)
    rename_entry.add_argument("--password-for", action="append", default=[], metavar="COMMIT_ID=FILE")
    rename_entry.add_argument("--new-commit-password-file", type=Path)
    rename_entry.add_argument("--yes", action="store_true", required=True)

    update_metadata = subcommands.add_parser("update-metadata")
    update_metadata.add_argument("--namespace", required=True, choices=("public", "user"))
    update_metadata.add_argument("--archive")
    _operation_id(update_metadata)
    update_metadata.add_argument("--set", dest="set_values", action="append", default=[], metavar="KEY=VALUE")
    update_metadata.add_argument("--set-string", action="append", default=[], metavar="KEY=VALUE")
    update_metadata.add_argument("--remove", action="append", default=[], metavar="KEY")
    update_metadata.add_argument("--archive-password-file", type=Path)
    update_metadata.add_argument("--password-for", action="append", default=[], metavar="COMMIT_ID=FILE")
    update_metadata.add_argument("--new-commit-password-file", type=Path)
    update_metadata.add_argument("--yes", action="store_true", required=True)

    details = subcommands.add_parser("update-commit-details")
    details.add_argument("--namespace", required=True, choices=("public", "user"))
    details.add_argument("--archive")
    _operation_id(details)
    details.add_argument("--commit-id", required=True)
    details.add_argument("--name")
    details.add_argument("--description")
    details.add_argument("--clear-name", action="store_true")
    details.add_argument("--clear-description", action="store_true")
    details.add_argument("--archive-password-file", type=Path)
    details.add_argument("--password-for", action="append", default=[], metavar="COMMIT_ID=FILE")
    details.add_argument("--yes", action="store_true", required=True)

    remove_commits = subcommands.add_parser("remove-commits")
    remove_commits.add_argument("--namespace", required=True, choices=("public", "user"))
    remove_commits.add_argument("--archive")
    _operation_id(remove_commits)
    remove_commits.add_argument("--commit-id", dest="commit_ids", action="append", required=True)
    remove_commits.add_argument("--archive-password-file", type=Path)
    remove_commits.add_argument("--password-for", action="append", default=[], metavar="COMMIT_ID=FILE")
    remove_commits.add_argument("--yes", action="store_true", required=True)

    join_commits = subcommands.add_parser("join-commits")
    join_commits.add_argument("--namespace", required=True, choices=("public", "user"))
    join_commits.add_argument("--archive")
    _operation_id(join_commits)
    join_commits.add_argument("--from", dest="from_commit", required=True)
    join_commits.add_argument("--to", dest="to_commit", required=True)
    join_commits.add_argument("--archive-password-file", type=Path)
    join_commits.add_argument("--password-for", action="append", default=[], metavar="COMMIT_ID=FILE")
    join_commits.add_argument("--new-commit-password-file", type=Path)
    join_commits.add_argument("--yes", action="store_true", required=True)

    encryption = subcommands.add_parser("change-encryption")
    encryption.add_argument("--namespace", required=True, choices=("public", "user"))
    encryption.add_argument("--archive")
    _operation_id(encryption)
    encryption.add_argument("--from", dest="from_commit", required=True)
    encryption.add_argument("--to", dest="to_commit", required=True)
    encryption.add_argument("--mode", choices=("encrypt", "reencrypt", "decrypt"), required=True)
    encryption.add_argument("--archive-password-file", type=Path)
    encryption.add_argument("--password-for", action="append", default=[], metavar="COMMIT_ID=FILE")
    encryption.add_argument("--new-commit-password-file", type=Path)
    encryption.add_argument("--yes", action="store_true", required=True)

    status = subcommands.add_parser("operation-status")
    status.add_argument("--operation-id", required=True)
    return parser


def _metadata_value(value: str) -> Union[str, int, float]:
    if _INTEGER.fullmatch(value):
        try:
            integer = int(value)
        except ValueError:
            integer = None
        if integer is not None and -(1 << 63) <= integer < (1 << 63):
            return integer
    if _FLOAT.fullmatch(value):
        floating = float(value)
        if math.isfinite(floating):
            return floating
    return value


def _check_operation_id(value: str) -> None:
    if not _OPERATION_ID.fullmatch(value):
        raise ValueError("operation ID must be 32 lowercase hexadecimal characters")


def _validate_args(args: argparse.Namespace) -> None:
    if hasattr(args, "operation_id"):
        _check_operation_id(args.operation_id)
    if args.command in ("list-entries", "read-metadata", "download"):
        if (args.from_commit is not None or args.to_commit is not None) and (
            args.last_name is not None or args.commit_names
        ):
            raise ValueError("commit ranges cannot be combined with commit-name selectors")
        if args.last_name is not None and args.commit_names:
            raise ValueError("--last-name cannot be combined with --commit-name")
    if args.command == "download":
        if args.overwrite and not args.directory:
            raise ValueError("--overwrite requires --directory")
        if args.directory and (
            args.include_metadata
            or args.append
            or args.new_commit_name is not None
            or args.new_commit_description is not None
            or args.new_commit_password_file is not None
            or args.local_archive_password_file is not None
            or args.local_password_for
        ):
            raise ValueError("archive-specific download options cannot be used with --directory")
        if (
            args.local_archive_password_file is not None or args.local_password_for
        ) and args.new_commit_password_file is None:
            raise ValueError("local archive passwords require --new-commit-password-file")
    elif args.command in ("upload", "upload-archive"):
        if args.archive_password_file is not None or args.password_for:
            if not args.append or args.new_commit_password_file is None:
                raise ValueError(
                    "archive passwords require --append and --new-commit-password-file"
                )
    elif args.command in ("delete-entries", "rename-entry", "update-metadata", "join-commits"):
        if args.archive_password_file is not None or args.password_for:
            if args.new_commit_password_file is None:
                raise ValueError("archive passwords require --new-commit-password-file")
    elif args.command == "change-encryption":
        if args.mode == "decrypt" and args.new_commit_password_file is not None:
            raise ValueError("decryption does not accept a new password")
        if args.mode != "decrypt" and args.new_commit_password_file is None:
            raise ValueError("a new password file is required for encryption")
    elif args.command == "update-commit-details":
        if args.name is not None and args.clear_name:
            raise ValueError("--name conflicts with --clear-name")
        if args.description is not None and args.clear_description:
            raise ValueError("--description conflicts with --clear-description")


def _manifest_and_passwords(
    default_file: Optional[Path], overrides: list[str]
) -> tuple[
    Optional[dict[str, Any]],
    tuple[Optional[bytearray], list[tuple[str, bytearray]]],
]:
    return archive_passwords(default_file, overrides)


def _clear_passwords(
    passwords: tuple[Optional[bytearray], list[tuple[str, bytearray]]]
) -> None:
    default, commits = passwords
    if default is not None:
        default.clear()
    for _, password in commits:
        password.clear()


def _selection_parameters(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "namespace": args.namespace,
        "archive": args.archive,
        "from": args.from_commit,
        "to": args.to_commit,
        "last_name": args.last_name,
        "commit_names": args.commit_names,
        "patterns": getattr(args, "patterns", []),
    }


def _capabilities(args: argparse.Namespace, config: Config) -> list[str]:
    command = args.command
    operation = "upload-archive" if command == "upload-archive" else command
    requested = [operation]
    if command in ("list-entries", "read-metadata", "download"):
        if args.archive_password_file is not None or args.password_for:
            requested.append("archive-passwords-v1")
    if command == "download":
        requested.extend(("block-stream-v1", "directory-download-v1"))
        if args.include_metadata:
            requested.append("download-metadata-v1")
        if config.retry_count:
            requested.append("download-resume-v1")
    elif command in ("upload", "upload-archive"):
        requested.append("block-stream-v1")
        if config.retry_count:
            requested.append("upload-resume-v1")
        if args.append:
            requested.append("append-upload-v1")
            if args.new_commit_password_file is not None:
                requested.extend(("archive-passwords-v1", "encrypted-append-upload-v1"))
        if args.commit_name is not None or args.commit_description is not None:
            requested.append("upload-commit-details-v1")
        if args.new_commit_password_file is not None:
            requested.append("encrypted-upload-v1")
            if args.include_metadata:
                requested.append("encrypted-metadata-upload-v1")
    elif command in ("delete-entries", "rename-entry", "update-metadata", "join-commits"):
        if args.new_commit_password_file is not None:
            requested.append("archive-passwords-v1")
            requested.append(
                {
                    "delete-entries": "encrypted-entries-v1",
                    "rename-entry": "encrypted-entries-v1",
                    "update-metadata": "encrypted-metadata-v1",
                    "join-commits": "encrypted-join-commits-v1",
                }[command]
            )
    elif command == "update-commit-details":
        if args.archive_password_file is not None or args.password_for:
            requested.append("archive-passwords-v1")
            requested.append("encrypted-commit-details-v1")
    elif command == "remove-commits":
        if args.archive_password_file is not None or args.password_for:
            requested.append("archive-passwords-v1")
            requested.append("encrypted-remove-commits-v1")
    elif command == "change-encryption":
        requested.append("archive-passwords-v1")
    return list(dict.fromkeys(requested))


def _request_with_passwords(
    client: Client,
    operation: str,
    parameters: dict[str, Any],
    default_file: Optional[Path],
    overrides: list[str],
    *,
    force_exchange: bool = False,
    new_password_file: Optional[Path] = None,
) -> Any:
    manifest, passwords = _manifest_and_passwords(default_file, overrides)
    new_password = None
    try:
        if new_password_file is not None:
            new_password = read_password_file(new_password_file)
        if "passwords" in parameters or force_exchange:
            parameters["passwords"] = manifest
        elif manifest is not None:
            parameters["passwords"] = manifest
        return client.request(
            operation,
            parameters,
            passwords=passwords if manifest is not None or force_exchange else None,
            new_password=new_password,
            password_exchange=force_exchange,
        )
    finally:
        if new_password is not None:
            new_password.clear()
        _clear_passwords(passwords)


def _run_command(client: Client, config: Config, args: argparse.Namespace) -> Any:
    command = args.command
    if command == "info":
        return client.request("info", None)
    if command == "list-archives":
        return client.request("list-archives", {"namespace": args.namespace})
    if command == "list-commits":
        return client.request(
            "list-commits", {"namespace": args.namespace, "archive": args.archive}
        )
    if command in ("list-entries", "read-metadata"):
        operation = command
        parameters = _selection_parameters(args)
        manifest, passwords = _manifest_and_passwords(
            args.archive_password_file, args.password_for
        )
        try:
            parameters["passwords"] = manifest
            return client.request(
                operation,
                parameters,
                passwords=passwords if manifest is not None else None,
            )
        finally:
            _clear_passwords(passwords)
    if command == "download":
        manifest, passwords = _manifest_and_passwords(
            args.archive_password_file, args.password_for
        )
        parameters = _selection_parameters(args)
        parameters["include_metadata"] = args.include_metadata
        try:
            download_archive(
                client,
                config,
                parameters,
                passwords,
                args.destination,
                directory=args.directory,
                overwrite=args.overwrite,
                append=args.append,
                commit_name=args.new_commit_name,
                commit_description=args.new_commit_description,
                new_password_file=args.new_commit_password_file,
                local_archive_password_file=args.local_archive_password_file,
                local_password_for=args.local_password_for,
            )
        except Exception:
            _clear_passwords(passwords)
            raise
        return {"status": "downloaded", "destination": str(args.destination)}
    if command in ("upload", "upload-archive"):
        _check_operation_id(args.operation_id)
        payload = build_upload_archive(args.source, args.patterns, args.include_metadata)
        result = upload_archive(
            client,
            config,
            args.namespace,
            args.archive,
            args.operation_id,
            payload,
            include_metadata=args.include_metadata,
            append=args.append,
            commit_name=args.commit_name,
            commit_description=args.commit_description,
            new_password_file=args.new_commit_password_file,
            archive_password_file=args.archive_password_file,
            password_for=args.password_for,
        )
        return result
    if command == "delete-archive":
        _check_operation_id(args.operation_id)
        return client.request(
            "delete-archive",
            {
                "namespace": args.namespace,
                "archive": args.archive,
                "operation_id": args.operation_id,
            },
        )
    if command == "rename-archive":
        _check_operation_id(args.operation_id)
        return client.request(
            "rename-archive",
            {
                "namespace": args.namespace,
                "archive": args.archive,
                "destination": args.destination,
                "operation_id": args.operation_id,
            },
        )
    if command in ("delete-entries", "rename-entry", "update-metadata", "join-commits"):
        _check_operation_id(args.operation_id)
        if command == "delete-entries":
            parameters = {
                "namespace": args.namespace,
                "archive": args.archive,
                "operation_id": args.operation_id,
                "paths": args.paths,
            }
        elif command == "rename-entry":
            parameters = {
                "namespace": args.namespace,
                "archive": args.archive,
                "operation_id": args.operation_id,
                "from": args.from_path,
                "to": args.to_path,
            }
        elif command == "update-metadata":
            assignments = []
            for value in args.set_values:
                key, separator, metadata = value.partition("=")
                if not separator:
                    raise ValueError("metadata assignments must use KEY=VALUE")
                assignments.append({"key": key, "value": _metadata_value(metadata)})
            for value in args.set_string:
                key, separator, metadata = value.partition("=")
                if not separator:
                    raise ValueError("metadata assignments must use KEY=VALUE")
                assignments.append({"key": key, "value": metadata})
            if not assignments and not args.remove:
                raise ValueError("at least one metadata change is required")
            parameters = {
                "namespace": args.namespace,
                "archive": args.archive,
                "operation_id": args.operation_id,
                "set": assignments,
                "remove": args.remove,
            }
        else:
            parameters = {
                "namespace": args.namespace,
                "archive": args.archive,
                "operation_id": args.operation_id,
                "from": args.from_commit,
                "to": args.to_commit,
            }
        encrypted = args.new_commit_password_file is not None
        if encrypted:
            operation = {
                "delete-entries": "delete-entries-encrypted",
                "rename-entry": "rename-entry-encrypted",
                "update-metadata": "update-metadata-encrypted",
                "join-commits": "join-commits-encrypted",
            }[command]
            return _request_with_passwords(
                client,
                operation,
                parameters,
                args.archive_password_file,
                args.password_for,
                force_exchange=True,
                new_password_file=args.new_commit_password_file,
            )
        return client.request(
            {
                "delete-entries": "delete-entries",
                "rename-entry": "rename-entry",
                "update-metadata": "update-metadata",
                "join-commits": "join-commits",
            }[command],
            parameters,
        )
    if command == "update-commit-details":
        _check_operation_id(args.operation_id)
        if args.name is None and args.description is None and not args.clear_name and not args.clear_description:
            raise ValueError("at least one commit detail change is required")
        return _request_with_passwords(
            client,
            "update-commit-details",
            {
                "namespace": args.namespace,
                "archive": args.archive,
                "operation_id": args.operation_id,
                "commit_id": args.commit_id,
                "name": args.name,
                "description": args.description,
                "clear_name": args.clear_name,
                "clear_description": args.clear_description,
            },
            args.archive_password_file,
            args.password_for,
        )
    if command == "remove-commits":
        _check_operation_id(args.operation_id)
        return _request_with_passwords(
            client,
            "remove-commits",
            {
                "namespace": args.namespace,
                "archive": args.archive,
                "operation_id": args.operation_id,
                "commit_ids": args.commit_ids,
            },
            args.archive_password_file,
            args.password_for,
        )
    if command == "change-encryption":
        _check_operation_id(args.operation_id)
        if args.mode != "decrypt" and args.new_commit_password_file is None:
            raise ValueError("a new password file is required for encryption")
        if args.mode == "decrypt" and args.new_commit_password_file is not None:
            raise ValueError("decryption does not accept a new password")
        return _request_with_passwords(
            client,
            "change-encryption",
            {
                "namespace": args.namespace,
                "archive": args.archive,
                "operation_id": args.operation_id,
                "from": args.from_commit,
                "to": args.to_commit,
                "mode": args.mode,
                "passwords": None,
            },
            args.archive_password_file,
            args.password_for,
            force_exchange=True,
            new_password_file=args.new_commit_password_file,
        )
    if command == "operation-status":
        _check_operation_id(args.operation_id)
        return client.request("operation-status", {"operation_id": args.operation_id})
    raise ValueError(f"unsupported command: {command}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = create_parser()
    args = parser.parse_args(argv)
    overrides: dict[str, Any] = {
        "address": args.address,
        "tls_ca": str(args.tls_ca) if args.tls_ca is not None else None,
        "tls_server_name": args.tls_server_name,
        "username": args.username,
        "password_file": str(args.password_file) if args.password_file is not None else None,
        "timeout_seconds": args.timeout_seconds,
        "retry_count": args.retry_count,
        "retry_delay_ms": args.retry_delay_ms,
    }
    try:
        _validate_args(args)
        config = Config.load(args.config, overrides)
        capabilities = _capabilities(args, config)
        with Client.connect(config) as client:
            client.negotiate(capabilities)
            result = _run_command(client, config, args)
        if result is not None:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except Exception as error:
        print(f"pyzarclient: {error}", file=sys.stderr)
        return 1

