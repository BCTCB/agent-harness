"""A fixed, pre-registered demo gate; mechanical and content quality stay separate."""

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator, model_serializer

from agent_harness.conversation.evaluation.acceptance import AcceptanceError, validate_quality_review
from agent_harness.conversation.definitions.specs import ContentHash, NonBlankText, DeliverySpec
from agent_harness.conversation.delivery.quality import ContentCheck, check_content
from agent_harness.conversation.evaluation import EvaluationReport
from agent_harness.conversation.storage.sessions import Turn
from agent_harness.conversation.delivery import DeliveryRecord, validate_delivery_audit


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, validate_default=True, hide_input_in_errors=True)


class PolicySuite(_Model):
    suite_id: NonBlankText
    sample_sha256: ContentHash
    sample_semantic_hash: ContentHash
    definition_hash: ContentHash
    cases: dict[str, int] = Field(min_length=1)
    checks: dict[str, tuple[tuple[ContentCheck, ...], ...]]
    delivery: DeliverySpec | None = None

    @model_serializer(mode="wrap")
    def legacy_policy_hash(self, handler):
        result = handler(self)
        if self.delivery is None:
            result.pop("delivery", None)
        return result

    @model_validator(mode="after")
    def positive_turn_counts(self):
        if any(not key.strip() or type(n) is not int or n <= 0 for key, n in self.cases.items()):
            raise ValueError("Policy cases require positive turn counts")
        if set(self.checks) != set(self.cases) or any(len(self.checks[c]) != n for c, n in self.cases.items()):
            raise ValueError("Policy checks must cover every planned turn")
        return self


class AcceptancePolicy(_Model):
    schema_version: Literal["1"] = "1"
    id: NonBlankText
    configuration_hash: ContentHash
    repeats: int = Field(default=2, ge=2, le=10)
    suites: tuple[PolicySuite, ...] = Field(min_length=1)
    minimum_complete_case_rate: float = Field(default=.95, ge=.95, le=1)
    minimum_mechanical_case_rate: float = Field(default=.95, ge=.95, le=1)
    minimum_dimension_score: Literal[2] = 2
    maximum_critical_failures: Literal[0] = 0
    require_human_review: bool = False

    @model_validator(mode="after")
    def distinct_suites(self):
        if len({s.suite_id for s in self.suites}) != len(self.suites):
            raise ValueError("Duplicate policy suite")
        return self


def load_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError
            result[key] = value
        return result
    def invalid(_):
        raise ValueError
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique, parse_constant=invalid)
    except (OSError, ValueError, TypeError, RecursionError, UnicodeError):
        raise AcceptanceError("invalid_acceptance_artifact") from None


def load_policy(path):
    try:
        return AcceptancePolicy.model_validate_json(json.dumps(load_json(path), ensure_ascii=False, allow_nan=False))
    except ValueError:
        raise AcceptanceError("invalid_acceptance_policy") from None


def manifest_for(team, suite, path):
    manifest = {"suite_id": suite.id, "sample_version": suite.sample_version,
        "sample_sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
        "sample_semantic_hash": digest(suite.model_dump(mode="json")),
        "definition_hash": team.content_hash, "runtime": team.runtime.model_dump(mode="json"),
        "selected_cases": [c.id for c in suite.cases], "case_turn_counts": {c.id: len(c.turns) for c in suite.cases},
        "case_expected_statuses": {c.id: [turn.expected_status for turn in c.turns] for c in suite.cases},
        "case_content_checks": {c.id: [[check.model_dump(mode="json") for check in turn.content_checks] for turn in c.turns] for c in suite.cases},
        "planned_cases_per_repeat": len(suite.cases), "planned_turns_per_repeat": sum(len(c.turns) for c in suite.cases)}
    if team.delivery is not None:
        manifest["delivery"] = team.delivery.model_dump(mode="json")
    return manifest


def make_policy(configuration, manifests, *, identifier="formal_demo_v1", repeats=2):
    if any(status != "completed" for manifest in manifests for statuses in manifest["case_expected_statuses"].values() for status in statuses):
        raise AcceptanceError("formal_policy_requires_normal_completed_turns")
    data = {"id": identifier, "configuration_hash": digest(configuration), "repeats": repeats,
        "suites": [{key: manifest[key] for key in ("suite_id", "sample_sha256", "sample_semantic_hash", "definition_hash")}
                   | {"cases": manifest["case_turn_counts"], "checks": manifest["case_content_checks"]}
                   | ({"delivery": manifest["delivery"]} if "delivery" in manifest else {}) for manifest in manifests]}
    return AcceptancePolicy.model_validate_json(json.dumps(data))


def validate_policy_run(policy, configuration, manifests, repeats):
    if repeats != policy.repeats or digest(configuration) != policy.configuration_hash:
        raise AcceptanceError("policy_configuration_mismatch")
    actual = {m["suite_id"]: m for m in manifests}
    if len(actual) != len(manifests) or set(actual) != {s.suite_id for s in policy.suites}:
        raise AcceptanceError("policy_suite_mismatch")
    for suite in policy.suites:
        manifest = actual[suite.suite_id]
        if any(status != "completed" for statuses in manifest.get("case_expected_statuses", {}).values() for status in statuses):
            raise AcceptanceError("formal_policy_requires_normal_completed_turns")
        if (any(manifest.get(key) != getattr(suite, key) for key in ("sample_sha256", "sample_semantic_hash", "definition_hash")) or
                manifest.get("case_turn_counts") != suite.cases or set(manifest["selected_cases"]) != set(suite.cases) or
                manifest.get("case_content_checks") != suite.model_dump(mode="json")["checks"]):
            raise AcceptanceError("policy_sample_or_definition_mismatch")
        expected_delivery = suite.delivery.model_dump(mode="json") if suite.delivery is not None else None
        if manifest.get("delivery") != expected_delivery:
            raise AcceptanceError("policy_delivery_mismatch")


def _assess_demo(result, transcripts, review, policy):
    """Only one batch may satisfy a policy. Missing/unknown evidence never passes."""
    checks = {}
    registration = result.get("policy_registration") or {}
    checks["pre_registered"] = (registration.get("sha256") == digest(policy.model_dump(mode="json")) and
        registration.get("policy") == policy.model_dump(mode="json") and registration.get("batch_requests_at_registration") == 0)
    try:
        validate_policy_run(policy, result["configuration"], result["suite_manifests"], result["requested_repeats"])
        checks["fixed_configuration_and_samples"] = True
    except (AcceptanceError, KeyError, TypeError, ValueError):
        checks["fixed_configuration_and_samples"] = False
    checks["run_completed"] = result.get("online_status") == "completed"
    expected = {(s.suite_id, c, repeat): n for s in policy.suites for c, n in s.cases.items() for repeat in range(1, policy.repeats+1)}
    actual, duplicate = {}, False
    for batch in result.get("reports", []):
        if type(batch["repeat"]) is not int or batch["repeat"] < 1:
            raise AcceptanceError("invalid_demo_repeat")
        validated = EvaluationReport.model_validate_json(json.dumps(batch["report"], ensure_ascii=False, allow_nan=False))
        if validated.mode != "live":
            raise AcceptanceError("demo_requires_live_reports")
        for case in batch["report"]["cases"]:
            key = (batch["report"]["suite_id"], case["id"], batch["repeat"])
            duplicate |= key in actual
            actual[key] = case
    checks["complete_case_coverage"] = not duplicate and set(actual) == set(expected)
    sources = {(c["suite_id"], c["case_id"], c["repeat"]): c for c in transcripts.get("cases", [])}
    checks["transcript_coverage"] = len(sources) == len(transcripts.get("cases", [])) and set(sources) == set(expected)
    complete, mechanical, critical, unknown, content_count = 0, 0, 0, 0, 0
    traces_match, declared_checks_match, delivery_valid = True, True, True
    policy_suites = {s.suite_id: s for s in policy.suites}
    for key, case in actual.items():
        turns = case["turns"]
        length_ok = len(turns) == expected.get(key) == case["expected_turns"]
        complete += length_ok and all(t["result"]["status"] == "completed" for t in turns)
        mechanically_ok = length_ok and all(t["passed"] and all(c["passed"] for c in t["checks"]) for t in turns)
        mechanical += mechanically_ok and case["passed"]
        source = sources.get(key, {})
        if source.get("session_id") != case["session_id"] or len(source.get("turns", [])) != len(turns):
            traces_match = False
        for index, turn in enumerate(turns):
            if index < len(source.get("turns", [])):
                saved = Turn.model_validate_json(json.dumps(source["turns"][index], ensure_ascii=False, allow_nan=False))
                delivery_policy = policy_suites[key[0]].delivery if key[0] in policy_suites else None
                try:
                    validate_delivery_audit(saved, delivery_policy)
                    if delivery_policy is not None:
                        delivery_valid &= saved.delivery_checks == tuple(DeliveryRecord.model_validate_json(json.dumps(r)) for r in turn.get("delivery_checks", []))
                        delivery_valid &= saved.content_requirements == policy_suites[key[0]].checks[key[1]][index]
                except ValueError:
                    delivery_valid = False
                traces_match &= saved.result().model_dump(mode="json") == turn["result"]
                traces_match &= len(saved.calls) == len(turn["calls"]) and all(
                    all(getattr(left, name) == right.get(name) for name in ("call_id", "agent_id", "parent_call_id", "previous_call_id", "status", "error_code", "model_called"))
                    for left, right in zip(saved.calls, turn["calls"]))
            declared = policy_suites[key[0]].checks.get(key[1], ()) if key[0] in policy_suites else ()
            calculated = check_content(source.get("turns", [])[index].get("reply") if index < len(source.get("turns", [])) else None,
                                       declared[index] if index < len(declared) else ())
            calculated = [c.model_dump(mode="json") for c in calculated]
            declared_checks_match &= calculated == turn.get("content_checks", [])
            for content in calculated:
                content_count += 1
                critical += content["status"] == "failed"
                unknown += content["status"] == "not_evaluated"
    total = len(expected)
    checks["transcript_results_match"] = traces_match
    if any(s.delivery is not None for s in policy.suites):
        checks["configured_delivery_gate_valid"] = delivery_valid
    checks["declared_content_checks_match"] = declared_checks_match
    checks["case_completion_rate"] = complete/total >= policy.minimum_complete_case_rate
    checks["mechanical_case_pass_rate"] = mechanical/total >= policy.minimum_mechanical_case_rate
    checks["no_critical_content_errors"] = critical <= policy.maximum_critical_failures
    checks["declared_content_checks_evaluated"] = unknown == 0
    try:
        validate_quality_review(review, transcripts)
        checks["review_valid_and_complete"] = review.get("schema_version") == "2"
    except AcceptanceError:
        checks["review_valid_and_complete"] = False
    checks["semantic_quality"] = checks["review_valid_and_complete"] and all(
        dimension.get("score") == policy.minimum_dimension_score for case in review.get("cases", []) for dimension in case["dimensions"].values())
    checks["reviewer_requirement"] = not policy.require_human_review or review.get("human_confirmed") is True
    return {"schema_version": "1", "formal_demo_ready": all(checks.values()), "checks": checks,
        "retrospective": not checks["pre_registered"], "policy_sha256": digest(policy.model_dump(mode="json")),
        "reviewer": review.get("reviewer"), "human_confirmed": review.get("human_confirmed", False),
        "metrics": {"planned_cases": total, "completed_cases": complete, "mechanically_passed_cases": mechanical,
            "case_completion_rate": complete/total, "mechanical_case_pass_rate": mechanical/total,
            "critical_content_errors": critical, "unevaluated_content_checks": unknown, "content_checks": content_count},
        "note": "Content checks cover declared facts only; subjective scores retain their stated reviewer provenance."}


def assess_demo(result, transcripts, review, policy):
    try:
        return _assess_demo(result, transcripts, review, policy)
    except AcceptanceError:
        raise
    except (KeyError, ValueError, TypeError, AttributeError, IndexError):
        raise AcceptanceError("invalid_demo_evidence") from None
