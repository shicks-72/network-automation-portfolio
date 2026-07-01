# This will get CDP neighbor info and write the data to an xlsx file 
# from wichever groups you choose. It will prepend the date to the file for reference.
# Uncomment the groups you want to target.
# It is best to test on a TRIAL device before deploying to the entire network
import asyncio
import csv
import json
from datetime import datetime
from credentials import async_login
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from scrapli.driver.core import AsyncIOSXEDriver
from scrapli.exceptions import ScrapliAuthenticationFailed
from rich import print as rprint
from Inventory import GROUPS

# Load credentials
with open("login.json", "r") as file:
    login = json.load(file)

# Config
TARGET_GROUPS = ["GSTSRF"]
# TARGET_GROUPS = list(GROUPS.keys()) # Use this if you want to iterate through ALL of the groups
OUTPUT_DIR = "/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/testcdpnei"
DATESTAMP = datetime.now().strftime("%d%b%Y")
OUTPUT_FILE = f"{OUTPUT_DIR}/{DATESTAMP}{TARGET_GROUPS}_description_output.xlsx"
semaphore = asyncio.Semaphore(5)

# Excel setup
wb = Workbook()
wb.remove(wb.active)


async def get_description(device, group_name):
    hostname = device["hostname"]
    neighbors = []
    conn = None  # Make sure conn is defined even if async_login fails

    try:
        conn = await async_login(device, semaphore)

        async with semaphore:
            await conn.open()
            rprint(f"[green]Connected to {device['host']}[/green]")

            response = await conn.send_command("show interface description")
            parsed = response.genie_parse_output()

            if "interfaces" in parsed:
                for interface, entry in parsed["interfaces"].items():
                    neighbors.append({
                        "hostname": hostname,
                        "interface": interface,
                        "description": entry.get("description", "")
                    })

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
#                rprint(f"[blue]Closed connection to {device['host']}[/blue]")
            except Exception as e:
                rprint(f"[yellow]Failed to close connection to {device['host']}: {e}[/yellow]")

    return "success", neighbors


async def main():
    all_failures = []

    for group_name in TARGET_GROUPS:
        devices = GROUPS.get(group_name, [])
        group_neighbors = []
        group_failures = []

        tasks = [get_description(device, group_name) for device in devices]
        results = await asyncio.gather(*tasks)

        for result_type, data in results:
            if result_type == "success":
                group_neighbors.extend(data)
            else:
                group_failures.append(data)

        if group_failures:
            fail_file = f"{OUTPUT_DIR}/{group_name}_failed_attempts.csv"
            with open(fail_file, "w", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["Host", "Error"])
                writer.writerows(group_failures)
            rprint(f"[blue]Wrote failures to {fail_file}[/blue]")
        else:
            rprint(f"[green]No failed attempts for {group_name}[/green]")

        all_failures.extend(group_failures)

        if group_neighbors:
            ws = wb.create_sheet(title=group_name[:31])
            headers = ["hostname", "interface", "description"]
            for col_num, header in enumerate(headers, start=1):
                cell = ws.cell(row=1, column=col_num, value=header.upper())
                cell.font = Font(bold=True)
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}1"

            for row_num, neighbor in enumerate(group_neighbors, start=2):
                for col_num, key in enumerate(headers, start=1):
                    ws.cell(row=row_num, column=col_num, value=neighbor.get(key, ""))

            for col in ws.columns:
                max_len = max((len(str(cell.value)) for cell in col if cell.value), default=0)
                ws.column_dimensions[get_column_letter(col[0].column)].width = max_len + 4

    if wb.sheetnames:
        wb.save(OUTPUT_FILE)
        rprint(f"[green]Workbook saved to {OUTPUT_FILE}[/green]")
    else:
        rprint("[yellow]No CDP neighbor data collected.[/yellow]")


if __name__ == "__main__":
    asyncio.run(main())
           