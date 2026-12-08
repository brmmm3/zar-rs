# Contributing

Thanks for considering a contribution to ZAR.

## Getting started

ZAR is a Cargo workspace containing the archive library, command-line and
desktop applications, language bindings, and network copy tool. Install a stable
Rust toolchain, then run these commands from the repository root:

```bash
cargo build --workspace
cargo test --workspace
cargo fmt --all --check
cargo clippy --workspace --all-targets -- -D warnings
```

Some packages have additional test or build requirements. See their package
documentation before changing those components.

## What CI checks

The GitHub Actions workflows run formatting, Clippy, and workspace tests. They
also build and test the C API, Python and C# bindings, Java bindings, and the
WASI/Node.js package, and build binaries for supported platforms.
Linux CI also runs the isolated X11 drag tests under Xvfb.

The main workflow is [`ci.yml`](.github/workflows/ci.yml); packaging jobs are
defined in [`packaging.yml`](.github/workflows/packaging.yml).

### Measuring package test coverage

Run the package coverage reporter from any directory:

```bash
python3 scripts/report_test_coverage.py
```

The first Rust coverage run may take substantially longer while it installs
`llvm-tools-preview` and compiles the workspace with coverage instrumentation.
Cargo output is streamed to the terminal during this step.

It writes a per-module and per-package Markdown table to
[`doc/test-coverage.md`](doc/test-coverage.md). Rust uses `cargo-llvm-cov`;
other language packages use their available test runner and collector. The
report lists unsupported or failed measurements with reasons. It exits nonzero
if any module is unmeasured or any test/collector command fails. Install the
relevant language runtime and coverage collector before rerunning. Node's
built-in reporter provides percentages rather than line counts, so the Node
package total is an unweighted average of measured module percentages. On Linux,
C++ coverage uses matching GCC `g++` and `gcov`, an isolated instrumented
Cargo build, and the native C++ integration tests. Java coverage uses JaCoCo
with Maven and the Java 25 JDK; C# uses the test project's Coverlet collector.
C coverage builds and tests the Lua binding with GCC/gcov on Linux. Lua-language
source coverage remains unavailable until LuaCov collection is configured.
Progress and the current
external command are printed to stderr while collection runs.
If the active Python interpreter lacks `coverage.py`, the reporter installs it
into the run's temporary directory and leaves the interpreter environment unchanged.

Run the focused reporter tests with:

```bash
python3 -m unittest discover -s scripts -p 'test_report_test_coverage.py'
```

### Running the CI workflow locally

Run `python3 scripts/run_ci.py` from any directory to execute the applicable
`ci.yml` jobs and matrix entries sequentially. The script runs the release
builds even when the checkout is not tagged and puts produced artifacts in
`dist/`; it never publishes a release. Existing files in `dist/` are not
cleaned, so remove or move old artifacts separately when a clean output is
needed.

If formatting or Clippy checks fail, the local runner applies available fixes
to the working tree (including dirty or staged files) and reruns the failing
check. The job still fails if the fix or recheck fails. Review the resulting
changes before committing.

The script runs jobs on the current operating system and CPU architecture,
including the C++, Go, and C# bindings where their native toolchains are
supported, release-mode binding builds, the Ruff, rumdl, and zizmor checks, and
the matching Linux musl build. Other matrix entries are explicitly reported as
skipped; run the script on each CI host to cover the full matrix.
The Go tests build the C library in `target/debug`, matching the wrapper's
configured cgo linker and runtime search paths.
The Lua job requires its [dependencies](bindings/luazarlib/README.md#requirements-and-build).
The isolated X11 tests require the separate Xvfb command above.
GitHub checkout, artifact reuse, uploads, and publication are not performed.
Linux wheels are built on the host rather than in the CI manylinux container,
so their portability may differ. Cross-host job dependencies cannot be enforced
locally; run the Linux checks before packaging on other hosts.

Install the stable Rust toolchain beforehand. The runner installs missing
`rustfmt`/`clippy` components and Rust targets as needed. On Linux it installs
supported build tools through the system package manager; on Windows it prefers
Chocolatey and falls back to `winget` for supported tools. It installs
`maturin`, `rumdl`, and
`zizmor` with Cargo and Ruff with pip. Windows binary builds use `cargo-xwin`;
the runner installs it along with Clang/LLVM when needed. These installs may
require administrator privileges or `sudo`. Pass `--no-install` to disable
automatic setup.

Python wheels are built in release mode for CPython 3.11 through 3.15. Linux
Python test matrix versions are provisioned with pyenv, including
free-threaded builds, and each temporary test environment installs `pytest>=8`.
Windows wheel builds use the Python launcher and install missing versions with
Chocolatey, falling back to `winget`. Select a specific interpreter with, for
example, `--python 3.14t=/path/to/python`. Other versioned runtimes, including
Node.js 22 must be installed separately. The WASI Node package must
already have its dependencies installed with `npm ci --include=optional`.
Missing prerequisites fail the affected job and are listed in the summary; jobs
blocked by failed dependencies are skipped. Any failed job gives the script a
nonzero exit status.

## Updating the project version

Use Python 3.11 or newer to preview and update the package versions:

```bash
python3 scripts/update_version.py --dry-run 0.15.1
python3 scripts/update_version.py 0.15.1
```

Replace `0.15.1` with the desired stable `MAJOR.MINOR.PATCH` version. Release
history and download checksums are not changed. After publishing the new
release assets, update the Scoop and Chocolatey checksums with
`python3 scripts/update_checksums.py 0.15.1` before publishing those packages.

## Pull requests

1. Open an issue first for larger changes so the design can be discussed.
2. Keep pull requests focused — one topic per pull request.
3. Add or update tests and documentation alongside behavior or API changes.
4. Add a suitable entry under `## Unreleased` in the root
   [`CHANGELOG.md`](CHANGELOG.md) for user-visible changes.
5. Run the relevant checks from “Getting started” before opening a pull request.

## Documentation map

| Path | Contents |
|---|---|
| [`README.md`](README.md) | Project overview, features, and workspace build instructions |
| [`doc/`](doc/) | Archive format, library developer guide, and benchmark reports |
| [`zarlib-cli/README.md`](zarlib-cli/README.md), [`zarlib-gui/README.md`](zarlib-gui/README.md) | CLI and desktop application |
| [`zarlib/`](zarlib/) | Core archive library |
| [`bindings/pyzarlib/README.md`](bindings/pyzarlib/README.md), [`bindings/czarlib/README.md`](bindings/czarlib/README.md), [`bindings/cxxzarlib/README.md`](bindings/cxxzarlib/README.md), [`bindings/gozarlib/README.md`](bindings/gozarlib/README.md), [`bindings/luazarlib/README.md`](bindings/luazarlib/README.md) | Python, C, C++, Go, and Lua bindings |
| [`bindings/jzarlib-jni/README.md`](bindings/jzarlib-jni/README.md), [`bindings/jzarlib-ffm/README.md`](bindings/jzarlib-ffm/README.md), [`bindings/csharpzarlib/README.md`](bindings/csharpzarlib/README.md) | Java and C# bindings |
| [`bindings/wasizarlib/README.md`](bindings/wasizarlib/README.md), [`bindings/wasizarlib/nodejs/README.md`](bindings/wasizarlib/nodejs/README.md) | WASI component and Node.js package |
| [`apps/zcopy/README.md`](apps/zcopy/README.md) | Network copy tool |
| [`zarmount/README.md`](zarmount/README.md) | Linux read-only FUSE mount |
| [`packaging/README.md`](packaging/README.md) | Platform packaging |

## Reporting bugs

Include your operating system and architecture, Rust or relevant runtime
version, the affected package or command, and a minimal reproduction. Include
the exact command and error output when possible. For performance reports,
include the input, environment, and steps needed to reproduce the measurement.

## License

By contributing, you agree that your contributions are licensed under
`MIT OR Apache-2.0`, matching the rest of the project. See
[`LICENSE-MIT`](LICENSE-MIT) and [`LICENSE-APACHE`](LICENSE-APACHE).
