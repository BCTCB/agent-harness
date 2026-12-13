"""Definition packages are loaded and compiled offline, with precise failures."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from agent_harness.conversation import (AgentSpec, DefinitionError, DefinitionLoader, ResolvedTeamSpec,
                                        SchemaValidator, SpecCompiler, TeamSpec, TeamValidator, load_definition)


def agent_data(agent_id="alpha", *, recipients=(), prompt=None, **changes):
    return {"id": agent_id, "description": "A generic conversation role.",
            "prompt": {"text": "Answer the current request."} if prompt is None else prompt,
            "collaboration": {"allowed_recipients": list(recipients)}, **changes}


class DefinitionFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.team_path = self.root / "team.json"
        (self.root / "agents").mkdir()
        self.write("team.json", {"id": "sample_team", "entry_agent": "alpha"})
        self.write("agents/alpha.agent.json", agent_data())

    def write(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def load(self):
        return DefinitionLoader().load(self.team_path)

    def compile(self, *, model_profiles=("default",)):
        return load_definition(self.team_path, model_profiles=model_profiles)

    def error(self, action, code):
        with self.assertRaises(DefinitionError) as caught:
            action()
        self.assertIn(code, [issue.code for issue in caught.exception.issues])
        return caught.exception


class DefinitionLoaderTests(DefinitionFixture):
    def test_loads_inline_and_relative_utf8_file_prompts_with_normalized_sources(self):
        prompt = "  这是完整指令。\r\nKeep whitespace.\n"
        prompt_path = self.root / "prompts/beta.md"
        prompt_path.parent.mkdir()
        prompt_path.write_bytes(prompt.encode("utf-8"))
        self.write("agents/z.agent.json", agent_data("beta", prompt={"file": "../prompts/./beta.md"}))
        loaded = DefinitionLoader().load(self.root / "agents/../team.json")
        self.assertEqual([item.spec.id for item in loaded.agents], ["alpha", "beta"])
        self.assertEqual(loaded.agents[1].prompt, prompt)
        self.assertEqual(loaded.agents[1].source.prompt_path, str(prompt_path.resolve()))
        self.assertEqual(loaded.agents[1].source.definition_path, str((self.root / "agents/z.agent.json").resolve()))
        self.assertEqual(loaded.source.definition_path, str(self.team_path))
        self.assertIsNone(loaded.agents[0].source.prompt_path)
        self.assertEqual(loaded.agents[1].spec.prompt.file, "../prompts/./beta.md")

    def test_scans_only_top_level_agent_json_files_in_stable_filename_order(self):
        self.write("agents/aaa.agent.json", agent_data("zeta"))
        self.write("agents/zzz.agent.json", agent_data("beta"))
        for name in ("team.json", "README.md", "ignored.json", "ignored.AGENT.JSON"):
            (self.root / "agents" / name).write_text("not a definition", encoding="utf-8")
        self.write("agents/nested/nested.agent.json", agent_data("nested"))
        (self.root / "agents/directory.agent.json").mkdir()
        self.assertEqual([item.spec.id for item in self.load().agents], ["zeta", "alpha", "beta"])

    def test_agents_dir_is_relative_to_team_not_process_working_directory(self):
        self.write("bundle/config/team.json", {"id": "sample_team", "entry_agent": "alpha", "agents_dir": "../roles"})
        self.write("bundle/roles/a.agent.json", agent_data())
        loaded = DefinitionLoader().load(self.root / "bundle/config/team.json")
        self.assertEqual(loaded.agents[0].source.definition_path, str(self.root / "bundle/roles/a.agent.json"))

    def test_absolute_paths_and_symlinked_prompts_are_normalized(self):
        target = self.root / "actual.md"
        target.write_text("External prompt.", encoding="utf-8")
        link = self.root / "link.md"
        link.symlink_to(target)
        self.write("team.json", {"id": "sample_team", "entry_agent": "alpha", "agents_dir": str(self.root / "agents")})
        self.write("agents/alpha.agent.json", agent_data(prompt={"file": str(link)}))
        self.assertEqual(self.load().agents[0].source.prompt_path, str(target))

    def test_missing_or_unreadable_team_has_a_definition_location(self):
        self.team_path.unlink()
        error = self.error(self.load, "definition_read_error")
        self.assertEqual(error.issues[0].path, str(self.team_path))
        with patch.object(Path, "read_bytes", side_effect=PermissionError("private provider detail")):
            error = self.error(self.load, "definition_read_error")
        self.assertNotIn("private provider detail", str(error))

    def test_entry_path_must_be_a_utf8_file(self):
        for data in (b"\xff",):
            self.team_path.write_bytes(data)
            self.error(self.load, "definition_read_error")
        self.team_path.unlink()
        self.team_path.mkdir()
        self.error(self.load, "definition_read_error")

    def test_bad_json_reports_line_and_column_without_source_text(self):
        self.team_path.write_text('{\n "id": "sample_team",\n "entry_agent": }', encoding="utf-8")
        error = self.error(self.load, "invalid_json")
        self.assertEqual((error.issues[0].line, error.issues[0].column), (3, 17))
        self.assertIn(str(self.team_path), str(error))

    def test_duplicate_json_keys_are_rejected_at_root_nested_and_agent_locations(self):
        documents = [
            ('{"id":"sample_team","id":"other","entry_agent":"alpha"}', ("id",)),
            ('{"id":"sample_team","entry_agent":"alpha","runtime":{"timeout_seconds":1,"timeout_seconds":2}}',
             ("runtime", "timeout_seconds")),
        ]
        for text, field in documents:
            with self.subTest(field=field):
                self.team_path.write_text(text, encoding="utf-8")
                error = self.error(self.load, "duplicate_json_field")
                self.assertEqual(error.issues[0].field, field)
        self.write("team.json", {"id": "sample_team", "entry_agent": "alpha"})
        path = self.root / "agents/alpha.agent.json"
        path.write_text('{"id":"alpha","description":"A role","prompt":{"text":"first","text":"second"}}', encoding="utf-8")
        error = self.error(self.load, "duplicate_json_field")
        self.assertEqual(error.issues[0].path, str(path))
        self.assertEqual(error.issues[0].field, ("prompt", "text"))

    def test_nonfinite_json_numbers_and_overflow_are_rejected_with_field_locations(self):
        for token in ("NaN", "Infinity", "-Infinity", "1e999"):
            with self.subTest(token=token):
                self.team_path.write_text('{"id":"sample_team","entry_agent":"alpha","runtime":{"timeout_seconds":'
                                          + token + '}}', encoding="utf-8")
                error = self.error(self.load, "non_finite_number")
                self.assertEqual(error.issues[0].field, ("runtime", "timeout_seconds"))

    def test_unpaired_unicode_surrogates_are_rejected_before_hash_encoding(self):
        for text in ('{"id":"sample_team","entry_agent":"alpha","agents_dir":"\\ud800"}',
                     '{"id":"sample_team","entry_agent":"alpha","\\ud800":1}'):
            self.team_path.write_text(text, encoding="utf-8")
            self.error(self.load, "invalid_unicode")

    def test_schema_errors_in_team_and_agents_use_the_existing_types(self):
        self.write("team.json", {"id": "sample_team", "entry_agent": "alpha", "runtime": {"timeout_seconds": "120"}})
        error = self.error(self.load, "schema_validation")
        self.assertEqual(error.issues[0].field, ("runtime", "timeout_seconds"))
        self.write("team.json", {"id": "sample_team", "entry_agent": "alpha"})
        self.write("agents/alpha.agent.json", agent_data(context={"history": "all"}))
        error = self.error(self.load, "schema_validation")
        self.assertEqual(error.issues[0].field, ("context", "history"))
        self.write("agents/alpha.agent.json", agent_data(prompt={"text": "valid", "file": "invalid.md"}))
        error = self.error(self.load, "schema_validation")
        self.assertEqual({issue.field for issue in error.issues}, {("prompt", "text"), ("prompt", "file")})

    def test_empty_missing_and_non_directory_agents_dir_are_errors(self):
        (self.root / "agents/alpha.agent.json").unlink()
        error = self.error(self.load, "empty_agents_dir")
        self.assertEqual(error.issues[0].field, ("agents_dir",))
        (self.root / "agents").rmdir()
        self.error(self.load, "agents_dir_not_directory")
        (self.root / "agents").write_text("not a directory", encoding="utf-8")
        self.error(self.load, "agents_dir_not_directory")

    def test_unlistable_agents_directory_fails_explicitly(self):
        with patch.object(Path, "iterdir", side_effect=PermissionError("private filesystem detail")):
            error = self.error(self.load, "directory_read_error")
        self.assertNotIn("private filesystem detail", str(error))
        with patch.object(Path, "is_dir", side_effect=PermissionError("private inspection detail")):
            error = self.error(self.load, "directory_read_error")
        self.assertNotIn("private inspection detail", str(error))

    def test_symlink_loop_is_an_invalid_reference(self):
        link = self.root / "loop.md"
        link.symlink_to(link)
        self.write("agents/alpha.agent.json", agent_data(prompt={"file": "../loop.md"}))
        error = self.error(self.load, "invalid_path")
        self.assertEqual(error.issues[0].field, ("prompt", "file"))

    def test_non_object_and_excessively_nested_json_fail_explicitly(self):
        for document, code in (("[]", "schema_validation"), ("null", "schema_validation"),
                               ('"text"', "schema_validation"), ("[" * 1200 + "0" + "]" * 1200, "invalid_json")):
            with self.subTest(code=code):
                self.team_path.write_text(document, encoding="utf-8")
                self.error(self.load, code)

    def test_invalid_paths_are_reported_at_the_reference_field(self):
        for field, value in (("agents_dir", "bad\x00path"),):
            self.write("team.json", {"id": "sample_team", "entry_agent": "alpha", field: value})
            self.assertEqual(self.error(self.load, "invalid_path").issues[0].field, (field,))
        self.write("team.json", {"id": "sample_team", "entry_agent": "alpha"})
        self.write("agents/alpha.agent.json", agent_data(prompt={"file": "bad\x00path"}))
        self.assertEqual(self.error(self.load, "invalid_path").issues[0].field, ("prompt", "file"))

    def test_missing_directory_invalid_utf8_and_blank_prompt_files_fail_at_reference(self):
        path = self.root / "prompts/instruction.md"
        self.write("agents/alpha.agent.json", agent_data(prompt={"file": "../prompts/instruction.md"}))
        error = self.error(self.load, "prompt_read_error")
        self.assertEqual(error.issues[0].field, ("prompt", "file"))
        self.assertEqual(error.issues[0].related_path, str(path))
        path.mkdir(parents=True)
        self.error(self.load, "prompt_read_error")
        path.rmdir()
        path.write_bytes(b"\xff")
        self.error(self.load, "prompt_read_error")
        path.write_text(" \n\t\u3000", encoding="utf-8")
        self.error(self.load, "empty_prompt")

    def test_broken_definition_symlink_does_not_disappear_from_scan(self):
        path = self.root / "agents/broken.agent.json"
        path.symlink_to(self.root / "missing.agent.json")
        error = self.error(self.load, "definition_read_error")
        self.assertEqual(error.issues[0].path, str(self.root / "missing.agent.json"))

    def test_independent_agent_file_errors_are_aggregated_without_partial_team(self):
        self.write("agents/alpha.agent.json", agent_data(prompt={"file": "../missing.md"}))
        self.write("agents/beta.agent.json", agent_data("beta", context={"max_chars": 0}))
        error = self.error(self.load, "prompt_read_error")
        self.assertEqual([issue.code for issue in error.issues], ["prompt_read_error", "schema_validation"])
        self.assertEqual({Path(issue.path).name for issue in error.issues}, {"alpha.agent.json", "beta.agent.json"})

    def test_errors_never_include_credential_values_raw_json_or_os_exception_details(self):
        marker = "SENSITIVE_VALUE_0123456789"
        for path, data in [("team.json", {"id": "sample_team", "entry_agent": "alpha", "api_key": marker}),
                           ("agents/alpha.agent.json", agent_data(model_profile=marker))]:
            with self.subTest(path=path):
                self.write("team.json", {"id": "sample_team", "entry_agent": "alpha"})
                self.write(path, data)
                with self.assertRaises(DefinitionError) as caught:
                    self.compile()
                self.assertNotIn(marker, str(caught.exception))
                self.assertNotIn(marker, repr(caught.exception.issues))
        self.team_path.write_text('{"api_key":"' + marker + '",}', encoding="utf-8")
        self.assertNotIn(marker, str(self.error(self.load, "invalid_json")))


class CrossFileValidationTests(DefinitionFixture):
    def test_duplicate_agent_ids_locate_both_files(self):
        self.write("agents/other.agent.json", agent_data())
        error = self.error(self.compile, "duplicate_agent_id")
        duplicates = [issue for issue in error.issues if issue.code == "duplicate_agent_id"]
        self.assertEqual(len(duplicates), 2)
        self.assertEqual({Path(issue.path).name for issue in duplicates}, {"alpha.agent.json", "other.agent.json"})
        self.assertTrue(all(issue.field == ("id",) and issue.related_path != issue.path for issue in duplicates))

    def test_entry_recipient_and_model_profile_errors_are_aggregated(self):
        self.write("team.json", {"id": "sample_team", "entry_agent": "missing"})
        self.write("agents/alpha.agent.json", agent_data(recipients=("missing",), model_profile="not_configured"))
        error = self.error(self.compile, "missing_entry_agent")
        self.assertEqual({issue.code for issue in error.issues},
                         {"missing_entry_agent", "unknown_recipient", "unknown_model_profile"})
        self.assertIn(("collaboration", "allowed_recipients", 0), [issue.field for issue in error.issues])

    def test_default_profile_is_host_supplied_and_empty_profile_list_is_not_auto_configured(self):
        self.assertEqual(self.compile().agents[0].model_profile, "default")
        self.error(lambda: self.compile(model_profiles=()), "unknown_model_profile")
        self.write("agents/alpha.agent.json", agent_data(model_profile="host/injected-model"))
        self.assertEqual(self.compile(model_profiles=["host/injected-model"]).agents[0].model_profile, "host/injected-model")

    def test_mapping_profile_values_and_api_keys_are_never_inspected_or_serialized(self):
        value = Mock()
        value.ensure_configured.side_effect = AssertionError("Host profile must not be configured or called")
        marker = "PRIVATE_PROFILE_SECRET_987654321"
        with patch.dict(os.environ, {}, clear=True):
            resolved = self.compile(model_profiles={"default": value, "unused": {"api_key": marker}})
        value.ensure_configured.assert_not_called()
        self.assertNotIn(marker, resolved.model_dump_json())
        self.assertNotIn("api_key", resolved.model_dump_json())

    def test_cycles_self_edges_and_disconnected_roles_are_legal(self):
        self.write("agents/alpha.agent.json", agent_data(recipients=("alpha", "beta")))
        self.write("agents/beta.agent.json", agent_data("beta", recipients=("alpha",)))
        self.write("agents/disconnected.agent.json", agent_data("disconnected"))
        resolved = self.compile()
        self.assertEqual(len(resolved.agents), 3)
        self.assertEqual(resolved.agents[0].allowed_recipients, ("alpha", "beta"))

    def test_depth_and_call_budgets_are_independent_limits(self):
        self.write("team.json", {"id": "sample_team", "entry_agent": "alpha", "collaboration": {"max_depth": 100},
                                 "runtime": {"max_model_calls_per_turn": 1}})
        self.assertEqual(self.compile().collaboration.max_depth, 100)
        self.write("team.json", {"id": "sample_team", "entry_agent": "alpha", "collaboration": {"max_depth": 0}})
        self.assertEqual(self.compile().collaboration.max_depth, 0)

    def test_compiler_cannot_skip_cross_file_validation_or_return_partial_specs(self):
        self.write("agents/beta.agent.json", agent_data("beta", recipients=("missing",)))
        loaded = self.load()
        self.error(lambda: TeamValidator({"default"}).validate(loaded), "unknown_recipient")
        with patch("agent_harness.conversation.definitions.compiler.ResolvedAgentSpec") as constructor:
            self.error(lambda: SpecCompiler().compile(loaded, model_profiles={"default"}), "unknown_recipient")
        constructor.assert_not_called()

    def test_profile_names_must_be_a_collection_of_names_not_a_single_string_or_clients(self):
        for names in ("default", [None], [" "], [object()]):
            with self.subTest(names=names), self.assertRaises(TypeError):
                TeamValidator(names)


class SpecCompilationTests(DefinitionFixture):
    def test_hashes_match_canonical_semantics_excluding_own_hash_and_sources(self):
        resolved = self.compile()
        for spec in (resolved.agents[0], resolved):
            semantic = spec.model_dump(mode="json", exclude={"content_hash"})
            expected = hashlib.sha256(json.dumps(semantic, sort_keys=True, separators=(",", ":"),
                                                 ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()
            self.assertEqual(spec.content_hash, expected)

    def test_copying_a_package_preserves_hashes_but_changes_diagnostic_paths(self):
        self.write("agents/alpha.agent.json", agent_data(prompt={"file": "../prompts/instruction.md"}))
        (self.root / "prompts").mkdir()
        (self.root / "prompts/instruction.md").write_text("A complete instruction.", encoding="utf-8")
        first = self.compile()
        destination = self.root / "copied"
        shutil.copytree(self.root / "agents", destination / "agents")
        shutil.copytree(self.root / "prompts", destination / "prompts")
        shutil.copy2(self.team_path, destination / "team.json")
        second = load_definition(destination / "team.json", model_profiles={"default"})
        self.assertEqual(first.model_dump(), second.model_dump())
        self.assertEqual(first.content_hash, second.content_hash)
        self.assertNotEqual(first.source.definition_path, second.source.definition_path)
        self.assertNotEqual(first.agents[0].source.prompt_path, second.agents[0].source.prompt_path)

    def test_file_renames_and_agents_directory_relocation_preserve_identity_and_hashes(self):
        self.write("agents/000.agent.json", agent_data("beta"))
        first = self.compile()
        (self.root / "agents/alpha.agent.json").rename(self.root / "agents/zzz.agent.json")
        (self.root / "agents").rename(self.root / "other_roles")
        self.write("team.json", {"id": "sample_team", "entry_agent": "alpha", "agents_dir": "other_roles"})
        second = self.compile()
        self.assertEqual([agent.id for agent in first.agents], ["alpha", "beta"])
        self.assertEqual(first.model_dump(), second.model_dump())

    def test_equivalent_inline_and_file_prompts_and_explicit_defaults_share_hashes(self):
        first = self.compile()
        explicit_agent = AgentSpec.model_validate(agent_data()).model_dump()
        explicit_agent["prompt"] = {"file": "../instruction.md"}
        self.write("agents/alpha.agent.json", explicit_agent)
        self.write("team.json", TeamSpec.model_validate({"id": "sample_team", "entry_agent": "alpha"}).model_dump())
        (self.root / "instruction.md").write_text(first.agents[0].prompt, encoding="utf-8")
        self.assertEqual(first.model_dump(), self.compile().model_dump())

    def test_semantic_edits_change_the_right_hashes(self):
        self.write("agents/beta.agent.json", agent_data("beta"))
        first = self.compile()
        for change in ({"prompt": {"text": "Changed instruction."}}, {"context": {"history": "none"}},
                       {"collaboration": {"allowed_recipients": ["beta"]}}, {"description": "Changed description."},
                       {"model_profile": "alternative"}):
            with self.subTest(change=change):
                self.write("agents/alpha.agent.json", {**agent_data(), **change})
                result = self.compile(model_profiles={"default", "alternative"})
                self.assertNotEqual(first.agents[0].content_hash, result.agents[0].content_hash)
                self.assertNotEqual(first.content_hash, result.content_hash)
                self.assertEqual(first.agents[1].content_hash, result.agents[1].content_hash)
        self.write("agents/alpha.agent.json", agent_data())
        self.write("team.json", {"id": "sample_team", "entry_agent": "alpha", "runtime": {"timeout_seconds": 10}})
        result = self.compile()
        self.assertNotEqual(first.content_hash, result.content_hash)
        self.assertEqual(first.agents[0].content_hash, result.agents[0].content_hash)

    def test_snapshots_and_loaded_definitions_cannot_be_mutated_through_nested_copies(self):
        loaded = self.load()
        copied = loaded.agents[0].spec
        copied.id = "changed"
        copied.collaboration.allowed_recipients.append("missing")
        raw = json.loads(loaded.definition_json)
        raw["entry_agent"] = "changed"
        self.assertEqual(loaded.agents[0].spec.id, "alpha")
        self.assertEqual(loaded.agents[0].spec.collaboration.allowed_recipients, [])
        self.assertEqual(loaded.spec.entry_agent, "alpha")
        with self.assertRaises(FrozenInstanceError):
            loaded.agents = ()
        resolved = SpecCompiler().compile(loaded, model_profiles={"default"})
        with self.assertRaises(ValidationError):
            resolved.agents[0].context.max_chars = 1
        with self.assertRaises(TypeError):
            resolved.agents[0] = resolved.agents[0]
        dump = deepcopy(resolved.model_dump(mode="json"))
        dump["agents"][0]["allowed_recipients"].append("missing")
        self.assertEqual(resolved.agents[0].allowed_recipients, ())

    def test_recompile_and_snapshot_restore_need_no_files_after_loading(self):
        self.write("agents/alpha.agent.json", agent_data(prompt={"file": "../instruction.md"}))
        (self.root / "instruction.md").write_text("Captured instruction.", encoding="utf-8")
        loaded = self.load()
        first = SpecCompiler().compile(loaded, model_profiles={"default"})
        snapshot = first.model_dump_json()
        shutil.rmtree(self.root / "agents")
        self.team_path.unlink()
        (self.root / "instruction.md").unlink()
        with patch.object(Path, "read_bytes", side_effect=AssertionError("No file reads allowed")):
            second = SpecCompiler().compile(loaded, model_profiles={"default"})
            restored = ResolvedTeamSpec.model_validate_json(snapshot)
        self.assertEqual(first.model_dump(), second.model_dump())
        self.assertEqual(first.model_dump(), restored.model_dump())
        self.assertIsNone(restored.source)
        self.assertIsNone(restored.agents[0].source)
        self.assertNotIn(str(self.root), snapshot)

    def test_loading_validation_and_compilation_make_zero_model_or_client_calls(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch("agent_harness.providers.gemini.GeminiClient.generate", new_callable=AsyncMock) as gemini, \
                patch("agent_harness.providers.deepseek.DeepSeekClient.generate", new_callable=AsyncMock) as deepseek, \
                patch("httpx.AsyncClient", side_effect=AssertionError("No HTTP clients allowed")) as http, \
                patch("agent_harness.providers.gemini.GeminiSettings.ensure_configured", side_effect=AssertionError) as configured:
            loaded = self.load()
            TeamValidator({"default"}).validate(loaded)
            compiled = SpecCompiler().compile(loaded, model_profiles={"default"})
            self.assertEqual(compiled, self.compile())
            self.write("agents/invalid.agent.json", agent_data("invalid", recipients=("missing",)))
            self.error(self.compile, "unknown_recipient")
        gemini.assert_not_called()
        deepseek.assert_not_called()
        http.assert_not_called()
        configured.assert_not_called()

    def test_schema_validator_uses_strict_models_for_in_memory_inputs(self):
        validator = SchemaValidator()
        self.assertEqual(validator.validate_agent(agent_data(), path="agent.json"), AgentSpec.model_validate(agent_data()))
        for model, data in [("agent", {**agent_data(), "unknown": "ignored?"}),
                            ("team", {"id": "sample_team", "entry_agent": "alpha", "runtime": {"timeout_seconds": True}})]:
            with self.subTest(model=model):
                error = self.error(lambda: getattr(validator, "validate_" + model)(data, path="definition.json"), "schema_validation")
                self.assertTrue(all(issue.path == "definition.json" for issue in error.issues))
