# This runs well for pushing configuration updates. 
# I am not sure what the limit is for the number of commands that can be sent
# IF you use this, save it as a copy so changes will not affect the known good copy.
import asyncio
from pathlib import Path

from scrapli.exceptions import (
    ScrapliAuthenticationFailed,
    ScrapliConnectionNotOpened,
    ScrapliTimeout,
)
from rich import print as rprint

from credentials import async_login
from Inventory import GROUPS
from excel_writer import write_failed_attempts

# ──────────────────────────────────────────────────────────
TARGET_GROUPS = ["HEMSRF"]          # change or expand as needed
# TARGET_GROUPS = list(GROUPS.keys())  # <- use this to target all groups
# TARGET_GROUPS = ["TRIAL"] For individual, or a list of groups
semaphore = asyncio.Semaphore(9)
CONFIG_FILE = (
    "/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/"
    "Documents/Python_Scripts/network-automation/HemDivPt1"
)
SESSION_LOG_DIR = Path(
    "/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/Documents/"
    "Python_Scripts/network-automation/logs/hemdiv_sessions"
)
CONFIG_PRIVILEGE_LEVEL = "configuration"
CONFIG_PROMPT_PATTERN = r"^.*\(config[^)]*\)#$"
EXEC_PROMPT_PATTERN = r"^.*#$"
CONFIRM_PROMPT_PATTERN = r"^.*\[confirm\].*$"
INTERACTION_COMPLETE_PATTERNS = [
    CONFIG_PROMPT_PATTERN,
    EXEC_PROMPT_PATTERN,
]

# ──────────────────────────────────────────────────────────


def _load_config_commands(config_path: str) -> list[str]:
    file_path = Path(config_path)
    if not file_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    commands: list[str] = []
    for line in file_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        commands.append(line.rstrip("\n"))
    return commands


CONFIG_COMMANDS = _load_config_commands(CONFIG_FILE)


async def main() -> None:
    """
    Apply the HemDiv removal configuration to each device in the target groups.
    Logs failures per group.
    """
    
    for group in TARGET_GROUPS:
        failed: list[tuple[str, str]] = []
        devices = GROUPS.get(group, [])

        tasks = [push_hemdiv_remove_config(device, failed) for device in devices]
        await asyncio.gather(*tasks)

        write_failed_attempts(group, failed)

    rprint("[green]✅ HemDiv removal config push completed.[/green]")


# ──────────────────────────────────────────────────────────
async def push_hemdiv_remove_config(device: dict, failed: list[tuple[str, str]]):
    """
    Connects to device and pushes the HemDiv removal config.
    Saves config only if the push succeeded.
    """
    identifier = (
        device.get("hostname")
        or device.get("host")
        or device.get("ip")
        or "unknown-device"
    )
    failure_id = device.get("host", identifier)
    conn = None

    total_commands = len(CONFIG_COMMANDS)
    if total_commands == 0:
        message = "Config file is empty – nothing to send"
        rprint(f"[red]✗ {identifier}: {message}[/red]")
        failed.append((failure_id, message))
        return

    last_command = ""
    last_index = 0

    try:
        rprint(f"[cyan]Connecting to {identifier}[/cyan]")
        conn = await async_login(device, semaphore, session_log_dir=SESSION_LOG_DIR)
        if conn is None:
            message = "Failed to open connection"
            rprint(f"[red]✗ {identifier}: {message}[/red]")
            failed.append((failure_id, message))
            return

        session_log_hint = getattr(conn, "codex_session_log_path", None) or "disabled"
        rprint(
            f"[yellow]{identifier}: pushing {total_commands} commands "
            f"(session log: {session_log_hint})[/yellow]"
        )

        for idx, command in enumerate(CONFIG_COMMANDS, start=1):
            last_command = command
            last_index = idx
            rprint(f"[yellow]{identifier} {idx}/{total_commands}: {command}[/yellow]")
            response = await _send_config_with_optional_confirm(conn, command)
            if response.failed:
                rprint(f"[red]✗ {identifier}: command failed (skipping)[/red]")
                rprint("[bold red]Response:[/bold red]")
                rprint(response.result)
                failed.append(
                    (
                        failure_id,
                        f"Command {idx}/{total_commands} failed: {command} — see session log",
                    )
                )
                continue

        rprint(f"[green]✓ Successfully configured {identifier}[/green]")

        # Save config only after a successful push
        response = await conn.send_interactive(
            interact_events=[
                ("copy running-config startup-config", "Destination filename"),
                ("\n", "#"),
            ]
        )

        if "Invalid" in response.result or "Error" in response.result:
            rprint(f"[red]✗ Copy failed on {identifier}[/red]")
            failed.append(
                (
                    failure_id,
                    "Copy run start failed – check output",
                )
            )
        else:
            rprint(f"[green]✓ Config saved on {identifier}[/green]")

    except ScrapliAuthenticationFailed:
        message = "Authentication failed"
        rprint(f"[red]✗ {identifier}: {message}[/red]")
        failed.append((failure_id, message))
    except ScrapliTimeout as exc:
        detail = ""
        if last_command:
            detail = (
                f" on command {last_index}/{total_commands}: {last_command}"
            )
        message = f"Timed out while applying config{detail} ({exc})"
        rprint(f"[red]✗ {identifier}: {message}[/red]")
        failed.append((failure_id, message))
    except Exception as exc:
        message = str(exc)
        rprint(f"[red]✗ {identifier}: {message}[/red]")
        failed.append((failure_id, message))
    finally:
        if conn:
            try:
                await conn.close()
            except ScrapliConnectionNotOpened:
                # Transport already gone; nothing left to close.
                pass

# ──────────────────────────────────────────────────────────


async def _send_config_with_optional_confirm(conn, command: str):
    """
    Send config command, handling confirmation prompts when required.
    """
    normalized = " ".join(command.split())
    if normalized == "no username netadmin":
        response = await conn.send_interactive(
            interact_events=[
                (command, CONFIRM_PROMPT_PATTERN),
                ("\n", CONFIG_PROMPT_PATTERN),
            ],
            privilege_level=CONFIG_PRIVILEGE_LEVEL,
            interaction_complete_patterns=INTERACTION_COMPLETE_PATTERNS,
        )
        return response

    return await conn.send_config(command)


if __name__ == "__main__":
    asyncio.run(main())
