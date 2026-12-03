# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Index library evidence without executing actions or claiming semantic compatibility."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
import sys


CATALOG_DIR = Path(__file__).resolve().parent / "catalogs"
REPO_ROOT = Path(__file__).resolve().parents[3]
SCHEMA_VERSION = 1


def library_root(repo, platform):
    root = (repo / "scenarios" / platform / "_library").resolve()
    if not root.is_relative_to(repo.resolve()) or not root.is_dir():
        raise ValueError(f"Library root missing or outside repository: {root}")
    return root


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(folder, root):
    files, errors = {}, []
    for path in sorted(folder.rglob("*")):
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            errors.append(f"Linked/escaping library content: {path.name}")
        elif path.is_file():
            files[str(path.relative_to(folder)).replace("/", "\\")] = sha256(path)
    return files, errors


def resolve_include(reference, folder, repo, root):
    if not isinstance(reference, str) or not reference:
        raise ValueError("Missing Include path")
    windows = PureWindowsPath(reference)
    if windows.drive or windows.root or "[" in reference or "]" in reference:
        raise ValueError(f"Absolute or parameterized Include path: {reference}")
    relative = Path(*windows.parts)
    local = (folder / relative).resolve()
    target = local if local.exists() else (repo / relative).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"Include escapes platform _library: {reference}")
    source = target / (target.name + ".json")
    if not source.is_file():
        raise ValueError(f"Missing library JSON: {reference}")
    return str(target.relative_to(repo)).replace("/", "\\")


def walk(nodes, prefix="$", inherited=True):
    if not isinstance(nodes, list):
        raise ValueError(f"{prefix}: expected action list")
    for index, node in enumerate(nodes):
        location = f"{prefix}[{index}]"
        if not isinstance(node, dict) or not isinstance(node.get("type"), str):
            raise ValueError(f"{location}: invalid action")
        if "enabled" in node and type(node["enabled"]) is not bool:
            raise ValueError(f"{location}: enabled must be Boolean")
        enabled = inherited and node.get("enabled", True)
        yield location, node, enabled
        yield from walk(node.get("children", []), location + ".children", enabled)


def inspect_entry(source, repo, root):
    folder = source.parent
    files, errors = snapshot(folder, root)
    entry = {
        "path": str(folder.relative_to(repo)).replace("/", "\\"),
        "name": folder.name,
        "group": str(folder.parent.relative_to(root)).replace("/", "\\"),
        "semantic_status": "requires_source_review",
        "information": [],
        "behavior_evidence": [],
        "parameters": [],
        "includes": [],
        "asset_references": [],
        "file_hashes": files,
        "errors": errors,
    }
    counts = Counter()
    try:
        data = json.loads(source.read_text(encoding="utf-8-sig"))
        if not data:
            raise ValueError("Empty action list")
        for location, node, enabled in walk(data):
            kind = node["type"]
            if not enabled:
                continue
            counts[kind] += 1
            if kind == "Information":
                entry["information"].append({
                    key: node[key] for key in ("description", "capture_device") if key in node
                })
            description = node.get("description", "")
            if description and kind != "Information":
                entry["behavior_evidence"].append({"source": location, "type": kind,
                                                   "description": description})
            if kind in ("Type", "Command"):
                field = "text" if kind == "Type" else "command"
                value = node.get(field, "")
                entry["behavior_evidence"].append({
                    "source": location, "type": kind, "field": field,
                    "excerpt": str(value)[:160], "truncated": len(str(value)) > 160,
                })
            if kind in ("Set Default", "Set User Default"):
                entry["parameters"].append({
                    "source": location, "type": kind,
                    **{key: node[key] for key in
                       ("name", "value", "description", "val_options") if key in node},
                })
            if kind == "Include":
                reference = {"source": location, "reference": node.get("include_path"),
                             "params": node.get("params", [])}
                try:
                    reference["path"] = resolve_include(
                        node.get("include_path"), folder, repo, root)
                except ValueError as error:
                    reference["error"] = str(error)
                    entry["errors"].append(f"{location}: {error}")
                entry["includes"].append(reference)
            if "file_name" in node:
                names = node["file_name"]
                if isinstance(names, str):
                    names = [names]
                if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                    raise ValueError(f"{location}: malformed file_name")
                for name in names:
                    path = (folder / Path(*PureWindowsPath(name).parts)).resolve()
                    entry["asset_references"].append({
                        "source": location, "type": kind, "reference": name,
                        "exists": path.is_file() and path.is_relative_to(root),
                        "role": "runtime_output" if kind == "Capture" else "requires_source_review",
                    })
    except (ValueError, UnicodeError) as error:
        entry["errors"].append(str(error))
    entry["action_types"] = dict(sorted(counts.items()))
    entry["interaction_methods"] = [
        label for label, kinds in (
            ("keyboard", {"Type"}), ("pointer", {"Click", "Move", "Scroll"}),
            ("image_or_capture", {"Click", "Move", "Check", "Check Until Found", "Capture"}),
            ("code", {"Code"}), ("command", {"Command"}), ("nested_include", {"Include"}),
        ) if kinds.intersection(counts)
    ]
    return entry


def build_catalog(repo, platform):
    repo = repo.resolve()
    root = library_root(repo, platform)
    entries = []
    for source in sorted(root.rglob("*.json")):
        if source.stem != source.parent.name:
            continue
        if source.is_symlink() or not source.resolve().is_relative_to(root):
            raise ValueError(f"Linked/escaping library JSON: {source}")
        entries.append(inspect_entry(source, repo, root))
    return {"schema_version": SCHEMA_VERSION, "platform": platform,
            "library_root": str(root.relative_to(repo)).replace("/", "\\"),
            "notice": "Discovery evidence only; inspect selected implementations and dependencies.",
            "entries": entries}


def table(catalog):
    def cell(value):
        value = str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")
        return "".join(f"\\u{ord(c):04x}" if 0xE000 <= ord(c) <= 0xF8FF else c for c in value)

    lines = [
        f"# {catalog['platform']} library catalog",
        "",
        "Generated by `library_catalog.py build`. Do not edit by hand.",
        "Descriptions are source evidence, not verified operation contracts. Every selection",
        "requires implementation, parameter, focus, side-effect and dependency review.",
        "Interaction methods below are local; nested libraries may add other methods.",
        "Use the JSON catalog or search command for parameters, assets, hashes and full evidence.",
        "",
        "| Library path | Declared description | Behavior evidence (preview) | Methods | Parameters | Includes | Index issues |",
        "|---|---|---|---|---|---:|---:|",
    ]
    for entry in catalog["entries"]:
        descriptions = "; ".join(i.get("description", "") for i in entry["information"])
        evidence = "; ".join(dict.fromkeys(
            e.get("description", e.get("excerpt", "")) for e in entry["behavior_evidence"]
        ))
        if len(evidence) > 240:
            evidence = evidence[:240] + "..."
        values = [entry["path"], descriptions, evidence,
                  ", ".join(entry["interaction_methods"]),
                  ", ".join(str(p.get("name", "")) for p in entry["parameters"]),
                  len(entry["includes"]), len(entry["errors"])]
        lines.append("| " + " | ".join(cell(v) for v in values) + " |")
    return "\n".join(lines) + "\n"


def search(catalog, query, limit=8):
    requested = set(re.findall(r"[a-z0-9]+", query.lower()))
    terms = set(requested)
    aliases = {"open": {"launch"}, "launch": {"open"}, "ppt": {"powerpoint"},
               "word": {"winword"}, "powerpoint": {"powerpnt"}}
    for term in tuple(terms):
        terms.update(aliases.get(term, set()))
    ranked = []
    for entry in catalog["entries"]:
        evidence = {key: entry[key] for key in
                    ("information", "behavior_evidence", "parameters")}
        name_words = set(re.findall(r"[a-z0-9]+", entry["name"].lower()))
        words = set(re.findall(r"[a-z0-9]+", json.dumps(evidence).lower()))
        name_hits = len(requested.intersection(name_words))
        score = (8 * name_hits + 4 * len((terms - requested).intersection(name_words))
                 + 2 * len(requested.intersection(words))
                 + len((terms - requested).intersection(words)))
        if score:
            ranked.append(((name_hits, score), entry))
    ranked.sort(key=lambda pair: (-pair[0][0], -pair[0][1], pair[1]["path"]))
    return {"matching_candidates": len(ranked), "returned": min(limit, len(ranked)),
            "notice": "Lexical shortlist, not a compatibility ranking; refine terms if needed.",
            "candidates": [
                {key: entry[key] for key in
                 ("path", "information", "behavior_evidence", "parameters",
                  "interaction_methods", "includes", "asset_references", "errors",
                  "semantic_status")}
                for _, entry in ranked[:limit]
            ]}


def verify(catalog, repo, paths):
    root = library_root(repo, catalog["platform"])
    entries = {entry["path"].casefold(): entry for entry in catalog["entries"]}
    checked, active, errors = {}, set(), []

    def visit(reference):
        key = reference.casefold()
        if key in active:
            errors.append(f"Cyclic Include: {reference}")
            return
        if key in checked:
            return
        entry = entries.get(key)
        if entry is None:
            errors.append(f"Unindexed library: {reference}")
            return
        folder = (repo / Path(*PureWindowsPath(entry["path"]).parts)).resolve()
        if not folder.is_relative_to(root) or not folder.is_dir():
            errors.append(f"Missing/escaping library: {reference}")
            return
        files, issues = snapshot(folder, root)
        if files != entry["file_hashes"]:
            issues.append("File inventory/hash changed since indexing")
        issues.extend(entry["errors"])
        checked[key] = {"path": entry["path"], "file_hashes": files}
        errors.extend(f"{reference}: {issue}" for issue in issues)
        active.add(key)
        for include in entry["includes"]:
            if "path" in include:
                visit(include["path"])
        active.remove(key)

    for path in paths:
        visit(path)
    return {"status": "stale_or_invalid" if errors else "current",
            "semantic_validation": "not_performed",
            "dependencies": list(checked.values()), "errors": errors}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("build", "search", "verify"))
    parser.add_argument("--platform", choices=("windows", "macos"), required=True)
    parser.add_argument("--query")
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--path", action="append", default=[])
    args = parser.parse_args(argv)
    catalog_path = CATALOG_DIR / (args.platform + ".json")
    if args.command == "build":
        catalog = build_catalog(REPO_ROOT, args.platform)
        CATALOG_DIR.mkdir(parents=True, exist_ok=True)
        catalog_path.write_text(json.dumps(catalog, indent=2, ensure_ascii=True) + "\n",
                                encoding="utf-8")
        catalog_path.with_suffix(".md").write_text(table(catalog), encoding="utf-8")
        result = {"catalog": str(catalog_path), "entries": len(catalog["entries"]),
                  "entries_with_issues": sum(bool(e["errors"]) for e in catalog["entries"])}
    else:
        if catalog_path.is_file():
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            origin = "saved"
        else:
            catalog = build_catalog(REPO_ROOT, args.platform)
            origin = "in_memory"
        if catalog.get("schema_version") != SCHEMA_VERSION or catalog.get("platform") != args.platform:
            raise ValueError("Catalog schema/platform mismatch; rebuild explicitly")
        if args.command == "search":
            if not args.query or args.limit < 1:
                raise ValueError("search requires --query and positive --limit")
            result = search(catalog, args.query, args.limit)
        else:
            if not args.path:
                raise ValueError("verify requires at least one --path")
            result = verify(catalog, REPO_ROOT, args.path)
        result["catalog_origin"] = origin
    print(json.dumps(result, ensure_ascii=True))
    return 1 if result.get("status") == "stale_or_invalid" else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError) as error:
        print(" ERROR - " + str(error), file=sys.stderr)
        sys.exit(1)
