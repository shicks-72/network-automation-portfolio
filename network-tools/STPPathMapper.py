#!/usr/bin/env python3
"""Trace a Cisco STP root path by following the root port to each neighbor."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from typing import Any


DEFAULT_DEVICE_TYPE = "cisco_ios"
DEFAULT_TIMEOUT = 30
DEFAULT_MAX_HOPS = 20


@dataclass
class Neighbor:
    protocol: str
    local_interface: str
    remote_device: str | None = None
    remote_interface: str | None = None
    management_ip: str | None = None


@dataclass
class StpInfo:
    vlan: str
    protocol: str | None
    root_address: str | None
    root_cost: str | None
    root_port: str | None
    bridge_address: str | None
    is_root: bool


@dataclass
class Hop:
    hop: int
    host: str
    prompt: str
    vlan: str
    is_root: bool
    root_address: str | None
    bridge_address: str | None
    root_cost: str | None
    root_port: str | None
    next_neighbor: dict[str, Any] | None
    status: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Start at a seed Cisco switch and follow the STP root port neighbor "
            "until the VLAN root bridge is reached or the path cannot continue."
        )
    )
    parser.add_argument("--seed", required=True, help="Seed switch hostname or management IP.")
    parser.add_argument("--vlan", required=True, help="VLAN ID or VLAN name accepted by IOS.")
    parser.add_argument(
        "--username",
        default=os.getenv("STP_USERNAME") or os.getenv("DEVICE_USERNAME"),
        help="SSH username. Can also be set with STP_USERNAME or DEVICE_USERNAME.",
    )
    parser.add_argument(
        "--password",
        default=os.getenv("STP_PASSWORD") or os.getenv("DEVICE_PASSWORD"),
        help="SSH password. Can also be set with STP_PASSWORD or DEVICE_PASSWORD.",
    )
    parser.add_argument(
        "--secret",
        default=os.getenv("STP_ENABLE_PASSWORD") or os.getenv("DEVICE_ENABLE_PASSWORD"),
        help="Optional enable password.",
    )
    parser.add_argument(
        "--device-type",
        default=os.getenv("STP_DEVICE_TYPE", DEFAULT_DEVICE_TYPE),
        help=f"Netmiko device_type. Default: {DEFAULT_DEVICE_TYPE}.",
    )
    parser.add_argument(
        "--neighbor-protocol",
        choices=("cdp", "lldp", "both"),
        default="both",
        help="Neighbor protocol to use for next-hop discovery. Default: both.",
    )
    parser.add_argument(
        "--domain-suffix",
        help="Optional DNS suffix to append when a neighbor has a name but no management IP.",
    )
    parser.add_argument(
        "--max-hops",
        type=int,
        default=DEFAULT_MAX_HOPS,
        help=f"Safety stop. Default: {DEFAULT_MAX_HOPS}.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT,
        help=f"SSH timeout in seconds. Default: {DEFAULT_TIMEOUT}.",
    )
    parser.add_argument(
        "--no-enable",
        action="store_true",
        help="Do not enter enable mode even if an enable secret is provided.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the final path as JSON instead of a table.",
    )
    parser.add_argument("--output-file", help="Write the final path JSON to this file.")
    parser.add_argument("--verbose", action="store_true", help="Print progress to stderr.")
    return parser.parse_args()


def require_credentials(args: argparse.Namespace) -> tuple[str, str]:
    username = args.username or input("SSH username: ").strip()
    password = args.password or getpass.getpass("SSH password: ")
    if not username or not password:
        raise ValueError("SSH username and password are required.")
    return username, password


def log(args: argparse.Namespace, message: str) -> None:
    if args.verbose:
        print(message, file=sys.stderr)


def canonical_interface(value: str | None) -> str:
    if not value:
        return ""

    text = re.sub(r"\s+", "", value.strip().lower())
    replacements = [
        ("twentyfivegigabitethernet", "twe"),
        ("twentyfivegige", "twe"),
        ("twentyfivegig", "twe"),
        ("fortygigabitethernet", "fo"),
        ("fortygige", "fo"),
        ("tengigabitethernet", "te"),
        ("tengige", "te"),
        ("gigabitethernet", "gi"),
        ("fastethernet", "fa"),
        ("ethernet", "eth"),
        ("port-channel", "po"),
        ("portchannel", "po"),
        ("vlan", "vl"),
    ]
    for long_name, short_name in replacements:
        if text.startswith(long_name):
            return short_name + text.removeprefix(long_name)
    return text


def clean_prompt(prompt: str) -> str:
    return prompt.strip().rstrip("#>").strip()


def section_between(output: str, start: str, end: str) -> str:
    start_match = re.search(start, output, re.IGNORECASE)
    if not start_match:
        return ""
    end_match = re.search(end, output[start_match.end() :], re.IGNORECASE)
    if not end_match:
        return output[start_match.start() :]
    end_index = start_match.end() + end_match.start()
    return output[start_match.start() : end_index]


def parse_stp(output: str, vlan: str) -> StpInfo:
    if "% " in output and "not exist" in output.lower():
        raise ValueError(output.strip())

    root_section = section_between(output, r"Root ID", r"\n\s*Bridge ID")
    bridge_section = section_between(output, r"Bridge ID", r"\n\s*Interface\s+")

    protocol_match = re.search(r"Spanning tree enabled protocol\s+(\S+)", output, re.IGNORECASE)
    root_address_match = re.search(r"Address\s+([0-9a-f.]+)", root_section, re.IGNORECASE)
    root_cost_match = re.search(r"\bCost\s+(\d+)", root_section, re.IGNORECASE)
    root_port_match = re.search(r"\bPort\s+\d+\s+\(([^)]+)\)", root_section, re.IGNORECASE)
    if not root_port_match:
        root_port_match = re.search(r"\bPort\s+(.+)", root_section, re.IGNORECASE)
    bridge_address_match = re.search(r"Address\s+([0-9a-f.]+)", bridge_section, re.IGNORECASE)

    root_address = root_address_match.group(1) if root_address_match else None
    bridge_address = bridge_address_match.group(1) if bridge_address_match else None
    root_port = root_port_match.group(1).strip() if root_port_match else None
    is_root = "this bridge is the root" in output.lower()
    if root_address and bridge_address and root_address.lower() == bridge_address.lower():
        is_root = True

    return StpInfo(
        vlan=str(vlan),
        protocol=protocol_match.group(1) if protocol_match else None,
        root_address=root_address,
        root_cost=root_cost_match.group(1) if root_cost_match else None,
        root_port=None if is_root else root_port,
        bridge_address=bridge_address,
        is_root=is_root,
    )


def parse_cdp_neighbors(output: str) -> list[Neighbor]:
    neighbors: list[Neighbor] = []
    blocks = re.split(r"\n-+\n", output)

    for block in blocks:
        if "Device ID:" not in block or "Interface:" not in block:
            continue

        device_match = re.search(r"Device ID:\s*(.+)", block)
        interface_match = re.search(
            r"Interface:\s*([^,]+),\s*Port ID \(outgoing port\):\s*(.+)",
            block,
        )
        ip_match = re.search(r"IP address:\s*([0-9.]+)", block)

        if not interface_match:
            continue

        neighbors.append(
            Neighbor(
                protocol="cdp",
                local_interface=interface_match.group(1).strip(),
                remote_device=device_match.group(1).strip() if device_match else None,
                remote_interface=interface_match.group(2).strip(),
                management_ip=ip_match.group(1).strip() if ip_match else None,
            )
        )

    return neighbors


def parse_lldp_neighbors(output: str) -> list[Neighbor]:
    neighbors: list[Neighbor] = []
    blocks = re.split(r"\n-+\n", output)

    for block in blocks:
        if "Local Intf:" not in block:
            continue

        local_match = re.search(r"Local Intf:\s*(.+)", block)
        system_match = re.search(r"System Name:\s*(.+)", block)
        port_match = re.search(r"Port id:\s*(.+)", block, re.IGNORECASE)
        ip_match = re.search(r"\bIP:\s*([0-9.]+)", block)

        if not local_match:
            continue

        neighbors.append(
            Neighbor(
                protocol="lldp",
                local_interface=local_match.group(1).strip(),
                remote_device=system_match.group(1).strip() if system_match else None,
                remote_interface=port_match.group(1).strip() if port_match else None,
                management_ip=ip_match.group(1).strip() if ip_match else None,
            )
        )

    return neighbors


def find_neighbor(root_port: str | None, neighbors: list[Neighbor]) -> Neighbor | None:
    root_port_key = canonical_interface(root_port)
    if not root_port_key:
        return None

    for neighbor in neighbors:
        if canonical_interface(neighbor.local_interface) == root_port_key:
            return neighbor
    return None


def neighbor_target(neighbor: Neighbor, domain_suffix: str | None) -> str | None:
    if neighbor.management_ip:
        return neighbor.management_ip
    if not neighbor.remote_device:
        return None

    name = neighbor.remote_device.split()[0].rstrip(".")
    if domain_suffix and "." not in name:
        return f"{name}.{domain_suffix.lstrip('.')}"
    return name


def connect_device(host: str, args: argparse.Namespace, username: str, password: str):
    try:
        from netmiko import ConnectHandler
    except ImportError as exc:
        raise RuntimeError(
            "Netmiko is required. Run with the project venv, for example: "
            "venv/bin/python STPPathMapper.py --seed <device> --vlan <vlan>"
        ) from exc

    conn = ConnectHandler(
        device_type=args.device_type,
        host=host,
        username=username,
        password=password,
        secret=args.secret or "",
        timeout=args.timeout,
        conn_timeout=args.timeout,
        banner_timeout=args.timeout,
        auth_timeout=args.timeout,
        fast_cli=False,
    )
    if args.secret and not args.no_enable:
        conn.enable()
    return conn


def collect_neighbors(conn, args: argparse.Namespace) -> list[Neighbor]:
    neighbors: list[Neighbor] = []

    if args.neighbor_protocol in ("cdp", "both"):
        cdp_output = conn.send_command("show cdp neighbors detail")
        neighbors.extend(parse_cdp_neighbors(cdp_output))

    if args.neighbor_protocol in ("lldp", "both"):
        lldp_output = conn.send_command("show lldp neighbors detail")
        neighbors.extend(parse_lldp_neighbors(lldp_output))

    return neighbors


def trace_path(args: argparse.Namespace) -> list[Hop]:
    username, password = require_credentials(args)
    current_host = args.seed
    visited: set[str] = set()
    path: list[Hop] = []

    for hop_index in range(1, args.max_hops + 1):
        visit_key = current_host.lower()
        if visit_key in visited:
            path.append(
                Hop(
                    hop=hop_index,
                    host=current_host,
                    prompt="",
                    vlan=args.vlan,
                    is_root=False,
                    root_address=None,
                    bridge_address=None,
                    root_cost=None,
                    root_port=None,
                    next_neighbor=None,
                    status="stopped: loop detected",
                )
            )
            break
        visited.add(visit_key)

        log(args, f"[hop {hop_index}] connecting to {current_host}")
        conn = connect_device(current_host, args, username, password)
        try:
            prompt = clean_prompt(conn.find_prompt())
            stp_output = conn.send_command(f"show spanning-tree vlan {args.vlan}")
            stp = parse_stp(stp_output, args.vlan)

            if stp.is_root:
                path.append(
                    Hop(
                        hop=hop_index,
                        host=current_host,
                        prompt=prompt,
                        vlan=args.vlan,
                        is_root=True,
                        root_address=stp.root_address,
                        bridge_address=stp.bridge_address,
                        root_cost=stp.root_cost,
                        root_port=stp.root_port,
                        next_neighbor=None,
                        status="reached STP root",
                    )
                )
                break

            neighbors = collect_neighbors(conn, args)
            next_neighbor = find_neighbor(stp.root_port, neighbors)
            next_target = neighbor_target(next_neighbor, args.domain_suffix) if next_neighbor else None

            status = "following root port"
            if not next_neighbor:
                status = f"stopped: no CDP/LLDP neighbor found on root port {stp.root_port}"
            elif not next_target:
                status = f"stopped: neighbor on {stp.root_port} has no management IP/name"

            path.append(
                Hop(
                    hop=hop_index,
                    host=current_host,
                    prompt=prompt,
                    vlan=args.vlan,
                    is_root=False,
                    root_address=stp.root_address,
                    bridge_address=stp.bridge_address,
                    root_cost=stp.root_cost,
                    root_port=stp.root_port,
                    next_neighbor=asdict(next_neighbor) if next_neighbor else None,
                    status=status,
                )
            )

            if not next_target:
                break
            current_host = next_target
        finally:
            conn.disconnect()
    else:
        path.append(
            Hop(
                hop=args.max_hops,
                host=current_host,
                prompt="",
                vlan=args.vlan,
                is_root=False,
                root_address=None,
                bridge_address=None,
                root_cost=None,
                root_port=None,
                next_neighbor=None,
                status=f"stopped: max hops {args.max_hops} reached",
            )
        )

    return path


def print_table(path: list[Hop]) -> None:
    headers = ["Hop", "Host", "Prompt", "Root Port", "Root Cost", "Next Neighbor", "Status"]
    rows: list[list[str]] = []

    for hop in path:
        neighbor = hop.next_neighbor or {}
        next_neighbor = neighbor.get("management_ip") or neighbor.get("remote_device") or ""
        rows.append(
            [
                str(hop.hop),
                hop.host,
                hop.prompt,
                hop.root_port or "",
                hop.root_cost or "",
                next_neighbor,
                hop.status,
            ]
        )

    widths = [
        max(len(headers[index]), *(len(row[index]) for row in rows)) if rows else len(header)
        for index, header in enumerate(headers)
    ]

    print("  ".join(header.ljust(widths[index]) for index, header in enumerate(headers)))
    print("  ".join("-" * widths[index] for index in range(len(headers))))
    for row in rows:
        print("  ".join(row[index].ljust(widths[index]) for index in range(len(headers))))


def main() -> int:
    args = parse_args()
    try:
        path = trace_path(args)
    except Exception as exc:
        print(f"STP path mapping failed: {exc}", file=sys.stderr)
        return 1

    data = [asdict(hop) for hop in path]
    if args.output_file:
        with open(args.output_file, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")

    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print_table(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
