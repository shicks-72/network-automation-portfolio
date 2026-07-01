#!/usr/bin/env python3
"""Trace a Cisco STP root path using Scrapli and credentials.py."""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from rich import print as rprint
from scrapli.exceptions import ScrapliAuthenticationFailed

from credentials import async_login

try:
    from Inventory import GROUPS
except ImportError:
    GROUPS = {}

# ---------------------------------------------------------------------------
# User-configurable defaults. CLI arguments can override these.
DEFAULT_SEED = ""
DEFAULT_VLAN = ""
DEFAULT_CREDS_FILE = (
    "/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/Documents/"
    "Python_Scripts/network-automation/login.json"
)
OUTPUT_DIR = Path("/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/testcdpnei")
DATESTAMP = datetime.now().strftime("%d%b%Y")
LOGIN_SEMAPHORE = asyncio.Semaphore(1)
SESSION_SEMAPHORE = asyncio.Semaphore(1)
MIN_OPS_TIMEOUT = 180
DEFAULT_MAX_HOPS = 20
DEFAULT_NEIGHBOR_PROTOCOL = "both"
# ---------------------------------------------------------------------------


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
            "Start at one Cisco seed switch and follow the STP root port neighbor "
            "until the VLAN root bridge is reached."
        )
    )
    parser.add_argument(
        "--seed",
        default=DEFAULT_SEED,
        help="Seed switch hostname or management IP.",
    )
    parser.add_argument(
        "--vlan",
        default=DEFAULT_VLAN,
        help="VLAN ID or VLAN name accepted by IOS XE.",
    )
    parser.add_argument(
        "--credentials-file",
        default=DEFAULT_CREDS_FILE,
        help=f"credentials.py login.json path. Default: {DEFAULT_CREDS_FILE}",
    )
    parser.add_argument(
        "--neighbor-protocol",
        choices=("cdp", "lldp", "both"),
        default=DEFAULT_NEIGHBOR_PROTOCOL,
        help=f"Neighbor protocol for next-hop discovery. Default: {DEFAULT_NEIGHBOR_PROTOCOL}.",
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
        default=MIN_OPS_TIMEOUT,
        help=f"Per-command timeout in seconds. Default: {MIN_OPS_TIMEOUT}.",
    )
    parser.add_argument(
        "--session-log",
        action="store_true",
        help="Write Scrapli session logs under OUTPUT_DIR/session_logs.",
    )
    parser.add_argument("--json", action="store_true", help="Print the final path as JSON.")
    parser.add_argument("--output-file", help="Optional explicit JSON output path.")
    parser.add_argument(
        "--show-auth-reference",
        action="store_true",
        help="Print the login.json/KeePass reference that will be used, without secrets.",
    )
    return parser.parse_args()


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


def is_port_channel(interface: str | None) -> bool:
    return canonical_interface(interface).startswith("po")


def parse_port_channel_members(output: str, port_channel: str | None) -> list[str]:
    port_channel_key = canonical_interface(port_channel)
    if not port_channel_key:
        return []

    members: list[str] = []
    for line in output.splitlines():
        if port_channel_key not in canonical_interface(line):
            continue
        for member in re.findall(
            r"\b((?:Gi|Te|Twe|Tw|Fo|Fa|Eth|Hu|Gig|Ten|TwentyFive|Forty)\S+)\([A-Za-z]\)",
            line,
            re.IGNORECASE,
        ):
            members.append(member)

    return list(dict.fromkeys(members))


def find_neighbor_on_members(
    members: list[str],
    neighbors: list[Neighbor],
) -> tuple[Neighbor | None, str | None]:
    for member in members:
        member_neighbor = find_neighbor(member, neighbors)
        if member_neighbor:
            return member_neighbor, member
    return None, None


def neighbor_target(neighbor: Neighbor, domain_suffix: str | None) -> str | None:
    if neighbor.management_ip:
        return neighbor.management_ip
    if not neighbor.remote_device:
        return None

    name = neighbor.remote_device.split()[0].rstrip(".")
    if domain_suffix and "." not in name:
        return f"{name}.{domain_suffix.lstrip('.')}"
    return name


def name_variants(value: str | None) -> set[str]:
    if not value:
        return set()
    raw = str(value).strip().lower().rstrip(".")
    if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", raw):
        return {raw}
    short = raw.split(".", 1)[0]
    return {raw, short}


def inventory_devices() -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = []
    for group_devices in GROUPS.values():
        devices.extend(group_devices)
    return devices


def resolve_inventory_device(target: str) -> dict[str, Any]:
    target_names = name_variants(target)
    for device in inventory_devices():
        candidates = set()
        candidates.update(name_variants(device.get("hostname")))
        candidates.update(name_variants(device.get("host")))
        candidates.update(name_variants(device.get("name")))
        if target_names & candidates:
            return dict(device)
    return {"host": target, "hostname": target}


def resolve_target(target: str) -> str:
    device = resolve_inventory_device(target)
    return str(device.get("host") or device.get("hostname") or target)


def show_auth_reference(args: argparse.Namespace) -> None:
    path = Path(args.credentials_file).expanduser()
    login = json.loads(path.read_text(encoding="utf-8"))
    device_auth = login.get("device_auth") or {}
    keepass = login.get("keepass") or {}
    keepass_enabled = bool(keepass.get("enabled"))
    entry = keepass.get("keepass_entry_path") or keepass.get("keepass_entry") or ""

    rprint(f"[blue]credentials file:[/blue] {path}")
    rprint(f"[blue]KeePass enabled:[/blue] {keepass_enabled}")
    if keepass_enabled:
        rprint(f"[blue]KeePass database:[/blue] {keepass.get('keepass_db', '')}")
        rprint(f"[blue]KeePass entry:[/blue] {entry}")
        rprint(
            "[blue]secondary password source:[/blue] "
            + (
                "primary KeePass password"
                if keepass.get("use_primary_password_for_secondary", True)
                else "device_auth.auth_secondary when set"
            )
        )
    else:
        rprint(f"[blue]device_auth username:[/blue] {device_auth.get('auth_username', '')}")

    rprint(f"[blue]port:[/blue] {device_auth.get('port', 22)}")
    rprint(f"[blue]ssh_config:[/blue] {device_auth.get('ssh_config')}")
    if args.seed:
        resolved = resolve_inventory_device(args.seed)
        rprint(f"[blue]seed requested:[/blue] {args.seed}")
        rprint(f"[blue]seed connection host:[/blue] {resolved.get('host', args.seed)}")
        rprint(f"[blue]seed inventory hostname:[/blue] {resolved.get('hostname', '')}")


async def send_command(conn, command: str, timeout: int) -> str:
    response = await conn.send_command(command, timeout_ops=timeout)
    if response.failed:
        raise RuntimeError(f"{command!r} failed: {response.result}")
    return response.result


async def collect_neighbors(conn, args: argparse.Namespace) -> list[Neighbor]:
    neighbors: list[Neighbor] = []

    if args.neighbor_protocol in ("cdp", "both"):
        cdp_output = await send_command(conn, "show cdp neighbors detail", args.timeout)
        neighbors.extend(parse_cdp_neighbors(cdp_output))

    if args.neighbor_protocol in ("lldp", "both"):
        lldp_output = await send_command(conn, "show lldp neighbors detail", args.timeout)
        neighbors.extend(parse_lldp_neighbors(lldp_output))

    return neighbors


async def get_prompt(conn) -> str:
    prompt = conn.get_prompt()
    if asyncio.iscoroutine(prompt):
        prompt = await prompt
    return clean_prompt(str(prompt))


async def trace_path(args: argparse.Namespace) -> tuple[list[Hop], list[list[str]]]:
    current_host = resolve_target(args.seed)
    visited: set[str] = set()
    path: list[Hop] = []
    failures: list[list[str]] = []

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

        conn = None
        async with SESSION_SEMAPHORE:
            try:
                rprint(f"[blue][hop {hop_index}] Connecting to {current_host}[/blue]")
                conn = await async_login(
                    {"host": current_host, "hostname": current_host},
                    LOGIN_SEMAPHORE,
                    creds_file=args.credentials_file,
                    session_log_dir=OUTPUT_DIR / "session_logs" if args.session_log else None,
                )
                if not conn:
                    raise RuntimeError("Login failed")

                conn.timeout_ops = max(getattr(conn, "timeout_ops", 0) or 0, args.timeout)
                prompt = await get_prompt(conn)
                rprint(f"[green]✓ Connected to {current_host} ({prompt})[/green]")

                stp_output = await send_command(conn, f"show spanning-tree vlan {args.vlan}", args.timeout)
                stp = parse_stp(stp_output, args.vlan)

                if stp.is_root:
                    rprint(f"[green]{current_host} is the STP root for VLAN {args.vlan}[/green]")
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

                neighbors = await collect_neighbors(conn, args)
                next_neighbor = find_neighbor(stp.root_port, neighbors)
                member_used = None
                port_channel_members: list[str] = []
                if not next_neighbor and is_port_channel(stp.root_port):
                    etherchannel_output = await send_command(
                        conn,
                        "show etherchannel summary",
                        args.timeout,
                    )
                    port_channel_members = parse_port_channel_members(
                        etherchannel_output,
                        stp.root_port,
                    )
                    next_neighbor, member_used = find_neighbor_on_members(
                        port_channel_members,
                        neighbors,
                    )
                next_target = neighbor_target(next_neighbor, args.domain_suffix) if next_neighbor else None
                if next_target:
                    next_target = resolve_target(next_target)

                status = "following root port"
                if not next_neighbor:
                    if port_channel_members:
                        status = (
                            f"stopped: no CDP/LLDP neighbor found on port-channel "
                            f"{stp.root_port} members {', '.join(port_channel_members)}"
                        )
                    else:
                        status = f"stopped: no CDP/LLDP neighbor found on root port {stp.root_port}"
                    rprint(f"[yellow]{current_host} -> {status}[/yellow]")
                elif not next_target:
                    status = f"stopped: neighbor on {stp.root_port} has no management IP/name"
                    rprint(f"[yellow]{current_host} -> {status}[/yellow]")
                else:
                    if member_used:
                        status = f"following port-channel {stp.root_port} member {member_used}"
                    rprint(
                        f"[blue]{current_host} -> root port {stp.root_port}"
                        f"{' member ' + member_used if member_used else ''} -> {next_target}[/blue]"
                    )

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

            except ScrapliAuthenticationFailed as e:
                message = str(e)
                rprint(f"[red]{current_host} ❌ Authentication failed[/red]")
                failures.append([current_host, message])
                break
            except Exception as e:
                log_path = getattr(conn, "codex_session_log_path", None) if conn else None
                log_note = f" (session log: {log_path})" if log_path else ""
                message = f"{str(e)}{log_note}"
                rprint(f"[red]{current_host} ❌ {message}[/red]")
                failures.append([current_host, message])
                break
            finally:
                if conn and conn.isalive():
                    try:
                        await conn.close()
                    except Exception as e:
                        rprint(f"[yellow]⚠️ Failed to close {current_host}: {e}[/yellow]")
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

    return path, failures


def print_table(path: list[Hop]) -> None:
    headers = ["Hop", "Host", "Root Port", "Root Cost", "Next Neighbor", "Status"]
    rows: list[list[str]] = []

    for hop in path:
        neighbor = hop.next_neighbor or {}
        next_neighbor = neighbor.get("management_ip") or neighbor.get("remote_device") or ""
        rows.append(
            [
                str(hop.hop),
                hop.host,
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

    rprint("")
    rprint("  ".join(header.ljust(widths[index]) for index, header in enumerate(headers)))
    rprint("  ".join("-" * widths[index] for index in range(len(headers))))
    for row in rows:
        rprint("  ".join(row[index].ljust(widths[index]) for index in range(len(headers))))


def write_outputs(path: list[Hop], failures: list[list[str]], args: argparse.Namespace) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    seed_label = re.sub(r"[^A-Za-z0-9_.-]+", "_", args.seed)
    json_path = (
        Path(args.output_file).expanduser()
        if args.output_file
        else OUTPUT_DIR / f"{DATESTAMP}_stp_path_{seed_label}_vlan{args.vlan}.json"
    )
    csv_path = OUTPUT_DIR / f"{DATESTAMP}_stp_path_{seed_label}_vlan{args.vlan}.csv"

    data = [asdict(hop) for hop in path]
    json_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    with open(csv_path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["hop", "host", "prompt", "vlan", "root_port", "root_cost", "next_neighbor", "status"])
        for hop in path:
            neighbor = hop.next_neighbor or {}
            next_neighbor = neighbor.get("management_ip") or neighbor.get("remote_device") or ""
            writer.writerow(
                [
                    hop.hop,
                    hop.host,
                    hop.prompt,
                    hop.vlan,
                    hop.root_port or "",
                    hop.root_cost or "",
                    next_neighbor,
                    hop.status,
                ]
            )

    rprint(f"[blue]📄 Wrote path JSON to {json_path}[/blue]")
    rprint(f"[blue]📄 Wrote path CSV to {csv_path}[/blue]")

    if failures:
        fail_file = OUTPUT_DIR / f"{DATESTAMP}_stp_path_failed_attempts.csv"
        with open(fail_file, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["Host", "Error"])
            writer.writerows(failures)
        rprint(f"[yellow]⚠️ Wrote failures to {fail_file}[/yellow]")


async def main() -> int:
    args = parse_args()
    if args.show_auth_reference:
        show_auth_reference(args)
        return 0

    if not args.seed or not args.vlan:
        rprint("[red]Seed and VLAN are required. Use --seed <host> --vlan <id>.[/red]")
        return 2

    path, failures = await trace_path(args)
    print_table(path)
    write_outputs(path, failures, args)

    if args.json:
        print(json.dumps([asdict(hop) for hop in path], indent=2, sort_keys=True))

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
