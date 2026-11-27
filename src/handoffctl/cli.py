"""Command-line entry point for local, file-based handoffs."""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

from . import __version__, bundle, channel
from .checkpoint import CheckpointError, create_checkpoint, verify_chain
from .ledger import LedgerError
from .workflow import Workflow, WorkflowError, compare, digest, encode, make_receipt, pinned


EXIT = {"USAGE": 2, "INVALID": 2, "MISMATCH": 3, "CONFLICT": 3, "NOT_FOUND": 4,
        "UNKNOWN": 3, "UNRESOLVED": 3, "IO_ERROR": 74, "STORE_ERROR": 74,
        "UNSUPPORTED": 69, "INTERRUPTED": 130}
RECEIVE_UNCONFIRMED = ("input preparation unconfirmed; preserve the original run if present; "
                       "do not use it even if complete; do not retry or resend, including with a new run; "
                       "give the original key to the operator for verification")


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message):
        raise WorkflowError("USAGE", "invalid arguments; see the command's --help")


def _channel_inputs(command, *, attest=False):
    command.add_argument("key")
    command.add_argument("--target", required=True, help="the independent receiver endpoint ID")
    command.add_argument("--delivery", required=True, type=Path, help="received raw delivery metadata JSON")
    command.add_argument("--bundle", required=True, type=Path, help="received original bundle bytes")
    if attest:
        command.add_argument("--input-root", required=True, type=Path)
        command.add_argument("--transcript", type=Path, help="trusted observer's complete input export")
        for identity in ("worker-id", "session-id", "turn-id"):
            command.add_argument(f"--{identity}", help="identity from the independent observer")


def _parser():
    parser = Parser(prog="handoffctl", description="Pin approved files, verify receiver bytes and recover local receipts.")
    parser.add_argument("--version", action="version", version=f"handoffctl {__version__}")
    parser.add_argument("--state", type=Path, metavar="DIR", help="private durable directory (or HANDOFFCTL_STATE)")
    parser.add_argument("--json", action="store_true", help="JSON is the default for operational commands")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="report offline runtime capabilities without creating state")
    command = commands.add_parser("compare", help="compare two raw files, without disclosing their contents")
    command.add_argument("left", type=Path)
    command.add_argument("right", type=Path)
    command = commands.add_parser("pack", help="freeze exact prompt and attachment bytes into a new package")
    command.add_argument("--root", required=True, type=Path)
    command.add_argument("--prompt", required=True, metavar="RELATIVE_NAME")
    command.add_argument("--file", action="append", default=[], metavar="RELATIVE_NAME")
    command.add_argument("--out", required=True, type=Path)
    command = commands.add_parser("submit", help="register a key and a pinned package without executing it")
    command.add_argument("key")
    command.add_argument("--bundle", required=True, type=Path)
    command.add_argument("--sha256", required=True)
    command.add_argument("--adapter", required=True, choices=("files", "probe"))
    command.add_argument("--target", help="operator-approved receiving endpoint ID for a routed files job")
    command.add_argument("--attachments", nargs="*", metavar="RELATIVE_NAME",
                         help="the complete ordered approval list, empty for a prompt-only bundle")
    for name, help_text in (("status", "read the recorded state without modifying it"),
                            ("observe", "record when the local state was actually checked")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("key")
        if name == "status":
            command.add_argument("--local", action="store_true", help="include private local paths to inspect")
    command = commands.add_parser("copy-original", help="copy one original files input from an offline snapshot")
    command.add_argument("key")
    command.add_argument("--sha256", required=True)
    command.add_argument("--workspace", type=Path, required=True)
    command.add_argument("--offline-snapshot", action="store_true", required=True,
                         help="confirm a static private snapshot and an unwatched recovery directory")
    commands.add_parser("reconcile", help="close a probe from its verified saved outcome without running it").add_argument("key")
    commands.add_parser("verify-probe", help="recheck retained artifacts for a successful probe without running it").add_argument("key")
    command = commands.add_parser("checkout", help="claim one files job and create a new delivery directory")
    command.add_argument("key")
    command.add_argument("--out", required=True, type=Path)
    route = commands.add_parser("channel", help="read approved routes and verify received handoffs")
    channel_actions = route.add_subparsers(dest="channel_action", required=True)
    command = channel_actions.add_parser("show", help="read the approved delivery metadata for one job")
    command.add_argument("key")
    command = channel_actions.add_parser("receive", help="prepare a new private input tree from an independently pinned envelope")
    _channel_inputs(command)
    command.add_argument("--expected-envelope-sha256", required=True, metavar="SHA256",
                         help="independently approved SHA-256 of the entire raw delivery file")
    command.add_argument("--run", required=True, type=Path, help="new run directory under an existing private parent")
    command = channel_actions.add_parser("checkout", help="verify the received route and bundle before local checkout")
    _channel_inputs(command)
    command.add_argument("--out", required=True, type=Path)
    command = channel_actions.add_parser("verify", help="verify the received files and optionally the actual input export")
    _channel_inputs(command, attest=True)
    command.add_argument("--stage", choices=("preflight", "attest"), default="preflight")
    command.add_argument("--receipt-out", type=Path, help="write a new v1 receipt after input attestation")
    command.add_argument("--prompt-out", type=Path, help="write exact prompt bytes extracted from the verified export")
    command = channel_actions.add_parser("finish", help="recheck routed evidence and record an operator-reported exit")
    _channel_inputs(command, attest=True)
    command.add_argument("--receipt", type=Path, required=True)
    command.add_argument("--exit-code", type=int, required=True)
    command = commands.add_parser("receipt", help="check a receiver's actual prompt export and received files")
    command.add_argument("key")
    command.add_argument("--bundle", required=True, type=Path)
    command.add_argument("--sha256", required=True)
    command.add_argument("--root", required=True, type=Path)
    command.add_argument("--received-prompt", required=True, type=Path)
    command.add_argument("--worker-id", required=True)
    command.add_argument("--out", required=True, type=Path)
    command = commands.add_parser("finish", help="record an operator-reported exit using the worker receipt")
    command.add_argument("key")
    command.add_argument("--receipt", required=True, type=Path)
    command.add_argument("--exit-code", type=int, required=True)
    command = commands.add_parser("run-probe", help="run the built-in offline three-file fixture or read its prior result")
    command.add_argument("key")
    command.add_argument("--observe-after", type=float, default=600, metavar="SECONDS")
    command.add_argument("--timeout", type=float, default=15, metavar="SECONDS")
    checkpoint = commands.add_parser("checkpoint", help="record and verify accepted long-task handoff units")
    actions = checkpoint.add_subparsers(dest="checkpoint_action", required=True)
    command = actions.add_parser("add", help="record one accepted L2 unit as an immutable checkpoint")
    command.add_argument("chain")
    command.add_argument("sequence", type=int)
    command.add_argument("key")
    command.add_argument("--input-bundle", required=True, type=Path)
    command.add_argument("--receipt", required=True, type=Path)
    command.add_argument("--received-prompt", required=True, type=Path)
    command.add_argument("--output-bundle", required=True, type=Path)
    command.add_argument("--criteria", required=True, type=Path)
    command.add_argument("--evidence", required=True, type=Path)
    command.add_argument("--accepted-by", required=True)
    command = actions.add_parser("verify", help="read back an entire accepted checkpoint chain")
    command.add_argument("chain")
    return parser


def _run(args):
    name = args.command
    if name == "copy-original":
        if args.state is not None:
            raise WorkflowError("USAGE", "copy-original uses --workspace, not --state")
        if os.name != "posix":
            raise WorkflowError("INVALID", "original input copy requires POSIX")
        from .copy_original import CopyUnconfirmed, copy_original
        try:
            return copy_original(args.workspace, args.key, args.sha256), 0
        except CopyUnconfirmed as error:
            return {"status": "INPUT_COPY_UNCONFIRMED", "error": error.code, "message": str(error)}, (
                130 if error.code == "INTERRUPTED" else EXIT[error.code])
    if name == "channel" and args.channel_action == "receive":
        try:
            return channel.receive(args.key, args.target, args.expected_envelope_sha256, args.delivery, args.bundle,
                                   args.run), 0
        except (FileExistsError, FileNotFoundError):
            raise
        except OSError as error:
            return {"error": "IO_ERROR", "errno": error.errno, "message": RECEIVE_UNCONFIRMED}, EXIT["IO_ERROR"]
        except KeyboardInterrupt:
            return {"error": "INTERRUPTED", "message": RECEIVE_UNCONFIRMED}, EXIT["INTERRUPTED"]
    state = args.state or Path(os.getenv("HANDOFFCTL_STATE") or (Path.home() / ".local/state/handoffctl"))
    if name == "checkpoint":
        root = state / "checkpoints"
        try:
            if args.checkpoint_action == "verify":
                return verify_chain(state, root, args.chain), 0
            return create_checkpoint(
                state=state, root=root, chain=args.chain, sequence=args.sequence, key=args.key,
                input_bundle=args.input_bundle, receipt=args.receipt,
                received_prompt=args.received_prompt, output_bundle=args.output_bundle,
                criteria=args.criteria, evidence=args.evidence, accepted_by=args.accepted_by,
            ), 0
        except CheckpointError as error:
            return {"error": error.code, "message": str(error)}, EXIT.get(error.code, 1)
    flow = Workflow(state)
    if name == "doctor":
        ok = os.name == "posix" and sys.version_info >= (3, 11)
        return {"ok": ok, "version": __version__, "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
                "mode": "offline", "auth": "not_required", "adapters": ["files", "probe"],
                "state_exists": flow.state.is_dir(), "state_persistence": "NOT_TESTED",
                "external_routes": "NOT_TESTED"}, 0 if ok else EXIT["UNSUPPORTED"]
    if name == "compare":
        result = compare(args.left, args.right)
        if not result["identical"]:
            return {**result, "error": "MISMATCH"}, EXIT["MISMATCH"]
        return result, 0
    if name == "pack":
        raw = bundle.freeze(args.root, args.prompt, args.file)
        bundle.write_new(args.out, raw)
        return {"bundle_sha256": digest(raw), "bytes": len(raw), "files": 1 + len(args.file)}, 0
    if name == "receipt":
        _, manifest, _ = pinned(args.bundle, args.sha256)
        received = bundle.read_regular(args.received_prompt, bundle.MAX_PROMPT)
        proof = make_receipt(args.key, args.sha256, manifest, args.root, received, args.worker_id)
        data = encode(proof)
        bundle.write_new(args.out, data)
        return {"key": args.key, "worker_id": args.worker_id, "receipt_sha256": digest(data),
                "verified_files": len(proof["files"])}, 0
    if name == "submit":
        return flow.submit(args.key, args.bundle, args.sha256, args.adapter,
                           target=args.target, attachments=args.attachments), 0
    if name in ("status", "observe"):
        return flow.status(args.key, observe=name == "observe", local=getattr(args, "local", False)), 0
    if name == "verify-probe":
        return flow.verify_probe(args.key), 0
    if name == "channel":
        if args.channel_action == "show":
            _, approved = channel.approval(flow, args.key)
            return approved, 0
        common = (flow, args.key, args.target, args.delivery, args.bundle)
        if args.channel_action == "checkout":
            result = channel.checkout(*common, args.out)
        else:
            identities = {field: getattr(args, field) for field in ("worker_id", "session_id", "turn_id")}
            if args.channel_action == "verify":
                if args.stage == "preflight":
                    if any(value is not None for value in identities.values()):
                        raise WorkflowError("USAGE", "worker, session and turn IDs require --stage attest")
                    identities = None
                return channel.verify(*common, args.input_root, transcript=args.transcript, identities=identities,
                                      receipt_out=args.receipt_out, prompt_out=args.prompt_out), 0
            result = channel.finish(*common, args.input_root, transcript=args.transcript, identities=identities,
                                    receipt=args.receipt, exit_code=args.exit_code)
    elif name == "checkout":
        result = flow.checkout(args.key, args.out)
    elif name == "finish":
        result = flow.finish(args.key, args.receipt, args.exit_code)
    elif name == "run-probe":
        result = flow.probe(args.key, args.observe_after, args.timeout)
    elif name == "reconcile":
        result = flow.reconcile(args.key)
    else:
        raise WorkflowError("USAGE", "unknown command")
    if result["state"] == "CLAIMED" and result.get("new_delivery") is False:
        return {**result, "error": "CONFLICT", "message": "already claimed; read the original job"}, EXIT["CONFLICT"]
    return result, result["exit_code"] or 0


def main(argv=None):
    values = list(sys.argv[1:] if argv is None else argv)
    if values[:1] == ["--internal-probe"]:
        from .probe_worker import main as fixture
        return fixture(values[1:])
    try:
        args = _parser().parse_args(values)
        result, code = _run(args)
    except (WorkflowError, LedgerError) as error:
        result = {"error": error.code, "message": str(error)}
        code = EXIT.get(error.code, 1)
    except bundle.BundleError as error:
        result, code = {"error": "INVALID", "message": str(error)}, EXIT["INVALID"]
    except FileExistsError:
        result, code = {"error": "CONFLICT", "message": "destination already exists"}, EXIT["CONFLICT"]
    except FileNotFoundError:
        result, code = {"error": "NOT_FOUND", "message": "required file or directory is missing"}, EXIT["NOT_FOUND"]
    except OSError as error:
        result, code = {"error": "IO_ERROR", "errno": error.errno, "message": "local I/O failed"}, EXIT["IO_ERROR"]
    except KeyboardInterrupt:
        result, code = {"error": "INTERRUPTED", "message": "look up the same job before taking action"}, 130
    print(json.dumps(result, sort_keys=True, ensure_ascii=True, allow_nan=False))
    return code
