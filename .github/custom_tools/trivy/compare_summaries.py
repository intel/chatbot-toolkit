# Copyright (C) 2024-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import argparse
import csv
import os


KEY_FIELDS = ("image", "cve", "name")
IMPORTANT_SEVERITIES = {"HIGH", "CRITICAL"}
PYTHON_VULN_CLASS = "lang-pkgs"
PYTHON_VULN_TYPE = "python-pkg"


def load_rows(csv_path: str):
    rows = []
    with open(csv_path, newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            rows.append(row)
    return rows


def build_keyed_rows(rows):
    keyed = {}
    for row in rows:
        key = tuple(row.get(field, "") for field in KEY_FIELDS)
        keyed[key] = row
    return keyed






def fmt_row(row: dict) -> str:
    return (
        f"| {row.get('image', '')} | {row.get('severity', '')} | "
        f"{row.get('cve', '')} | {row.get('name', '')} | "
        f"{row.get('version', '')} |"
    )


def build_markdown(mitigated_rows, baseline_count, current_count):
    mitigated_count = len(mitigated_rows)
    lines = [
        "## Trivy CVE delta",
        "",
        f"- Baseline (`latest`) findings: **{baseline_count}**",
        f"- Current PR findings: **{current_count}**",
        f"- Mitigated HIGH/CRITICAL Python-library findings: **{mitigated_count}**",
        "",
    ]

    if mitigated_count == 0:
        lines.append("No mitigated HIGH/CRITICAL CVEs were detected for Python libraries.")
        lines.append("")
        return "\n".join(lines)

    lines.extend([
        "### Mitigated HIGH/CRITICAL Python-library findings",
        "",
        "| Image | Severity | CVE | Package | Old version |",
        "| --- | --- | --- | --- | --- |",
    ])

    for row in mitigated_rows:
        lines.append(fmt_row(row))

    lines.append("")
    return "\n".join(lines)


def write_github_outputs(baseline_count, current_count, mitigated_count):
    github_output = os.getenv("GITHUB_OUTPUT")
    if not github_output:
        return

    with open(github_output, "a", encoding="utf-8") as fh:
        fh.write(f"baseline_count={baseline_count}\n")
        fh.write(f"current_count={current_count}\n")
        fh.write(f"mitigated_count={mitigated_count}\n")


def is_python_library_vuln(row: dict) -> bool:
    vuln_class = (row.get("vuln_class") or "").strip().lower()
    vuln_type = (row.get("vuln_type") or "").strip().lower()
    return vuln_class == PYTHON_VULN_CLASS and vuln_type == PYTHON_VULN_TYPE


def main():
    parser = argparse.ArgumentParser(description="Compare Trivy summary CSV files")
    parser.add_argument("baseline_csv", help="Baseline summary CSV (e.g. latest images)")
    parser.add_argument("current_csv", help="Current summary CSV (e.g. PR images)")
    parser.add_argument("output_markdown", help="Output markdown report")
    args = parser.parse_args()

    baseline_rows = load_rows(args.baseline_csv)
    current_rows = load_rows(args.current_csv)

    baseline_keyed = build_keyed_rows(baseline_rows)
    current_keyed = build_keyed_rows(current_rows)

    mitigated_keys = sorted(set(baseline_keyed) - set(current_keyed))
    mitigated_rows = [baseline_keyed[key] for key in mitigated_keys]
    mitigated_rows = [
        row for row in mitigated_rows
        if (row.get("severity") or "").upper() in IMPORTANT_SEVERITIES and is_python_library_vuln(row)
    ]

    markdown = build_markdown(
        mitigated_rows=mitigated_rows,
        baseline_count=len(baseline_rows),
        current_count=len(current_rows),
    )

    with open(args.output_markdown, "w", encoding="utf-8") as fh:
        fh.write(markdown)

    write_github_outputs(
        baseline_count=len(baseline_rows),
        current_count=len(current_rows),
        mitigated_count=len(mitigated_rows),
    )


if __name__ == "__main__":
    main()

