# Copyright (C) 2024-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
This script processes Trivy JSON to form that will be used
for per-image results and summary.
"""

import json
import argparse

from data_models import AffectedDependency, Severity, errors_path

parser = argparse.ArgumentParser(description="Process Trivy JSON results.")
parser.add_argument("input_file", help="Input Trivy JSON filename")
parser.add_argument("output_file", help="Output processed JSON filename")
args = parser.parse_args()

with open(args.input_file, 'r') as f:
    data = json.load(f)


def vuln_url(vuln: dict) -> str:
    """Trivy omits PrimaryURL for advisories without an NVD entry,
    e.g. Go-only ones like GO-2026-5932. Fall back to a reference
    pointing at the advisory itself, then to its data source."""
    if vuln.get("PrimaryURL"):
        return vuln["PrimaryURL"]
    for ref in vuln.get("References", []):
        if vuln["VulnerabilityID"] in ref:
            return ref
    return vuln.get("DataSource", {}).get("URL", "")


deps = []
errors = []

for r in data["Results"]:
    if "Vulnerabilities" not in r:
        continue

    for vuln in r["Vulnerabilities"]:
        try:
            fix = None
            if vuln["Status"] == "fixed":
                fix = vuln["FixedVersion"]
            dep = AffectedDependency(
                r["Class"],
                r["Type"],
                vuln["PkgName"],
                vuln["InstalledVersion"],
                Severity[vuln["Severity"]],
                vuln.get("PublishedDate"),
                fix,
                vuln["VulnerabilityID"],
                vuln_url(vuln),
                vuln.get("Title", f"Title not found. Description: {vuln.get('Description', 'Also not found.')}")
            )
            deps.append(dep)
        except KeyError as e:
            print(
                f"ERROR: missing key {e} in vulnerability "
                f"{json.dumps(vuln, indent=4)}",
            )
            errors.append({"missing_key": e.args[0], "vulnerability": vuln})

# Remove duplicates
deps = set(deps)
deps = list(deps)
deps_dicted = [d.to_dict() for d in deps]

with open(args.output_file, 'w') as f:
    f.write(json.dumps(deps_dicted, indent=4))

# The summary builder picks this up to report that some vulnerabilities
# are missing from its tables.
if errors:
    with open(errors_path(args.output_file), 'w') as f:
        f.write(json.dumps(errors, indent=4))
