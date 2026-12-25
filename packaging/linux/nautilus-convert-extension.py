#!/usr/bin/env python3
"""Show conversion actions only for compatible Nautilus selections."""

import subprocess
from pathlib import Path

import gi

try:
    gi.require_version("Nautilus", "4.0")
except ValueError:
    gi.require_version("Nautilus", "3.0")

from gi.repository import GObject, Nautilus


SUPPORTED_EXTENSIONS = frozenset(
    {
        ".zip",
        ".7z",
        ".rar",
        ".iso",
        ".tar",
        ".tgz",
        ".gz",
        ".tbz2",
        ".bz2",
        ".txz",
        ".xz",
        ".tzst",
        ".zst",
    }
)
EXPORT_ACTIONS = (
    ("Zip", "Convert to - zip Archive", "zip", "export-zip"),
    ("7z", "Convert to - 7z Archive", "7z", "export-7z"),
    ("TarGz", "Convert to - tar.gz Archive", "tar.gz", "export-tar-gz"),
    ("TarXz", "Convert to - tar.xz Archive", "tar.xz", "export-tar-xz"),
    ("Rar", "Convert to - rar Archive", "rar", "export-rar"),
)


class ConvertToZarMenuProvider(GObject.GObject, Nautilus.MenuProvider):
    def get_file_items(self, *args):
        files = args[-1] if args else []
        if not files:
            return []

        paths = []
        zar_only = True
        convertible_only = True
        for file_info in files:
            if file_info.is_directory():
                return []
            path = file_info.get_location().get_path()
            if path is None:
                return []
            suffix = Path(path).suffix.lower()
            paths.append(path)
            zar_only = zar_only and suffix == ".zar"
            convertible_only = (
                convertible_only and suffix in SUPPORTED_EXTENSIONS
            )

        if zar_only:
            items = []
            for identifier, label, archive_format, action in EXPORT_ACTIONS:
                item = Nautilus.MenuItem(
                    name=f"ZarRs::Export{identifier}",
                    label=label,
                    tip=f"Export each selected ZAR archive to {archive_format}",
                )
                item.connect("activate", self._export_files, paths, action)
                items.append(item)
            return items

        if not convertible_only:
            return []
        item = Nautilus.MenuItem(
            name="ZarRs::ConvertToZar",
            label="Convert to ZAR",
            tip="Convert selected supported archive files to ZAR",
        )
        item.connect("activate", self._convert_files, paths)
        return [item]

    @staticmethod
    def _convert_files(_item, paths):
        subprocess.Popen(
            ["zarg", "--context", "convert-to-zar", "--", *paths],
            start_new_session=True,
        )

    @staticmethod
    def _export_files(_item, paths, action):
        for path in paths:
            subprocess.Popen(
                ["zarg", "--context", action, "--", path],
                start_new_session=True,
            )
