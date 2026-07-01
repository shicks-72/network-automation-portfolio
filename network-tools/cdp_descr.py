#!/usr/bin/env python3
import asyncio
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Tuple, Union

from scrapli.exceptions import ScrapliAuthenticationFailed
from scrapli.driver.core import AsyncIOSXEDriver
from rich import print as rprint

from credentials import async_login
from Inventory import GROUPS
from excel_writer import (
    write_grouped_data_to_excel,
    write_failed_attempts_to_excel,
)

# ───────────────────────────────────────────────
# CONFIGURATION
TARGET_GROUPS = ["TRIAL"]
OUTPUT_DIR    = Path(
    "/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/testcdpnei"
)
DATESTAMP     = datetime.now().strftime("%d%b%Y")
DESC_DATE     = datetime.now().strftime("%d %b %Y")
DRY_RUN       = False
CONCURRENCY   = 5
semaphore     = asyncio.Semaphore(CONCURRENCY)
# ───────────────────────────────────────────────

# regexes for fallback parsing
RE_BLOCK_SPLIT      = re.compile(r"\n\s*\n")
RE_CDP_DEVICE_ID    = re.compile(r"^Device ID: (.+)$", re.MULTILINE)
RE_CDP_INTF_LINE    = re.compile(
    r"Interface: (\S+),\s+Port ID \(outgoing port\): (\S+)"
)
RE_INTF_HEADER      = re.compile(r"^(\S+) is .+")
RE_LAST_IO          = re.compile(r"Last input\s+(\S+),\s+output\s+(\S+)", re.IGNORECASE)
RE_INTF_DESC_LINE   = re.compile(r"^(\S+)\s+\S+\s+\S+\s+(.*)$")
STALE_THRESHOLD     = 60 * 60 * 24 * 7 * 12  # seconds in 12 weeks

def is_virtual_intf(intf: str) -> bool:
    return intf.lower().startswith((
        "vlan", "loopback", "port-channel", "po", "tunnel", "null", "vtep", "mgmt"
    ))

def is_cisco_phone(device_id: str) -> bool:
    d = device_id.upper()
    return d.startswith("SEP") or "PHONE" in d

def parse_cdp_neighbors_regex(raw: str) -> List[Tuple[str,str,str]]:
    entries: List[Tuple[str,str,str]] = []
    for block in RE_BLOCK_SPLIT.split(raw):
        m_dev  = RE_CDP_DEVICE_ID.search(block)
        m_intf = RE_CDP_INTF_LINE.search(block)
        if not m_dev or not m_intf:
            continue
        dev_id   = m_dev.group(1).strip()
        local_i  = m_intf.group(1).strip()
        remote_i = m_intf.group(2).strip()
        if is_virtual_intf(local_i) or is_cisco_phone(dev_id):
            continue
        entries.append((local_i, dev_id, remote_i))
    return entries

def parse_down_interfaces(raw: str) -> List[str]:
    down: List[str] = []
    for block in RE_BLOCK_SPLIT.split(raw):
        lines = block.splitlines()
        if not lines:
            continue
        m_hdr = RE_INTF_HEADER.match(lines[0])
        if not m_hdr:
            continue
        intf = m_hdr.group(1)
        if is_virtual_intf(intf):
            continue
        m_io = RE_LAST_IO.search(block)
        if not m_io:
            continue
        inp = m_io.group(1)
        outp = m_io.group(2)
        inp_sec = _duration_to_seconds(inp)
        out_sec = _duration_to_seconds(outp)
        stale = False
        for val, secs in ((inp, inp_sec), (outp, out_sec)):
            if val and str(val).strip().lower() == "never":
                stale = True
                break
            if secs is not None and secs >= STALE_THRESHOLD:
                stale = True
                break
        if stale:
            down.append(intf)
    return down

def parse_interface_descriptions(raw: str) -> Dict[str,str]:
    desc_map: Dict[str,str] = {}
    for line in raw.splitlines():
        m = RE_INTF_DESC_LINE.match(line)
        if not m:
            continue
        desc_map[m.group(1)] = m.group(2).strip()
    return desc_map

def parse_interface_status_desc(raw: str) -> Dict[str, Dict[str, str]]:
    """
    Parse 'show interfaces description' table into a mapping of interface -> fields.
    Expected columns: Interface  Status  Protocol  Description
    """
    info: Dict[str, Dict[str, str]] = {}
    for line in raw.splitlines():
        if not line.strip() or line.lower().startswith("interface"):
            continue
        parts = line.split(None, 3)
        if len(parts) < 3:
            continue
        intf = parts[0]
        status = parts[1]
        proto = parts[2]
        desc = parts[3] if len(parts) >= 4 else ""
        info[intf] = {"status": status, "protocol": proto, "description": desc}
    return info

def extract_date_from_desc(desc: str) -> Union[datetime, None]:
    """Extract a date like '21 May 2025' from a description."""
    if not desc:
        return None
    m = re.search(
        r"\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{4})",
        desc,
        re.IGNORECASE,
    )
    if not m:
        return None
    day = int(m.group(1))
    month_str = m.group(2)[:3].title()
    year = int(m.group(3))
    try:
        return datetime.strptime(f"{day:02d} {month_str} {year}", "%d %b %Y")
    except Exception:
        return None

def _duration_to_seconds(val: str) -> Union[int, None]:
    """
    Parse IOS-style timers like 1y2w, 5d03h, 00:01:02, 3h, 5m, 10s.
    Returns seconds or None if unparsable; returns 0 for 'never' to treat as stale.
    """
    if val is None:
        return None
    text = str(val).strip().lower()
    if text == "never":
        return 0
    if re.match(r"^\d{1,2}:\d{2}:\d{2}$", text):
        h, m, s = map(int, text.split(":"))
        return h * 3600 + m * 60 + s
    total = 0
    matched = False
    for number, unit in re.findall(r"(\d+)\s*([ywdhms])", text):
        matched = True
        num = int(number)
        if unit == "y":
            total += num * 365 * 24 * 3600
        elif unit == "w":
            total += num * 7 * 24 * 3600
        elif unit == "d":
            total += num * 24 * 3600
        elif unit == "h":
            total += num * 3600
        elif unit == "m":
            total += num * 60
        elif unit == "s":
            total += num
    return total if matched else None

async def gather_outputs(conn: AsyncIOSXEDriver) -> Tuple[str,str,str]:
    cdp       = await conn.send_command("show cdp neighbors detail")
    intfs     = await conn.send_command("show interfaces")
    intf_desc = await conn.send_command("show interfaces description")
    return cdp.result, intfs.result, intf_desc.result

async def process_device(
    device: Dict[str, Any]
) -> Tuple[str, Union[List[Dict[str,str]], Tuple[str,str]]]:
    host = device.get("host") or device.get("hostname")
    conn = None
    try:
        conn = await async_login(device, semaphore)
        if not conn:
            return "error", (host, "connection failed")

        rprint(f"[cyan]🔌 Connected to {host}[/cyan]")
        raw_cdp, raw_intfs, raw_desc = await gather_outputs(conn)
        desc_map    = parse_interface_descriptions(raw_desc)
        status_desc = parse_interface_status_desc(raw_desc)
        down_intfs  = parse_down_interfaces(raw_intfs)

        # Detect stale by description date when status/protocol are down/down
        stale_by_desc: List[str] = []
        for intf, info in status_desc.items():
            if info.get("status", "").lower() == "down" and info.get("protocol", "").lower() == "down":
                dt = extract_date_from_desc(info.get("description", ""))
                if dt and datetime.now() - dt >= timedelta(weeks=12):
                    stale_by_desc.append(intf)

        stale_intfs = set(down_intfs) | set(stale_by_desc)

        # 1) Try Genie for CDP neighbors
        neighbors: List[Tuple[str,str,str]] = []
        try:
            resp = await conn.send_command("show cdp neighbors detail", parse="genie")
            parsed = resp.genie_parse_output() or {}
            cdp_section = parsed.get("cdp", {})
            # Genie under IOS-XE uses 'neighbors' or 'index'
            nb_index = cdp_section.get("neighbors") or cdp_section.get("index") or {}
            for local_intf, info in nb_index.items():
                entries = info if isinstance(info, list) else [info]
                for nb in entries:
                    dev_id   = nb.get("device_id") or nb.get("neighbor_device") or nb.get("neighbor")
                    remote_i = nb.get("port_id") or nb.get("neighbor_port")
                    if not dev_id or not remote_i:
                        continue
                    if is_virtual_intf(local_intf) or is_cisco_phone(dev_id):
                        continue
                    neighbors.append((local_intf, dev_id, remote_i))
            if not neighbors:
                raise ValueError("Genie parse returned no neighbors")
        except Exception:
            rprint("[yellow]⚠️  Genie parse failed or empty—falling back to regex[/yellow]")
            neighbors = parse_cdp_neighbors_regex(raw_cdp)

        cmds: List[str] = []
        rows: List[Dict[str,str]] = []

        # 2) Stale interfaces → remove desc & shutdown (unless IT/APC)
        for intf in stale_intfs:
            cur = desc_map.get(intf, "")
            if cur.upper().startswith(("IT","APC")):
                rprint(f"[yellow]Skipping shutdown of {intf} on {host} (protected='{cur}')[/yellow]")
                continue
            cmds += [f"interface {intf}", "no description"]
            rows.append({
                "hostname":   host,
                "interface":  intf,
                "action":     "no_description",
                "description": ""
            })

        # 3) Add CDP descriptions (unless IT/APC), truncating remote device
        for local, remote_dev, remote_int in neighbors:
            cur = desc_map.get(local, "")
            if cur.upper().startswith(("IT","APC")):
                rprint(f"[yellow]Skipping CDP desc on {local} (protected='{cur}')[/yellow]")
                continue
            short_remote = (remote_dev or "")[:14]
            descr = f"{DESC_DATE} {short_remote} {remote_int}"
            cmds += [f"interface {local}", f"description {descr}"]
            rows.append({
                "hostname":    host,
                "interface":   local,
                "action":      "add_description",
                "description": descr
            })

        if not cmds:
            rprint(f"[green]✔ No changes for {host}[/green]")
            return "success", [{
                "hostname":    host,
                "interface":   "(none)",
                "action":      "no_change",
                "description": ""
            }]

        rprint(f"[magenta]🛠 Applying {len(rows)} changes to {host}[/magenta]")
        if not DRY_RUN:
            cfg_rsp = await conn.send_configs(cmds)
            errs = [r.result for r in cfg_rsp if getattr(r, "failed", False) or "%" in (r.result or "")]
            if errs:
                return "error", (host, "\n".join(errs))
        else:
            rprint("[yellow]⏭ DRY RUN: no config pushed[/yellow]")

        return "success", rows

    except ScrapliAuthenticationFailed as e:
        return "auth_failed", (host, str(e))
    except Exception as e:
        return "error", (host, str(e))
    finally:
        if conn:
            await conn.close()

async def main():
    grouped_changes: Dict[str, List[Dict[str,str]]] = {}
    grouped_failures: Dict[str, List[Tuple[str,str]]] = {}

    for group in TARGET_GROUPS:
        devices = GROUPS.get(group, [])
        tasks = [process_device(d) for d in devices]
        results = await asyncio.gather(*tasks)

        changes:  List[Dict[str,str]] = []
        failures: List[Tuple[str,str]] = []

        for tag, payload in results:
            if tag == "success":
                changes.extend(payload)   # payload is a list of rows
            else:
                failures.append(payload)  # (host, errmsg)

        grouped_changes[group]   = changes
        grouped_failures[group]  = failures

    # Write results and failures
    write_grouped_data_to_excel(
        grouped_data=grouped_changes,
        headers=["hostname", "interface", "action", "description"],
        file_name=f"{'_'.join(TARGET_GROUPS)}_cdp_desc_{DATESTAMP}.xlsx",
        output_dir=OUTPUT_DIR,
    )
    write_failed_attempts_to_excel(
        grouped_failed_attempts=grouped_failures,
        output_dir=OUTPUT_DIR,
    )

if __name__ == "__main__":
    asyncio.run(main())
