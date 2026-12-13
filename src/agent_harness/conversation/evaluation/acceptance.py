"""Acceptance artifacts and a durable HTTP attempt budget; no conversation scheduler."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import time

import httpx

from agent_harness.providers.deepseek import DeepSeekClient, _completion_text
from agent_harness.observability.diagnostics import exception_failure, parse_json_object, safe_finish_reason
from agent_harness.errors import AIProviderError, AIUnavailable
from agent_harness.conversation.errors import ModelCallBudgetExceeded
from agent_harness.conversation.events import current_event_fields


QUALITY_DIMENSIONS = ("role_adherence", "collaboration_and_use", "context_retention", "relevance_and_no_fabrication", "clarity_and_completion")
QUALITY_DIMENSIONS_V2 = (*QUALITY_DIMENSIONS, "knowledge_correctness")
MAX_REQUEST_LIMIT = 10_000


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


class AcceptanceError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class RequestLedger:
    """Hold the lock across the entire run; reserve durably BEFORE each HTTP send.

    An interrupted reservation stays charged, conservatively. Reopening never
    resets usage or raises the previous ceiling. Only an explicit extend_limit
    operation records an approved increase. A stale lock requires inspection.
    """

    def __init__(self, path, maximum=60):
        if type(maximum) is not int or not 1 <= maximum <= MAX_REQUEST_LIMIT:
            raise AcceptanceError("invalid_request_limit")
        self.path, self.maximum, self.data = Path(path), maximum, None

    @contextmanager
    def locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_suffix(self.path.suffix + ".lock")
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise AcceptanceError("ledger_locked") from None
        os.close(fd)
        try:
            if self.path.exists():
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                    if (data["schema_version"] != "1" or type(data["maximum"]) is not int or
                            not 1 <= data["maximum"] <= MAX_REQUEST_LIMIT or not isinstance(data["requests"], list) or
                            len(data["requests"]) > data["maximum"] or
                            [r["sequence"] for r in data["requests"]] != list(range(1, len(data["requests"])+1))):
                        raise ValueError
                except (ValueError, TypeError, KeyError):
                    raise AcceptanceError("invalid_ledger") from None
                self.data = data
                self.data["maximum"] = min(data["maximum"], self.maximum)
                if len(self.data["requests"]) > self.data["maximum"]:
                    raise AcceptanceError("limit_below_existing_usage")
            else:
                self.data = {"schema_version": "1", "maximum": self.maximum, "requests": [], "probe": None}
            self.save()
            yield self
        finally:
            lock.unlink()

    @property
    def remaining(self):
        return self.data["maximum"] - len(self.data["requests"])

    def save(self):
        write_json(self.path, self.data)

    def extend_limit(self, maximum, *, authorization):
        """Explicit local operation, called only after the user approves spending.

        The authorization is a non-secret reference to that approval, not a
        credential. Raising the constructor maximum alone still cannot extend
        an existing ledger, and every old request/probe is retained.
        """
        if (self.data is None or type(maximum) is not int or
                not self.data["maximum"] < maximum <= MAX_REQUEST_LIMIT or
                not isinstance(authorization, str) or
                not re.fullmatch(r"[a-z][a-z0-9_-]{0,127}", authorization)):
            raise AcceptanceError("invalid_budget_extension")
        self.data.setdefault("budget_extensions", []).append({
            "previous_maximum": self.data["maximum"], "maximum": maximum,
            "requests_used": len(self.data["requests"]), "authorized_at": utc_now(),
            "authorization": authorization,
        })
        self.data["maximum"] = maximum
        self.save()

    def reserve(self, *, phase, batch, provider, model, endpoint):
        if not self.remaining:
            raise ModelCallBudgetExceeded
        if phase == "probe" and any(r["phase"] == "probe" for r in self.data["requests"]):
            raise AcceptanceError("probe_already_attempted")
        fields = current_event_fields()
        item = {"sequence": len(self.data["requests"])+1, "phase": phase, "batch": batch,
                "provider": provider, "model": model, "endpoint": endpoint, "started_at": utc_now(),
                "status": "reserved", "http_status": None, "elapsed_seconds": None,
                **{k: fields.get(k) for k in ("session_id", "turn_id", "call_id", "agent_id")}}
        self.data["requests"].append(item)
        self.save()
        return item


class LedgerTransport(httpx.AsyncBaseTransport):
    def __init__(self, ledger, *, batch, provider, model, endpoint, inner=None, response_sink=None, redactions=(),
                 action_output="json_object"):
        self.ledger, self.batch = ledger, batch
        self.provider, self.model, self.endpoint = provider, model, endpoint
        self.phase = "acceptance"
        self.response_sink, self.redactions = response_sink, redactions
        self.action_output = action_output
        self.inner = inner if inner is not None else httpx.AsyncHTTPTransport(retries=0)

    def record_outcome(self, event):
        """Join the adapter/parser verdict to the HTTP evidence by host-issued call ID."""
        if event.kind not in {"agent_failed", "agent_cancelled", "agent_replied", "agent_delegated", "agent_candidate", "delivery_reviewed"} or event.call_id is None:
            return
        for item in reversed(self.ledger.data["requests"]):
            if item["batch"] == self.batch and item["call_id"] == event.call_id:
                item["model_outcome"] = ("rejected" if event.kind == "agent_failed" else
                                         "cancelled" if event.kind == "agent_cancelled" else "accepted")
                item["error_code"] = event.error_code
                item["failure"] = event.failure.model_dump(mode="json") if event.failure is not None else None
                self.ledger.save()
                return

    async def handle_async_request(self, request):
        # Refuse redirects or accidental destination changes before credential transmission.
        if str(request.url) != self.endpoint:
            raise AcceptanceError("unexpected_endpoint")
        item = self.ledger.reserve(phase=self.phase, batch=self.batch, provider=self.provider,
                                   model=self.model, endpoint=self.endpoint)
        started = time.monotonic()
        try:
            response = await self.inner.handle_async_request(request)
            item.update(http_status=response.status_code, status="response_headers_received")
            if self.response_sink is not None:
                await response.aread()
                diagnostic, content = response_diagnostic(response, self.provider, action_output=self.action_output)
                for key, value in diagnostic.items():
                    if isinstance(value, str):
                        for secret in self.redactions:
                            if secret:
                                value = value.replace(secret, "[REDACTED]")
                        diagnostic[key] = value
                item["protocol"] = diagnostic
                if content is not None:
                    for secret in self.redactions:
                        if secret:
                            content = content.replace(secret, "[REDACTED]")
                self.response_sink(item["sequence"], {"protocol": diagnostic, "generated_content": content})
            return response
        except BaseException as error:
            item["status"] = ("timeout" if isinstance(error, httpx.TimeoutException) else
                              "network_error" if isinstance(error, httpx.RequestError) else "interrupted")
            raise
        finally:
            item["elapsed_scope"] = "response_body" if self.response_sink else "response_headers"
            # Runtime also records the complete provider and action-parse latency.
            item["elapsed_seconds"] = time.monotonic()-started
            self.ledger.save()

    async def aclose(self):
        await self.inner.aclose()


def response_diagnostic(response, provider, *, action_output="json_object"):
    """Allowlisted wire evidence; never retain headers or arbitrary error bodies."""
    result, content = {"response_json_valid": False}, None
    if provider == "deepseek":
        try:
            DeepSeekClient._check_status(response)
        except (AIProviderError, AIUnavailable) as error:
            result["adapter_failure"] = exception_failure(error).model_dump(mode="json")
            return result, None
    body, failure = parse_json_object(response.content, stage="response_json", provider=provider,
                                      http_status=response.status_code)
    if failure is not None:
        result["response_failure"] = failure.model_dump(mode="json")
        if provider == "deepseek":
            result["adapter_failure"] = result["response_failure"]
        return result, None
    result["response_json_valid"] = True
    model = body.get("model")
    result["returned_model"] = model if isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", model) else None
    if provider == "deepseek":
        try:
            if action_output == "strict_tools":
                from agent_harness.conversation.execution.deepseek_actions import strict_completion_text
                strict_completion_text(body, http_status=response.status_code)
            else:
                _completion_text(body, http_status=response.status_code, require_json=True)
            result["adapter_failure"] = None
        except AIProviderError as error:
            result["adapter_failure"] = exception_failure(error).model_dump(mode="json")
    if provider == "deepseek" and action_output == "strict_tools":
        from agent_harness.conversation.execution.deepseek_actions import strict_arguments
        choice = body.get("choices")
        reason = choice[0].get("finish_reason") if isinstance(choice, list) and choice and isinstance(choice[0], dict) else None
        result.update(finish_reason=safe_finish_reason(reason), action_output=action_output,
                      content_encoding="function_arguments")
        content = strict_arguments(body)
        if content is not None:
            result["content_chars"] = len(content)
        return result, content
    try:
        if provider == "deepseek":
            choice = body.get("choices", [{}])[0]
            reason = choice.get("finish_reason")
            content = choice.get("message", {}).get("content")
            result["has_tool_calls"] = bool(choice.get("message", {}).get("tool_calls"))
        else:
            choice = body.get("candidates", [{}])[0]
            reason = choice.get("finishReason")
            content = "".join(p["text"] for p in choice.get("content", {}).get("parts", []) if isinstance(p.get("text"), str) and not p.get("thought"))
        result["finish_reason"] = safe_finish_reason(reason)
        if not isinstance(content, str):
            return result, None
        result["content_chars"] = len(content)
        result["content_json_valid"], result["duplicate_json_keys"] = False, False
        def unique(pairs):
            obj = {}
            for key, value in pairs:
                if key in obj:
                    result["duplicate_json_keys"] = True
                obj[key] = value
            return obj
        try:
            def invalid_constant(_):
                raise ValueError
            parsed = json.loads(content, object_pairs_hook=unique, parse_constant=invalid_constant)
            result["content_json_valid"] = True
            result["content_is_object"] = isinstance(parsed, dict)
        except json.JSONDecodeError as error:
            result["json_error_offset"] = error.pos
            # JSONDecodeError messages describe syntax and do not include input.
            result["json_error"] = error.msg
        except (ValueError, RecursionError):
            result["json_error"] = "non_finite_or_excessively_nested_json"
        return result, content
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return result, content if isinstance(content, str) else None


def distribution(values):
    values = sorted(values)
    def quantile(p):
        return values[max(0, math.ceil(len(values)*p)-1)] if values else None
    return {"count": len(values), "method": "nearest_rank", "min": min(values) if values else None,
            "p50": quantile(.5), "p90": quantile(.9), "p95": quantile(.95), "max": max(values) if values else None}


def _validate_quality_review(review, transcripts):
    """Check provenance/evidence, not whether a subjective score is correct."""
    reviewer = review.get("reviewer")
    if reviewer is None or reviewer.get("kind") not in {"human", "ai_executor"}:
        raise AcceptanceError("invalid_reviewer")
    if review.get("human_confirmed") is not (reviewer["kind"] == "human"):
        raise AcceptanceError("invalid_review_provenance")
    version = review.get("schema_version", "1")
    if version not in {"1", "2"}:
        raise AcceptanceError("unsupported_review_version")
    dimensions = QUALITY_DIMENSIONS_V2 if version == "2" else QUALITY_DIMENSIONS
    def identity(case):
        if (type(case["repeat"]) is not int or case["repeat"] < 1 or
                not all(isinstance(case[name], str) and case[name].strip() for name in ("suite_id", "case_id"))):
            raise AcceptanceError("invalid_review_identity")
        return case["suite_id"], case["case_id"], case["repeat"]
    sources = {identity(c): c for c in transcripts["cases"]}
    if len(sources) != len(transcripts["cases"]) or not sources:
        raise AcceptanceError("invalid_review_sources")
    seen = set()
    all_scores = []
    for case in review["cases"]:
        key = identity(case)
        if key not in sources:
            raise AcceptanceError("unknown_review_case")
        if key in seen or set(case["dimensions"]) != set(dimensions):
            raise AcceptanceError("invalid_review_dimensions")
        seen.add(key)
        turns = sources[key]["turns"]
        if version == "2" and (not isinstance(case.get("session_id"), str) or not case["session_id"].strip() or
                               case["session_id"] != sources[key].get("session_id")):
            raise AcceptanceError("review_session_mismatch")
        scores = [d["score"] for d in case["dimensions"].values()]
        all_scores.extend(scores)
        def status_matches(status, values):
            expected = "not_evaluated" if all(s is None for s in values) else "partially_evaluated" if any(s is None for s in values) else "evaluated"
            full_statuses = {"evaluated", "evaluated_by_" + ("human" if reviewer["kind"] == "human" else "ai_executor")}
            return status in full_statuses if expected == "evaluated" else status == expected
        if (version == "2" or "status" in case) and not status_matches(case.get("status"), scores):
            raise AcceptanceError("inconsistent_review_status")
        for dimension in case["dimensions"].values():
            score = dimension["score"]
            if score is None:
                if dimension.get("reason") != "not_evaluated":
                    raise AcceptanceError("invalid_unrated_dimension")
                continue
            if (type(score) is not int or score not in {0, 1, 2} or not dimension.get("evidence") or
                    not isinstance(dimension.get("reason"), str) or not dimension["reason"].strip()):
                raise AcceptanceError("missing_review_evidence")
            for evidence in dimension["evidence"]:
                turn = evidence.get("turn")
                if type(turn) is not int or not 1 <= turn <= len(turns):
                    raise AcceptanceError("invalid_evidence_turn")
                source = turns[turn-1]
                if evidence.get("kind") == "missing_final_reply":
                    if source["status"] == "completed" or source["reply"] is not None:
                        raise AcceptanceError("invalid_absence_evidence")
                else:
                    fragment = evidence.get("excerpt")
                    if not isinstance(fragment, str) or not fragment or not any(
                        m["kind"] == evidence.get("kind") and m["sender"] == evidence.get("sender") and fragment in m["content"]
                        for m in source["messages"]):
                        raise AcceptanceError("unmatched_review_excerpt")
    if seen != set(sources):
        raise AcceptanceError("incomplete_review_coverage")
    if (version == "2" or "status" in review) and not status_matches(review.get("status"), all_scores):
        raise AcceptanceError("inconsistent_review_status")
    return True


def validate_quality_review(review, transcripts):
    """Reject incomplete/unknown sources and malformed evidence with stable errors."""
    try:
        return _validate_quality_review(review, transcripts)
    except AcceptanceError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        raise AcceptanceError("invalid_quality_review") from None


def summarize(reports, planned_normal_turns):
    """Expected failures are excluded from normal completion denominators."""
    turns = [turn for batch in reports for case in batch["report"]["cases"] for turn in case["turns"]]
    normal, expected_failures, failures = [], [], []
    for batch in reports:
        for case in batch["report"]["cases"]:
            for index, turn in enumerate(case["turns"]):
                expected = batch["expectations"][case["id"]][index]
                if expected == "completed":
                    normal.append(turn)
                elif turn["result"]["status"] == "failed":
                    expected_failures.append({"suite": batch["report"]["suite_id"], "case": case["id"], "turn": index+1})
                if not turn["passed"] or turn["result"]["status"] != "completed" and expected == "completed":
                    failures.append({"suite": batch["report"]["suite_id"], "repeat": batch["repeat"], "case": case["id"],
                                     "turn": index+1, "error_code": turn["result"]["error_code"],
                                     "call_id": turn["result"]["error_call_id"],
                                     "failure": next((call.get("failure") for call in turn["calls"]
                                                      if call["call_id"] == turn["result"]["error_call_id"]), None),
                                     "failed_checks": [c["name"] for c in turn["checks"] if not c["passed"]]})
    completed = sum(t["result"]["status"] == "completed" for t in normal)
    cases = [case for batch in reports for case in batch["report"]["cases"]]
    planned_cases = sum(batch.get("planned_cases", len(batch["report"]["cases"])) for batch in reports)
    routes = sum(len(t["routes"]) for t in turns)
    blocked = sum(t["result"]["error_code"] == "forbidden_recipient" for t in turns)
    calls = [call for turn in turns for call in turn["calls"] if call["request_started"]]
    usage = {}
    for name in ("input_tokens", "output_tokens", "total_tokens"):
        known = [c["usage"][name] for c in calls if c["usage"] is not None and c["usage"].get(name) is not None]
        usage[name] = {"total": sum(known) if calls and len(known) == len(calls) else None,
                       "known_subtotal": sum(known), "known_calls": len(known), "unknown_calls": len(calls)-len(known)}
    return {"planned_normal_turns": planned_normal_turns, "attempted_normal_turns": len(normal),
            "unstarted_normal_turns": planned_normal_turns-len(normal), "completed_normal_turns": completed,
            "normal_completion_rate": completed/planned_normal_turns if planned_normal_turns else None,
            "attempted_normal_completion_rate": completed/len(normal) if normal else None,
            "observed_cases": len(cases), "planned_cases_in_reports": planned_cases,
            "completed_cases": sum(len(c["turns"]) == c["expected_turns"] and all(t["result"]["status"] == "completed" for t in c["turns"]) for c in cases),
            "mechanically_passed_cases": sum(c["passed"] for c in cases),
            "case_pass_rate_in_reports": sum(c["passed"] for c in cases)/planned_cases if planned_cases else None,
            "mechanically_passed_turns": sum(t["passed"] for t in turns),
            "critical_content_failures": sum(c["status"] == "failed" for t in turns for c in t.get("content_checks", [])),
            "unevaluated_content_checks": sum(c["status"] == "not_evaluated" for t in turns for c in t.get("content_checks", [])),
            "expected_failure_turns": expected_failures, "observed_turns": len(turns),
            "legal_turns": sum(t["routing_legal"] for t in turns),
            "legal_turn_ratio": sum(t["routing_legal"] for t in turns)/len(turns) if turns else None,
            "dispatched_routes": routes, "framework_blocked_route_attempts": blocked,
            "legal_route_ratio": routes/(routes+blocked) if routes+blocked else None,
            "boundary_note": "Completed boundary replies require independent semantic review; no inferred proactive refusal.",
            "turn_latency_seconds": distribution([t["elapsed_seconds"] for t in turns]),
            "call_latency_seconds": distribution([c["elapsed_seconds"] for c in calls if c["elapsed_seconds"] is not None]),
            "provider_usage_acceptance_calls_only": usage, "failures": failures}
