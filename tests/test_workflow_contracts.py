"""Offline public contract checks, deliberately without graph/runtime claims."""

import ast
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from jsonschema import Draft202012Validator

from agent_harness.workflow import (
    WorkflowValidationError, builtin_tool_catalog, load_workflow_app, parse_config,
    parse_tool_catalog, parse_workflow_app, validate_instance,
)
from agent_harness.workflow.export_schemas import (
    check_packaged_schemas, export_schemas, workflow_schemas,
)

ROOT = Path(__file__).resolve().parents[1]


def example(name="learning"):
    return json.loads((ROOT / f"docs/studio/examples/{name}.workflow.json").read_text())


class WorkflowContractTests(unittest.TestCase):
    def setUp(self):
        self.catalog = builtin_tool_catalog()
        self.config = example()["application"]["config"]

    def assert_issue(self, raw, code, path, node_id=None):
        with self.assertRaises(WorkflowValidationError) as caught:
            parse_config(raw, catalog=self.catalog)
        matching = [issue for issue in caught.exception.issues if issue.field_path == path and issue.code == code]
        self.assertTrue(matching, [issue.model_dump() for issue in caught.exception.issues])
        if node_id:
            self.assertEqual(matching[0].node_id, node_id)
        return matching[0]

    def test_examples_parse_and_roundtrip_through_generated_contract(self):
        schema = workflow_schemas()["workflow-app.schema.json"]
        Draft202012Validator.check_schema(schema)
        for name in ("learning", "tool-node", "custom-role"):
            with self.subTest(name=name):
                raw = example(name)
                Draft202012Validator(schema).validate(raw)
                app = parse_workflow_app(raw, catalog=self.catalog)
                dumped = app.model_dump(mode="json")
                Draft202012Validator(schema).validate(dumped)
                self.assertEqual(parse_workflow_app(dumped, catalog=self.catalog), app)
        learning = parse_workflow_app(example(), catalog=self.catalog)
        self.assertEqual(learning.application.config.workflow.revision_regions[0].revision_node_id, "revise")

    def test_custom_roles_are_not_tied_to_template_names(self):
        app = parse_workflow_app(example("custom-role"), catalog=self.catalog, mode="live")
        self.assertEqual(app.application.config.roles[0].id, "editor")
        self.assertEqual(app.application.config.workflow.nodes[1].role_id, "editor")

    def test_required_field_error_locates_node_task(self):
        del self.config["workflow"]["nodes"][1]["task"]
        self.assert_issue(self.config, "invalid_config", "/workflow/nodes/1/task", "analysis")

    def test_unknown_node_type(self):
        self.config["workflow"]["nodes"][1]["type"] = "python"
        self.assert_issue(self.config, "invalid_config", "/workflow/nodes/1", "analysis")

    def test_no_ambiguous_string_references_or_expressions(self):
        for ref in ("input.duration", {"source": "input", "path": ["*"]},
                    {"source": "input", "path": [-1]}, {"source": "input", "path": [], "node_id": "analysis"},
                    {"source": "node", "path": []}, {"source": "revision", "region_id": "delivery", "slot": "latest", "path": []}):
            with self.subTest(ref=ref):
                raw = deepcopy(self.config)
                raw["workflow"]["nodes"][1]["inputs"]["topic"] = ref
                with self.assertRaises(WorkflowValidationError) as caught:
                    parse_config(raw, catalog=self.catalog)
                self.assertTrue(all(i.field_path.startswith("/workflow/nodes/1/inputs/topic") for i in caught.exception.issues))
                self.assertTrue(all(i.node_id == "analysis" for i in caught.exception.issues))

    def test_unknown_reference_field_and_owner(self):
        self.config["workflow"]["nodes"][1]["inputs"]["topic"]["path"] = ["missing"]
        self.assert_issue(self.config, "invalid_reference", "/workflow/nodes/1/inputs/topic/path", "analysis")

    def test_unknown_tool_version(self):
        self.config["tool_bindings"][0]["version"] = "999"
        self.assert_issue(self.config, "unknown_tool_version", "/tool_bindings/0/version")

    def test_unknown_grant_and_disabled_binding(self):
        self.config["roles"][0]["allowed_tools"] = ["shell"]
        self.assert_issue(self.config, "invalid_tool_authorization", "/roles/0/allowed_tools/0")
        raw = example("tool-node")["application"]["config"]
        raw["tool_bindings"][0]["enabled"] = False
        self.assert_issue(raw, "tool_not_enabled", "/workflow/nodes/1/tool_id", "bank")

    def test_duplicate_grants(self):
        self.config["roles"][0]["allowed_tools"] = ["sum_minutes", "sum_minutes"]
        self.assert_issue(self.config, "invalid_tool_authorization", "/roles/0/allowed_tools")

    def test_mock_only_tool_rejected_in_live_preflight(self):
        with self.assertRaises(WorkflowValidationError) as caught:
            parse_config(self.config, catalog=self.catalog, mode="live")
        self.assertEqual(caught.exception.issues[0].code, "unsupported_tool_mode")

    def test_tool_argument_missing_extra_and_invalid_value(self):
        for arguments, suffix in (({"topic": {"source": "input", "path": ["topic"]}}, "limit"),
                                  ({"topic": {"source": "input", "path": ["topic"]}, "limit": {"source": "literal", "value": 6}}, "limit/value"),
                                  ({"topic": {"source": "input", "path": ["duration"]}, "limit": {"source": "literal", "value": 3}}, "topic"),
                                  ({"topic": {"source": "literal", "value": "分数"}, "limit": {"source": "literal", "value": True}}, "limit/value"),
                                  ({"topic": {"source": "literal", "value": "分数"}, "limit": {"source": "literal", "value": 3}, "actor": {"source": "literal", "value": "admin"}}, "actor")):
            with self.subTest(arguments=arguments):
                raw = example("tool-node")["application"]["config"]
                raw["workflow"]["nodes"][1]["arguments"] = arguments
                self.assert_issue(raw, "invalid_tool_arguments", "/workflow/nodes/1/arguments/" + suffix, "bank")

    def test_tool_result_schema_cannot_be_overridden_in_app(self):
        raw = example("tool-node")["application"]["config"]
        raw["workflow"]["nodes"][1]["output_schema_id"] = "learning_plan"
        self.assert_issue(raw, "invalid_config", "/workflow/nodes/1/output_schema_id", "bank")

    def test_projection_and_finite_array_index(self):
        raw = deepcopy(self.config)
        node = {"id": "sum", "name": "求和", "type": "tool", "tool_id": "sum_minutes", "arguments": {
            "minutes": {"source": "node", "node_id": "generate", "path": ["sections"],
                        "projection": {"kind": "array_field", "path": ["minutes"]}}}}
        raw["workflow"]["nodes"].append(node)
        parsed = parse_config(raw, catalog=self.catalog)
        self.assertEqual(parsed.workflow.nodes[-1].arguments["minutes"].projection.path, ["minutes"])
        node["arguments"]["minutes"]["projection"]["path"] = ["unknown"]
        self.assert_issue(raw, "invalid_reference", "/workflow/nodes/8/arguments/minutes/projection/path", "sum")
        raw = deepcopy(self.config)
        raw["workflow"]["nodes"][1]["inputs"]["topic"] = {"source": "node", "node_id": "generate", "path": ["sections", 20, "minutes"]}
        self.assert_issue(raw, "invalid_reference", "/workflow/nodes/1/inputs/topic/path", "analysis")

    def test_schema_subset_rejects_remote_recursive_composition_and_open_objects(self):
        for schema in ({"$ref": "https://example.com/schema"}, {"$ref": "#"},
                       {"type": "object", "properties": {}, "additionalProperties": True},
                       {"type": "object", "properties": {}, "oneOf": []},
                       {"type": "array", "items": {"type": "string"}, "maxItems": 10},
                       {"type": "object", "properties": {"x": {"type": "array", "items": {"type": "string"}}}}):
            with self.subTest(schema=schema):
                raw = deepcopy(self.config)
                raw["schemas"]["analysis_output"] = schema
                with self.assertRaises(WorkflowValidationError) as caught:
                    parse_config(raw, catalog=self.catalog)
                self.assertTrue(all(i.code == "unsupported_schema" for i in caught.exception.issues))
                self.assertTrue(all(i.field_path.startswith("/schemas/analysis_output") for i in caught.exception.issues))

    def test_schema_depth_bounds_defaults_enum_and_required(self):
        nested = {"type": "string"}
        for _ in range(9):
            nested = {"type": "object", "properties": {"child": nested}}
        bad = [(nested, "depth"),
               ({"type": "object", "properties": {"x": {"type": "string", "minLength": 3, "maxLength": 1}}}, "range"),
               ({"type": "object", "properties": {"x": {"type": "integer", "enum": ["1"]}}}, "enum"),
               ({"type": "object", "properties": {"x": {"type": "integer", "default": "1"}}}, "default"),
               ({"type": "object", "properties": {}, "required": ["missing"]}, "required")]
        for schema, label in bad:
            with self.subTest(label=label):
                raw = deepcopy(self.config)
                raw["schemas"]["analysis_output"] = schema
                with self.assertRaises(WorkflowValidationError) as caught:
                    parse_config(raw, catalog=self.catalog)
                self.assertTrue(any(i.code == "unsupported_schema" for i in caught.exception.issues))

    def test_closed_objects_and_standard_data_validation(self):
        config = parse_config(example("custom-role")["application"]["config"], catalog=self.catalog)
        schema = config.schemas["document"]
        self.assertIs(schema.model_dump()["additionalProperties"], False)
        validate_instance(schema, {"text": "hello"})
        for value in ({"text": "hello", "hidden": 1}, {"text": 5}, {}):
            with self.assertRaises(WorkflowValidationError):
                validate_instance(schema, value)

    def test_budget_errors_are_local_and_strict(self):
        for key, value in (("max_model_attempts", 0), ("max_tool_calls", -1), ("max_tool_calls", 33),
                           ("timeout_seconds", 301), ("protocol_retries", 2), ("tool_timeout_seconds", 0),
                           ("max_model_attempts", True), ("timeout_seconds", "60")):
            with self.subTest(key=key, value=value):
                raw = deepcopy(self.config)
                raw["execution"][key] = value
                self.assert_issue(raw, "invalid_budget", "/execution/" + key)
        self.config["workflow"]["revision_regions"][0]["max_revisions"] = 4
        self.assert_issue(self.config, "invalid_budget", "/workflow/revision_regions/0/max_revisions")

    def test_missing_targets_and_edge_errors_keep_locations(self):
        self.config["workflow"]["edges"][0]["target"] = "missing"
        issue = self.assert_issue(self.config, "unknown_node", "/workflow/edges/0/target")
        self.assertEqual(issue.edge_id, "e1")
        self.config["workflow"]["revision_regions"][0]["revision_node_id"] = "missing"
        self.assert_issue(self.config, "unknown_node", "/workflow/revision_regions/0/revision_node_id")

    def test_layout_is_separate_from_semantics(self):
        raw = example()
        first = parse_workflow_app(raw, catalog=self.catalog)
        raw["application"]["editor_layout"]["nodes"]["start"]["x"] += 50
        second = parse_workflow_app(raw, catalog=self.catalog)
        self.assertEqual(first.application.config, second.application.config)
        raw["application"]["config"]["workflow"]["nodes"][0]["x"] = 40
        with self.assertRaises(WorkflowValidationError):
            parse_workflow_app(raw, catalog=self.catalog)

    def test_import_boundary_rejects_bad_json_duplicate_keys_and_nonfinite(self):
        for text in ('{', '{"kind":"a","kind":"b"}', '{"x":NaN}', b'\xff', ' ' * (2 * 1024 * 1024 + 1)):
            with self.subTest(text=text[:30]):
                with self.assertRaises(WorkflowValidationError):
                    load_workflow_app(text, catalog=self.catalog)

    def test_catalog_is_versioned_validated_and_isolated(self):
        raw = self.catalog.model_dump(mode="json")
        self.assertEqual(parse_tool_catalog(raw), self.catalog)
        raw["tools"][0]["supported_modes"] = ["simulate", "simulate"]
        with self.assertRaises(WorkflowValidationError):
            parse_tool_catalog(raw)
        self.catalog.tools.clear()
        self.assertEqual(len(builtin_tool_catalog().tools), 3)

    def test_generated_files_are_reproducible_and_packaged(self):
        export_schemas(ROOT / "schemas", check=True)
        self.assertEqual(len(check_packaged_schemas()), 4)
        for schema in workflow_schemas().values():
            Draft202012Validator.check_schema(schema)
        with tempfile.TemporaryDirectory() as directory:
            paths = export_schemas(directory)
            paths[0].write_text("stale")
            with self.assertRaisesRegex(ValueError, "stale"):
                export_schemas(directory, check=True)
            self.assertEqual(paths[0].read_text(), "stale")

    def test_python_310_syntax(self):
        for path in (ROOT / "src/agent_harness/workflow").glob("*.py"):
            ast.parse(path.read_text(), feature_version=(3, 10))


if __name__ == "__main__":
    unittest.main()
