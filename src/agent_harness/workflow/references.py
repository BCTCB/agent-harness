"""Declared field types and run-local, concrete execution references."""

from copy import deepcopy

from .errors import WorkflowIssue, WorkflowValidationError
from .schema_types import ArraySchema, ObjectSchema
from .specs import InputReference, NodeReference


def select_schema(schema, path):
    """A reference must be available, including required fields and array length."""
    for part in path:
        if isinstance(schema, ObjectSchema) and isinstance(part, str) and part in schema.required:
            schema = schema.properties[part]
        elif isinstance(schema, ArraySchema) and isinstance(part, int) and part < schema.minItems:
            schema = schema.items
        else:
            raise ValueError("Referenced field/index is not guaranteed by the source Schema")
    return schema


def reference_schema(ref, source_schema):
    schema = select_schema(source_schema, ref.path)
    if ref.projection is None:
        return schema
    if not isinstance(schema, ArraySchema):
        raise ValueError("Projection requires a bounded array")
    item = select_schema(schema.items, ref.projection.path)
    return ArraySchema(type="array", items=item, minItems=schema.minItems, maxItems=schema.maxItems)


def assignable(source, target):
    """Conservative containment for the supported closed Schema subset."""
    if source.type != target.type and not (source.type == "integer" and target.type == "number"):
        return False
    if source.enum is not None:
        from jsonschema import Draft202012Validator
        return all(Draft202012Validator(target.model_dump()).is_valid(value) for value in source.enum)
    if target.enum is not None and (source.enum is None or any(value not in target.enum for value in source.enum)):
        return False
    if isinstance(target, ObjectSchema):
        return (set(target.required) <= set(source.required)
                and set(source.properties) <= set(target.properties)
                and all(assignable(child, target.properties[key]) for key, child in source.properties.items()))
    if isinstance(target, ArraySchema):
        return (source.minItems >= target.minItems and source.maxItems <= target.maxItems
                and assignable(source.items, target.items))
    a, b = source.model_dump(), target.model_dump()
    for lower, upper in (("minimum", "maximum"), ("minLength", "maxLength")):
        lower_value = a.get(lower, 0 if lower == "minLength" else None)
        if lower in b and b[lower] is not None and (lower_value is None or lower_value < b[lower]):
            return False
        if upper in b and b[upper] is not None and (a.get(upper) is None or a[upper] > b[upper]):
            return False
    return True


def node_references(node):
    """Yield (relative field path, reference) for executable workflow nodes."""
    from .specs import ConditionNodeSpec, EndNodeSpec, GenerateNodeSpec, ReviewNodeSpec, LiteralArgument, ToolNodeSpec
    if isinstance(node, (GenerateNodeSpec, ReviewNodeSpec)):
        yield from ((("inputs", key), ref) for key, ref in node.inputs.items())
    elif isinstance(node, ToolNodeSpec):
        yield from ((("arguments", key), arg) for key, arg in node.arguments.items() if not isinstance(arg, LiteralArgument))
    elif isinstance(node, ConditionNodeSpec):
        yield ("value_ref",), node.value_ref
    elif isinstance(node, EndNodeSpec):
        yield ("result_ref",), node.result_ref


def resolve_reference(ref, *, run_id, inputs, executions, revision_slots=None):
    if isinstance(ref, InputReference):
        value = inputs
    elif isinstance(ref, NodeReference):
        execution = executions.get(ref.node_id)
        if execution is None or execution.run_id != run_id or execution.status != "completed":
            raise WorkflowValidationError([WorkflowIssue(code="unavailable_reference", message="Source execution is unavailable in this run", field_path="")])
        value = execution.output
    else:
        key = (ref.region_id, ref.slot)
        if revision_slots is None or key not in revision_slots:
            raise WorkflowValidationError([WorkflowIssue(code="unavailable_revision_slot", message="Region slot is not available in this phase", field_path="")])
        value = revision_slots[key]

    def select(data, path):
        try:
            for part in path:
                data = data[part]
        except (KeyError, IndexError, TypeError) as exc:
            raise WorkflowValidationError([WorkflowIssue(code="unavailable_reference", message="Declared data is missing from this execution", field_path="")]) from exc
        return data

    value = select(value, ref.path)
    if ref.projection is not None:
        value = [select(item, ref.projection.path) for item in value]
    return deepcopy(value)
