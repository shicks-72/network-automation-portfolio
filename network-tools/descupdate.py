import asyncio
import os
import csv
import json
from datetime import datetime
from scrapli.driver.core import AsyncIOSXEDriver
from rich import print as rprint
from Inventory import (CRSSRF, CRNSRF, GSTSRF, GSTMUG, GSTRUG, TRITUG, GSTELN,
                       CORSRF, CORGRU, CORCHU, TRISRF, ELKWHS, TWCPIN, TWCJUN,
                       TWCVIS, TWCVUG, HEMSRF, HEMHUG, CRNEXO, CRNPBJ, CRNLEE, CRNRTK,
                       GSTBDV, BARGOL, TRIAL)

# Load creds from json file
with open("login.json", "r") as file:
    login = json.load(file)

semaphore = asyncio.Semaphore(9)

# Target groups
groups = {
#           "CRSSRF": CRSSRF,
#           "CRNSRF": CRNSRF,
#           "GSTSRF": GSTSRF,
#           "GSTMUG": GSTMUG,
#           "GSTRUG": GSTRUG,
#           "TRITUG": TRITUG,
#           "GSTELN": GSTELN,
#           "CORSRF": CORSRF,
#           "CORGRU": CORGRU,
#           "CORCHU": CORCHU,
#           "TRISRF": TRISRF,
#           "ELKWHS": ELKWHS,
#           "TWCPIN": TWCPIN,
#           "TWCJUN": TWCJUN,
#           "TWCVIS": TWCVIS,
#           "TWCVUG": TWCVUG,
#           "HEMSRF": HEMSRF,
#           "HEMHUG": HEMHUG,
#           "CRNEXO": CRNEXO,
#           "CRNPBJ": CRNPBJ,
#           "CRNLEE": CRNLEE,
#           "CRNRTK": CRNRTK,
#           "GSTBDV": GSTBDV,
#           "BARGOL": BARGOL,
           "TRIAL": TRIAL
        
}

def build_config_commands(parsed_cdp_output, parsed_interface_output):
    config_commands = []
    current_date = datetime.now().strftime("%d %b %Y")
    neighbor_data = []

    if "index" in parsed_cdp_output:
        for idx, entry in parsed_cdp_output["index"].items():
            neighbor = str(entry.get("device_id", "unknown"))
            interface = entry.get("local_interface", "unknown")

            if "SEP" in neighbor:
                continue

            # Get existing interface description from full interface data
            intf_data = parsed_interface_output.get(interface, {})
            current_description = intf_data.get("description", "")

            if current_description.startswith(("IT", "APC")):
                continue

            ip_address = next(iter(entry.get("entry_addresses", {"unknown": {}})), "unknown")

            neighbor_info = {
                "interface": interface,
                "neighbor": neighbor[:14],
                "ip_address": ip_address,
            }

            if neighbor_info not in neighbor_data:
                neighbor_data.append(neighbor_info)
                description = f"{neighbor_info['neighbor']} {neighbor_info['ip_address']} {current_date}"
                config_commands.append(f"interface {interface}")
                config_commands.append(f"description {description}")
    return config_commands

async def connect_device(device, group_name, failed_attempts):
    async with semaphore:
        try:
            conn = AsyncIOSXEDriver(
                host=device["host"],
                auth_username=login["auth_username"],
                auth_password=login["auth_password"],
                auth_secondary=login["auth_secondary"],
                auth_strict_key=login["auth_strict"],
                port=login["port"],
                ssh_config_file=login["ssh_config"],
                transport="asyncssh"
            )

            await conn.open()
            rprint(f"[green]Connected to {device['host']}[/green]")

            config_commands = []
            virt_intf = ("Vlan", "Loopback", "Tunnel", "Port-Channel")

            # Always gather interface info first
            try:
                intf_response = await conn.send_command("show interfaces")
                intf_parsed = intf_response.genie_parse_output()
            except Exception as intf_err:
                rprint(f"[yellow]Interface parsing failed on {device['host']}: {intf_err}[/yellow]")
                intf_parsed = {}

            # Try to parse CDP neighbor info
            try:
                cdp_response = await conn.send_command("show cdp neighbor detail")
                cdp_parsed = cdp_response.genie_parse_output()
                config_commands.extend(build_config_commands(cdp_parsed, intf_parsed))
            except Exception as cdp_err:
                rprint(f"[yellow]CDP parsing failed on {device['host']}: {cdp_err}[/yellow]")

            # Remove descriptions from down/down physical interfaces
            for intf_name, intf_data in intf_parsed.items():
                description = intf_data.get("description", "")
                if intf_name.startswith(virt_intf) or description.startswith(("IT", "APC")):
                    continue
                oper_status = intf_data.get("oper_status", "").lower()
                line_status = intf_data.get("line_protocol", "").lower()

                if oper_status == "down" and line_status == "down":
                    config_commands.append(f"interface {intf_name}")
                    config_commands.append("no description")

            # Apply configs
            if config_commands:
                await conn.send_configs(config_commands)

            await conn.close()

        except Exception as e:
            rprint(f"[red]Error connecting to {device['host']}:[/red] [magenta]{e}[/magenta]")
            failed_attempts.append([device["host"], str(e)])

async def main():
    failed_attempts = {group: [] for group in groups}
    tasks = []

    for group_name, devices in groups.items():
        for device in devices:
            tasks.append(connect_device(device, group_name, failed_attempts[group_name]))

    await asyncio.gather(*tasks)

    # Set save path
    save_path = r"/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/Documents/descupdate"
    
    # ✅ Ensure directory exists
    os.makedirs(save_path, exist_ok=True)

    for group_name, failures in failed_attempts.items():
        if failures:
            file_name = f"{group_name}_{datetime.now().strftime('%d%b%Y')}.csv"
            full_path = os.path.join(save_path, file_name)
            with open(full_path, mode="w", newline="") as file:
                writer = csv.writer(file)
                writer.writerow(["Host", "Error"])
                writer.writerows(failures)
            rprint(f"[blue]Failed attempts written to {full_path}[/blue]")
        else:
            rprint(f"[green]No failed attempts for {group_name}![/green]")

if __name__ == "__main__":
    asyncio.run(main())
