"""Source-checkout CLI for the Codex v0 fixture adapter."""

import argparse
import json
import os
import sys
from pathlib import Path

from . import orchestrator, record
from .errors import AdapterError
from .molt_cli import MoltCLI
from .transport import ProbeNoModel, StubCodexTransport


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise AdapterError("input_unavailable", "invalid arguments; see --help")


def _parser():
    parser = _Parser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("probe-no-model")
    inspect = commands.add_parser("inspect")
    inspect.add_argument("--record", required=True, type=Path)
    inspect.add_argument("--json", action="store_true")
    execute = commands.add_parser("execute")
    commit = commands.add_parser("commit")
    for command in (execute, commit):
        command.add_argument("--molt-bin", required=True)
        command.add_argument("--workspace", required=True, type=Path)
    for flag in ("snapshot", "state-id", "branch", "head", "transport", "owner-token"):
        execute.add_argument(f"--{flag}", required=True)
    execute.add_argument("--generation", required=True, type=int)
    for flag in ("export-dir", "record", "claim"):
        execute.add_argument(f"--{flag}", required=True, type=Path)
    propose = commands.add_parser("propose")
    propose.add_argument("--record", required=True, type=Path)
    propose.add_argument("--files-json", required=True, help="JSON array of pinned file paths")
    propose.add_argument("--stage", required=True, type=Path)
    for command in (propose, commit):
        command.add_argument("--state-dir", required=True, metavar="DIR")
    for flag in ("proposal", "grant", "stage"):
        commit.add_argument(f"--{flag}", required=True, type=Path)
    return parser


def _run(args):
    match args.command:
        case "probe-no-model":
            return ProbeNoModel(os.environ.get("CODEX_BIN", "codex"))
        case "inspect":
            return orchestrator.inspect(args.record)
        case "execute":
            cli = MoltCLI(args.molt_bin, args.workspace)
            transport = StubCodexTransport(json.loads(args.transport), args.claim.with_suffix(".ingress"))
            prepared = orchestrator.prepare(cli, args.snapshot, args.state_id, args.branch,
                                            args.generation, args.head, args.export_dir, None)
            orchestrator.execute(prepared, args.record, args.claim, transport, args.owner_token)
            return orchestrator.inspect(args.record)
        case "propose":
            data = record.load(args.record)
            if record.outcome_of(data) != "complete":
                raise AdapterError("result_unavailable", "verified result required")
            return orchestrator.propose_commit(data["input"]["prepared"], data["result"]["result_digest"],
                                               args.stage, json.loads(args.files_json), state_dir=args.state_dir)
        case "commit":
            try:
                proposal = json.loads(args.proposal.read_bytes())
                grant = json.loads(args.grant.read_bytes())
                if not isinstance(proposal, dict) or args.stage.resolve() != Path(proposal["stage"]):
                    raise ValueError("stage does not match proposal")
            except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                raise AdapterError("commit_not_authorized", "invalid proposal, grant, or stage") from None
            return orchestrator.commit(MoltCLI(args.molt_bin, args.workspace), proposal, grant, state_dir=args.state_dir)


def main(argv=None):
    try:
        output = _run(_parser().parse_args(argv))
        print(json.dumps(output, sort_keys=True, allow_nan=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        error = AdapterError("input_unavailable", "invalid input or unavailable adapter storage")
    except AdapterError as exc:
        error = exc
    print(json.dumps({"error": error.code, "facts": error.facts}, sort_keys=True))
    print(error, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
