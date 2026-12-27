"""The `vitr` command. Every command prints one JSON result."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, config as configuration, skills, steps
from .errors import EXIT_ERROR, VitrError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vitr", description="Architecture review against a project's own knowledge.")
    parser.add_argument("--version", action="version", version=f"vitr {__version__}")
    parser.add_argument("-C", dest="directory", default=".", help="run as if started in this directory")
    sub = parser.add_subparsers(dest="command", required=True)

    def model_step(name: str, help_text: str) -> argparse.ArgumentParser:
        command = sub.add_parser(name, help=help_text)
        command.add_argument("--engine", help="engine from [reviewer] engines (default: the first)")
        command.add_argument("--context", default="implementation", help="policy context (default: implementation)")
        return command

    sub.add_parser("init", help="write a starter vitr.toml and reviewer instructions, and install the client skills")
    ask = model_step("ask", "answer a question from the corpus")
    ask.add_argument("question")
    propose = model_step("propose", "review a proposal; write a sealed specification on approval")
    propose.add_argument("proposal", type=Path, help="proposal file, or - for standard input")
    propose.add_argument("--revise", type=Path, help="the specification this proposal replaces")
    propose.add_argument("--reconcile", type=Path, action="append", help="committed active tip to consolidate; repeat for every tip")
    propose.add_argument("--out", type=Path, help="where to write the specification")
    propose.add_argument("--base-only", action="store_true", help="review an exact committed revision; requires --revise and --base")
    propose.add_argument("--base", help="comparison commit; must be an ancestor of captured HEAD (default: HEAD)")
    propose.add_argument("--alternative", type=Path, action="append",
                         help="an alternative proposal for the same problem; repeat for each. Vitr ranks the "
                              "proposal and its alternatives, then reviews the top-ranked one")
    propose.add_argument("--ranker", choices=("reviewer", "jev"), help="ranking engine for --alternative "
                         "(default: [ranking] engine, else reviewer)")
    rank = model_step("rank", "rank alternative proposals for one problem, best first")
    rank.add_argument("proposals", type=Path, nargs="+", help="two through 25 proposal files")
    rank.add_argument("--ranker", choices=("reviewer", "jev"), help="ranking engine (default: [ranking] engine, "
                      "else reviewer)")
    for name, help_text in (("verify", "check a specification's shape, seal, coverage and base"),
                            ("test", "run a specification's tests and record the result")):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("spec", type=Path)
        command.add_argument("--context", default="implementation")
    check = sub.add_parser("check", help="check a commit range: changed code needs a changed specification that "
                                         "verifies and passes its tests")
    check.add_argument("--base", required=True, help="the commit the range starts from")
    check.add_argument("--commit", default="HEAD", help="the commit the range ends at (default: HEAD)")
    check.add_argument("--context", default="implementation")
    check.add_argument("--metadata-only", action="store_true", help="project authenticated structural roles without executing tests or models")
    review = model_step("review", "review a finished change; write a receipt on approval")
    review.add_argument("spec", type=Path)
    review.add_argument("--commit", default="HEAD", help="the candidate commit (default: HEAD)")
    review.add_argument("--request", default="", help="what to review, in words")
    reindex = sub.add_parser("reindex", help="rebuild every configured index, or the named ones, from the current sources")
    reindex.add_argument("--index", dest="indexes", action="append", metavar="NAME",
                         help="rebuild this index; repeat for more (default: every configured index)")
    sub.add_parser("status", help="show review series, open findings, the quality record and index freshness")
    skill = sub.add_parser("skills", help="manage the client skills")
    skill_sub = skill.add_subparsers(dest="skills_command", required=True)
    skill_sub.add_parser("install", help="install the client skills into this project")
    skill_sub.add_parser("check", help="report installed client skills older than this Vitr")
    bundle = skill_sub.add_parser("bundle", help="build a Claude Code or Codex plugin from the client skills")
    bundle.add_argument("client", choices=("claude", "codex"))
    bundle.add_argument("out", type=Path)
    sub.add_parser("mcp", help="serve Vitr's steps as MCP tools over standard input and output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    start = Path(args.directory)
    try:
        if args.command == "init":
            from . import init
            return _emit(init.init(start.resolve()))
        if args.command == "skills" and args.skills_command == "bundle":
            return _emit(skills.bundle(args.client, args.out))
        root = configuration.find_root(start)
        if args.command == "mcp":
            from . import mcp
            return mcp.serve(root)
        config = configuration.load(root)
        if args.command == "ask":
            result = steps.ask(config, args.question, args.engine, args.context)
        elif args.command == "propose":
            text = sys.stdin.read() if str(args.proposal) == "-" else args.proposal.read_text(encoding="utf-8")
            if args.alternative:
                proposals = [(str(args.proposal), text)] + [(str(path), path.read_text(encoding="utf-8"))
                                                            for path in args.alternative]
                result = steps.propose_alternatives(
                    config, proposals, args.engine, args.context, args.ranker, revise=args.revise, out=args.out,
                    base=args.base, base_only=args.base_only, reconcile=args.reconcile)
                return _emit(result)
            result = steps.propose(config, text, args.engine, args.revise, args.out, args.context, base=args.base, base_only=args.base_only, reconcile=args.reconcile)
        elif args.command == "rank":
            proposals = [(str(path), path.read_text(encoding="utf-8")) for path in args.proposals]
            result = steps.rank(config, proposals, args.engine, args.context, args.ranker)
        elif args.command == "verify":
            result = steps.verify(config, args.spec, args.context)
        elif args.command == "test":
            result = steps.test(config, args.spec, args.context)
        elif args.command == "check":
            result = steps.check(config, args.base, args.context, args.commit, metadata_only=args.metadata_only)
        elif args.command == "review":
            result = steps.review(config, args.spec, args.commit, args.request, args.engine, args.context)
        elif args.command == "reindex":
            result = steps.reindex(config, args.indexes)
        elif args.command == "status":
            result = steps.status(config)
        elif args.skills_command == "install":
            result = skills.install(root)
        else:
            result = skills.check(root)
    except (VitrError, OSError) as error:
        result = {"status": "ERROR", "verdict": None, "message": str(error), **steps.error_seed_evidence(error)}
    return _emit(result)


def _emit(result: dict) -> int:
    json.dump(result, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return steps.exit_code(result) if "status" in result else EXIT_ERROR
