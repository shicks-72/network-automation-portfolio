#!/usr/bin/env python3
"""Continuously ping a host, timestamp output, and save it to a local log."""

from __future__ import annotations

import csv
import datetime as dt
import os
import queue
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path


STOP_WORDS = {"q", "quit", "exit", "stop"}
LATENCY_RE = re.compile(r"(?:time|time<)[=<]?\s*(\d+(?:\.\d+)?)\s*ms", re.IGNORECASE)
PING_TIMEOUT_SECONDS = 2


def build_ping_command(target: str) -> list[str]:
    if os.name == "nt":
        return ["ping", "-t", "-w", str(PING_TIMEOUT_SECONDS * 1000), target]
    if sys.platform.startswith("linux"):
        return ["ping", "-O", "-W", str(PING_TIMEOUT_SECONDS), target]
    return ["ping", target]


def sanitize_target(target: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", target.strip())
    return cleaned or "ping_target"


def input_watcher(stop_queue: queue.Queue[str]) -> None:
    while True:
        try:
            text = input().strip().lower()
        except EOFError:
            stop_queue.put("stdin_closed")
            return
        if text in STOP_WORDS:
            stop_queue.put("user_requested_stop")
            return


def parse_ping_line(raw_line: str) -> tuple[str, str, str]:
    lowered = raw_line.lower()
    latency_match = LATENCY_RE.search(raw_line)
    latency_ms = latency_match.group(1) if latency_match else ""

    if "ttl=" in lowered or "bytes from" in lowered or "reply from" in lowered:
        status = "success"
    elif "timed out" in lowered or "timeout" in lowered or "no answer yet" in lowered:
        status = "timeout"
    elif "unreachable" in lowered:
        status = "unreachable"
    elif "could not find host" in lowered or "name or service not known" in lowered:
        status = "dns_error"
    else:
        status = "info"

    return status, latency_ms, raw_line.rstrip()


def stream_ping(target: str, log_path: Path, csv_path: Path) -> int:
    stop_queue: queue.Queue[str] = queue.Queue()
    watcher = threading.Thread(target=input_watcher, args=(stop_queue,), daemon=True)
    watcher.start()
    stop_reason: str | None = None

    process = subprocess.Popen(
        build_ping_command(target),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    def stop_process() -> None:
        if process.poll() is None:
            process.terminate()

    signal.signal(signal.SIGINT, lambda *_: stop_queue.put("keyboard_interrupt"))

    with (
        log_path.open("a", encoding="utf-8") as logfile,
        csv_path.open("w", encoding="utf-8", newline="") as csvfile,
    ):
        csv_writer = csv.writer(csvfile)
        csv_writer.writerow(["timestamp", "target", "event", "status", "latency_ms", "raw_line"])
        logfile.write(f"# Ping log started {dt.datetime.now().isoformat()} target={target}\n")
        logfile.flush()
        csv_writer.writerow([dt.datetime.now().isoformat(), target, "start", "", "", ""])
        csvfile.flush()

        try:
            assert process.stdout is not None
            for raw_line in process.stdout:
                try:
                    stop_reason = stop_queue.get_nowait()
                    print(f"\nStopping ping ({stop_reason}).")
                    stop_process()
                    break
                except queue.Empty:
                    pass

                timestamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                line = f"{timestamp} {raw_line.rstrip()}"
                status, latency_ms, clean_raw_line = parse_ping_line(raw_line)
                print(line)
                logfile.write(line + "\n")
                logfile.flush()
                csv_writer.writerow([timestamp, target, "ping", status, latency_ms, clean_raw_line])
                csvfile.flush()
        finally:
            stop_process()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            logfile.write(f"# Ping log ended {dt.datetime.now().isoformat()}\n")
            logfile.flush()
            csv_writer.writerow([dt.datetime.now().isoformat(), target, "end", stop_reason or "", "", ""])
            csvfile.flush()

    if stop_reason is not None:
        return 0
    return process.returncode or 0


def main() -> int:
    try:
        target = input("IP address or hostname to ping: ").strip()
    except EOFError:
        print("No target provided.")
        return 1

    if not target:
        print("A target is required.")
        return 1

    default_name = f"{sanitize_target(target)}-ping-log.txt"
    name_input = input(f"Log file name [{default_name}]: ").strip()
    log_name = Path(name_input or default_name).name
    log_path = (Path.cwd() / log_name).resolve()
    csv_path = log_path.with_suffix(".csv")

    print(f"Logging to {log_path}")
    print(f"CSV output to {csv_path}")
    print(f"Ping reply timeout set to {PING_TIMEOUT_SECONDS} seconds.")
    print("Type q and press Enter to stop. Ctrl+C also stops the capture.")

    try:
        return stream_ping(target, log_path, csv_path)
    except FileNotFoundError:
        print("The system ping command was not found on this machine.")
        return 1
    except subprocess.TimeoutExpired:
        print("Timed out while stopping ping.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
