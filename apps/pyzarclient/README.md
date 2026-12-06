# pyzarclient

`pyzarclient` is the Python command-line client for `zarserver`. It implements
the same protocol-v1 commands as the Rust `zarclient`, using `pyzarlib` for
local archive creation, extraction, and append operations.

## Installation and configuration

Install this package and a matching `pyzarlib` release:

```sh
python -m pip install .
pyzarclient --help
```

By default the client reads `zarclient.json` in the current directory. The
file must be a JSON object with these fields:

```json
{
  "address": "archive.example:7443",
  "tls_ca": "certificates/server-ca.pem",
  "tls_server_name": "archive.example",
  "username": "archive-user",
  "password_file": "credentials/login-password",
  "timeout_seconds": 30,
  "retry_count": 3,
  "retry_delay_ms": 100
}
```

`address`, `tls_ca`, `tls_server_name`, and `username` are required. The
password can instead be entered interactively when standard input is a
terminal. Password files contain the exact password bytes; do not add a
newline unless it is part of the password. Protect these files with
appropriate filesystem permissions. TLS certificate verification and
hostname verification are always enabled; there is no plaintext or
insecure-certificate mode.

Global connection options (`--address`, `--tls-ca`, `--tls-server-name`,
`--username`, `--password-file`, `--timeout-seconds`, `--retry-count`, and
`--retry-delay-ms`) override configuration values. Use `--config FILE` to
select another configuration file. Global options go before the command.

## Commands

All commands accept the global connection options above.

```text
pyzarclient info
pyzarclient list-archives --namespace public|user
pyzarclient list-commits --namespace public|user [--archive NAME]
pyzarclient list-entries --namespace public|user [selection options]
pyzarclient read-metadata --namespace public|user [selection options]
pyzarclient download --namespace public|user --destination PATH [selection options]
pyzarclient upload --namespace public|user --source PATH --operation-id ID [options]
```

Selection options used by listing, metadata, and download commands are:

- `--archive NAME` selects an archive when the namespace contains more than
  one.
- `--from COMMIT` and `--to COMMIT` select an inclusive commit range.
- `--last-name NAME` selects a commit by name.
- Repeat `--commit-name PATTERN` to select commits by name patterns instead of
  a range.
- `--archive-password-file FILE` supplies the default archive password.
- Repeat `--password-for COMMIT_ID=FILE` to provide passwords for individual
  commits. Commit IDs are eight hexadecimal digits.

`list-entries` and `download` also accept repeatable `--pattern GLOB`
filters. `download` accepts `--include-metadata` (also `--metadata`) when
downloading an archive. Use `--directory` to extract a directory view into an
existing destination directory; `--overwrite` permits replacing existing
regular files in that view. Without `--directory`, the archive is saved as a
local `.zar` file. `--append` appends to an existing local archive. Optional
`--new-commit-name`, `--new-commit-description`, and
`--new-commit-password-file` set details or encryption for the downloaded
commit. Existing local archive passwords are provided with
`--local-archive-password-file` and repeatable `--local-password-for
COMMIT_ID=FILE`; these require `--new-commit-password-file`.

`upload` snapshots a regular file or directory into a bounded temporary
archive, then sends it through the recoverable stream protocol. Options
include `--archive NAME`, `--append`, repeatable `--pattern GLOB`,
`--include-metadata`, `--commit-name`, `--commit-description`, and
`--new-commit-password-file`. For an encrypted append, supply the existing
archive passwords with `--archive-password-file` and repeatable
`--password-for COMMIT_ID=FILE`.

Archive mutation commands require an operation ID and explicit confirmation
with `--yes`. `operation-status` is read-only and requires only its operation
ID:

```text
delete-archive       --namespace public|user [--archive NAME]
rename-archive       --namespace public|user [--archive NAME] --destination NAME
delete-entries       --namespace public|user [--archive NAME] --path PATH...
rename-entry         --namespace public|user [--archive NAME] --from PATH --to PATH
update-metadata      --namespace public|user [--archive NAME]
update-commit-details --namespace public|user [--archive NAME] --commit-id ID
remove-commits       --namespace public|user [--archive NAME] --commit-id ID...
join-commits         --namespace public|user [--archive NAME] --from ID --to ID
change-encryption    --namespace public|user [--archive NAME]
operation-status     --operation-id ID
```

`update-metadata` accepts repeatable `--set KEY=VALUE`, `--set-string
KEY=VALUE`, and `--remove KEY` options. `--set` infers signed 64-bit integers
and finite floating-point values; `--set-string` always stores a string.
`update-commit-details` accepts `--name`, `--description`, `--clear-name`, and
`--clear-description`; at least one change is required, and a field cannot be
set and cleared in the same request. Repeat `--commit-id` for
`remove-commits`. `change-encryption` uses `--from`, `--to`, and
`--mode encrypt|reencrypt|decrypt`.
Encrypted mutations that create a commit accept
`--new-commit-password-file`; provide prior commit passwords using
`--archive-password-file` and `--password-for`. Commit-range operations use
`--from` and `--to`.

Use `pyzarclient COMMAND --help` for the exact options of an individual
command. Interrupted uploads report that completion may be uncertain; query
the operation with `operation-status` before retrying with the same ID.
