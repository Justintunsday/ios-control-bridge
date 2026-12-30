"""Standalone JSON CLI; no AI SDK, coding-agent server or SSH credential dependency."""
import argparse
import json
import sys
from uuid import UUID

from . import __version__
from .probe_ios26 import run_probe_ios26
from .registry import OPERATIONS, catalog, invoke
from .result import EXIT_CODES, result


class ArgumentError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ArgumentError(message)


def parse(argv):
    parser = Parser(prog="iosctl", description="Control API")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    capability = commands.add_parser("capabilities", help="List implemented and planned operations")
    capability.add_argument("--service", choices=sorted({op.name.split(".")[0] for op in OPERATIONS}))
    call = commands.add_parser("call", help="Invoke one operation with JSON parameters")
    call.add_argument("operation")
    call.add_argument("--params", default="{}")
    call.add_argument("--request-id", help="Optional caller-provided UUID")
    call.add_argument(
        "--allow-unverified-diagnostic",
        action="store_true",
        help="Explicit diagnostic opt-in for unverified OS builds (also requires ICB_DIAGNOSTIC_UNVERIFIED=1)",
    )
    probe = commands.add_parser(
        "probe-ios26",
        help="Read-only diagnostic probe of native helpers, Mach-O headers, and ObjC ABI diff vs 16.1.1/20B101",
    )
    probe.add_argument("--request-id", help="Optional caller-provided UUID")
    probe.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")
    for name in ("opencode", "iosremote"):
        optional = commands.add_parser(name, add_help=False,
                                       help="Optional " + name + " integration (see " + name + " --help)")
        optional.add_argument("arguments", nargs=argparse.REMAINDER)
    return parser.parse_args(argv)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    values = list(sys.argv[1:] if argv is None else argv)
    if values and values[0] in ("opencode", "iosremote"):
        if values[0] == "opencode":
            from .opencode import main as optional_main
        else:
            from .iosremote import main as optional_main
        return optional_main(values[1:])
    operation = "cli"
    request_id = None
    pretty = False
    try:
        args = parse(argv)
        if args.command == "capabilities":
            output = result("capabilities", "verified", data={"project": "Control API",
                            "version": __version__, "operations": catalog(args.service)},
                            source="declared_catalog+runtime_probe", complete=True)
        elif args.command == "probe-ios26":
            operation = "probe.ios26"
            pretty = bool(args.pretty)
            if args.request_id:
                try:
                    request_id = str(UUID(args.request_id))
                except ValueError:
                    raise ArgumentError("invalid request ID")
            output = run_probe_ios26(request_id=request_id)
        else:
            operation = args.operation
            if args.request_id:
                try:
                    request_id = str(UUID(args.request_id))
                except ValueError:
                    raise ArgumentError("invalid request ID")
            try:
                params = json.loads(args.params)
            except ValueError:
                raise ArgumentError("invalid JSON parameters")
            output = invoke(
                operation,
                params,
                request_id,
                allow_unverified_diagnostic=bool(args.allow_unverified_diagnostic),
            )
    except ArgumentError:
        output = result(operation, "error", reason="invalid_arguments", request_id=request_id)
    except (OSError, ValueError, TypeError):
        output = result(operation, "error", reason="adapter_error", request_id=request_id)
    if pretty:
        sys.stdout.write(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    else:
        sys.stdout.write(json.dumps(output, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")
    return EXIT_CODES[output["status"]]
