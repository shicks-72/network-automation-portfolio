import asyncio
from scrapli.exceptions import ScrapliAuthenticationFailed
from rich import print as rprint
from show_commands import COMMAND_LOOKUP
from credentials import async_login
from Inventory import GROUPS
from show_functions import build_CDP_descriptions          # <- your new parser
from excel_writer import (                                 # already contains
    write_grouped_data_to_excel,
    write_failed_attempts,
)

# ──────────────────────────────────────────────────────────
TARGET_GROUPS = ["TRIAL"]          # add more group names if you like
# TARGET_GROUPS = list(GROUPS.keys()) # Use this if you want to iterate through ALL of the groups 
semaphore     = asyncio.Semaphore(9)
# ──────────────────────────────────────────────────────────


async def main() -> None:
    """
    Gather CDP neighbour info for each TARGET_GROUP, write results to Excel,
    and log per-group connection failures.
    """
    grouped_data = {}                      # {group_name: [dict, dict, …]}
    for group in TARGET_GROUPS:
        failed: list[tuple[str, str]] = []         # reset per-group list
        devices = GROUPS.get(group, [])

        # one coroutine per device
        tasks = [fetch_cdp(device, failed) for device in devices]
        device_results = await asyncio.gather(*tasks)   # list[ list[dict] | None ]

        # flatten & filter out Nones
        neighbours = [
            entry
            for device_list in device_results if device_list
            for entry in device_list
        ]
        if neighbours:
            grouped_data[group] = neighbours

        # write failures for just this group
        write_failed_attempts(group, failed)

    # ─── final Excel workbook (only if any good data) ───
    if grouped_data:
        write_grouped_data_to_excel(
            grouped_data,
            headers  = ["HOSTNAME", "LOCAL_IF", "NEIGHBOR",
                        "PLATFORM", "IP_ADDRESS", "PORT_ID", "SEEN"],
            key_map  = ["hostname", "local_if", "neighbor",
                        "platform", "ip_address", "port_id", "seen"],
            file_name="CDP_Neighbors.xlsx",
        )
        rprint("[green]✓ CDP neighbour workbook created.[/green]")
    else:
        rprint("[yellow]No neighbour data collected – nothing written.[/yellow]")


# ──────────────────────────────────────────────────────────
async def fetch_cdp(device: dict, failed: list[tuple[str, str]]):
    """
    • Logs into one device
    • Runs CDP + interface commands
    • Uses build_CDP_descriptions() to parse
    • Returns list[dict] | None
    """
    try:
        conn = await async_login(device, semaphore)

        cdp_result = await conn.send_command(COMMAND_LOOKUP["cdp"]["detail"])
        intf_result = await conn.send_command(COMMAND_LOOKUP["interfaces"]["description"])
    
        
        parsed_cdp = cdp_result.genie_parse_output()
        parsed_intf = intf_result.genie_parse_output()
#        print(parsed_intf)
        
        neighbor_data, config_commands = build_CDP_descriptions(parsed_cdp, parsed_intf)
                # ✅ Send config commands if there are any
        if config_commands:
            rprint(f"[cyan]Sending {len(config_commands)} config lines to {device['hostname']}[/cyan]")
            await conn.send_configs(config_commands)
        await conn.close()
        # tag each row with the device hostname
        for entry in neighbor_data:
            entry["hostname"] = device["hostname"]

        return neighbor_data # list[dict]


    except ScrapliAuthenticationFailed:
        failed.append((device["host"], "Authentication failed"))
    except Exception as exc:
        failed.append((device["host"], str(exc)))
    return None
# ──────────────────────────────────────────────────────────


if __name__ == "__main__":
    asyncio.run(main())
