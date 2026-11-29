"""Print the effective ReportBox configuration (secret values are never printed).

Usage:
    python -m src.tools.show_config [--app private_banking] [--agent sql_generator]
"""
from __future__ import annotations

import argparse
import sys

import yaml

from ..config import load_config, secret_status
from ..observability.errors import ReportBoxError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show the effective ReportBox configuration.")
    parser.add_argument("--app", help="application profile (default: settings.active_app)")
    parser.add_argument("--agent", action="append", default=[], help="also show the resolved LLM profile of an agent")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.app)
    except ReportBoxError as error:
        print(error, file=sys.stderr)
        return 2

    data = config.model_dump(mode="json", exclude={"root"})
    print(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))

    print("# Resolved LLM profile per agent")
    agents = args.agent or sorted(config.llm.agents)
    for agent in agents:
        try:
            profile = config.llm.for_agent(agent)
        except ReportBoxError as error:
            print(f"  {agent}: {error}")
            continue
        print(f"  {agent}: {profile.provider}:{profile.model} temperature={profile.temperature} "
              f"max_tokens={profile.max_tokens} timeout_s={profile.timeout_s} retries={profile.retries}")

    print("\n# Secrets referenced by config (values hidden)")
    for name, present in secret_status(config).items():
        print(f"  {name}: {'set' if present else 'MISSING'}")

    try:
        from ..llm.prompts import PromptRegistry

        registry = PromptRegistry(config.path(config.settings.paths.prompts_dir), config.app.prompt_set)
        print(f"\n# Prompts (set: {config.app.prompt_set})")
        for prompt_id, version in registry.versions().items():
            print(f"  {prompt_id}@{version}")
    except ReportBoxError as error:
        print(f"\n# Prompts: {error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
