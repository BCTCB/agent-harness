"""Offline contract checks for versioned definitions and portable snapshots."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from pydantic import ValidationError

from agent_harness.conversation import AgentSpec, ResolvedAgentSpec, ResolvedTeamSpec, TeamSpec
from agent_harness.conversation.definitions.export_schemas import definition_schemas, export_schemas
from agent_harness.conversation.definitions.specs import DefinitionSource, FilePrompt, InlinePrompt


ROOT = Path(__file__).resolve().parents[1]


def agent_data():
    return {"id": "alpha", "description": "Coordinate the conversation.", "prompt": {"text": "Answer the user."}}


def team_data():
    return {"id": "sample_team", "entry_agent": "alpha"}


class DefinitionContractTests(unittest.TestCase):
    def assert_invalid(self, model, data):
        # Both supported entry points must reject the same JSON-compatible input.
        for parse in (model.model_validate, lambda value: model.model_validate_json(json.dumps(value))):
            with self.assertRaises(ValidationError):
                parse(data)

    def test_inline_and_file_definitions_parse_without_reading_files(self):
        for prompt, kind in [({"text": "A generic instruction."}, InlinePrompt),
                             ({"file": "../prompts/not_created.md"}, FilePrompt)]:
            data = {**agent_data(), "prompt": prompt}
            for spec in (AgentSpec.model_validate(data), AgentSpec.model_validate_json(json.dumps(data))):
                self.assertIsInstance(spec.prompt, kind)
                self.assertEqual(spec.model_dump()["prompt"], prompt)

    def test_defaults_are_explicit_and_round_trip(self):
        agent = AgentSpec.model_validate(agent_data())
        self.assertEqual(agent.model_dump(), {
            **agent_data(), "schema_version": "1", "model_profile": "default",
            "context": {"history": "user_visible", "max_chars": 24000},
            "collaboration": {"allowed_recipients": []},
        })
        team = TeamSpec.model_validate(team_data())
        self.assertEqual(team.model_dump(), {
            **team_data(), "schema_version": "1", "agents_dir": "agents",
            "collaboration": {"mode": "delegation", "max_depth": 3},
            "runtime": {"max_model_calls_per_turn": 8, "timeout_seconds": 120.0},
        })
        self.assertEqual(AgentSpec.model_validate_json(agent.model_dump_json()), agent)
        self.assertEqual(TeamSpec.model_validate_json(team.model_dump_json()), team)

    def test_required_definition_fields_cannot_be_omitted(self):
        for model, data, fields in [(AgentSpec, agent_data(), ("id", "description", "prompt")),
                                    (TeamSpec, team_data(), ("id", "entry_agent"))]:
            for field in fields:
                with self.subTest(model=model.__name__, field=field):
                    self.assert_invalid(model, {key: value for key, value in data.items() if key != field})

    def test_prompt_requires_exactly_one_non_null_closed_alternative(self):
        invalid = [{}, {"text": "x", "file": "x.md"}, {"text": "x", "file": None},
                   {"file": "x.md", "text": None}, {"text": None}, {"file": None},
                   {"text": "x", "unknown": True}, {"file": "x.md", "unknown": True},
                   "An instruction", [], None]
        for prompt in invalid:
            with self.subTest(prompt=prompt):
                self.assert_invalid(AgentSpec, {**agent_data(), "prompt": prompt})

    def test_prompt_rejects_blank_content_without_rewriting_valid_text(self):
        for name in ("text", "file"):
            for value in ("", " \n\t", "\u3000", 42, True, [], {}):
                with self.subTest(name=name, value=value):
                    self.assert_invalid(AgentSpec, {**agent_data(), "prompt": {name: value}})
        text = "  First line\nSecond line.\n"
        self.assertEqual(AgentSpec.model_validate({**agent_data(), "prompt": {"text": text}}).prompt.text, text)

    def test_unknown_fields_are_rejected_at_every_raw_object_boundary(self):
        for model, base, paths in [(AgentSpec, agent_data(), ((), ("context",), ("collaboration",))),
                                    (TeamSpec, team_data(), ((), ("collaboration",), ("runtime",)))]:
            for path in paths:
                data = deepcopy(base)
                target = data
                for name in path:
                    target = target.setdefault(name, {})
                target["unexpected"] = "value"
                with self.subTest(model=model.__name__, path=path):
                    self.assert_invalid(model, data)

    def test_only_string_version_one_is_supported(self):
        for model, data in ((AgentSpec, agent_data()), (TeamSpec, team_data())):
            for version in ("2", "01", "1.0", 1, 1.0, True, None, []):
                with self.subTest(model=model.__name__, version=version):
                    self.assert_invalid(model, {**data, "schema_version": version})

    def test_role_ids_follow_one_rule_for_agents_teams_entry_and_recipients(self):
        for value in ("a", "role_7", "z" * 64):
            self.assertEqual(AgentSpec.model_validate({**agent_data(), "id": value}).id, value)
            self.assertEqual(TeamSpec.model_validate({"id": value, "entry_agent": value}).entry_agent, value)
            self.assertEqual(AgentSpec.model_validate({**agent_data(), "collaboration": {
                "allowed_recipients": [value]}}).collaboration.allowed_recipients, [value])
        for value in ("", "A", "role-name", "role.name", "7role", "_role", "含义", "a b", "a\n", "a" * 65, 7, True):
            with self.subTest(value=value):
                self.assert_invalid(AgentSpec, {**agent_data(), "id": value})
                self.assert_invalid(TeamSpec, {**team_data(), "id": value})
                self.assert_invalid(TeamSpec, {**team_data(), "entry_agent": value})
                self.assert_invalid(AgentSpec, {**agent_data(), "collaboration": {"allowed_recipients": [value]}})

    def test_text_metadata_and_paths_are_strict_and_nonblank(self):
        for model, data, field in [(AgentSpec, agent_data(), "description"),
                                    (AgentSpec, agent_data(), "model_profile"),
                                    (TeamSpec, team_data(), "agents_dir")]:
            for value in ("", " \t\n", 1, True, None, [], {}):
                with self.subTest(field=field, value=value):
                    self.assert_invalid(model, {**data, field: value})

    def test_nested_settings_must_be_objects(self):
        for model, data, fields in [(AgentSpec, agent_data(), ("context", "collaboration")),
                                    (TeamSpec, team_data(), ("runtime", "collaboration"))]:
            for field in fields:
                for value in (None, [], "value", True, 1):
                    with self.subTest(field=field, value=value):
                        self.assert_invalid(model, {**data, field: value})

    def test_history_supports_only_none_and_user_visible(self):
        for history in ("none", "user_visible"):
            spec = AgentSpec.model_validate({**agent_data(), "context": {"history": history}})
            self.assertEqual(spec.context.history, history)
        for history in ("all", "private", "NONE", None, False, 1):
            with self.subTest(history=history):
                self.assert_invalid(AgentSpec, {**agent_data(), "context": {"history": history}})

    def test_character_and_call_budgets_require_positive_strict_integers(self):
        for model, base, path, field in [(AgentSpec, agent_data(), "context", "max_chars"),
                                         (TeamSpec, team_data(), "runtime", "max_model_calls_per_turn")]:
            self.assertEqual(model.model_validate({**base, path: {field: 1}}).model_dump()[path][field], 1)
            for value in (0, -1, 1.0, 1.5, "1", True, False, None, float("inf"), float("nan")):
                with self.subTest(field=field, value=value):
                    self.assert_invalid(model, {**base, path: {field: value}})

    def test_recipients_are_a_unique_strict_array(self):
        for recipients in (["beta", "beta"], "beta", {"beta": True}, [None], [True], None):
            with self.subTest(recipients=recipients):
                self.assert_invalid(AgentSpec, {**agent_data(), "collaboration": {"allowed_recipients": recipients}})
        for recipients in (("beta",), {"beta"}):
            with self.subTest(recipients=recipients), self.assertRaises(ValidationError):
                AgentSpec.model_validate({**agent_data(), "collaboration": {"allowed_recipients": recipients}})

    def test_mutable_raw_defaults_are_not_shared(self):
        first, second = (AgentSpec.model_validate(agent_data()) for _ in range(2))
        first.collaboration.allowed_recipients.append("beta")
        self.assertEqual(second.collaboration.allowed_recipients, [])
        self.assertEqual(AgentSpec.model_validate(agent_data()).collaboration.allowed_recipients, [])

    def test_contract_does_not_resolve_paths_or_references(self):
        # Cross-file existence, model-profile names and graph checks are stage 02.
        agent = AgentSpec.model_validate({**agent_data(), "model_profile": "not_configured",
                                         "collaboration": {"allowed_recipients": ["alpha", "missing"]}})
        self.assertEqual(agent.collaboration.allowed_recipients, ["alpha", "missing"])
        team = TeamSpec.model_validate({**team_data(), "agents_dir": "missing/directory", "entry_agent": "missing"})
        self.assertEqual(team.entry_agent, "missing")

    def test_only_delegation_mode_is_supported(self):
        for mode in ("parallel", "review", "", 1, True, None):
            with self.subTest(mode=mode):
                self.assert_invalid(TeamSpec, {**team_data(), "collaboration": {"mode": mode}})

    def test_depth_allows_zero_but_rejects_negative_and_nonintegers(self):
        for depth in (0, 1, 3):
            team = TeamSpec.model_validate({**team_data(), "collaboration": {"max_depth": depth}})
            self.assertEqual(team.collaboration.max_depth, depth)
        for depth in (-1, 1.0, "1", True, None, float("inf")):
            with self.subTest(depth=depth):
                self.assert_invalid(TeamSpec, {**team_data(), "collaboration": {"max_depth": depth}})

    def test_timeout_accepts_finite_positive_json_numbers(self):
        for timeout in (1, 0.01, 120.5):
            team = TeamSpec.model_validate({**team_data(), "runtime": {"timeout_seconds": timeout}})
            self.assertEqual(team.runtime.timeout_seconds, timeout)
        for timeout in (0, -1, "120", True, False, None, float("nan"), float("inf"), -float("inf")):
            with self.subTest(timeout=timeout):
                self.assert_invalid(TeamSpec, {**team_data(), "runtime": {"timeout_seconds": timeout}})
        # Overflow can become infinity even without nonstandard NaN/Infinity tokens.
        with self.assertRaises(ValidationError):
            TeamSpec.model_validate_json('{"id":"sample_team","entry_agent":"alpha","runtime":{"timeout_seconds":1e999}}')

    def test_credentials_and_client_objects_are_not_definition_fields(self):
        for model, data in ((AgentSpec, agent_data()), (TeamSpec, team_data())):
            for field in ("api_key", "credentials", "client"):
                with self.subTest(model=model.__name__, field=field):
                    with self.assertRaises(ValidationError) as error:
                        model.model_validate({**data, field: "secret-value"})
                    self.assertNotIn("secret-value", str(error.exception))


class SchemaExportTests(unittest.TestCase):
    def test_checked_in_schemas_are_exactly_generated_from_current_types(self):
        expected = {"agent.schema.json": AgentSpec.model_json_schema(),
                    "team.schema.json": TeamSpec.model_json_schema()}
        self.assertEqual(definition_schemas(), expected)
        for name, schema in expected.items():
            self.assertEqual(json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8")), schema)
        export_schemas(ROOT / "schemas", check=True)

    def test_schema_expresses_closed_prompt_alternatives_and_unique_recipients(self):
        schema = AgentSpec.model_json_schema()
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        alternatives = schema["properties"]["prompt"]["anyOf"]
        self.assertEqual(len(alternatives), 2)
        for variant, field in zip(alternatives, ("text", "file")):
            prompt = schema["$defs"][variant["$ref"].rsplit("/", 1)[1]]
            self.assertFalse(prompt["additionalProperties"])
            self.assertEqual(prompt["required"], [field])
            self.assertEqual(set(prompt["properties"]), {field})
            self.assertEqual(prompt["properties"][field]["type"], "string")
            self.assertEqual(prompt["properties"][field]["pattern"], r"\S")
        recipients = schema["$defs"]["AgentCollaborationSpec"]["properties"]["allowed_recipients"]
        self.assertTrue(recipients["uniqueItems"])
        self.assertEqual(recipients["default"], [])
        self.assertEqual(recipients["items"]["pattern"], schema["properties"]["id"]["pattern"])

    def test_schema_exposes_all_defaults_and_numeric_boundaries(self):
        for model, data in ((AgentSpec, agent_data()), (TeamSpec, team_data())):
            schema = model.model_json_schema()
            defaults = model.model_validate(data).model_dump()
            for name in set(defaults) - set(data):
                self.assertEqual(schema["properties"][name]["default"], defaults[name])
            self.assertEqual(schema["properties"]["schema_version"]["const"], "1")
            self.assertEqual(schema["properties"]["schema_version"]["type"], "string")
            for obj in [schema, *schema["$defs"].values()]:
                self.assertFalse(obj["additionalProperties"])
        agent = AgentSpec.model_json_schema()["$defs"]
        team = TeamSpec.model_json_schema()["$defs"]
        self.assertEqual(agent["ContextSpec"]["properties"]["max_chars"]["exclusiveMinimum"], 0)
        self.assertEqual(team["TeamCollaborationSpec"]["properties"]["max_depth"]["minimum"], 0)
        self.assertEqual(team["TeamCollaborationSpec"]["properties"]["mode"]["const"], "delegation")
        for field in ("max_model_calls_per_turn", "timeout_seconds"):
            self.assertEqual(team["RuntimeSpec"]["properties"][field]["exclusiveMinimum"], 0)

    def test_exporter_is_deterministic_and_check_never_rewrites_stale_files(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = export_schemas(Path(directory) / "generated")
            first = [path.read_bytes() for path in paths]
            self.assertEqual(export_schemas(paths[0].parent, check=True), paths)
            export_schemas(paths[0].parent)
            self.assertEqual([path.read_bytes() for path in paths], first)
            paths[0].write_text("stale\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Missing or stale"):
                export_schemas(paths[0].parent, check=True)
            self.assertEqual(paths[0].read_text(encoding="utf-8"), "stale\n")
            paths[0].unlink()
            with self.assertRaisesRegex(ValueError, "agent.schema.json"):
                export_schemas(paths[0].parent, check=True)
            self.assertFalse(paths[0].exists())

    def test_schema_export_module_runs_outside_the_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            command = [sys.executable, "-I", "-m", "agent_harness.conversation.definitions.export_schemas", "--output", "schemas"]
            result = subprocess.run(command, cwd=directory, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run(command + ["--check"], cwd=directory, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            path = Path(directory) / "schemas/agent.schema.json"
            path.write_text("{}\n", encoding="utf-8")
            result = subprocess.run(command + ["--check"], cwd=directory, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Missing or stale", result.stderr)
            self.assertEqual(path.read_text(encoding="utf-8"), "{}\n")


class ResolvedBoundaryTests(unittest.TestCase):
    def snapshot(self):
        agent = AgentSpec.model_validate(agent_data())
        team = TeamSpec.model_validate(team_data())
        resolved = ResolvedAgentSpec(
            id=agent.id, description=agent.description, prompt=agent.prompt.text,
            model_profile=agent.model_profile, context=agent.context, allowed_recipients=("beta",),
            content_hash="a" * 64, source=DefinitionSource(definition_path="/example/alpha.agent.json"),
        )
        return ResolvedTeamSpec(id=team.id, entry_agent=team.entry_agent, collaboration=team.collaboration,
                                runtime=team.runtime, agents=(resolved,), content_hash="b" * 64,
                                source=DefinitionSource(definition_path="/example/team.json"))

    def test_semantic_snapshot_round_trips_without_local_source_or_file_reads(self):
        team = self.snapshot()
        snapshot = team.model_dump_json()
        self.assertNotIn("/example/", snapshot)
        self.assertNotIn("source", json.loads(snapshot))
        restored = ResolvedTeamSpec.model_validate_json(snapshot)
        self.assertEqual(restored.model_dump(), team.model_dump())
        self.assertIsNone(restored.source)
        self.assertIsNone(restored.agents[0].source)
        self.assertEqual(restored.agents[0].prompt, "Answer the user.")

    def test_resolved_snapshot_is_deeply_immutable(self):
        team = self.snapshot()
        for obj, field, value in [(team, "entry_agent", "beta"), (team.agents[0], "prompt", "changed"),
                                   (team.agents[0].context, "max_chars", 1), (team.runtime, "timeout_seconds", 1),
                                   (team.collaboration, "max_depth", 0), (team.agents[0].source, "definition_path", "changed")]:
            with self.subTest(field=field), self.assertRaises(ValidationError):
                setattr(obj, field, value)
        with self.assertRaises(TypeError):
            team.agents[0].allowed_recipients[0] = "changed"
        with self.assertRaises(TypeError):
            team.agents[0] = team.agents[0]
        external = team.model_dump()
        external["runtime"]["max_model_calls_per_turn"] = 999
        self.assertEqual(team.runtime.max_model_calls_per_turn, 8)

    def test_resolved_requires_complete_prompt_hash_and_immutable_recipients(self):
        data = self.snapshot().agents[0].model_dump()
        for field in ("prompt", "model_profile", "context", "allowed_recipients", "content_hash"):
            with self.subTest(missing=field), self.assertRaises(ValidationError):
                ResolvedAgentSpec.model_validate({key: value for key, value in data.items() if key != field})
        for field, value in [("prompt", {"file": "x.md"}), ("prompt", " \n"),
                              ("content_hash", ""), ("content_hash", "A" * 64),
                              ("content_hash", "a" * 63), ("content_hash", "g" * 64),
                              ("allowed_recipients", ["beta"]), ("allowed_recipients", ("beta", "beta")),
                              ("client", object()), ("api_key", "secret-value")]:
            with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                ResolvedAgentSpec.model_validate({**data, field: value})
