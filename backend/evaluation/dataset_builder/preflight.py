"""Offline preflight for Step 6 bundles. Does not publish cases."""
import argparse
import json
from pathlib import Path
from .contracts import Evidence, Source, parse, validate_bundle


def check(folder, snapshots, release=False):
    def read(name, parser):
        with (folder / (name+".jsonl")).open(encoding="utf-8-sig") as stream:
            for i, line in enumerate(stream, 1):
                try:
                    yield parser(line)
                except (KeyError, TypeError, ValueError) as error:
                    raise ValueError(f"Invalid {name} row {i}") from error
    return validate_bundle(read("sources", Source.model_validate_json),
                           read("evidence", Evidence.model_validate_json),
                           read("cases", parse), snapshots, release=release)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("bundle", type=Path)
    cli.add_argument("snapshots", type=Path)
    cli.add_argument("--release", action="store_true")
    args = cli.parse_args()
    print(json.dumps(check(args.bundle, args.snapshots, args.release), indent=2))
