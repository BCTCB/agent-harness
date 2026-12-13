"""Explicit host-owned checks shared by evaluation and configured delivery."""

from fractions import Fraction
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, validate_default=True, hide_input_in_errors=True)


class FractionCheck(_Model):
    kind: Literal["fraction_equalities"]
    id: str = Field(min_length=1)


class NumberFactCheck(_Model):
    kind: Literal["number_fact"]
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    expected: int = Field(ge=0)
    unit: str = Field(default="分钟", min_length=1)


class TimeBudgetCheck(_Model):
    kind: Literal["time_budget"]
    id: str = Field(min_length=1)
    components: tuple[str, ...] = Field(min_length=1)
    total_label: str = "合计"
    maximum: int = Field(gt=0)

    @model_validator(mode="after")
    def unique_labels(self):
        if any(not label.strip() for label in self.components) or len(set((*self.components, self.total_label))) != len(self.components)+1:
            raise ValueError("Time budget labels must be distinct and nonblank")
        return self


class NumberedItemsCheck(_Model):
    """Count an explicit top-level ordered list; other formats remain unknown."""

    kind: Literal["numbered_items"]
    id: str = Field(min_length=1)
    expected: int = Field(gt=0, le=100)


ContentCheck = Annotated[FractionCheck | NumberFactCheck | TimeBudgetCheck | NumberedItemsCheck, Field(discriminator="kind")]


class ContentCheckResult(_Model):
    id: str
    kind: Literal["fraction_equalities", "number_fact", "time_budget", "numbered_items"]
    status: Literal["passed", "failed", "not_evaluated"]
    reason: str
    evidence: tuple[str, ...] = ()


def _number(text, label, unit):
    # Require one explicit, unambiguous labelled value. Ranges/prose need review.
    expression = re.escape(label) + r"\s*[：:]?\s*(?:最多|至多|上限|约)?\s*(\d{1,6})\s*" + re.escape(unit)
    matches = list(re.finditer(expression, text))
    if any(re.match(r"\s*(?:到|至|[-–~～])", text[m.end():]) for m in matches):
        return None, None
    return (int(matches[0][1]), matches[0][0]) if len(matches) == 1 else (None, None)


def check_content(text, checks):
    results = []
    for check in checks:
        status, reason, evidence = "not_evaluated", "missing_or_ambiguous_evidence", []
        if text is None:
            reason = "missing_final_reply"
        elif isinstance(check, FractionCheck):
            # Overlapping lookahead also checks every pair in a chain of equalities.
            pattern = r"(?<![\d./+\-])(?=((-?\d+)\s*/\s*(\d+)\s*[=＝]\s*(-?\d+)\s*/\s*(\d+)))"
            matches = list(re.finditer(pattern, text))
            failed, ambiguous = False, False
            for match in matches:
                evidence.append(match[1])
                # Quoted/negated/correction examples cannot be judged from arithmetic alone.
                context = text[max(0, text.rfind('\n', 0, match.start())):text.find('\n', match.start()) if '\n' in text[match.start():] else len(text)]
                if any(word in context for word in ("错误", "不对", "错在", "纠错", "反例", "不成立", "不等于", "误以为", "小明说", "“", "”", '"')) or any(len(match[i]) > 100 for i in (2, 3, 4, 5)):
                    ambiguous = True
                    continue
                if int(match[3]) == 0 or int(match[5]) == 0 or Fraction(int(match[2]), int(match[3])) != Fraction(int(match[4]), int(match[5])):
                    failed = True
            if failed:
                status, reason = "failed", "false_asserted_fraction_equality"
            elif matches and not ambiguous:
                status, reason = "passed", "observed_fraction_equalities_hold"
        elif isinstance(check, NumberFactCheck):
            value, fragment = _number(text, check.label, check.unit)
            if value is not None:
                evidence.append(fragment)
                status, reason = ("passed", "expected_number_observed") if value == check.expected else ("failed", "incorrect_number_fact")
        elif isinstance(check, TimeBudgetCheck):
            values = [_number(text, label, "分钟") for label in (*check.components, check.total_label)]
            if all(value is not None for value, _ in values):
                evidence.extend(fragment for _, fragment in values)
                total = sum(value for value, _ in values[:-1])
                status, reason = (("passed", "sum_and_budget_hold") if total == values[-1][0] and total <= check.maximum
                                  else ("failed", "incorrect_sum_or_exceeded_budget"))
        elif isinstance(check, NumberedItemsCheck):
            matches = list(re.finditer(r"^(\d{1,3})[.)、]\s+\S[^\n]*$", text, re.MULTILINE))
            # A reset, skipped number or alternate/nested list is ambiguous, not a pass.
            alternate = re.search(r"^(?:[ \t]+\d+[.)、]|[ \t]*[-+*]\s+\S|[ \t]*[一二三四五六七八九十]+[、.])", text, re.MULTILINE)
            if matches and [int(m[1]) for m in matches] == list(range(1, len(matches)+1)):
                evidence.extend(m[0] for m in matches)
                if len(matches) != check.expected:
                    status, reason = "failed", "incorrect_item_count"
                elif not alternate:
                    status, reason = "passed", "observed_item_count_matches"
        results.append(ContentCheckResult(id=check.id, kind=check.kind, status=status, reason=reason, evidence=tuple(evidence)))
    return tuple(results)
