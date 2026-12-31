#!/usr/bin/env python3
"""Merge packaged benchmark result archives into docs/benchmarks.html.

Every top-level .zar file in doc/benchmarks is extracted with zarc. Run and
result JSON files are converted to the existing schema-2 web payload. Matching
machine labels and dataset/result identities are merged, with the newest run winning.
If the HTML report does not exist, it is created from the current
benchmark_archivers2.py template with an empty schema-2 payload. For an existing
report, only the embedded benchmark-data script is replaced; its HTML template
and all other files are preserved. Writes are atomic and an optional backup can
be created before replacing an existing report.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from scripts import benchmark_archivers2 as benchmark
else:
    import benchmark_archivers2 as benchmark

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = ROOT / "doc" / "benchmarks"
DEFAULT_OUTPUT = ROOT / "docs" / "benchmarks.html"
DATA_PATTERN = re.compile(
    r'(<script\b[^>]*\bid="benchmark-data"[^>]*>).*?(</script>)',
    re.DOTALL,
)
PALETTE = (
    "#2563eb", "#16a34a", "#9333ea", "#ea580c", "#0891b2",
    "#4f46e5", "#0f766e", "#dc2626", "#db2777", "#65a30d",
)
OS_NAMES = ("Windows", "Ubuntu", "Debian", "Fedora", "CentOS", "Arch", "macOS", "Darwin")
MIN_TIME = dt.datetime.min.replace(tzinfo=dt.timezone.utc)


@dataclass
class RunBundle:
    machine: dict[str, object]
    testdata: dict[str, object]
    updated_at: dt.datetime
    source: Path


def normalized_machine_name(label: str) -> str:
    return label.replace(" · ", "_").replace(" ", "_")


def parse_time(value: object, fallback: dt.datetime) -> dt.datetime:
    if not isinstance(value, str) or not value:
        return fallback
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return fallback
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=fallback.tzinfo)
    return parsed


def machine_identity(machine: dict[str, object]) -> dict[str, object]:
    cpu = machine.get("cpu") or {}
    os_info = machine.get("os") or {}
    assert isinstance(cpu, dict) and isinstance(os_info, dict)
    filesystems = machine.get("filesystems") or []
    assert isinstance(filesystems, list)
    return {
        "cpu": {
            key: cpu.get(key)
            for key in ("model", "vendor", "architecture", "logical_cpus", "physical_cores")
        },
        "os": {
            key: os_info.get(key)
            for key in (
                "family", "name", "version", "kernel_name", "kernel",
                "kernel_version", "architecture",
            )
        },
        "filesystems": sorted(
            {str(entry.get("type")) for entry in filesystems if isinstance(entry, dict)},
        ),
    }


def machine_label_key(machine: dict[str, object]) -> str | None:
    label = machine.get("label")
    if not isinstance(label, str) or not label.strip():
        return None
    return normalized_machine_name(label)


def has_metadata(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip()) and value.strip().lower() != "unknown"
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


def machine_detail_score(machine: dict[str, object]) -> int:
    """Measure metadata completeness so fallback records never hide full ones."""
    identity = machine_identity(machine)
    score = 0
    for section in ("cpu", "os"):
        values = identity[section]
        assert isinstance(values, dict)
        score += sum(has_metadata(value) for value in values.values())
    cpu = machine.get("cpu") or {}
    os_info = machine.get("os") or {}
    assert isinstance(cpu, dict) and isinstance(os_info, dict)
    score += sum(
        has_metadata(cpu.get(key))
        for key in (
            "frequency", "cache", "family", "model_id", "stepping",
            "microcode", "virtualization",
        )
    )
    score += has_metadata(os_info.get("platform"))
    filesystems = machine.get("filesystems") or []
    assert isinstance(filesystems, list)
    score += sum(
        has_metadata(entry.get(key))
        for entry in filesystems
        if isinstance(entry, dict)
        for key in ("mountpoint", "device", "paths", "total_bytes", "free_bytes")
    )
    return score


def minimal_machine(stem: str) -> dict[str, object]:
    match = re.match(
        r"^(?P<cpu>.+)_(?P<os>" + "|".join(OS_NAMES) + r")_(?P<version>.+)_(?P<fs>[A-Za-z0-9]+)$",
        stem,
    )
    if match is None:
        raise ValueError(f"cannot derive machine metadata from archive name: {stem}")
    cpu_model = match.group("cpu").replace("_", " ")
    os_name = match.group("os")
    version = match.group("version").replace("_", " ")
    filesystem = match.group("fs")
    pretty_name = f"{os_name} {version}"
    label = f"{cpu_model} · {pretty_name} · {filesystem}"
    lowered = cpu_model.lower()
    architecture = (
        "x86_64" if any(value in lowered for value in ("intel64", "amd64", "x86_64"))
        else "arm64" if any(value in lowered for value in ("arm64", "aarch64"))
        else "unknown"
    )
    family = "Windows" if os_name == "Windows" else "macOS" if os_name in ("macOS", "Darwin") else "Linux"
    vendor = (
        "GenuineIntel" if "genuineintel" in lowered
        else "AuthenticAMD" if "amd" in lowered
        else None
    )
    machine: dict[str, object] = {
        "id": "",
        "label": label,
        "cpu": {
            "model": cpu_model, "vendor": vendor, "architecture": architecture,
            "logical_cpus": None, "physical_cores": None, "frequency": None,
            "cache": None, "family": None, "model_id": None, "stepping": None,
            "microcode": None, "virtualization": None,
        },
        "os": {
            "family": family, "name": os_name, "version": version,
            "pretty_name": pretty_name, "kernel_name": family, "kernel": None,
            "kernel_version": None, "architecture": architecture, "platform": None,
        },
        "filesystems": [{
            "mountpoint": "", "type": filesystem, "device": "", "paths": [],
            "total_bytes": None, "free_bytes": None,
        }],
        "testdata": [],
    }
    encoded = json.dumps(machine_identity(machine), sort_keys=True, default=str).encode()
    machine["id"] = hashlib.sha256(encoded).hexdigest()[:16]
    return machine


def machine_for_archive(path: Path, payload: dict[str, object]) -> dict[str, object]:
    machines = payload.get("machines") or []
    assert isinstance(machines, list)
    matches = [
        machine
        for machine in machines
        if isinstance(machine, dict) and machine_label_key(machine) == path.stem
    ]
    if matches:
        return copy.deepcopy(max(matches, key=machine_detail_score))
    return minimal_machine(path.stem)


def parse_run_directory(path: Path) -> tuple[str, str, bool]:
    match = re.match(r"^(plain|encrypted)-(.+)-([0-9a-f]{16})$", path.name)
    if match is None:
        raise ValueError(f"unrecognized benchmark run directory: {path.name}")
    mode, dataset, _ = match.groups()
    encrypted = mode == "encrypted"
    name = f"{dataset}.zar" + (" (encrypted)" if encrypted else "")
    return name, dataset, encrypted


def find_testdata_template(
    payload: dict[str, object], machine: dict[str, object], name: str
) -> dict[str, object] | None:
    machines = payload.get("machines") or []
    assert isinstance(machines, list)
    ordered = [machine, *machines]
    for candidate in ordered:
        if not isinstance(candidate, dict):
            continue
        entries = candidate.get("testdata") or []
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and entry.get("name") == name:
                return copy.deepcopy(entry)
    return None


def testdata_for_run(
    payload: dict[str, object],
    machine: dict[str, object],
    run_dir: Path,
) -> dict[str, object]:
    name, dataset, encrypted = parse_run_directory(run_dir)
    template = find_testdata_template(payload, machine, name)
    if template is not None:
        # Tool paths and versions are machine-specific. Only preserve them when
        # the same machine already has this dataset in the HTML.
        local = (machine.get("testdata") or [])
        assert isinstance(local, list)
        if not any(isinstance(entry, dict) and entry.get("name") == name for entry in local):
            template["tools"] = {}
        template["results"] = []
        return template
    archive = ROOT / "testdata" / f"{dataset}.zar"
    digest = (
        benchmark.file_sha256(archive)
        if archive.is_file()
        else hashlib.sha256(name.encode()).hexdigest()
    )
    testdata_id = digest[:16]
    if encrypted:
        testdata_id = hashlib.sha256(f"{digest}:encrypted".encode()).hexdigest()[:16]
    return {
        "id": testdata_id,
        "name": name,
        "archive": str(archive) if archive.is_file() else dataset,
        "archiveBytes": archive.stat().st_size if archive.is_file() else None,
        "sha256": digest,
        "sourceFiles": None,
        "sourceFolders": None,
        "sourceBytes": None,
        "encrypted": encrypted,
        "formats": [],
        "results": [],
        "tools": {},
    }


def result_from_cache(payload: dict[str, object], source: Path) -> dict[str, object]:
    try:
        data = payload["result"]
        assert isinstance(data, dict)
        result = benchmark.Result(
            operation=str(data["operation"]),
            archive_format=str(data["archive_format"]),
            tool=str(data["tool"]),
            status=str(data["status"]),
            seconds=[float(value) for value in data["seconds"]],
            archive_bytes=(
                int(data["archive_bytes"]) if data.get("archive_bytes") is not None else None
            ),
            detail=str(data.get("detail") or data.get("failure_reason") or ""),
            peak_rss_bytes=(
                int(data["peak_rss_bytes"]) if data.get("peak_rss_bytes") is not None else None
            ),
            memory_samples=[
                benchmark.MemorySample(
                    int(run), float(elapsed), int(rss_bytes),
                    float(cpu_percent) if cpu_percent is not None else None,
                )
                for run, elapsed, rss_bytes, cpu_percent in data["memory_samples"]
            ],
            total_cpu_seconds=(
                float(data["total_cpu_seconds"])
                if data.get("total_cpu_seconds") is not None
                else None
            ),
            commandline=str(data.get("commandline") or ""),
            cwd=str(data["cwd"]) if data.get("cwd") is not None else None,
        )
        if payload.get("schema") != benchmark.RESULT_CACHE_SCHEMA:
            raise ValueError("unsupported result schema")
        if payload.get("identity") != benchmark.ResultCache.identity(result):
            raise ValueError("result identity does not match its contents")
        return benchmark._web_result_data(result)
    except (KeyError, TypeError, ValueError, AssertionError) as error:
        raise ValueError(f"invalid benchmark result {source}: {error}") from error


def result_identity(result: dict[str, object]) -> tuple[object, object, object, object]:
    return (
        result.get("operation"), result.get("format"),
        result.get("label"), result.get("tool"),
    )


def result_sort_key(result: dict[str, object]) -> tuple[object, ...]:
    operation = str(result.get("operation") or "")
    format_id = str(result.get("format") or "")
    tool = str(result.get("tool") or "")
    category = benchmark.result_category(operation, tool)
    try:
        format_rank = benchmark.BENCHMARK_FORMATS.index(format_id)
    except ValueError:
        format_rank = len(benchmark.BENCHMARK_FORMATS)
    if format_id == "zar":
        format_rank = -1
    operation_rank = {"create": 0, "extract": 1, "export": 2}.get(category, 3)
    if category == "create":
        phase = 0 if format_id == "zar" else 1
        tool_rank = 1 if tool == "zarc create" else 0
    else:
        phase = 0
        tool_rank = 1 if category == "extract" and tool == "zarc" else 0
    return (
        operation_rank, phase, format_rank, tool_rank,
        str(result.get("label") or ""), tool,
    )


Extractor = Callable[[Path, Path], None]


def extract_with_zarc(archive: Path, destination: Path, zarc: Path) -> None:
    command = [
        str(zarc), "extract", str(archive), "--output", str(destination), "--no-progress",
    ]
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise RuntimeError(
            f"zarc could not extract {archive}: {completed.stderr.strip() or completed.stdout.strip()}"
        )


def read_json(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"could not read JSON from {path}: {error}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"expected a JSON object in {path}")
    return payload


def load_archive_bundles(
    archive: Path,
    payload: dict[str, object],
    extractor: Extractor,
) -> list[RunBundle]:
    bundles: list[RunBundle] = []
    with tempfile.TemporaryDirectory(prefix="zar-merge-") as temporary:
        root = Path(temporary)
        extractor(archive, root)
        machine = machine_for_archive(archive, payload)
        fallback = dt.datetime.fromtimestamp(archive.stat().st_mtime).astimezone()
        for run_path in sorted(root.rglob("run.json")):
            if run_path.is_symlink() or not run_path.is_file():
                continue
            run_dir = run_path.parent
            run = read_json(run_path)
            updated_at = parse_time(run.get("updated_at"), fallback)
            results: list[dict[str, object]] = []
            for result_path in sorted((run_dir / "results").rglob("*.json")):
                if result_path.is_symlink() or not result_path.is_file():
                    continue
                results.append(result_from_cache(read_json(result_path), result_path))
            if not results:
                continue
            testdata = testdata_for_run(payload, machine, run_dir)
            testdata["results"] = results
            run_tools = run.get("tools")
            if isinstance(run_tools, dict):
                testdata["tools"] = copy.deepcopy(run_tools)
            else:
                # Legacy archives did not record tool metadata. Do not replace
                # useful existing metadata with an empty placeholder on merge.
                testdata.pop("tools", None)
            run_date = parse_time(run.get("date"), updated_at)
            testdata["date"] = run_date.isoformat(timespec="seconds")
            bundles.append(RunBundle(machine, testdata, updated_at, run_dir))
    return bundles


def merge_result_lists(
    existing: list[dict[str, object]],
    incoming: list[dict[str, object]],
    incoming_time: dt.datetime,
    payload_time: dt.datetime,
) -> list[dict[str, object]]:
    merged = copy.deepcopy(existing)
    positions = {result_identity(result): index for index, result in enumerate(merged)}
    for result in sorted(incoming, key=result_sort_key):
        identity = result_identity(result)
        if identity in positions:
            if incoming_time < payload_time:
                continue
            merged[positions[identity]] = copy.deepcopy(result)
        else:
            positions[identity] = len(merged)
            merged.append(copy.deepcopy(result))
    return merged


def merge_run_metadata(
    testdata: dict[str, object], bundle: RunBundle, payload_time: dt.datetime
) -> None:
    """Merge tool details and the run date without letting older runs win."""
    incoming_date = parse_time(bundle.testdata.get("date"), bundle.updated_at)
    current_date = parse_time(testdata.get("date"), payload_time)
    newer = incoming_date >= current_date
    incoming_tools = bundle.testdata.get("tools")
    if isinstance(incoming_tools, dict):
        existing_tools = testdata.get("tools")
        tools = (
            copy.deepcopy(existing_tools) if isinstance(existing_tools, dict) else {}
        )
        for name, information in incoming_tools.items():
            if newer or name not in tools:
                tools[str(name)] = copy.deepcopy(information)
        testdata["tools"] = tools
    else:
        testdata.setdefault("tools", {})
    if newer:
        testdata["date"] = incoming_date.isoformat(timespec="seconds")


def fill_missing_metadata(
    target: dict[str, object], source: dict[str, object]
) -> None:
    """Fill gaps without replacing more detailed metadata."""
    for key, value in source.items():
        current = target.get(key)
        if not has_metadata(current) and has_metadata(value):
            target[key] = copy.deepcopy(value)
        elif isinstance(current, dict) and isinstance(value, dict):
            fill_missing_metadata(current, value)


def testdata_time(testdata: dict[str, object]) -> dt.datetime:
    """Treat missing or invalid run dates as older than every dated run."""
    return parse_time(testdata.get("date"), MIN_TIME)


def same_testdata(left: dict[str, object], right: dict[str, object]) -> bool:
    left_id = left.get("id")
    right_id = right.get("id")
    left_name = left.get("name")
    right_name = right.get("name")
    return (
        left_id is not None and left_id == right_id
        or left_name is not None and left_name == right_name
    )


def merge_testdata_pair(
    existing: dict[str, object],
    incoming: dict[str, object],
    existing_score: int,
    incoming_score: int,
) -> dict[str, object]:
    existing_time = testdata_time(existing)
    incoming_time = testdata_time(incoming)
    if (incoming_time, incoming_score) >= (existing_time, existing_score):
        winner, winner_time = incoming, incoming_time
        loser, loser_time = existing, existing_time
    else:
        winner, winner_time = existing, existing_time
        loser, loser_time = incoming, incoming_time

    if incoming_score >= existing_score:
        preferred, other = incoming, existing
    else:
        preferred, other = existing, incoming
    merged = copy.deepcopy(preferred)
    fill_missing_metadata(merged, other)

    loser_results = loser.get("results") or []
    winner_results = winner.get("results") or []
    assert isinstance(loser_results, list) and isinstance(winner_results, list)
    # The winner is later by date, or more detailed when dates are equal.
    merged["results"] = merge_result_lists(
        loser_results, winner_results, winner_time, loser_time
    )

    loser_tools = loser.get("tools")
    winner_tools = winner.get("tools")
    tools = copy.deepcopy(loser_tools) if isinstance(loser_tools, dict) else {}
    if isinstance(winner_tools, dict):
        for name, information in winner_tools.items():
            tools[str(name)] = copy.deepcopy(information)
    merged["tools"] = tools

    winner_date = winner.get("date")
    if isinstance(winner_date, str) and winner_date.strip():
        merged["date"] = winner_time.isoformat(timespec="seconds")
    elif not has_metadata(merged.get("date")):
        merged.pop("date", None)
    return merged


def merge_testdata_lists(
    existing: list[object],
    incoming: list[object],
    existing_score: int,
    incoming_score: int,
) -> list[object]:
    merged = copy.deepcopy(existing)
    for incoming_entry in incoming:
        if not isinstance(incoming_entry, dict):
            merged.append(copy.deepcopy(incoming_entry))
            continue
        match = next(
            (
                index
                for index, entry in enumerate(merged)
                if isinstance(entry, dict) and same_testdata(entry, incoming_entry)
            ),
            None,
        )
        if match is None:
            merged.append(copy.deepcopy(incoming_entry))
        else:
            existing_entry = merged[match]
            assert isinstance(existing_entry, dict)
            merged[match] = merge_testdata_pair(
                existing_entry, incoming_entry, existing_score, incoming_score
            )
    return merged


def merge_machine_pair(
    existing: dict[str, object], incoming: dict[str, object]
) -> dict[str, object]:
    existing_score = machine_detail_score(existing)
    incoming_score = machine_detail_score(incoming)
    if incoming_score >= existing_score:
        preferred, other = incoming, existing
    else:
        preferred, other = existing, incoming
    merged = copy.deepcopy(preferred)
    fill_missing_metadata(merged, other)

    existing_entries = existing.get("testdata") or []
    incoming_entries = incoming.get("testdata") or []
    assert isinstance(existing_entries, list) and isinstance(incoming_entries, list)
    merged["testdata"] = merge_testdata_lists(
        existing_entries, incoming_entries, existing_score, incoming_score
    )
    return merged


def coalesce_machine_entries(machines: list[object]) -> dict[str, str]:
    """Merge equal normalized labels and return old-to-canonical machine IDs."""
    id_mapping: dict[str, str] = {}
    index = 0
    while index < len(machines):
        machine = machines[index]
        if not isinstance(machine, dict):
            index += 1
            continue
        label = machine_label_key(machine)
        if label is None:
            index += 1
            continue
        duplicate_index = next(
            (
                other_index
                for other_index in range(index + 1, len(machines))
                if isinstance(machines[other_index], dict)
                and machine_label_key(machines[other_index]) == label
            ),
            None,
        )
        if duplicate_index is None:
            index += 1
            continue

        duplicate = machines[duplicate_index]
        assert isinstance(duplicate, dict)
        previous_ids = (machine.get("id"), duplicate.get("id"))
        combined = merge_machine_pair(machine, duplicate)
        machines[index] = combined
        del machines[duplicate_index]

        canonical_id = combined.get("id")
        if isinstance(canonical_id, str):
            for old_id in previous_ids:
                if isinstance(old_id, str):
                    id_mapping[old_id] = canonical_id
            # Flatten mappings when three or more duplicates are coalesced.
            for old_id, target in list(id_mapping.items()):
                if target in previous_ids:
                    id_mapping[old_id] = canonical_id
        # Check the combined record against any remaining duplicates.
    return id_mapping


def remap_current_machine(
    payload: dict[str, object], id_mapping: dict[str, str]
) -> None:
    current_id = payload.get("currentMachineId")
    if isinstance(current_id, str):
        payload["currentMachineId"] = id_mapping.get(current_id, current_id)


def merge_payload(
    payload: dict[str, object],
    bundles: list[RunBundle],
    now: dt.datetime,
) -> dict[str, object]:
    merged = copy.deepcopy(payload)
    merged.setdefault("schema", benchmark.WEB_REPORT_SCHEMA)
    machines = merged.setdefault("machines", [])
    assert isinstance(machines, list)
    payload_time = parse_time(merged.get("updatedAt"), now)
    remap_current_machine(merged, coalesce_machine_entries(machines))
    for bundle in sorted(bundles, key=lambda item: (item.updated_at, str(item.source))):
        machine = next(
            (
                entry for entry in machines
                if isinstance(entry, dict) and entry.get("id") == bundle.machine.get("id")
            ),
            None,
        )
        if machine is None:
            machine = copy.deepcopy(bundle.machine)
            machine["testdata"] = []
            machines.append(machine)
        entries = machine.setdefault("testdata", [])
        assert isinstance(entries, list)
        testdata = next(
            (
                entry for entry in entries
                if isinstance(entry, dict)
                and (
                    entry.get("id") == bundle.testdata.get("id")
                    or entry.get("name") == bundle.testdata.get("name")
                )
            ),
            None,
        )
        if testdata is None:
            testdata = copy.deepcopy(bundle.testdata)
            testdata["results"] = []
            if not testdata.get("date"):
                testdata["date"] = parse_time(
                    bundle.testdata.get("date"), bundle.updated_at
                ).isoformat(timespec="seconds")
            entries.append(testdata)
        existing = testdata.get("results") or []
        incoming = bundle.testdata.get("results") or []
        assert isinstance(existing, list) and isinstance(incoming, list)
        testdata["results"] = merge_result_lists(existing, incoming, bundle.updated_at, payload_time)
        merge_run_metadata(testdata, bundle, payload_time)

    remap_current_machine(merged, coalesce_machine_entries(machines))
    for machine in machines:
        if not isinstance(machine, dict):
            continue
        entries = machine.get("testdata") or []
        assert isinstance(entries, list)
        for testdata in entries:
            if not isinstance(testdata, dict):
                continue
            results = testdata.get("results") or []
            assert isinstance(results, list)
            results.sort(key=result_sort_key)
            benchmark._add_native_comparison_factors(results)
            for index, result in enumerate(results):
                result["color"] = PALETTE[index % len(PALETTE)]
            present = {result.get("format") for result in results}
            testdata["formats"] = [
                fmt for fmt in benchmark.BENCHMARK_FORMATS if fmt in present
            ] + sorted(
                str(fmt) for fmt in present
                if fmt not in benchmark.BENCHMARK_FORMATS and fmt is not None
            )

    merged["schema"] = benchmark.WEB_REPORT_SCHEMA
    merged["updatedAt"] = now.isoformat(timespec="seconds")
    current_machine = next(
        (
            machine for machine in machines
            if isinstance(machine, dict) and machine.get("id") == merged.get("currentMachineId")
        ),
        machines[0] if machines else None,
    )
    if isinstance(current_machine, dict):
        merged["currentMachineId"] = current_machine.get("id", "")
        entries = current_machine.get("testdata") or []
        current_testdata = next(
            (
                entry for entry in entries
                if isinstance(entry, dict) and entry.get("id") == merged.get("currentTestdataId")
            ),
            entries[0] if entries else None,
        )
        merged["currentTestdataId"] = (
            current_testdata.get("id", "") if isinstance(current_testdata, dict) else ""
        )
    else:
        merged["currentMachineId"] = ""
        merged["currentTestdataId"] = ""
    return merged



def empty_report() -> tuple[dict[str, object], str]:
    """Return an empty payload and the current standalone HTML template."""
    payload: dict[str, object] = {
        "schema": benchmark.WEB_REPORT_SCHEMA,
        "machines": [],
        "currentMachineId": "",
        "currentTestdataId": "",
        # Every packaged run must be newer than the empty report's baseline.
        "updatedAt": MIN_TIME.isoformat(),
    }
    text = benchmark.interactive_web_report(
        [],
        [],
        0,
        machine={"id": "template"},
        testdata={
            "id": "template",
            "name": "Benchmark template",
            "date": MIN_TIME.isoformat(),
        },
    )
    return payload, text


def read_payload(path: Path) -> tuple[dict[str, object], str]:
    text = path.read_bytes().decode("utf-8")
    match = DATA_PATTERN.search(text)
    if match is None:
        raise ValueError(f"no benchmark-data script found in {path}")
    try:
        encoded = match.group(0)[len(match.group(1)) : -len(match.group(2))]
        encoding = re.search(
            r'<meta name="benchmark-data-encoding" content="([^"]+)">', text
        )
        payload = benchmark._decode_web_payload(
            encoded, encoding.group(1) if encoding is not None else None
        )
    except ValueError as error:
        raise ValueError(f"invalid benchmark-data JSON in {path}: {error}") from error
    if payload.get("schema") != benchmark.WEB_REPORT_SCHEMA or not isinstance(
        payload.get("machines"), list
    ):
        raise ValueError(f"unsupported benchmark payload in {path}")
    return payload, text


def replace_payload(text: str, payload: dict[str, object]) -> str:
    encoded, encoding = benchmark._encode_web_payload(payload)
    script_hash = benchmark.file_sha256(Path(benchmark.__file__).resolve())
    current_hash = re.search(
        r'<meta name="benchmark-script-sha256" content="([0-9a-f]{64})">', text
    )
    if current_hash is not None and current_hash.group(1) != script_hash:
        # UI markup changes with the generator. Rebuild it from the current
        # template, then restore the fully merged data payload below.
        text = benchmark.interactive_web_report([], [], 0, machine={}, testdata={})
    updated, replacements = DATA_PATTERN.subn(
        lambda match: (
            '<script type="application/octet-stream" id="benchmark-data">'
            + encoded
            + match.group(2)
        ),
        text,
        count=1,
    )
    if replacements != 1:
        raise ValueError("expected exactly one benchmark-data script")
    updated, replacements = re.subn(
        r'<meta name="benchmark-data-encoding" content="[^"]+">',
        f'<meta name="benchmark-data-encoding" content="{encoding}">',
        updated,
        count=1,
    )
    if replacements == 0:
        updated = re.sub(
            r'(<meta name="viewport"[^>]*>)',
            rf'\1\n<meta name="benchmark-data-encoding" content="{encoding}">',
            updated,
            count=1,
        )
    return benchmark._upgrade_web_report_loader(updated)


def write_payload(
    output: Path,
    text: str,
    payload: dict[str, object],
    backup: Path | None,
) -> None:
    updated = replace_payload(text, payload)
    output_exists = output.exists()
    if backup is not None and output_exists:
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(output, backup)
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=output.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as target:
            target.write(updated)
            target.flush()
            os.fsync(target.fileno())
        if output_exists:
            shutil.copymode(output, temporary)
        os.replace(temporary, output)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def default_zarc() -> Path:
    executable = "zarc.exe" if os.name == "nt" else "zarc"
    for candidate in (
        ROOT / "target" / "release" / executable,
        ROOT / "target" / "debug" / executable,
    ):
        if candidate.is_file():
            return candidate
    found = shutil.which(executable)
    if found is None:
        raise FileNotFoundError("zarc was not found; pass --zarc /path/to/zarc")
    return Path(found)


def merge_files(
    input_dir: Path,
    output: Path,
    zarc: Path,
    *,
    backup: Path | None = None,
    dry_run: bool = False,
    now: dt.datetime | None = None,
) -> tuple[dict[str, object], list[RunBundle]]:
    archives = sorted(path for path in input_dir.glob("*.zar") if path.is_file())
    if not archives:
        raise ValueError(f"no .zar files found in {input_dir}")
    payload, text = read_payload(output) if output.exists() else empty_report()
    bundles = [
        bundle
        for archive in archives
        for bundle in load_archive_bundles(
            archive,
            payload,
            lambda source, destination: extract_with_zarc(source, destination, zarc),
        )
    ]
    if not bundles:
        raise ValueError("no benchmark result JSON files found in the supplied archives")
    merged = merge_payload(payload, bundles, now or dt.datetime.now().astimezone())
    if not dry_run:
        write_payload(output, text, merged, backup)
    return merged, bundles



def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--zarc", type=Path, help="zarc executable (default: target/release, target/debug, PATH)")
    parser.add_argument("--backup", type=Path, help="optional copy of the HTML before replacement")
    parser.add_argument("--dry-run", action="store_true", help="merge and summarize without writing HTML")
    args = parser.parse_args(argv)
    output_existed = args.output.exists()
    try:
        merged, bundles = merge_files(
            args.input_dir,
            args.output,
            args.zarc or default_zarc(),
            backup=args.backup,
            dry_run=args.dry_run,
        )
    except (OSError, ValueError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    machines = merged.get("machines") or []
    datasets = sum(
        len(machine.get("testdata") or [])
        for machine in machines
        if isinstance(machine, dict)
    )
    results = sum(
        len(testdata.get("results") or [])
        for machine in machines
        if isinstance(machine, dict)
        for testdata in machine.get("testdata") or []
        if isinstance(testdata, dict)
    )
    action = "Validated" if args.dry_run else "Merged"
    print(
        f"{action} {len(bundles)} benchmark runs: {len(machines)} machines, "
        f"{datasets} datasets, {results} result records."
    )
    if not args.dry_run:
        print(f"{'Updated' if output_existed else 'Created'} {args.output}")
        if args.backup is not None and output_existed:
            print(f"Backup written to {args.backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

