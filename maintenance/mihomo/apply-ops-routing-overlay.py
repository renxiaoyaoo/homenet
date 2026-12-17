#!/usr/bin/env python3
"""Attach the temporary HomeNet Ops routing layer to Mihomo config.

Long-lived Mihomo settings and rules belong to the tracked subscription source.
This script only keeps the local Ops rule providers available after a refresh.

Instance policy names live outside this repository: if an
``ops-routing.json`` file sits next to the Mihomo config, its
``{"policies": [[provider-name, policy-group], ...]}`` list replaces the
generic defaults below. The config path is argv[1] or $MIHOMO_CONFIG_PATH.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import yaml


DEFAULT_POLICIES = [
    ("ops-routing-direct", "DIRECT"),
    ("ops-routing-openai", "OPENAI"),
    ("ops-routing-japan-ai", "JAPAN-AI"),
    ("ops-routing-ipv6", "IPV6-NODES"),
    ("ops-routing-proxy", "PROXY"),
]


def load_policies(config_path: Path) -> list[tuple[str, str]]:
    instance_config = config_path.parent / "ops-routing.json"
    if not instance_config.exists():
        return DEFAULT_POLICIES
    data = json.loads(instance_config.read_text(encoding="utf-8"))
    policies = [(str(name), str(policy)) for name, policy in data["policies"]]
    if not policies:
        raise SystemExit("ops-routing.json policies must not be empty")
    return policies


def provider(name: str) -> dict:
    return {
        "type": "file",
        "behavior": "classical",
        "format": "yaml",
        "path": f"./rules/{name}.yaml",
    }


def main() -> int:
    raw_path = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("MIHOMO_CONFIG_PATH")
    if not raw_path:
        raise SystemExit("usage: apply-ops-routing-overlay.py <mihomo-config.yaml>")
    config_path = Path(raw_path)
    policies = load_policies(config_path)
    rules_dir = config_path.parent / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)
    for name, _policy in policies:
        rule_file = rules_dir / f"{name}.yaml"
        if not rule_file.exists():
            rule_file.write_text("payload: []\n", encoding="utf-8")

    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(config, dict):
        raise SystemExit("mihomo config root is not a map")

    providers = config.setdefault("rule-providers", {})
    if not isinstance(providers, dict):
        raise SystemExit("mihomo rule-providers is not a map")
    for name, _policy in policies:
        providers[name] = provider(name)

    overlay_rules = [f"RULE-SET,{name},{policy}" for name, policy in policies]
    rules = config.setdefault("rules", [])
    if not isinstance(rules, list):
        raise SystemExit("mihomo rules is not a list")
    config["rules"] = [*overlay_rules, *[rule for rule in rules if rule not in overlay_rules]]

    config_path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
