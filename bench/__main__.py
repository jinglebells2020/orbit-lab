"""Run the console or list hardware resources without sending instrument commands."""
import argparse
import asyncio
from contextlib import suppress
from datetime import datetime, timezone
from getpass import getpass
import os
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

import uvicorn

from .app import create_app
from .instruments import BenchError, read_config
from .live import Live, VoiceError


def ask_api_key(parser, optional=False):
    if not sys.stdin.isatty():
        parser.error("Use an interactive local terminal or set OPENAI_API_KEY in the local environment.")
    prompt = "Paste your OpenAI API key (hidden), then press Enter"
    if optional:
        prompt += ". Press Enter alone to skip voice"
    value = getpass(prompt + ": ").strip()
    if not value and optional:
        os.environ.pop("OPENAI_API_KEY", None)
        print("No key. Voice is off; type commands in the browser instead.")
        return
    if not value or any(char.isspace() for char in value):
        parser.error("Paste a single API key.")
    os.environ["OPENAI_API_KEY"] = value


async def check_api():
    async def unused(*args):
        return None

    connection = Live(unused, unused, unused, unused, unused)
    try:
        await connection.open()
        print(f"{connection.settings()[0]} session started.")
        pcm = await connection.synthesize("Bench Partner connection test. Five volts.")
        print("Audio speech synthesis succeeded.")
        transcript = await connection.transcribe(pcm)
        if not transcript:
            raise VoiceError("The speech transcription response was empty.")
        print("Audio transcription succeeded.")
    finally:
        with suppress(Exception):
            await connection.finish_session()
            await asyncio.wait_for(connection.run(), timeout=3)
        await connection.close()


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("serve")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", default=3000, type=int)
    connection = run.add_mutually_exclusive_group()
    connection.add_argument("--hardware", metavar="TOML")
    connection.add_argument("--usb", action="store_true",
                            help="Use bench.usb.toml here if present, or discover USBTMC instruments with @py")
    run.add_argument("--journal-dir", type=Path)
    run.add_argument("--ask-api-key", action="store_true", help="Prompt in this terminal with input hidden")
    discover = commands.add_parser("instruments")
    discover.add_argument("--backend", default="")
    discover.add_argument("--identify", action="store_true", help="Query *IDN? for USBTMC and GPIB instruments")
    diagnose = commands.add_parser("check-api", help="Test Live and both Audio endpoints from this computer")
    diagnose.add_argument("--ask-api-key", action="store_true")
    args = parser.parse_args()
    if args.command == "instruments":
        import pyvisa

        manager = pyvisa.ResourceManager(args.backend)
        try:
            for resource in manager.list_resources("?*"):
                if not args.identify or not resource.startswith(("USB", "GPIB")) or not resource.endswith("::INSTR"):
                    print(resource)
                    continue
                handle = None
                try:
                    handle = manager.open_resource(resource)
                    handle.timeout = 1500
                    handle.write_termination = handle.read_termination = "\n"
                    print(f"{resource}  {handle.query('*IDN?').strip()}")
                except pyvisa.errors.VisaIOError:
                    print(f"{resource}  identity query timed out or failed")
                finally:
                    if handle:
                        handle.close()
        finally:
            manager.close()
        return
    if args.command == "check-api":
        if args.ask_api_key or not os.getenv("OPENAI_API_KEY"):
            ask_api_key(parser)
        try:
            asyncio.run(check_api())
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            detail = str(exc) if isinstance(exc, VoiceError) else f"HTTP {status}" if status else type(exc).__name__
            parser.exit(1, f"API check failed: {detail}\n")
        return
    if (args.hardware or args.usb or args.ask_api_key or os.getenv("OPENAI_API_KEY")) and args.host not in {"127.0.0.1", "::1", "localhost"}:
        parser.error("Hardware and API-key modes require a loopback address.")
    if args.ask_api_key:
        ask_api_key(parser, optional=True)
    try:
        config = None
        if args.hardware:
            config = read_config(args.hardware)
        elif args.usb:
            profile = Path("bench.usb.toml")
            config = read_config(profile) if profile.exists() else {"discovery": {"backend": "@py"}}
        journal_dir = args.journal_dir or (Path("logs") if config is not None else Path(tempfile.mkdtemp(prefix="bench-sim-")))
        journal_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = journal_dir / f"{stamp}-{uuid4().hex[:8]}.jsonl"
        path.touch(mode=0o600, exist_ok=False)
        app = create_app(config, path)
    except (BenchError, OSError, KeyError, ValueError) as exc:
        parser.exit(1, f"Bridge startup failed: {exc}\n")
    uvicorn.run(app, host=args.host, port=args.port, ws_max_size=12000)


if __name__ == "__main__":
    main()
