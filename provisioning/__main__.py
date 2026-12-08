"""Validate, plan or apply one domain in one AIDP environment."""

import argparse
import os
import sys
from pathlib import Path

from .engine import MemoryClient, RestClient, apply, plan
from .model import ENVIRONMENTS, ProvisioningError, compile_domain, read_yaml


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", choices=("validate", "plan", "apply"), default="plan")
    parser.add_argument("--spec", type=Path, required=True, help="Path to one domain spec")
    parser.add_argument("--env", choices=ENVIRONMENTS, required=True, help="Target environment")
    parser.add_argument("--remote", action="store_true", help="Read current state from the configured HTTPS adapter")
    parser.add_argument("--routes", type=Path, help="Verified REST adapter routes for the target environment")
    args = parser.parse_args(argv)
    if args.command == "apply" and not args.remote:
        parser.error("apply requires --remote; without it, use plan for an offline dry run")
    if args.remote != bool(args.routes) or (args.command == "validate" and args.remote):
        parser.error("--remote and --routes must be used together, and only for plan or apply")

    try:
        resources = compile_domain(read_yaml(args.spec), args.env)
        if args.command == "validate":
            print(f"Valid spec: {resources[0].id} ({len(resources)} resources)")
            return 0
        client = (RestClient(os.getenv("AIDP_URL", ""), os.getenv("AIDP_TOKEN", ""), read_yaml(args.routes))
                  if args.remote else MemoryClient())
        print(f"{args.env} {'remote' if args.remote else 'offline'} plan:")
        changes = plan(resources, client)
        for change in changes:
            fields = f" ({', '.join(change.differing_fields)})" if change.differing_fields else ""
            print(f"{change.action:9} {change.resource.kind:14} {change.resource.id}{fields}")
        if args.command == "apply":
            print(f"Created {apply(changes, client)} resources")
        elif any(change.action == "conflict" for change in changes):
            return 1
        return 0
    except ProvisioningError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
