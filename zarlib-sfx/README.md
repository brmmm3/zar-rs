# Minimal ZAR SFX stub

`zarc-sfx` is a small, native-ZAR-only self-extracting stub. It does not enable
`zarlib`'s `foreign-archives` feature and accepts no positional archive path:
the only input is the ZAR embedded in the executable itself.

## Build

```sh
cargo build -p zarc-sfx
cargo build --release -p zarc-sfx
```

The binary is written as `target/debug/zarc-sfx` or
`target/release/zarc-sfx` (`zarc-sfx.exe` on Windows). When `zarc` creates an
SFX file, it prefers a `zarc-sfx` binary beside the running `zarc` and falls
back to the full `zarc` executable when no minimal stub is installed.

To select a stub explicitly, including a stub for another OS/CPU target:

```sh
zarc sfx backup.zar package --sfx-stub target/release/zarc-sfx
zarc create --self-extracting --sfx-stub target/release/zarc-sfx package docs/
```

## Commands

Commands are case-insensitive and support the usual `zarc` aliases:

```sh
./package                 # extract (default)
./package Extract --output ./unpacked
./package Info
./package List
./package e --overwrite --output ./unpacked
./package i
./package l
```

- `extract` (`e`, `x`): extracts the embedded ZAR with path, symlink, collision,
  existing-file, frame, and resource-limit checks. Supports output, overwrite,
  commit selection, dry-run, metadata, symlink, device, and checksum options.
- `info` (`i`): prints commit sizes, compression ratios, encryption details,
  names, descriptions, and cross-commit reference counts.
- `list` (`l`): prints files, directories, links, and special entries.

All commands accept `--password`, `--password-stdin`, and repeatable
`--password-for COMMIT_ID`. Extraction requires every commit to be unlocked.
Run `./package --help` for the supported option subset. Other `zarc` commands
and foreign archive formats are intentionally not included.

## Test

```sh
cargo test -p zarc-sfx
```

The integration tests build SFX files with this stub and execute plain and
encrypted `Info`, `List`, and `Extract` commands.
