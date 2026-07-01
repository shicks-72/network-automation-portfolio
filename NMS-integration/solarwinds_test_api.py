#!/usr/bin/env python3
# use this to find down nodes in SW.  
# run then at the end use --down to only show down nodes.  you can also filter by location with --location 
# and --location-field if you have a custom property for that.  or just use --query to run any SWQL you want.
#  if you have a lot of nodes, increase the --limit or remove it and add "TOP 1000" or whatever to your query. 
#  you can also write results to an XLSX file with --xlsx-file. you must include the extension .xlsx
#  and it will be created or overwritten.  the XLSX will have a single sheet named "SolarWinds Nodes" with all the results.
# With --location, enter the 6 character location such as CRSSRF then use --location-field Site
#  to indicate that Site == location.  This will do a contains match so it will find any node with that string in the Site 
# custom property.  You can also use --query to run a custom SWQL query if you want more control. 
#  use --no-credentials-file if you don't want to use credentials.py/login.json and
#  instead want to rely on username/password options or prompts. 
"""Query SolarWinds SWIS for Orion node data."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import requests
import urllib3
from requests.auth import HTTPBasicAuth


DEFAULT_HOST = "10.9.124.136"
DEFAULT_PORT = 17774
DEFAULT_LIMIT = 25
DEFAULT_TIMEOUT = 20
DEFAULT_CREDENTIALS_FILE = str(Path(__file__).with_name("login.json"))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run a SWQL query against the SolarWinds SWIS API."
    )
    parser.add_argument(
        "--host",
        default=os.getenv("SOLARWINDS_HOST", DEFAULT_HOST),
        help=f"SolarWinds host/IP. Default: {DEFAULT_HOST}.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("SOLARWINDS_PORT", DEFAULT_PORT)),
        help=f"SolarWinds SWIS REST port. Default: {DEFAULT_PORT}.",
    )
    parser.add_argument(
        "--username",
        default=os.getenv("SOLARWINDS_USERNAME"),
        help="SolarWinds username. Can also be set with SOLARWINDS_USERNAME.",
    )
    parser.add_argument(
        "--password",
        default=os.getenv("SOLARWINDS_PASSWORD"),
        help="SolarWinds password. Can also be set with SOLARWINDS_PASSWORD.",
    )
    parser.add_argument(
        "--keepass-entry",
        help="Optional KeePass entry title/path for SolarWinds credentials.",
    )
    parser.add_argument(
        "--credentials-file",
        default=os.getenv("SOLARWINDS_CREDENTIALS_FILE", DEFAULT_CREDENTIALS_FILE),
        help=(
            "login.json path. Uses credentials.py get_device_auth() from this "
            f"script folder to resolve username/password. Default: {DEFAULT_CREDENTIALS_FILE}."
        ),
    )
    parser.add_argument(
        "--no-credentials-file",
        action="store_true",
        help="Do not use credentials.py/login.json; prompt or use username/password options instead.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"Maximum rows to return. Default: {DEFAULT_LIMIT}.",
    )
    parser.add_argument(
        "--down",
        action="store_true",
        help="Only return down nodes. Equivalent to --status 2.",
    )
    parser.add_argument(
        "--status",
        type=int,
        help="Filter by Orion node status code. Down is usually 2.",
    )
    parser.add_argument(
        "--location",
        help="Filter by node custom property location using a contains match.",
    )
    parser.add_argument(
        "--location-field",
        default="Location",
        help="Custom property field to use for --location. Default: Location.",
    )
    parser.add_argument(
        "--list-custom-properties",
        action="store_true",
        help="List available Orion.NodesCustomProperties field names and exit.",
    )
    parser.add_argument(
        "--query",
        help="Run a custom SWQL query instead of building one from options.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT,
        help=f"HTTP timeout in seconds. Default: {DEFAULT_TIMEOUT}.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify the SolarWinds HTTPS certificate. Default is disabled.",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="Print the raw JSON response instead of a table.",
    )
    parser.add_argument(
        "--xlsx-file",
        help="Write query results to an XLSX file.",
    )
    return parser.parse_args()


def swql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def valid_identifier(value: str) -> str:
    if not value.replace("_", "").isalnum() or value[0].isdigit():
        raise ValueError(f"Invalid SWQL field name: {value}")
    return value


def build_query(args: argparse.Namespace) -> str:
    if args.list_custom_properties:
        return (
            "SELECT Name "
            "FROM Metadata.Property "
            "WHERE EntityName = 'Orion.NodesCustomProperties' "
            "ORDER BY Name"
        )

    if args.query:
        return args.query

    where_parts: list[str] = []
    status = 2 if args.down else args.status
    if status is not None:
        where_parts.append(f"n.Status = {status}")

    location_select = ""
    location_join = ""
    if args.location:
        location_field = valid_identifier(args.location_field)
        location_select = f", cp.{location_field} AS Location"
        location_join = " LEFT JOIN Orion.NodesCustomProperties cp ON n.NodeID = cp.NodeID"
        where_parts.append(f"cp.{location_field} LIKE {swql_string('%' + args.location + '%')}")

    where_clause = f" WHERE {' AND '.join(where_parts)}" if where_parts else ""

    return (
        "SELECT TOP {limit} "
        "n.NodeID, n.Caption, n.IPAddress, n.Status, n.StatusDescription, "
        "n.Vendor, n.MachineType{location_select} "
        "FROM Orion.Nodes n"
        "{location_join}"
        "{where_clause} "
        "ORDER BY n.Caption"
    ).format(
        limit=args.limit,
        location_select=location_select,
        location_join=location_join,
        where_clause=where_clause,
    )


def get_credentials(args: argparse.Namespace) -> tuple[str, str]:
    if args.username and args.password:
        return args.username, args.password

    if args.keepass_entry:
        try:
            from KeePass import KeePassVault
        except ImportError as exc:
            raise RuntimeError("Could not import KeePass.py from this directory.") from exc
        return KeePassVault().get_credentials(args.keepass_entry)

    if args.credentials_file and not args.no_credentials_file:
        try:
            from credentials import get_device_auth
        except ImportError as exc:
            raise RuntimeError("Could not import credentials.py from this directory.") from exc

        auth = get_device_auth(args.credentials_file)
        username = auth.get("auth_username")
        password = auth.get("auth_password")
        if not username or not password:
            raise ValueError(
                f"{args.credentials_file} did not provide auth_username/auth_password."
        )
        return str(username), str(password)

    username = args.username or input("SolarWinds username: ").strip()
    password = args.password or getpass.getpass("SolarWinds password: ")
    if not username or not password:
        raise ValueError("SolarWinds username and password are required.")
    return username, password


def query_url(host: str, port: int) -> str:
    host = host.strip()
    if host.startswith("https://"):
        host = host.removeprefix("https://")
    elif host.startswith("http://"):
        host = host.removeprefix("http://")
    return f"https://{host.rstrip('/')}:{port}/SolarWinds/InformationService/v3/Json/Query"


def run_query(args: argparse.Namespace, username: str, password: str) -> dict[str, Any]:
    if not args.verify:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    response = requests.get(
        query_url(args.host, args.port),
        params={"query": build_query(args)},
        auth=HTTPBasicAuth(username, password),
        verify=args.verify,
        timeout=args.timeout,
        headers={"Accept": "application/json"},
    )
    response.raise_for_status()
    return response.json()


def print_table(results: list[dict[str, Any]], custom_headers: bool = False) -> None:
    if not results:
        print("SolarWinds API responded, but the query returned no rows.")
        return

    if custom_headers:
        headers = list(results[0].keys())
    else:
        headers = ["NodeID", "Caption", "IPAddress", "Status", "StatusDescription", "Vendor", "MachineType"]
        if any("Location" in row for row in results):
            headers.append("Location")

    widths = {
        header: max(len(header), *(len(str(row.get(header, ""))) for row in results))
        for header in headers
    }

    print("  ".join(header.ljust(widths[header]) for header in headers))
    print("  ".join("-" * widths[header] for header in headers))
    for row in results:
        print("  ".join(str(row.get(header, "")).ljust(widths[header]) for header in headers))


def result_headers(results: list[dict[str, Any]], custom_headers: bool = False) -> list[str]:
    if not results:
        return []
    if custom_headers:
        return list(results[0].keys())

    headers = ["NodeID", "Caption", "IPAddress", "Status", "StatusDescription", "Vendor", "MachineType"]
    if any("Location" in row for row in results):
        headers.append("Location")
    return headers


def excel_col_name(index: int) -> str:
    name = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        name = chr(65 + remainder) + name
    return name


def worksheet_xml(headers: list[str], rows: list[dict[str, Any]]) -> str:
    xml_rows: list[str] = []
    all_rows = [headers] + [[row.get(header, "") for header in headers] for row in rows]

    for row_index, row_values in enumerate(all_rows, start=1):
        cells: list[str] = []
        for col_index, value in enumerate(row_values, start=1):
            cell_ref = f"{excel_col_name(col_index)}{row_index}"
            text = "" if value is None else str(value)
            cells.append(
                f'<c r="{cell_ref}" t="inlineStr"><is><t>{escape(text)}</t></is></c>'
            )
        xml_rows.append(f'<row r="{row_index}">{"".join(cells)}</row>')

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_rows)}</sheetData>'
        '</worksheet>'
    )


def write_xlsx(path: str, results: list[dict[str, Any]], custom_headers: bool = False) -> None:
    headers = result_headers(results, custom_headers=custom_headers)
    output_path = Path(path).expanduser()

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="SolarWinds Nodes" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )

    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as workbook_zip:
        workbook_zip.writestr("[Content_Types].xml", content_types)
        workbook_zip.writestr("_rels/.rels", root_rels)
        workbook_zip.writestr("xl/workbook.xml", workbook)
        workbook_zip.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        workbook_zip.writestr("xl/worksheets/sheet1.xml", worksheet_xml(headers, results))


def main() -> int:
    args = parse_args()
    try:
        username, password = get_credentials(args)
        payload = run_query(args, username, password)
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else "unknown"
        print(f"SolarWinds API returned HTTP {status}: {exc}", file=sys.stderr)
        if exc.response is not None and exc.response.text:
            print(exc.response.text, file=sys.stderr)
        if status in (401, 403):
            print("Check the username/password and SolarWinds account permissions.", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        print(f"SolarWinds API request failed: {exc}", file=sys.stderr)
        return 1
    except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"Input or response error: {exc}", file=sys.stderr)
        return 2

    custom_headers = bool(args.query or args.list_custom_properties)
    results = payload.get("results", [])

    if args.xlsx_file:
        write_xlsx(args.xlsx_file, results, custom_headers=custom_headers)
        print(f"Wrote {len(results)} row(s) to {args.xlsx_file}.")
    elif args.raw:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print_table(results, custom_headers=custom_headers)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
