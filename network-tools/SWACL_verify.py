#!/usr/bin/env python3
"""
Validate SOLARWINDS-SNMP ACL on network devices via SSH (Netmiko).
Results are appended to an Excel log file with autofilter for easy tracking.

Usage:
    pip install netmiko openpyxl
    python validate_acl.py
"""

import sys
import re
from datetime import datetime
from dataclasses import dataclass, field
from typing import Optional
from pathlib import Path

try:
    from netmiko import ConnectHandler, NetmikoTimeoutException, NetmikoAuthenticationException
except ImportError:
    sys.exit("Netmiko not installed. Run: pip install netmiko")

try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, PatternFill
    from openpyxl.utils import get_column_letter
except ImportError:
    sys.exit("openpyxl not installed. Run: pip install openpyxl")

# ---------------------------------------------------------------------------
# Inventory import
# ---------------------------------------------------------------------------

import sys as _sys
_sys.path.append("/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/Documents/Python_Scripts/network-automation")

from Inventory import GROUPS

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

from pykeepass import PyKeePass
from getpass import getpass

KEEPASS_DB = "/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/Documents/Keepass-7-03-2025.kdbx"  # update path

def load_credentials() -> dict:
    master_password = getpass("Enter KeePass master password: ")
    kp = PyKeePass(KEEPASS_DB, password=master_password)
    entry = next(
    (e for e in kp.find_entries(title="Alt", first=False)
     if list(e.path) == ["Network", "General", "Alt"]),
    None
)
    if not entry:
        sys.exit("KeePass entry not found. Check the title matches your database.")
    return {
        "username": entry.username,
        "password": entry.password,
        "secret":   entry.password,  # remove this line if enable secret differs
    }

CREDENTIALS = load_credentials()

EXCEL_LOG = "/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/Documents/Python_Scripts/network-automation/ACL_Validation_Log.xlsx"
REMEDIATION_INVENTORY = "/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/Documents/Python_Scripts/network-automation/failed_SWACL.ini"

# ---------------------------------------------------------------------------
# Expected ACL definition
# ---------------------------------------------------------------------------

EXPECTED_ACL_NAME = "SOLARWINDS-SNMP"

EXPECTED_ENTRIES: list[tuple[str, str]] = [
    ("permit", "10.14.124.122"),
    ("permit", "10.14.250.60"),
    ("permit", "10.9.250.60"),
    ("permit", "10.12.1.252"),
    ("permit", "10.12.1.251"),
    ("permit", "10.9.124.128"),
    ("permit", "10.14.124.149"),
    ("deny",   "any"),
]

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class AclValidationResult:
    host: str
    hostname: str = ""
    group: str = ""
    acl_found: bool = False
    missing_entries: list[str] = field(default_factory=list)
    extra_entries: list[str] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def passed(self) -> bool:
        return (
            self.acl_found
            and not self.missing_entries
            and not self.extra_entries
            and self.error is None
        )

    @property
    def status(self) -> str:
        if self.error:
            return "ERROR"
        return "PASS" if self.passed else "FAIL"

# ---------------------------------------------------------------------------
# ACL parsing
# ---------------------------------------------------------------------------

def parse_acl_entries(acl_output: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for line in acl_output.splitlines():
        line = line.strip()
        line = re.sub(r"\(\d+\s+matche?s?\)", "", line).strip()
        line = re.sub(r"^\d+\s+", "", line)
        m = re.match(
            r"^(permit|deny)\s+(?:host\s+)?(\d+\.\d+\.\d+\.\d+(?:\s+\S+)?|any)\b",
            line,
            re.IGNORECASE,
        )
        if m:
            entries.append((m.group(1).lower(), m.group(2).strip().lower()))
    return entries

# ---------------------------------------------------------------------------
# Validation logic
# ---------------------------------------------------------------------------

def validate_acl(host: str, acl_output: str, hostname: str = "", group: str = "") -> AclValidationResult:
    result = AclValidationResult(host=host, hostname=hostname, group=group)

    if not acl_output or EXPECTED_ACL_NAME not in acl_output:
        result.acl_found = False
        return result

    result.acl_found = True
    actual_entries = parse_acl_entries(acl_output)
    expected_set = {(a.lower(), t.lower()) for a, t in EXPECTED_ENTRIES}
    actual_set   = {(a.lower(), t.lower()) for a, t in actual_entries}

    for action, target in EXPECTED_ENTRIES:
        if (action.lower(), target.lower()) not in actual_set:
            result.missing_entries.append(f"{action} {target}")

    for action, target in actual_entries:
        if (action, target) not in expected_set:
            result.extra_entries.append(f"{action} {target}")

    return result

# ---------------------------------------------------------------------------
# Device connection
# ---------------------------------------------------------------------------

def check_device(host: str, hostname: str, group: str, device_type: str = "cisco_ios") -> AclValidationResult:
    result = AclValidationResult(host=host, hostname=hostname, group=group)
    conn_params = {
        "host":        host,
        "device_type": device_type,
        "username":    CREDENTIALS["username"],
        "password":    CREDENTIALS["password"],
    }
    if CREDENTIALS.get("secret"):
        conn_params["secret"] = CREDENTIALS["secret"]

    try:
        with ConnectHandler(**conn_params) as net_connect:
            if CREDENTIALS.get("secret"):
                net_connect.enable()
            output = net_connect.send_command(
                f"show ip access-lists {EXPECTED_ACL_NAME}",
                read_timeout=30,
            )
        result = validate_acl(host, output, hostname=hostname, group=group)
    except NetmikoAuthenticationException as exc:
        result.error = f"Authentication failed: {exc}"
    except NetmikoTimeoutException as exc:
        result.error = f"Connection timed out: {exc}"
    except Exception as exc:
        result.error = f"Unexpected error: {exc}"

    return result

# ---------------------------------------------------------------------------
# Excel logging
# ---------------------------------------------------------------------------

HEADERS = ["Timestamp", "Group", "Hostname", "Host (IP)", "Status", "ACL Found", "Missing Entries", "Extra Entries", "Error"]

# Column color map for header
HEADER_FILL  = PatternFill("solid", start_color="1F3864", end_color="1F3864")  # dark blue
PASS_FILL    = PatternFill("solid", start_color="C6EFCE", end_color="C6EFCE")  # green
FAIL_FILL    = PatternFill("solid", start_color="FFC7CE", end_color="FFC7CE")  # red
ERROR_FILL   = PatternFill("solid", start_color="FFEB9C", end_color="FFEB9C")  # yellow
WHITE_FONT   = Font(name="Arial", bold=True, color="FFFFFF")
BODY_FONT    = Font(name="Arial", size=10)
BOLD_FONT    = Font(name="Arial", size=10, bold=True)

COL_WIDTHS = [20, 12, 20, 16, 8, 10, 45, 45, 40]

def get_or_create_workbook(path: str):
    p = Path(path)
    if p.exists():
        wb = openpyxl.load_workbook(path)
        ws = wb.active
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "ACL Validation Log"
        # Write header row
        for col_idx, header in enumerate(HEADERS, start=1):
            cell = ws.cell(row=1, column=col_idx, value=header)
            cell.font = WHITE_FONT
            cell.fill = HEADER_FILL
            cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[1].height = 20
        # Column widths
        for col_idx, width in enumerate(COL_WIDTHS, start=1):
            ws.column_dimensions[get_column_letter(col_idx)].width = width
    return wb, ws

def apply_row_formatting(ws, row_idx: int, status: str):
    fill = PASS_FILL if status == "PASS" else (FAIL_FILL if status == "FAIL" else ERROR_FILL)
    for col_idx in range(1, len(HEADERS) + 1):
        cell = ws.cell(row=row_idx, column=col_idx)
        cell.font = BOLD_FONT if col_idx == 5 else BODY_FONT  # bold status column
        cell.fill = fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)

def write_remediation_inventory(results, path: str):
    failed = [r for r in results if r.status == "FAIL"]
    if not failed:
        return
    with open(path, "w") as f:
        f.write("[failed_devices]\n")
        for r in failed:
            f.write(f"{r.hostname} ansible_host={r.host}\n")
    print(f"Remediation inventory written to: {path}")

def append_results_to_excel(results: list[AclValidationResult], path: str):
    wb, ws = get_or_create_workbook(path)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for r in results:
        row = [
            timestamp,
            r.group,
            r.hostname,
            r.host,
            r.status,
            "Yes" if r.acl_found else "No",
            "; ".join(r.missing_entries) if r.missing_entries else "",
            "; ".join(r.extra_entries)   if r.extra_entries   else "",
            r.error or "",
        ]
        ws.append(row)
        apply_row_formatting(ws, ws.max_row, r.status)

    # Apply/refresh autofilter over all data
    ws.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}{ws.max_row}"

    # Freeze top row
    ws.freeze_panes = "A2"

    wb.save(path)
    print(f"\nResults saved to: {path}")

# ---------------------------------------------------------------------------
# Console reporting
# ---------------------------------------------------------------------------

PASS_TXT = "\033[92m✔ PASS\033[0m"
FAIL_TXT = "\033[91m✘ FAIL\033[0m"
WARN_TXT = "\033[93m⚠ ERROR\033[0m"

def print_result(r: AclValidationResult) -> None:
    status_txt = WARN_TXT if r.error else (PASS_TXT if r.passed else FAIL_TXT)
    print(f"\n{'='*60}")
    print(f"Host     : {r.host}  ({r.hostname})")
    print(f"Group    : {r.group}")
    print(f"Status   : {status_txt}")
    if r.error:
        print(f"  Error  : {r.error}")
        return
    print(f"  ACL '{EXPECTED_ACL_NAME}' found : {r.acl_found}")
    if r.missing_entries:
        print("  Missing entries:")
        for e in r.missing_entries:
            print(f"    - {e}")
    if r.extra_entries:
        print("  Unexpected extra entries:")
        for e in r.extra_entries:
            print(f"    + {e}")
    if r.passed:
        print("  All expected entries present, no extras.")

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    group_input = input(f"Enter group name or 'ALL' {list(GROUPS.keys())}: ").strip().upper()

    if group_input == "ALL":
        selected_groups = GROUPS
    elif group_input in GROUPS:
        selected_groups = {group_input: GROUPS[group_input]}
    else:
        sys.exit(f"Unknown group '{group_input}'. Exiting.")

    results: list[ACLValidationResult] = []

    for group_name, devices in selected_groups.items():
        print(f"\nValidating SWACL on {len(devices)} device(s) in group '{group_name}'...\n")

        for dev in devices:
            host     = dev["host"]
            hostname = dev.get("hostname", host)
            print(f"Connecting to {hostname} ({host}) ...", end=" ", flush=True)
            r = check_device(host=host, hostname=hostname, group=group_name)
            results.append(r)
            print("done")

    for r in results:
        print_result(r)

    passed  = sum(1 for r in results if r.passed)
    failed  = sum(1 for r in results if not r.passed and not r.error)
    errored = sum(1 for r in results if r.error)

    print(f"\n{'='*60}")
    print(f"Summary: {passed} passed | {failed} failed | {errored} errors  (total: {len(results)})")

    append_results_to_excel(results, EXCEL_LOG)
    write_remediation_inventory(results, REMEDIATION_INVENTORY)

if __name__ == "__main__":
    main()