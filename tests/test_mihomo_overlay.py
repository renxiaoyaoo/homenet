import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if importlib.util.find_spec('yaml') is None:
    raise unittest.SkipTest('PyYAML not installed (overlay runtime dependency)')
import yaml


ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / "maintenance/mihomo/apply-ops-routing-overlay.py"


class MihomoOverlayTest(unittest.TestCase):
    def test_overlay_only_attaches_temporary_ops_rules(self) -> None:
        source = {
            "dns": {"fake-ip-filter": ["source.example"]},
            "proxy-groups": [{"name": "PROXY-AUTO", "url": "https://source.example/check"}],
            "rule-providers": {"my-direct": {"type": "http"}},
            "rules": ["RULE-SET,my-direct,DIRECT", "MATCH,DIRECT"],
        }

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.yaml"
            config_path.write_text(yaml.safe_dump(source, sort_keys=False), encoding="utf-8")
            subprocess.run([sys.executable, str(OVERLAY), str(config_path)], check=True)
            result = yaml.safe_load(config_path.read_text(encoding="utf-8"))

        self.assertEqual(result["dns"], source["dns"])
        self.assertEqual(result["proxy-groups"], source["proxy-groups"])
        self.assertEqual(result["rules"][5:], source["rules"])
        self.assertEqual(result["rule-providers"]["my-direct"], source["rule-providers"]["my-direct"])
        self.assertEqual(
            result["rules"][:5],
            [
                "RULE-SET,ops-routing-direct,DIRECT",
                "RULE-SET,ops-routing-openai,OPENAI",
                "RULE-SET,ops-routing-japan-ai,JAPAN-AI",
                "RULE-SET,ops-routing-ipv6,IPV6-NODES",
                "RULE-SET,ops-routing-proxy,PROXY",
            ],
        )


class MihomoOverlayInstanceConfigTest(unittest.TestCase):
    def test_instance_config_overrides_policy_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.yaml"
            config_path.write_text('rules: ["MATCH,DIRECT"]\n', encoding="utf-8")
            (Path(directory) / "ops-routing.json").write_text(
                json.dumps({"policies": [["ops-routing-direct", "DIRECT"],
                                          ["ops-routing-ai", "AI-GROUP"]]}),
                encoding="utf-8",
            )
            subprocess.run([sys.executable, str(OVERLAY), str(config_path)], check=True)
            result = yaml.safe_load(config_path.read_text(encoding="utf-8"))

        self.assertEqual(
            result["rules"],
            ["RULE-SET,ops-routing-direct,DIRECT",
             "RULE-SET,ops-routing-ai,AI-GROUP",
             "MATCH,DIRECT"],
        )


if __name__ == "__main__":
    unittest.main()
