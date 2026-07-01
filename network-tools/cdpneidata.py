# This will get CDP neighbor info and write the data to an xlsx file 
# from wichever groups you choose. It will prepend the date to the file for reference.
# Uncomment the groups you want to target.
# It is best to test on a TRIAL device before deploying to the entire network
import argparse
import asyncio
import csv
from datetime import datetime
from pathlib import Path
from credentials import async_login
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from scrapli.exceptions import ScrapliAuthenticationFailed
from rich import print as rprint
from Inventory import GROUPS

# Config
BASE_DIR = Path(__file__).resolve().parent
TARGET_GROUPS = ["CORGRU"]
# TARGET_GROUPS = list(GROUPS.keys()) # Use this if you want to iterate through ALL of the groups
DEFAULT_OUTPUT_DIR = BASE_DIR / "testcdpnei"
DATESTAMP = datetime.now().strftime("%d%b%Y")
semaphore = asyncio.Semaphore(5)

# Excel setup
wb = Workbook()
wb.remove(wb.active)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Collect CDP neighbor information and export to Excel per target group."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=("Directory where reports and failure CSVs are written. "
              "Relative paths resolve next to this script."),
    )
    return parser.parse_args()


async def get_cdp_data(device, group_name):
    hostname = device["hostname"]
    neighbors = []
    conn = None  # Make sure conn is defined even if async_login fails

    try:
        conn = await async_login(device, semaphore)

        async with semaphore:
            await conn.open()
            rprint(f"[green]Connected to {device['host']}[/green]")

            response = await conn.send_command("show cdp neighbor detail")
            parsed = response.genie_parse_output()

            if "index" in parsed:
                for entry in parsed["index"].values():
                    neighbor = entry.get("device_id", "unknown")
                    if "SEP" in neighbor:
                        continue
                    neighbors.append({
                        "hostname": hostname,
                        "interface": entry.get("local_interface", "unknown"),
                        "neighbor": neighbor[:14],
                        "ip_address": next(iter(entry.get("entry_addresses", {})), "unknown"),
                        "platform": entry.get("platform", "unknown"),
                        "port_id": entry.get("port_id", "unknown")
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


async def main(output_dir: Path):
    all_failures = []
    output_dir.mkdir(parents=True, exist_ok=True)
    group_suffix = "_".join(TARGET_GROUPS) or "ALL"
    output_file = output_dir / f"{DATESTAMP}_{group_suffix}_cdp_neighbors_output.xlsx"

    for group_name in TARGET_GROUPS:
        devices = GROUPS.get(group_name, [])
        group_neighbors = []
        group_failures = []

        tasks = [get_cdp_data(device, group_name) for device in devices]
        results = await asyncio.gather(*tasks)

        for result_type, data in results:
            if result_type == "success":
                group_neighbors.extend(data)
            else:
                group_failures.append(data)

        if group_failures:
            fail_file = output_dir / f"{group_name}_failed_attempts.csv"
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
            headers = ["hostname", "interface", "neighbor", "ip_address", "platform", "port_id"]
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
        wb.save(output_file)
        rprint(f"[green]Workbook saved to {output_file}[/green]")
    else:
        rprint("[yellow]No CDP neighbor data collected.[/yellow]")


if __name__ == "__main__":
    args = parse_args()
    out_dir = args.output_dir
    if not out_dir.is_absolute():
        out_dir = BASE_DIR / out_dir
    asyncio.run(main(out_dir))
           
