#!/usr/bin/env python3
"""Show Convert to ZAR only for selected supported archive files in Nautilus."""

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


class ConvertToZarMenuProvider(GObject.GObject, Nautilus.MenuProvider):
    def get_file_items(self, *args):
        files = args[-1] if args else []
        if not files:
            return []

        paths = []
        for file_info in files:
            if file_info.is_directory():
                return []
            path = file_info.get_location().get_path()
            if path is None or Path(path).suffix.lower() not in SUPPORTED_EXTENSIONS:
                return []
            paths.append(path)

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
