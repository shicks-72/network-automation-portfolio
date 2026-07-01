#!/usr/bin/env python3
"""Ansible dynamic inventory backed by the NetBrain device API."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
from typing import Any

import requests
import urllib3


DEFAULT_HOST = "10.14.124.113"
DEFAULT_SCHEME = "https"
DEFAULT_TIMEOUT = 90
DEFAULT_LIMIT = 100
DEFAULT_TENANT_ID = "546f4a7d-39da-b05e-bb83-bf88e3fda1ba"
DEFAULT_DOMAIN_ID = "5c54cdf5-42e5-4d34-9333-6a3d06faea79"
SUCCESS_CODE = 790200
UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)

# Add hostname/name substrings here to keep the inventory scoped by default.
# Example: ["USACRS", "USACAN"]
DEFAULT_HOSTNAME_CONTAINS = ["USACRS"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build an Ansible dynamic inventory from NetBrain devices."
    )
    parser.add_argument("--list", action="store_true", help="Print full inventory JSON.")
    parser.add_argument("--host", help="Print host variables for one host.")
    parser.add_argument(
        "--netbrain-host",
        default=os.getenv("NB_HOST", DEFAULT_HOST),
        help=f"NetBrain Web/API server hostname or IP. Default: {DEFAULT_HOST}.",
    )
    parser.add_argument(
        "--scheme",
        choices=("http", "https"),
        default=os.getenv("NB_SCHEME", DEFAULT_SCHEME),
        help=f"NetBrain API URL scheme. Default: {DEFAULT_SCHEME}.",
    )
    parser.add_argument(
        "--username",
        default=os.getenv("NB_USERNAME"),
        help="NetBrain username. Can also be set with NB_USERNAME.",
    )
    parser.add_argument(
        "--password",
        default=os.getenv("NB_PASSWORD"),
        help="NetBrain password. Can also be set with NB_PASSWORD.",
    )
    parser.add_argument(
        "--authentication-id",
        default=os.getenv("NB_AUTHENTICATION_ID"),
        help="Optional NetBrain external authentication ID.",
    )
    parser.add_argument(
        "--tenant-id",
        default=os.getenv("NB_TENANT_ID", DEFAULT_TENANT_ID),
        help="Optional NetBrain tenant ID for the working domain.",
    )
    parser.add_argument(
        "--tenant-name",
        default=os.getenv("NB_TENANT_NAME"),
        help="Optional NetBrain tenant name. Used when tenant ID is not provided.",
    )
    parser.add_argument(
        "--domain-id",
        default=os.getenv("NB_DOMAIN_ID", DEFAULT_DOMAIN_ID),
        help="Optional NetBrain domain ID for the working domain.",
    )
    parser.add_argument(
        "--domain-name",
        default=os.getenv("NB_DOMAIN_NAME"),
        help="Optional NetBrain domain name. Used when domain ID is not provided.",
    )
    parser.add_argument(
        "--no-auto-domain",
        action="store_true",
        help="Do not auto-select the only accessible tenant/domain.",
    )
    parser.add_argument(
        "--list-domains",
        action="store_true",
        help="Log in and print accessible NetBrain tenants/domains, then exit.",
    )
    parser.add_argument(
        "--debug-domains",
        action="store_true",
        help="Print raw tenant/domain/session API responses to locate the domain ID.",
    )
    parser.add_argument(
        "--domain-summary",
        action="store_true",
        help="Print concise tenant/domain field names and likely ID values, then exit.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=int(os.getenv("NB_PAGE_LIMIT", DEFAULT_LIMIT)),
        help=f"Devices per NetBrain API request. Default: {DEFAULT_LIMIT}.",
    )
    parser.add_argument(
        "--basic-attrs",
        action="store_true",
        help="Fetch only basic NetBrain device attributes.",
    )
    parser.add_argument(
        "--hostname-contains",
        action="append",
        default=[],
        help=(
            "Only include devices whose NetBrain hostname/name contains this text. "
            "Can be used more than once. Also supports NB_HOSTNAME_CONTAINS as a "
            "comma-separated list."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=int(os.getenv("NB_TIMEOUT", DEFAULT_TIMEOUT)),
        help=f"HTTP timeout in seconds. Default: {DEFAULT_TIMEOUT}.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        default=os.getenv("NB_VERIFY_TLS", "").lower() in ("1", "true", "yes"),
        help="Verify NetBrain HTTPS certificate. Default is disabled.",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="Print raw NetBrain devices JSON instead of Ansible inventory JSON.",
    )
    parser.add_argument(
        "--include-raw",
        action="store_true",
        help="Include the full NetBrain device object in each host's variables.",
    )
    return parser.parse_args()


def csv_env(name: str) -> list[str]:
    value = os.getenv(name, "")
    return [item.strip() for item in value.split(",") if item.strip()]


def base_url(args: argparse.Namespace) -> str:
    host = args.netbrain_host.strip().rstrip("/")
    if host.startswith("https://"):
        return host
    if host.startswith("http://"):
        return host
    return f"{args.scheme}://{host}"


def api_url(args: argparse.Namespace, path: str) -> str:
    return f"{base_url(args)}/ServicesAPI/API/V1/{path.lstrip('/')}"


def require_credentials(args: argparse.Namespace) -> tuple[str, str]:
    username = args.username
    password = args.password

    if sys.stdin.isatty() and not (username and password):
        username = username or input("NetBrain username: ").strip()
        password = password or getpass.getpass("NetBrain password: ")

    if not username or not password:
        raise ValueError("NetBrain credentials are required. Set NB_USERNAME and NB_PASSWORD.")
    return username, password


def check_netbrain_status(payload: dict[str, Any], action: str) -> None:
    status_code = payload.get("statusCode")
    if status_code in (None, SUCCESS_CODE):
        return
    description = payload.get("statusDescription", "No statusDescription returned.")
    raise RuntimeError(f"{action} failed: {status_code} {description}")


class NetBrainClient:
    def __init__(self, args: argparse.Namespace, username: str, password: str) -> None:
        self.args = args
        self.username = username
        self.password = password
        self.session = requests.Session()
        self.session.headers.update(
            {"Accept": "application/json", "Content-Type": "application/json"}
        )
        self.token: str | None = None

    def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        response = self.session.request(
            method,
            api_url(self.args, path),
            timeout=self.args.timeout,
            verify=self.args.verify,
            **kwargs,
        )
        response.raise_for_status()
        if not response.text.strip():
            return {}
        return response.json()

    def probe(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        response = self.session.request(
            method,
            api_url(self.args, path),
            timeout=self.args.timeout,
            verify=self.args.verify,
            **kwargs,
        )
        result: dict[str, Any] = {
            "method": method,
            "path": path,
            "url": response.url,
            "http_status": response.status_code,
        }
        try:
            result["body"] = response.json()
        except ValueError:
            result["body"] = response.text
        return result

    def login(self) -> None:
        body = {"username": self.username, "password": self.password}
        if self.args.authentication_id:
            body["authentication_id"] = self.args.authentication_id

        payload = self.request("POST", "Session", json=body)
        check_netbrain_status(payload, "NetBrain login")
        token = payload.get("token")
        if not token:
            raise RuntimeError("NetBrain login response did not include a token.")
        self.token = str(token)
        self.session.headers["Token"] = self.token

    def logout(self) -> None:
        if not self.token:
            return
        try:
            self.request("DELETE", "Session")
        except requests.RequestException:
            pass

    def get_tenants(self) -> list[dict[str, Any]]:
        payload = self.request("GET", "CMDB/Tenants")
        check_netbrain_status(payload, "Get NetBrain tenants")
        return list(payload.get("tenants", []))

    def get_domains(self, tenant_id: str) -> list[dict[str, Any]]:
        payload = self.request("GET", "CMDB/Domains", params={"tenantId": tenant_id})
        check_netbrain_status(payload, "Get NetBrain domains")
        return [normalize_domain(domain) for domain in payload.get("domains", [])]

    def list_domains(self) -> list[dict[str, Any]]:
        tenants = self.get_tenants()
        results: list[dict[str, Any]] = []

        for tenant in tenants:
            tenant_id = str(tenant.get("tenantId", ""))
            tenant_info = {
                "tenantId": tenant.get("tenantId"),
                "tenantName": tenant.get("tenantName"),
                "domains": [],
            }
            if tenant_id:
                tenant_info["domains"] = self.get_domains(tenant_id)
            results.append(tenant_info)

        return results

    def debug_domains(self) -> dict[str, Any]:
        diagnostics: dict[str, Any] = {
            "base_url": base_url(self.args),
            "probes": [],
        }

        tenants_response = self.probe("GET", "CMDB/Tenants")
        diagnostics["probes"].append(tenants_response)

        tenants = tenants_response.get("body", {}).get("tenants", [])
        for tenant in tenants:
            tenant_id = tenant.get("tenantId")
            if not tenant_id:
                continue
            diagnostics["probes"].append(
                self.probe("GET", "CMDB/Domains", params={"tenantId": tenant_id})
            )
            diagnostics["probes"].append(
                self.probe("GET", "Session/CurrentDomain", params={"tenantId": tenant_id})
            )

        diagnostics["probes"].append(self.probe("GET", "Session/CurrentDomain"))
        diagnostics["probes"].append(self.probe("GET", "Session"))
        return diagnostics

    def domain_summary(self) -> dict[str, Any]:
        tenants = self.get_tenants()
        summaries: list[dict[str, Any]] = []

        for tenant in tenants:
            tenant_id = str(tenant.get("tenantId", ""))
            domains = self.get_domains(tenant_id) if tenant_id else []
            summaries.append(
                {
                    "tenant": tenant,
                    "tenant_keys": sorted(tenant.keys()),
                    "domains": [
                        {
                            "domain": domain,
                            "domain_keys": sorted(domain.keys()),
                            "uuid_values": find_uuid_values(domain),
                        }
                        for domain in domains
                    ],
                }
            )

        return {"tenants": summaries}

    def set_current_domain(self) -> bool:
        tenant_id = self.args.tenant_id
        domain_id = self.args.domain_id

        if not tenant_id:
            tenants = self.get_tenants()
            tenant_id = select_by_name_or_single(
                tenants,
                id_key="tenantId",
                name_key="tenantName",
                requested_name=self.args.tenant_name,
                auto_select=not self.args.no_auto_domain,
                object_name="tenant",
            )

        if not tenant_id:
            return False

        if not domain_id:
            domains = self.get_domains(tenant_id)
            domain_id = select_by_name_or_single(
                domains,
                id_key="domainId",
                name_key="domainName",
                requested_name=self.args.domain_name,
                auto_select=not self.args.no_auto_domain,
                object_name="domain",
            )

        body: dict[str, str] = {"tenantId": tenant_id}
        if domain_id:
            body["domainId"] = domain_id

        payload = self.request("PUT", "Session/CurrentDomain", json=body)
        check_netbrain_status(payload, "Set NetBrain working domain")
        return True

    def get_devices(self) -> list[dict[str, Any]]:
        devices: list[dict[str, Any]] = []
        skip = 0
        limit = max(10, min(self.args.limit, 100))

        while True:
            params: dict[str, Any] = {
                "skip": skip,
                "limit": limit,
                "fullattr": 0 if self.args.basic_attrs else 1,
                "version": 1,
            }
            payload = self.request("GET", "CMDB/Devices", params=params)
            check_netbrain_status(payload, "Get NetBrain devices")

            page = list(payload.get("devices", []))
            devices.extend(page)

            total = payload.get("totalResultCount")
            if isinstance(total, int) and len(devices) >= total:
                break
            if len(page) < limit:
                break
            skip += limit

        return devices


def select_by_name_or_single(
    objects: list[dict[str, Any]],
    *,
    id_key: str,
    name_key: str,
    requested_name: str | None,
    auto_select: bool,
    object_name: str,
) -> str | None:
    if requested_name:
        for item in objects:
            if str(item.get(name_key, "")).lower() == requested_name.lower():
                return str(item[id_key])
        raise ValueError(f"NetBrain {object_name} named {requested_name!r} was not found.")

    if auto_select and len(objects) == 1:
        return str(objects[0][id_key])

    return None


def normalize_domain(domain: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(domain)
    if not normalized.get("domainName"):
        normalized["domainName"] = first_value(domain, "name", "tenantName")
    return normalized


def first_value(data: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return value
    return None


def find_uuid_values(data: Any, prefix: str = "") -> list[dict[str, str]]:
    values: list[dict[str, str]] = []
    if isinstance(data, dict):
        for key, value in data.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            values.extend(find_uuid_values(value, path))
    elif isinstance(data, list):
        for index, value in enumerate(data):
            values.extend(find_uuid_values(value, f"{prefix}[{index}]"))
    elif isinstance(data, str) and UUID_RE.search(data):
        values.append({"path": prefix, "value": data})
    return values


def hostname_filters(args: argparse.Namespace) -> list[str]:
    filters = DEFAULT_HOSTNAME_CONTAINS + csv_env("NB_HOSTNAME_CONTAINS")
    filters.extend(args.hostname_contains)
    return list(dict.fromkeys(item.strip() for item in filters if item.strip()))


def device_matches_hostname_filter(device: dict[str, Any], filters: list[str]) -> bool:
    if not filters:
        return True

    device_name = str(first_value(device, "hostname", "name") or "")
    device_name = device_name.lower()
    return any(match.lower() in device_name for match in filters)


def filter_devices(devices: list[dict[str, Any]], args: argparse.Namespace) -> list[dict[str, Any]]:
    filters = hostname_filters(args)
    return [device for device in devices if device_matches_hostname_filter(device, filters)]


def inventory_hostname(device: dict[str, Any], used_names: set[str]) -> str:
    base = str(first_value(device, "hostname", "name", "mgmtIP", "ip") or "unknown")
    base = base.strip() or "unknown"
    name = base
    counter = 2
    while name in used_names:
        name = f"{base}_{counter}"
        counter += 1
    used_names.add(name)
    return name


def sanitize_group(value: Any, prefix: str) -> str | None:
    if value in (None, ""):
        return None
    group = re.sub(r"[^A-Za-z0-9_]", "_", str(value).strip().lower())
    group = re.sub(r"_+", "_", group).strip("_")
    if not group:
        return None
    if group[0].isdigit():
        group = f"{prefix}_{group}"
    return f"{prefix}_{group}"


def add_group(inventory: dict[str, Any], group: str | None, hostname: str) -> None:
    if not group:
        return
    inventory.setdefault(group, {"hosts": []})
    inventory[group]["hosts"].append(hostname)
    children = inventory["all"].setdefault("children", [])
    if group not in children:
        children.append(group)


def build_inventory(devices: list[dict[str, Any]], include_raw: bool = False) -> dict[str, Any]:
    inventory: dict[str, Any] = {
        "_meta": {"hostvars": {}},
        "all": {"children": ["netbrain"]},
        "netbrain": {"hosts": []},
    }
    used_names: set[str] = set()

    for device in devices:
        hostname = inventory_hostname(device, used_names)
        mgmt_ip = first_value(device, "mgmtIP", "mgmtIp", "managementIp", "ip")
        vendor = first_value(device, "vendor")
        device_type = first_value(device, "subTypeName", "deviceTypeName", "driverName")
        site = first_value(device, "site")

        hostvars = {
            "ansible_host": mgmt_ip,
            "netbrain_id": first_value(device, "id", "deviceID", "devicesID"),
            "netbrain_name": first_value(device, "name", "hostname"),
            "netbrain_mgmt_ip": mgmt_ip,
            "netbrain_vendor": vendor,
            "netbrain_model": first_value(device, "model"),
            "netbrain_os": first_value(device, "os"),
            "netbrain_os_version": first_value(device, "ver", "version"),
            "netbrain_serial": first_value(device, "sn", "serialNumber"),
            "netbrain_site": site,
            "netbrain_location": first_value(device, "loc"),
            "netbrain_mgmt_interface": first_value(device, "mgmtIntf"),
            "netbrain_snmp_name": first_value(device, "snmpName"),
            "netbrain_last_discovery": first_value(device, "lDiscoveryTime"),
            "netbrain_device_type": device_type,
        }
        if include_raw:
            hostvars["netbrain_raw"] = device
        inventory["_meta"]["hostvars"][hostname] = {
            key: value for key, value in hostvars.items() if value is not None
        }
        inventory["netbrain"]["hosts"].append(hostname)

        add_group(inventory, sanitize_group(vendor, "vendor"), hostname)
        add_group(inventory, sanitize_group(device_type, "type"), hostname)
        add_group(inventory, sanitize_group(site, "site"), hostname)

    return inventory


def run(args: argparse.Namespace) -> Any:
    username, password = require_credentials(args)
    if not args.verify:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    client = NetBrainClient(args, username, password)
    try:
        client.login()
        if args.debug_domains:
            return client.debug_domains()
        if args.domain_summary:
            return client.domain_summary()
        if args.list_domains:
            return client.list_domains()
        if not client.set_current_domain():
            raise RuntimeError(
                "No NetBrain tenant/domain was selected. Run "
                "./NBInventory.py --list-domains, then set NB_TENANT_ID and "
                "NB_DOMAIN_ID or pass --tenant-id and --domain-id."
            )
        return filter_devices(client.get_devices(), args)
    finally:
        client.logout()


def main() -> int:
    args = parse_args()
    if (
        not args.list
        and not args.host
        and not args.raw
        and not args.list_domains
        and not args.debug_domains
        and not args.domain_summary
    ):
        args.list = True

    try:
        devices = run(args)
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else "unknown"
        print(f"NetBrain API returned HTTP {status}: {exc}", file=sys.stderr)
        if exc.response is not None and exc.response.text:
            print(exc.response.text, file=sys.stderr)
        return 1
    except (requests.RequestException, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"NetBrain inventory error: {exc}", file=sys.stderr)
        return 2

    if args.raw:
        print(json.dumps(devices, indent=2, sort_keys=True))
        return 0

    if args.list_domains or args.debug_domains or args.domain_summary:
        print(json.dumps(devices, indent=2, sort_keys=True))
        return 0

    inventory = build_inventory(devices, include_raw=args.include_raw)
    if args.host:
        print(json.dumps(inventory["_meta"]["hostvars"].get(args.host, {}), indent=2))
    else:
        print(json.dumps(inventory, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
