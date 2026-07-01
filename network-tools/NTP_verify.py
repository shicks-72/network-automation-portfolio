#!/usr/bin/env python3
"""
Validate NTP server configuration on network devices via SSH (Netmiko).
Checks that exactly the expected NTP servers are configured — flags missing
servers and any unexpected extras.
Results are appended to an Excel log file with autofilter for easy tracking.

Usage:
    pip install netmiko openpyxl
    python validate_ntp.py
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
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
except ImportError:
    sys.exit("openpyxl not installed. Run: pip install openpyxl")

# ---------------------------------------------------------------------------
# Inventory import
# ---------------------------------------------------------------------------

sys.path.append("/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/Documents/Python_Scripts/network-automation")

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

EXCEL_LOG = "/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/Documents/Python_Scripts/network-automation/NTP_Validation_Log.xlsx"
REMEDIATION_INVENTORY = "/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/Documents/Python_Scripts/network-automation/failed_ntp.ini"

# ---------------------------------------------------------------------------
# Expected NTP servers
# ---------------------------------------------------------------------------

EXPECTED_NTP_SERVERS = [
    "10.14.124.18",
    "10.9.124.18",
]

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class NtpValidationResult:
    host: str
    hostname: str = ""
    group: str = ""
    missing_servers: list[str] = field(default_factory=list)
    extra_servers: list[str] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def passed(self) -> bool:
        return (
            not self.missing_servers
            and not self.extra_servers
            and self.error is None
        )

    @property
    def status(self) -> str:
        if self.error:
            return "ERROR"
        return "PASS" if self.passed else "FAIL"

# ---------------------------------------------------------------------------
# NTP parsing
# ---------------------------------------------------------------------------

def parse_ntp_servers(ntp_output: str) -> list[str]:
    """
    Parse 'show run | include ntp server' output into a list of IP addresses.

    Handles lines like:
        ntp server 10.14.124.18
        ntp server 10.9.124.18 prefer
    Ignores 'ntp server vrf ...' lines and source-interface lines.
    """
    servers = []
    for line in ntp_output.splitlines():
        line = line.strip()
        m = re.match(r"^ntp server\s+(\d+\.\d+\.\d+\.\d+)", line, re.IGNORECASE)
        if m:
            servers.append(m.group(1))
    return servers

# ---------------------------------------------------------------------------
# Validation logic
# ---------------------------------------------------------------------------

def validate_ntp(host: str, ntp_output: str, hostname: str = "", group: str = "") -> NtpValidationResult:
    result = NtpValidationResult(host=host, hostname=hostname, group=group)
    actual_servers = parse_ntp_servers(ntp_output)
    expected_set = set(EXPECTED_NTP_SERVERS)
    actual_set   = set(actual_servers)

    for server in EXPECTED_NTP_SERVERS:
        if server not in actual_set:
            result.missing_servers.append(server)

    for server in actual_servers:
        if server not in expected_set:
            result.extra_servers.append(server)

    return result

# ---------------------------------------------------------------------------
# Device connection
# ---------------------------------------------------------------------------

def check_device(host: str, hostname: str, group: str, device_type: str = "cisco_ios") -> NtpValidationResult:
    result = NtpValidationResult(host=host, hostname=hostname, group=group)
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
                "show run | include ntp server",
                read_timeout=30,
            )
        result = validate_ntp(host, output, hostname=hostname, group=group)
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

HEADERS = ["Timestamp", "Group", "Hostname", "Host (IP)", "Status", "Missing Servers", "Extra Servers", "Error"]

HEADER_FILL = PatternFill("solid", start_color="1F3864", end_color="1F3864")
PASS_FILL   = PatternFill("solid", start_color="C6EFCE", end_color="C6EFCE")
FAIL_FILL   = PatternFill("solid", start_color="FFC7CE", end_color="FFC7CE")
ERROR_FILL  = PatternFill("solid", start_color="FFEB9C", end_color="FFEB9C")
WHITE_FONT  = Font(name="Arial", bold=True, color="FFFFFF")
BODY_FONT   = Font(name="Arial", size=10)
BOLD_FONT   = Font(name="Arial", size=10, bold=True)

COL_WIDTHS = [20, 12, 20, 16, 8, 35, 35, 40]

def get_or_create_workbook(path: str):
    p = Path(path)
    if p.exists():
        wb = openpyxl.load_workbook(path)
        ws = wb.active
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "NTP Validation Log"
        for col_idx, header in enumerate(HEADERS, start=1):
            cell = ws.cell(row=1, column=col_idx, value=header)
            cell.font = WHITE_FONT
            cell.fill = HEADER_FILL
            cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[1].height = 20
        for col_idx, width in enumerate(COL_WIDTHS, start=1):
            ws.column_dimensions[get_column_letter(col_idx)].width = width
    return wb, ws

def apply_row_formatting(ws, row_idx: int, status: str):
    fill = PASS_FILL if status == "PASS" else (FAIL_FILL if status == "FAIL" else ERROR_FILL)
    for col_idx in range(1, len(HEADERS) + 1):
        cell = ws.cell(row=row_idx, column=col_idx)
        cell.font = BOLD_FONT if col_idx == 5 else BODY_FONT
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


def append_results_to_excel(results: list[NtpValidationResult], path: str):
    wb, ws = get_or_create_workbook(path)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for r in results:
        row = [
            timestamp,
            r.group,
            r.hostname,
            r.host,
            r.status,
            "; ".join(r.missing_servers) if r.missing_servers else "",
            "; ".join(r.extra_servers)   if r.extra_servers   else "",
            r.error or "",
        ]
        ws.append(row)
        apply_row_formatting(ws, ws.max_row, r.status)

    ws.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}{ws.max_row}"
    ws.freeze_panes = "A2"
    wb.save(path)
    print(f"\nResults saved to: {path}")

# ---------------------------------------------------------------------------
# Console reporting
# ---------------------------------------------------------------------------

PASS_TXT = "\033[92m✔ PASS\033[0m"
FAIL_TXT = "\033[91m✘ FAIL\033[0m"
WARN_TXT = "\033[93m⚠ ERROR\033[0m"

def print_result(r: NtpValidationResult) -> None:
    status_txt = WARN_TXT if r.error else (PASS_TXT if r.passed else FAIL_TXT)
    print(f"\n{'='*60}")
    print(f"Host     : {r.host}  ({r.hostname})")
    print(f"Group    : {r.group}")
    print(f"Status   : {status_txt}")
    if r.error:
        print(f"  Error  : {r.error}")
        return
    if r.missing_servers:
        print("  Missing NTP servers:")
        for s in r.missing_servers:
            print(f"    - {s}")
    if r.extra_servers:
        print("  Unexpected extra NTP servers:")
        for s in r.extra_servers:
            print(f"    + {s}")
    if r.passed:
        print("  All expected NTP servers present, no extras.")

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

    results: list[NtpValidationResult] = []

    for group_name, devices in selected_groups.items():
        print(f"\nValidating NTP servers on {len(devices)} device(s) in group '{group_name}'...\n")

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