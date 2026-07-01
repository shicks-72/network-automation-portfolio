import asyncio
import json
from datetime import datetime
from pathlib import Path
from scrapli.exceptions import ScrapliAuthenticationFailed
from rich import print as rprint
from credentials import async_login
from Inventory import GROUPS
from excel_writer import (
    write_grouped_data_to_excel,
    write_failed_attempts_to_excel
)

# Config
TARGET_GROUPS = ["CRSSRF"]
#TARGET_GROUPS = list(GROUPS.keys())  # <- target all groups
OUTPUT_DIR = Path("/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/testcdpnei")
DATESTAMP = datetime.now().strftime("%d%b%Y")
semaphore = asyncio.Semaphore(5)

# Load credentials
#with open("login.json", "r") as file:
#    login = json.load(file)


async def get_ver_ser(device, group_name):
    hostname = device["hostname"]
    conn = None

    try:
        conn = await async_login(device, semaphore)
        if not conn:
            return "error", [device["host"], "Failed to establish connection"]

        rprint(f"[green]Connected to {device['host']}[/green]")

        response = await conn.send_command("show version")
        parsed = response.textfsm_parse_output()

        if not parsed:
            return "error", [device["host"], "Failed to parse show version"]

        structured_result = parsed[0]

        version = structured_result.get("version", "N/A")
        serials = structured_result.get("serial", [])
        serial = serials[0] if serials else "N/A"
        hardware = structured_result.get("hardware", [])
        model = hardware[0] if hardware else "N/A"

        rprint(f"[cyan]{hostname} - {version} - {serial} - {model}[/cyan]")

        return "success", {
            "hostname": hostname,
            "version": version,
            "serial": serial,
            "model": model,
        }

    except ScrapliAuthenticationFailed as e:
        return "auth_failed", [device["host"], str(e)]
    except asyncio.CancelledError:
        rprint(f"[red]Cancelled task for {device['host']}[/red]")
        return "error", [device["host"], "CancelledError"]
    except Exception as e:
        return "error", [device["host"], str(e)]
    finally:
        if conn:
            try:
                await conn.close()
            except Exception as e:
                rprint(f"[yellow]Failed to close connection to {device['host']}: {e}[/yellow]")


async def main():
    grouped_device_data = {}
    grouped_failures = {}

    for group_name in TARGET_GROUPS:
        devices = GROUPS.get(group_name, [])
        group_device_info = []
        group_failures = []

        tasks = [get_ver_ser(device, group_name) for device in devices]
        results = await asyncio.gather(*tasks)

        for result_type, data in results:
            if result_type == "success":
                group_device_info.append(data)
            else:
                group_failures.append(data)

        grouped_device_data[group_name] = group_device_info
        grouped_failures[group_name] = group_failures

    # Write device data to Excel
    write_grouped_data_to_excel(
        grouped_data=grouped_device_data,
        headers=["hostname", "version", "serial", "model"],
        key_map=["hostname", "version", "serial", "model"],
        file_name=f"{'_'.join(TARGET_GROUPS)}_device_info.xlsx",
        output_dir=OUTPUT_DIR
    )

    # Write all failures to Excel
    write_failed_attempts_to_excel(
        grouped_failed_attempts=grouped_failures,
        output_dir=OUTPUT_DIR
    )


if __name__ == "__main__":
    asyncio.run(main())

