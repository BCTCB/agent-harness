"""Distribution resources must work in both development and isolated wheel installs."""

import base64
import hashlib
from importlib import metadata, resources
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent_harness.conversation.definitions.export_schemas import check_packaged_schemas, export_schemas


class DistributionTests(unittest.TestCase):
    def test_packaged_and_public_schemas_match_the_only_type_source_byte_for_byte(self):
        names = check_packaged_schemas()
        self.assertEqual(set(names), {"agent.schema.json", "team.schema.json"})
        packaged = resources.files("agent_harness.conversation").joinpath("schemas")
        with tempfile.TemporaryDirectory() as directory:
            for generated in export_schemas(directory):
                self.assertEqual(packaged.joinpath(generated.name).read_bytes(), generated.read_bytes())
        export_schemas(Path(__file__).resolve().parents[1] / "schemas", check=True)

    def test_missing_or_stale_packaged_schemas_fail_without_rewriting_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("agent_harness.conversation.definitions.export_schemas.files", return_value=root):
                with self.assertRaisesRegex(ValueError, "Missing or stale packaged schemas"):
                    check_packaged_schemas()
                paths = export_schemas(root / "schemas")
                paths[0].write_text("{}\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "agent.schema.json"):
                    check_packaged_schemas()
                self.assertEqual(paths[0].read_text(encoding="utf-8"), "{}\n")

    def test_installed_cli_and_schema_records_belong_to_this_distribution(self):
        dist = metadata.distribution("agent-harness")
        entries = [entry for entry in dist.entry_points if entry.group == "console_scripts" and entry.name == "agent-harness"]
        self.assertEqual([entry.value for entry in entries], ["agent_harness.cli.commands:main"])
        origin = json.loads(dist.read_text("direct_url.json") or "{}")
        if origin.get("dir_info", {}).get("editable", False):
            self.assertEqual(len(check_packaged_schemas()), 2)
        else:
            records = [item for item in dist.files or []
                       if str(item).startswith("agent_harness/conversation/schemas/")]
            self.assertEqual({item.name for item in records}, {"agent.schema.json", "team.schema.json"})
            for item in records:
                self.assertIsNotNone(item.hash)
                self.assertEqual(item.hash.mode, "sha256")
                data = Path(dist.locate_file(item)).read_bytes()
                digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
                self.assertEqual(digest, item.hash.value)

    def test_isolated_resource_check_never_creates_an_output_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            command = [sys.executable, "-I", "-m", "agent_harness.conversation.definitions.export_schemas", "--check-packaged"]
            result = subprocess.run(command, cwd=directory, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Checked agent.schema.json", result.stdout)
            self.assertEqual(list(Path(directory).iterdir()), [])
            result = subprocess.run(command + ["--output", "bad"], cwd=directory, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(list(Path(directory).iterdir()), [])
