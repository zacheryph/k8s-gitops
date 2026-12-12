# /// script
# requires-python = ">=3.12"
# dependencies = ["ruamel.yaml==0.18.17"]
# ///

import argparse
import os
import subprocess
import sys
import tarfile
import tempfile
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
from html import escape
from pathlib import Path

from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.constructor import DuplicateKeyError


ROOT = Path(__file__).resolve().parents[1]
SYNC = Path("bootstrap/flux-system/gotk-sync.yaml")
KUSTOMIZE_GROUP = "kustomize.toolkit.fluxcd.io"
HELM_GROUP = "helm.toolkit.fluxcd.io"
SOURCE_GROUP = "source.toolkit.fluxcd.io"
FLUX_KUSTOMIZATION = (KUSTOMIZE_GROUP, "Kustomization")
FLUX_HELM_RELEASE = (HELM_GROUP, "HelmRelease")


def read_yaml(path):
    try:
        return list(YAML(typ="safe").load_all(path.read_text()))
    except DuplicateKeyError as error:
        line = error.problem_mark.line + 1
        raise ValueError(f"{path}:{line}: duplicate YAML key") from None
    except YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        location = f"{path}:{mark.line + 1}" if mark else path
        raise ValueError(f"{location}: invalid YAML") from None


def check_source_yaml():
    files = subprocess.check_output(
        [
            "git", "ls-files", "-z", "--deduplicate", "--cached", "--others",
            "--exclude-standard", "--", "bootstrap", "components", "config",
            "core", "platform", "services",
        ],
        cwd=ROOT,
    )
    for filename in os.fsdecode(files).split("\0"):
        path = Path(filename)
        if path.suffix in {".yaml", ".yml"} and (ROOT / path).is_file():
            read_yaml(ROOT / path)


def identity(document):
    metadata = document["metadata"]
    group = document["apiVersion"].rpartition("/")[0]
    return group, document["kind"], metadata.get("namespace") or "default", metadata["name"]


def describe(resource):
    group, kind, namespace, name = resource
    type_name = f"{kind}.{group}" if group else kind
    return f"{type_name} {namespace}/{name}" if namespace != "default" else f"{type_name} {name}"


def source_key(ref, namespace):
    return SOURCE_GROUP, ref["kind"], ref.get("namespace") or namespace, ref["name"]


def build(root):
    sync = next(doc for doc in read_yaml(root / SYNC) if doc and identity(doc)[:2] == FLUX_KUSTOMIZATION)
    _, _, namespace, name = identity(sync)
    _, source_kind, source_namespace, source_name = source_key(sync["spec"]["sourceRef"], namespace)
    output = subprocess.check_output(
        [
            "flux", "build", "kustomization", name,
            "--namespace", namespace,
            "--dry-run",
            "--path", sync["spec"]["path"],
            "--kustomization-file", str(SYNC),
            "--recursive",
            "--local-sources", f"{source_kind}/{source_namespace}/{source_name}=.",
        ],
        cwd=root,
        text=True,
    )
    documents = [document for document in YAML(typ="safe").load_all(output) if document is not None]
    return documents, (SOURCE_GROUP, source_kind, source_namespace, source_name)


def owner(document):
    labels = document["metadata"]["labels"]
    return (labels[f"{KUSTOMIZE_GROUP}/namespace"], labels[f"{KUSTOMIZE_GROUP}/name"])


def inventory(documents):
    resources = defaultdict(list)
    for document in documents:
        resources[identity(document)].append(document)
    return resources


def check_dependencies(resources, resource_type):
    graph = {}
    errors = []
    for key, documents in resources.items():
        if key[:2] != resource_type:
            continue
        graph[key] = []
        for dependency in documents[0]["spec"].get("dependsOn") or []:
            target = (*resource_type, dependency.get("namespace") or key[2], dependency["name"])
            if target in resources:
                graph[key].append(target)
            else:
                errors.append(f"{describe(key)} depends on missing {describe(target)}")
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as error:
        cycle = " -> ".join(f"{key[2]}/{key[3]}" for key in error.args[1])
        errors.append(f"Circular {resource_type[1]} dependency: {cycle}")
    return errors


def validate(resources, root_source):
    errors = []
    built = {owner(doc) for documents in resources.values() for doc in documents}
    for key, documents in resources.items():
        if len(documents) > 1:
            owners = ", ".join("/".join(owner(doc)) for doc in documents)
            errors.append(f"Duplicate {describe(key)} rendered by {owners}")
        spec = documents[0].get("spec") or {}
        if key[:2] == FLUX_KUSTOMIZATION:
            source = source_key(spec["sourceRef"], key[2])
            if source not in resources:
                errors.append(f"{describe(key)} references missing source {describe(source)}")
            elif source == root_source and key[2:] not in built:
                errors.append(f"{describe(key)} rendered no objects from {spec.get('path', '.')}")
        if key[:2] == FLUX_HELM_RELEASE:
            chart = spec.get("chart") or {}
            ref = spec.get("chartRef") or chart.get("spec", {}).get("sourceRef")
            if ref:
                chart_source = source_key(ref, key[2])
                if chart_source not in resources:
                    errors.append(f"{describe(key)} references missing chart source {describe(chart_source)}")
    for resource_type in (FLUX_KUSTOMIZATION, FLUX_HELM_RELEASE):
        errors.extend(check_dependencies(resources, resource_type))
    return errors


def compare(base, current):
    added = [describe(key) for key in sorted(current.keys() - base.keys())]
    removed = [
        f"{describe(key)} (owned by {'/'.join(owner(base[key][0]))})"
        for key in sorted(base.keys() - current.keys())
    ]
    moved = []
    policy_changes = []
    for key in sorted(base.keys() & current.keys()):
        old, new = base[key][0], current[key][0]
        if owner(old) != owner(new):
            moved.append(f"{describe(key)}: {'/'.join(owner(old))} -> {'/'.join(owner(new))}")
        if key[:2] == FLUX_KUSTOMIZATION:
            for field, default in (("prune", False), ("deletionPolicy", "MirrorPrune")):
                before = old["spec"].get(field, default)
                after = new["spec"].get(field, default)
                if before != after:
                    policy_changes.append(f"{describe(key)} {field}: {before} -> {after}")
    return added, removed, moved, policy_changes


def annotation(level, message):
    if os.environ.get("GITHUB_ACTIONS") == "true":
        encoded = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::{level}::{encoded}")
    else:
        print(f"{level}: {message}", file=sys.stderr)


def report(resources, base_ref, changes, errors):
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    lines = ["## GitOps validation", "", f"Rendered {len(resources)} resource identities."]
    sections = []
    if base_ref:
        added, removed, moved, policy_changes = changes
        lines.extend([
            "", f"Compared with `{escape(base_ref)}`. "
            f"**{len(added)} added · {len(removed)} removed · {len(moved)} moved**.",
        ])
        if removed:
            annotation("warning", f"{len(removed)} GitOps resource(s) removed from the desired state. See the job summary.")
        sections = [
            ("Removed resources", removed),
            ("Flux ownership moves", moved),
            ("Added resources", added),
            ("Flux deletion policy changes", policy_changes),
        ]
    for error in errors:
        annotation("error", error)
    sections.append(("Validation errors", errors))
    for title, entries in sections:
        if entries:
            body = "\n".join(entries)
            lines.extend(["", f"### {title}", "", f"<pre>{escape(body)}</pre>" if summary_path else body])
    summary = "\n".join(lines) + "\n"
    if summary_path:
        with open(summary_path, "a") as summary_file:
            summary_file.write(summary)
    else:
        print(summary, end="")


def base_inventory(ref):
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
        cwd=ROOT,
        text=True,
    ).strip()
    with tempfile.TemporaryDirectory(prefix="gitops-base-") as directory:
        root = Path(directory)
        archive = root / "base.tar"
        with archive.open("wb") as stream:
            subprocess.run(["git", "archive", commit], cwd=ROOT, stdout=stream, check=True)
        with tarfile.open(archive) as stream:
            stream.extractall(root, filter="data")
        documents, _ = build(root)
    return commit[:12], inventory(documents)


def main():
    parser = argparse.ArgumentParser(description="Validate offline Flux builds and compare desired state.")
    parser.add_argument("--base", default=os.environ.get("GITOPS_BASE_REF"), help="Git ref to compare against")
    args = parser.parse_args()

    try:
        check_source_yaml()
        documents, root_source = build(ROOT)
        resources = inventory(documents)
        errors = validate(resources, root_source)
        base = None
        changes = None
        if args.base and not errors:
            base, previous = base_inventory(args.base)
            changes = compare(previous, resources)
        report(resources, base, changes, errors)
        return bool(errors)
    except (OSError, ValueError, KeyError, TypeError, StopIteration, YAMLError, subprocess.CalledProcessError) as error:
        report({}, None, None, [str(error) or "Could not read the Flux bootstrap definition"])
        return 1


if __name__ == "__main__":
    sys.exit(main())
