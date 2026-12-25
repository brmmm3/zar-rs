#!/usr/bin/env python3
"""Merge the packaged ZAR actions into the current user's Thunar config."""

import os
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


LEGACY_COMMANDS = {
    "2026061001": "zarg --context create -- %F",
    "2026061004": "zarg --context open -- %F",
    "2026061005": "zarg --context extract-here -- %F",
    "2026061006": "zarg --context extract-to -- %F",
    "2026061007": "zarg --context convert-to-zar -- %F",
    "2026061009": "zarmount --ask %f",
}
DEPRECATED_ACTION_COMMANDS = {
    "2026061010": {
        "zarg --context convert-to-zar -- %F",
        "zarg-context zarg zarmount convert-to-zar %F",
    }
}


def merge_actions(existing: ET.Element, incoming: ET.Element) -> None:
    for action in list(existing.findall("action")):
        identity = action.findtext("unique-id")
        if action.findtext("command") in DEPRECATED_ACTION_COMMANDS.get(identity, set()):
            existing.remove(action)

    installed = {
        node.findtext("unique-id"): node for node in existing.findall("action")
    }
    for action in incoming.findall("action"):
        identity = action.findtext("unique-id")
        previous = installed.get(identity)
        if previous is None:
            existing.append(action)
            installed[identity] = action
        elif (command := previous.find("command")) is not None and command.text in {
            action.findtext("command"),
            LEGACY_COMMANDS.get(identity),
        }:
            command.text = action.findtext("command")
            name = previous.find("name")
            if name is not None:
                name.text = action.findtext("name")
            patterns = previous.find("patterns")
            if patterns is not None and patterns.text in ("*.zar", "*"):
                patterns.text = action.findtext("patterns")


def main() -> None:
    source = Path(__file__).resolve().parent.parent / "share/zar-rs/thunar-uca.xml"
    target = Path.home() / ".config/Thunar/uca.xml"
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    incoming = ET.parse(source).getroot()
    if target.exists():
        existing = ET.parse(target, parser=parser).getroot()
        if existing.tag != "actions":
            raise ValueError(f"Unexpected Thunar action root in {target}")
    else:
        existing = ET.Element("actions")

    merge_actions(existing, incoming)

    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix="uca.", suffix=".xml", dir=target.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as output:
            ET.ElementTree(existing).write(
                output, encoding="utf-8", xml_declaration=True
            )
        os.replace(temporary_name, target)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    print(f"Installed ZAR actions in {target}")


if __name__ == "__main__":
    main()
