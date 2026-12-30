"""Clean Cargo artifacts and generated files from the repository."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def clear_repository(root: Path, *, dry_run: bool = False) -> None:
    if dry_run:
        print("Would run: cargo clean")
    else:
        subprocess.run(["cargo", "clean"], cwd=root, check=True)

    def raise_walk_error(error: OSError) -> None:
        raise error

    for current, dirs, _ in os.walk(root, topdown=True, onerror=raise_walk_error):
        parent = Path(current)
        for name in dirs[:]:
            path = parent / name
            if path.is_symlink():
                dirs.remove(name)
                continue
            relative = path.relative_to(root)
            parts = relative.parts
            remove = (
                name in {"__pycache__", ".pytest_cache"}
                or (
                    parts[0] == "bindings" and len(parts) > 1 and name in {"bin", "obj"}
                )
                or relative
                in {
                    Path(".build"),
                    Path(".flatpak-builder"),
                    Path(".ruff-cache"),
                    Path(".rumdl-cache"),
                    Path("apps/zar-archive-manager/.gradle"),
                    Path("apps/zar-archive-manager/build"),
                    Path("apps/zar-archive-manager/app/build"),
                    Path("apps/zar-archive-manager/app/release"),
                    Path("apps/zarlib-android-example/.gradle"),
                    Path("apps/zarlib-android-example/build"),
                    Path("apps/zarlib-android-example/app/build"),
                    Path("apps/zarlib-android-example/app/release"),
                    Path("bindings/android/.gradle"),
                    Path("bindings/android/build"),
                    Path("bindings/luazarlib/build"),
                    Path("bindings/pyzarlib/dist"),
                    Path("bindings/target"),
                    Path("bindings/jzarlib-ffm/target"),
                    Path("bindings/jzarlib-jni/target"),
                    Path("bindings/wasizarlib/nodejs/dist"),
                    Path("bindings/wasizarlib/nodejs/node_modules"),
                    Path("fuzz/artifacts"),
                    Path("fuzz/corpus"),
                    Path("fuzz/target"),
                    Path("jzarlib-ffm"),
                    Path("jzarlib-jni"),
                    Path("vendor/eframe/target"),
                    Path("vendor/lzma-turbo/target"),
                    Path("vendor/zip/target"),
                    Path("builddir"),
                    Path("dist"),
                    Path("testresults"),
                    Path("tmpdata"),
                    Path("userdata"),
                    Path("target"),
                }
            )
            if remove:
                print(
                    f"{'Would remove' if dry_run else 'Removing'}: {relative.as_posix()}"
                )
                try:
                    if not dry_run:
                        shutil.rmtree(path)
                    dirs.remove(name)
                except Exception as e:
                    print(f"Failed to remove {relative.as_posix()}: {e}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="show what would be cleaned"
    )
    args = parser.parse_args(argv)
    clear_repository(ROOT, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
