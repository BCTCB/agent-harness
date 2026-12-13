"""Decode only caller-permitted model preview text from an incomplete top-level ReAct JSON object."""

import json

from agent_harness.errors import AIProviderError
from agent_harness.review.answers import AnswerTypes


def partial_string(raw: str, start: int) -> tuple[str, int, bool]:
    parts, index = [], start + 1
    escapes = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
    while index < len(raw):
        char = raw[index]
        if char == '"':
            return "".join(parts), index + 1, True
        if char == "\\":
            if index + 1 >= len(raw):
                break
            kind = raw[index + 1]
            if kind == "u":
                if index + 6 > len(raw):
                    break
                try:
                    code = int(raw[index + 2:index + 6], 16)
                    width = 6
                    if 0xD800 <= code <= 0xDBFF:
                        if index + 12 > len(raw):
                            break
                        if raw[index + 6:index + 8] != "\\u":
                            raise ValueError
                        low = int(raw[index + 8:index + 12], 16)
                        if not 0xDC00 <= low <= 0xDFFF:
                            raise ValueError
                        code = 0x10000 + ((code - 0xD800) << 10) + low - 0xDC00
                        width = 12
                    elif 0xDC00 <= code <= 0xDFFF:
                        raise ValueError
                except ValueError:
                    raise AIProviderError from None
                parts.append(chr(code))
                index += width
                continue
            if kind not in escapes:
                raise AIProviderError
            parts.append(escapes[kind])
            index += 2
            continue
        if ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF:
            raise AIProviderError
        parts.append(char)
        index += 1
    return "".join(parts), index, False


class AnswerStream:
    def __init__(self, answer_types: AnswerTypes | None = None):
        self.answer_types = answer_types or AnswerTypes()
        self.raw = ""
        self.emitted = ""

    def feed(self, chunk: str) -> str:
        self.raw += chunk
        if len(self.raw) > 200_000:
            raise AIProviderError
        raw = self.raw
        index = len(raw) - len(raw.lstrip())
        if index == len(raw):
            return ""
        if raw[index] != "{":
            raise AIProviderError
        index += 1
        fields = {}
        decoder = json.JSONDecoder()
        while index < len(raw):
            while index < len(raw) and raw[index].isspace():
                index += 1
            if index == len(raw) or raw[index] == "}":
                break
            try:
                key, end = decoder.raw_decode(raw, index)
                if not isinstance(key, str) or key in fields:
                    raise AIProviderError
                index = end
                while index < len(raw) and raw[index].isspace():
                    index += 1
                if index == len(raw):
                    break
                if raw[index] != ":":
                    raise AIProviderError
                index += 1
                while index < len(raw) and raw[index].isspace():
                    index += 1
                if index == len(raw):
                    break
                complete = True
                if key == "answer" and raw[index] == '"':
                    value, end, complete = partial_string(raw, index)
                else:
                    value, end = decoder.raw_decode(raw, index)
                fields[key] = value
                index = end
                if not complete:
                    break
                while index < len(raw) and raw[index].isspace():
                    index += 1
                if index == len(raw) or raw[index] == "}":
                    break
                if raw[index] != ",":
                    raise AIProviderError
                index += 1
            except json.JSONDecodeError:
                break  # Wait for the next provider fragment; final validation remains strict.
        answer = fields.get("answer")
        if fields.get("action") != "final" or not isinstance(fields.get("answer_kind"), str) or fields.get("tool_calls") != [] or not isinstance(answer, str):
            return ""
        if self.answer_types.get(fields["answer_kind"]).preview != "model":
            return ""
        if not answer.startswith(self.emitted):
            raise AIProviderError
        delta = answer[len(self.emitted):]
        self.emitted = answer
        return delta
