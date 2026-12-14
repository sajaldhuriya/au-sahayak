"""Infrastructure commands only. Run from backend with python -m evaluation.run."""
import argparse
from pathlib import Path

from .core.storage import Workspace
from .dataset_builder.datasets import load, publish, read_cases, validate_cases
from .core.schemas import SPLITS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="Override the local evaluation data root")
    cmd = parser.add_subparsers(dest="command", required=True)
    cmd.add_parser("init")
    cmd.add_parser("stages")
    cmd.add_parser("validate").add_argument("input", type=Path)
    for name in ("publish", "verify"):
        sub = cmd.add_parser(name)
        sub.add_argument("stage")
        sub.add_argument("version")
        if name == "publish":
            sub.add_argument("input", type=Path)
    args = parser.parse_args()
    ws = Workspace(args.root) if args.root else Workspace()
    if args.command == "init":
        ws.initialize()
        print("Initialized evaluation folders at", ws.root)
    elif args.command == "stages":
        print(*ws.config.stages, sep="\n")
    elif args.command == "validate":
        groups = validate_cases(read_cases(args.input))
        print(sum(map(len, groups.values())), "cases in", len(groups), "groups")
    elif args.command == "publish":
        print(publish(ws, args.stage, args.version, read_cases(args.input)).model_dump_json(indent=2))
    elif args.command == "verify":
        for split in SPLITS:
            _, rows = load(ws, args.stage, args.version, split)
            print(split, len(rows))


if __name__ == "__main__":
    main()
