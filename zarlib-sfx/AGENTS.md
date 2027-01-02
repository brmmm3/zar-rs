# AGENTS.md (zarc-sfx - minimal SFX stub)

`zarc-sfx` is the minimal self-extracting stub for native ZAR archives. It supports only `extract`, `info`, and `list`; do not add foreign archive formats or unrelated `zarc` commands.

## Build & Test Instructions
- **Check**: `cargo check -p zarc-sfx`
- **Run tests**: `cargo test -p zarc-sfx`
- **Lint**: `cargo clippy -p zarc-sfx --all-targets`
- **Format**: `cargo fmt`

## Architecture & Conventions
- SFX trailer parsing, assembly, and embedded-archive materialization belong to `zarlib::operations::sfx`; this binary is only the command/presentation layer.
- Do not enable `zarlib`'s `foreign-archives` feature. The embedded payload must be a native ZAR archive.
- Keep command parsing and output small. Shared archival validation, extraction safety, and resource limits stay in `zarlib`.
- Passwords and other secrets must use `zeroize::Zeroizing` or `PasswordSet`'s zeroizing storage.
- Test generated executables, not only parser helpers. Cover plain and encrypted `Info`, `List`, and `Extract` operations.
