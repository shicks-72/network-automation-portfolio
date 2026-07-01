import asyncio
import re
import json
from pathlib import Path
from datetime import datetime

from credentials import async_login
from Inventory import GROUPS
from excel_writer import write_grouped_data_to_excel, write_failed_attempts_to_excel
from scrapli.exceptions import ScrapliAuthenticationFailed, ScrapliException
from rich import print as rprint

# ------------------- CONFIG -------------------
TARGET_GROUPS = ["TRIAL"]
LOGIN_FILE = "login.json"
BASELINE_VERSION = "17.18.01"
BASELINE_IMAGE = "cat9k_iosxe.17.18.01.SPA.bin"
DRY_RUN = False  # Set True to test without making changes
COPY_TIMEOUT_SEC = 1800
INSTALL_TIMEOUT_SEC = 3600
MAX_CONCURRENT = 5  # Max simultaneous SSH sessions
OUTPUT_DIR = Path("outputs")
# ---------------------------------------------

# Load login JSON
with open(LOGIN_FILE) as f:
    login_data = json.load(f)

# Prepare devices
DEVICES = []
for group in TARGET_GROUPS:
    for dev in GROUPS.get(group, []):
        DEVICES.append({"host": dev["host"]})

# File server info
FILE_SERVER = login_data.get("ftp_auth", {})
PROTOCOL = "ftp"
SERVER_HOST = FILE_SERVER.get("ftp_host", "10.140.3.49")
SERVER_USER = FILE_SERVER.get("ftp_username")
SERVER_PASS = FILE_SERVER.get("ftp_password")
REMOTE_PATH = "/Cisco/C9300/cat9k_iosxe.17.18.01.SPA.bin"  # adjust as needed

# ------------------- Helper Functions -------------------

async def run_cmd(conn, command, timeout=None):
            result = await conn.send_command(command, timeout_ops=timeout)
            return result.result

async def run_cfg(conn, cmds, timeout=120):
    if DRY_RUN:
        rprint(f"[yellow]DRY RUN: Would run config: {cmds}[/yellow]")
        return
    await conn.send_configs(cmds, timeout_ops=timeout)

async def image_present(conn, filename):
    out = await run_cmd(conn, f"dir flash: | include {filename}")
    return filename in out

async def copy_image(conn, filename):
    if DRY_RUN:
        rprint(f"[yellow]DRY RUN: Would copy {filename} to flash[/yellow]")
        return
    await run_cfg(conn, ["terminal length 0", "file prompt quiet"])
    url = f"{PROTOCOL}://{SERVER_USER}:{SERVER_PASS}@{SERVER_HOST}{REMOTE_PATH}"
    await run_cmd(conn, f"copy {url} flash:", timeout=COPY_TIMEOUT_SEC)

def parse_version(show_ver):
    m = re.search(r"Version\s+([0-9]+\.[0-9]+\.[0-9]+[A-Za-z]?)", show_ver)
    return m.group(1) if m else None

def detect_platform(show_ver):
    m = re.search(r"cisco\s+(C[0-9]{4}[^\s,]+)", show_ver, re.IGNORECASE)
    return m.group(1).upper() if m else "UNKNOWN"

# ------------------- Device Processing -------------------

async def process_device(dev, semaphore):
    host = dev["host"]
    rprint(f"\n[blue]=== {host} ===[/blue]")

    conn = await async_login(dev, semaphore)
    if not conn:
        return {"host": host, "platform": None, "version": None, "status": "connection failed"}

    try:
        show_ver = await run_cmd(conn, "show version")
        version = parse_version(show_ver)
        platform = detect_platform(show_ver)

        if not platform.startswith("C9300"):
            return {"host": host, "platform": platform, "version": version, "status": "unsupported platform"}

        if version == BASELINE_VERSION:
            return {"host": host, "platform": platform, "version": version, "status": "already baseline"}


        # Check stack members
        show_switch = await run_cmd(conn, "show switch")
        stack_lines = [
            line for line in show_switch.splitlines()
            if re.search(r"[0-9]+ +Active|Member|Standby", line)
        ]

        models = set()
        for line in stack_lines:
            match = re.search(r"(C\d{4})", line)
            if match:
                models.add(match.group(1))

        if len(models) > 1:
            return {"host": host, "platform": platform, "version": version, "status": "mixed stack members, skipping"}

        # Ensure image present
        if not await image_present(conn, BASELINE_IMAGE):
            rprint(f"[yellow]{host}: Image not found, copying via {PROTOCOL.upper()}[/yellow]")
            await copy_image(conn, BASELINE_IMAGE)
            if not await image_present(conn, BASELINE_IMAGE):
                return {"host": host, "platform": platform, "version": version, "status": "image copy failed"}
            rprint(f"[green]{host}: Image copy complete[/green]")

        # Determine upgrade method based on version
        major, minor, patch = re.match(r'(\d+)\.(\d+)\.(\d+)', version).groups()
        minor = int(minor)

        if minor < 7:
            status_msg = "DRY RUN – request platform software" if DRY_RUN else "Upgrade scheduled via request platform software"
            await run_cfg(conn, [
                f"request platform software package install switch all file flash:{BASELINE_IMAGE} auto-copy on-reboot"
            ], timeout=INSTALL_TIMEOUT_SEC)
        else:
            status_msg = "DRY RUN – install add/activate" if DRY_RUN else "Upgrade scheduled via install add/activate"
            await run_cfg(conn, [
                f"install add file flash:{BASELINE_IMAGE}",
                f"install activate file flash:{BASELINE_IMAGE} on-reboot",
                "install commit"
            ], timeout=INSTALL_TIMEOUT_SEC)

        return {"host": host, "platform": platform, "version": version, "status": status_msg}

    except ScrapliAuthenticationFailed as e:
        return {"host": host, "platform": None, "version": None, "status": f"auth failed: {e}"}
    except ScrapliException as e:
        return {"host": host, "platform": None, "version": None, "status": f"scrapli error: {e}"}
    except Exception as e:
        return {"host": host, "platform": None, "version": None, "status": f"unhandled error: {e}"}
    finally:
        await conn.close()

# ------------------- Main -------------------

async def main():
    semaphore = asyncio.Semaphore(MAX_CONCURRENT)

    # Prepare grouped structures
    grouped_upgrade_data = {group: [] for group in TARGET_GROUPS}
    grouped_failures = {group: [] for group in TARGET_GROUPS}

    # Run devices
    tasks = [process_device(dev, semaphore) for dev in DEVICES]
    results = await asyncio.gather(*tasks)

    # Sort results into groups
    for res in results:
        if not res:
            continue
        group_name = TARGET_GROUPS[0]  # adjust if you have multiple groups
        status_lower = res.get("status", "").lower()
        if status_lower.startswith(("already baseline", "upgrade scheduled", "dry run")):
            grouped_upgrade_data[group_name].append(res)
        else:
            grouped_failures[group_name].append((res["host"], res["status"]))

    # Write Excel outputs
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    write_grouped_data_to_excel(
        grouped_data=grouped_upgrade_data,
        headers=["Host", "Platform", "Version", "Status"],
        file_name=f"{'_'.join(TARGET_GROUPS)}_upgrade_results.xlsx",
        output_dir=OUTPUT_DIR
    )

    write_failed_attempts_to_excel(
        grouped_failed_attempts=grouped_failures,
        output_dir=OUTPUT_DIR
    )

# ------------------- Entry Point -------------------

if __name__ == "__main__":
    asyncio.run(main())
