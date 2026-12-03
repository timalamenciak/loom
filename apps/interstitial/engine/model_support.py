"""Model and validation utilities with no CAMO or WARP assumptions.

Split out of schema_test_support.py for the WARP migration (Step 2): prompt
parsing, output-schema handling, the Anthropic and OpenAI-compatible callers,
usage accounting, the LinkML validator wrapper (any schema, any target class)
and text normalisation. schema_test_support re-exports every name here, so
existing imports keep working unchanged.
"""

from __future__ import annotations

import inspect
import json
import re
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

# --------------------------------------------------------------------------- #
# Prompts                                                                     #
# --------------------------------------------------------------------------- #

STAGE_NUMBERS = (1, 2, 3, 4)


@dataclass
class StagePrompt:
    """One stage's system prompt, user template and output schema."""

    number: int
    title: str
    system: str
    user: str
    schema: dict[str, Any]


@dataclass
class Prompts:
    version: str
    stages: dict[int, StagePrompt]
    seed_gap_types: list[dict[str, str]]
    source: Path

    def stage(self, number: int) -> StagePrompt:
        return self.stages[number]


def _fenced_block(text: str, start: int) -> tuple[str, int]:
    """The first fenced code block at or after `start`; returns (body, end offset)."""
    opening = re.compile(r"^```[a-zA-Z]*\s*$", re.MULTILINE)
    match = opening.search(text, start)
    if not match:
        raise ValueError("expected a fenced code block")
    body_start = match.end() + 1
    closing = opening.search(text, body_start)
    if not closing:
        raise ValueError("unterminated fenced code block")
    return text[body_start:closing.start()].rstrip("\n"), closing.end()


def _block_after_heading(section: str, heading: str, stage: int) -> str:
    match = re.search(rf"^###\s+{re.escape(heading)}\s*$", section, re.MULTILINE)
    if not match:
        raise SystemExit(
            f"stage {stage} in the prompts file has no '### {heading}' heading"
        )
    try:
        body, _ = _fenced_block(section, match.end())
    except ValueError as exc:
        raise SystemExit(f"stage {stage}, '{heading}': {exc}") from exc
    return body


def _seed_gap_types(section: str) -> list[dict[str, str]]:
    """Parse the seed gap-type table out of the stage 3 section."""
    match = re.search(r"^###\s+Seed gap types\s*$", section, re.MULTILINE)
    if not match:
        return []
    rows: list[dict[str, str]] = []
    for line in section[match.end():].splitlines():
        line = line.strip()
        if line.startswith("##"):
            break
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) != 2:
            continue
        label, definition = cells
        if label.lower() == "label" or set(label) <= set("- :"):
            continue
        rows.append({"label": label, "definition": definition})
    return rows


def parse_prompts(path: Path) -> Prompts:
    """Read the stage prompts and seed gap types out of the prompts markdown file."""
    text = path.read_text(encoding="utf-8")

    version_match = re.search(r"Prompt version for this file:\s*`([^`]+)`", text)
    version = version_match.group(1) if version_match else "unversioned"

    # Split on the stage headings, keeping each stage's heading with its body.
    marks = [(m.start(), int(m.group(1)), m.group(2).strip())
             for m in re.finditer(r"^##\s+Stage\s+(\d)\s*:\s*(.+?)\s*$", text, re.MULTILINE)]
    if not marks:
        raise SystemExit(f"no '## Stage N:' headings found in {path}")
    bounds = [m[0] for m in marks] + [len(text)]

    stages: dict[int, StagePrompt] = {}
    seeds: list[dict[str, str]] = []
    for i, (_, number, title) in enumerate(marks):
        section = text[bounds[i]:bounds[i + 1]]
        if number == 3:
            seeds = _seed_gap_types(section)
        raw_schema = _block_after_heading(section, "Output schema", number)
        try:
            schema = json.loads(raw_schema)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"stage {number} output schema is not valid JSON: {exc}") from exc
        stages[number] = StagePrompt(
            number=number,
            title=title,
            system=_block_after_heading(section, "System", number),
            user=_block_after_heading(section, "User", number),
            schema=schema,
        )

    missing = [n for n in STAGE_NUMBERS if n not in stages]
    if missing:
        raise SystemExit(f"{path} is missing stage(s) {missing}; expected 1-4")
    if not seeds:
        raise SystemExit(f"{path} has no seed gap types table under stage 3")
    return Prompts(version=version, stages=stages, seed_gap_types=seeds, source=path)


SCHEMA_BLOCK = """

OUTPUT SCHEMA

Return one JSON object and nothing else: no prose, no explanation, no code
fence. It must match this JSON Schema, and every property listed under
"required" must be present on every object.

{schema}
"""


def strict_schema(schema: Any) -> Any:
    """The schema as the structured-output API wants it.

    Every object must set `additionalProperties: false` and every subschema
    needs an explicit `type`, which the enum-only properties in the prompts file
    do not have. `required` is left exactly as written, so optional properties
    stay optional. Only the enforced copy is tightened: the copy used for
    validation stays permissive, so a harmless extra key does not fail a
    response that was not enforced.
    """
    if isinstance(schema, list):
        return [strict_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out = {key: strict_schema(value) for key, value in schema.items()}
    if "type" not in out and "enum" in out:
        # Every enum in these prompts is a string enum.
        out["type"] = "string"
    if out.get("type") == "object" or "properties" in out:
        out["additionalProperties"] = False
    return out


def grammar_schema(schema: Any) -> Any:
    """`strict_schema`, but leaving property-less objects open.

    A server that enforces the schema as a grammar rather than through
    OpenAI's strict mode - vLLM's guided decoding does - has no need for every
    object to be closed. So the one thing that made the stage-2 schema
    unenforceable can be left alone: an object that declares no properties goes
    on accepting anything, while every object that does declare them is still
    closed.

    That buys the enforcement worth having without the cost that
    `open_objects` warns about. Stage 2's `residue` items get their required
    `label_is_new` enforced - an unenforced Qwen3 was observed to omit it, and
    the repair round-trip did not recover it - while `camo_record` stays
    free-form instead of collapsing to `{}`.
    """
    if isinstance(schema, list):
        return [grammar_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out = {key: grammar_schema(value) for key, value in schema.items()}
    if "type" not in out and "enum" in out:
        out["type"] = "string"
    if out.get("properties"):
        out["additionalProperties"] = False
    return out


def open_objects(schema: Any, path: str = "$") -> list[str]:
    """Paths of objects that declare no properties, i.e. may hold anything.

    `additionalProperties: false` on one of these would permit only `{}`, so a
    schema that has any cannot be enforced without changing what the model is
    allowed to say. Stage 2's `camo_record` is exactly this on purpose: it holds
    whatever CAMO slots the fit used.
    """
    found: list[str] = []
    if isinstance(schema, dict):
        if schema.get("type") == "object" and not schema.get("properties"):
            found.append(path)
        for key, value in schema.items():
            found.extend(open_objects(value, f"{path}.{key}"))
    elif isinstance(schema, list):
        for i, value in enumerate(schema):
            found.extend(open_objects(value, f"{path}[{i}]"))
    return found


def with_output_schema(system: str, schema: dict[str, Any]) -> str:
    """Append a stage's output schema to its system prompt.

    Each stage's prompt ends by telling the model to match "the output schema",
    so the schema has to be in the request. The schemas in the prompts file name
    no CAMO slots, so showing stage 1 its schema does not undo the point of
    keeping that stage schema-agnostic.
    """
    return system.rstrip() + SCHEMA_BLOCK.format(schema=json.dumps(schema, indent=2))


PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


def fill(template: str, values: dict[str, Any], *, where: str) -> str:
    """Substitute {{placeholders}} in one pass, so inserted text is never rescanned."""
    unknown: list[str] = []

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            unknown.append(key)
            return match.group(0)
        value = values[key]
        return "" if value is None else str(value)

    filled = PLACEHOLDER.sub(replace, template)
    if unknown:
        raise SystemExit(
            f"{where}: the prompt template wants {sorted(set(unknown))}, "
            f"which the tool does not supply (it has {sorted(values)})"
        )
    return filled


# --------------------------------------------------------------------------- #
# JSON schema validation of model output                                      #
# --------------------------------------------------------------------------- #

def validate_against(instance: Any, schema: dict[str, Any]) -> list[str]:
    """Validate a model response against a stage's output schema.

    Returns a list of human-readable problems; empty means valid.
    """
    try:
        import jsonschema
    except ImportError:  # keep the mode usable without the extra dependency
        if not isinstance(instance, dict):
            return ["response is not a JSON object"]
        return [f"{key!r} is required but missing"
                for key in schema.get("required", []) if key not in instance]

    validator = jsonschema.Draft7Validator(schema)
    problems = []
    for error in sorted(validator.iter_errors(instance), key=lambda e: list(e.path)):
        where = "/".join(str(p) for p in error.path) or "/"
        problems.append(f"{where}: {error.message}")
    return problems[:20]


def extract_json_object(text: str) -> dict[str, Any]:
    """Pull the JSON object out of a model response, tolerating fences or stray prose."""
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end > start:
        return json.loads(cleaned[start:end + 1])
    raise ValueError("no JSON object found in model response")


# --------------------------------------------------------------------------- #
# Model calls                                                                 #
# --------------------------------------------------------------------------- #

@dataclass
class Usage:
    """Token and call counts, accumulated across one stage."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    repairs: int = 0
    truncated: int = 0

    def add(self, info: dict[str, Any]) -> None:
        self.calls += 1
        for key in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                    "cache_creation_input_tokens"):
            setattr(self, key, getattr(self, key) + (info.get(key) or 0))
        self.repairs += max(0, (info.get("attempts") or 1) - 1)
        self.truncated += 1 if info.get("stop_reason") == "max_tokens" else 0

    def as_dict(self) -> dict[str, int]:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "repairs": self.repairs,
            "truncated_responses": self.truncated,
        }


class ModelCaller:
    """One streamed request per unit of work, validated against the stage schema.

    A response that is unparseable or fails the stage's output schema is sent
    back once with the error, as the prompts file asks for. A response that was
    cut off at max_tokens is not retried: it would only be cut off again.
    """

    # Whether a schema containing an open object is refused for enforcement.
    # True for OpenAI strict mode, which needs every object closed; an endpoint
    # that enforces the schema as a grammar sets this False and uses
    # `grammar_schema` instead. See `open_objects` and `grammar_schema`.
    veto_open_objects = True

    def __init__(
        self,
        client: Any,
        model: str,
        max_tokens: int,
        effort: str | None = None,
        temperature: float | None = 0.0,
        structured: bool = False,
        verbose: bool = True,
    ) -> None:
        self.client = client
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        self.temperature = temperature
        self.structured = structured
        self.verbose = verbose
        self.usage: dict[str, Usage] = {}
        self._lock = threading.Lock()
        self._params: frozenset[str] | None = None
        self._temperature_rejected = False
        self._format_rejected = False
        self._open_warned: set[Any] = set()

    # -- request assembly --------------------------------------------------- #

    def _supports(self, name: str) -> bool:
        """Does the installed SDK's messages.stream take this parameter?

        anthropic 2.x dropped `temperature` entirely in favour of
        `output_config`, so asking is better than sending and failing.
        """
        if self._params is None:
            params = inspect.signature(self.client.messages.stream).parameters
            self._params = frozenset(params)
            if self.effort and "output_config" not in self._params:
                self._note(f"installed anthropic SDK has no output_config; "
                           f"--effort {self.effort} ignored")
            if self.temperature is not None and "temperature" not in self._params:
                self._note(
                    f"this SDK (anthropic {getattr(__import__('anthropic'), '__version__', '?')}) "
                    f"has no temperature parameter - it was replaced by output_config "
                    f"effort - so --temperature {self.temperature} is ignored")
        return name in self._params

    def _enforcement_available(self) -> bool:
        """Can this transport enforce a schema at all?

        The Anthropic path needs `output_config`; an OpenAI-compatible one has
        `response_format` instead and overrides this.
        """
        return self._supports("output_config")

    def structured_output(self, schema: dict[str, Any]) -> bool | None:
        """Whether a call will constrain the model to the schema.

        None when there is no client to ask, as in a dry run. A schema with an
        open object is never enforced, whatever was asked for: see
        `open_objects`.
        """
        if self.client is None:
            return None
        if not (self.structured and not self._format_rejected
                and self._enforcement_available()):
            return False
        open_paths = open_objects(schema) if self.veto_open_objects else []
        if open_paths:
            key = id(schema)
            with self._lock:
                first = key not in self._open_warned
                self._open_warned.add(key)
            if first:
                self._note(
                    "not enforcing this stage's schema: "
                    f"{', '.join(open_paths[:2])} accept any object, and enforcing "
                    "would allow only an empty one. The schema is in the prompt.")
            return False
        return True

    def _kwargs(self, system: str, user: str,
                schema: dict[str, Any] | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            # The system prompt is the stable part of every call in a stage, so
            # cache it; the per-unit text goes in the user turn.
            system=[{"type": "text", "text": system,
                     "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
        )
        output_config: dict[str, Any] = {}
        if self.effort and self._supports("output_config"):
            output_config["effort"] = self.effort
        # Structured outputs: the schema is enforced, not just requested. The
        # prompt carries it too, so a schema the API will not take costs one
        # retry rather than the run.
        if schema and self.structured_output(schema):
            output_config["format"] = {"type": "json_schema",
                                       "schema": strict_schema(schema)}
        if output_config:
            kwargs["output_config"] = output_config
        if self.temperature is not None and not self._temperature_rejected \
                and self._supports("temperature"):
            kwargs["temperature"] = self.temperature
        return kwargs

    def _note(self, message: str) -> None:
        if self.verbose:
            print(f"      note: {message}", flush=True)

    def _stream(self, kwargs: dict[str, Any]) -> Any:
        """One request, dropping `temperature` if this model will not take it.

        A model with extended thinking refuses any temperature but 1. The test
        is on this request's own kwargs rather than on the shared flag, so that
        several calls already in flight when the first one is refused each
        recover instead of failing.
        """
        try:
            with self.client.messages.stream(**kwargs) as stream:
                return stream.get_final_message()
        except Exception as exc:  # noqa: BLE001 - narrowed by the message tests below
            text = str(exc)
            retry = False

            if "temperature" in text and "temperature" in kwargs:
                with self._lock:
                    first = not self._temperature_rejected
                    self._temperature_rejected = True
                if first:
                    self._note("this model rejected temperature; running at its "
                               f"default for the rest of the run ({text.strip()[:120]})")
                kwargs.pop("temperature", None)
                retry = True

            # A schema the structured-output API will not accept: fall back to
            # the copy of it in the prompt rather than losing the run.
            if (kwargs.get("output_config") or {}).get("format") and any(
                    word in text.lower() for word in ("format", "schema", "output_config")):
                with self._lock:
                    first = not self._format_rejected
                    self._format_rejected = True
                if first:
                    self._note("this API would not take the output schema as a "
                               "structured-output format; relying on the copy in the "
                               f"prompt instead ({text.strip()[:160]})")
                kwargs["output_config"] = {
                    k: v for k, v in kwargs["output_config"].items() if k != "format"}
                if not kwargs["output_config"]:
                    kwargs.pop("output_config")
                retry = True

            if not retry:
                raise
            with self.client.messages.stream(**kwargs) as stream:
                return stream.get_final_message()

    # -- the call ----------------------------------------------------------- #

    def call(
        self,
        stage: str,
        system: str,
        user: str,
        schema: dict[str, Any],
        label: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        kwargs = self._kwargs(system, user, schema)
        problem = ""

        for attempt in (1, 2):
            message = self._stream(kwargs)

            if getattr(message, "stop_reason", None) == "refusal":
                raise RuntimeError(
                    f"{stage} {label}: model declined the request "
                    f"({getattr(message, 'stop_details', None)})"
                )

            raw = "".join(b.text for b in message.content if b.type == "text")
            truncated = message.stop_reason == "max_tokens"

            try:
                payload = extract_json_object(raw)
                problems = validate_against(payload, schema)
                if problems:
                    raise ValueError("output schema: " + "; ".join(problems[:5]))
            except (ValueError, json.JSONDecodeError) as exc:
                problem = str(exc)
                if truncated:
                    raise RuntimeError(
                        f"{stage} {label}: response hit max_tokens at {self.max_tokens} "
                        f"and was cut off ({problem}). Re-run with a larger --max-tokens."
                    ) from exc
                if attempt == 2:
                    raise RuntimeError(
                        f"{stage} {label}: no valid JSON after 2 attempts ({problem})"
                    ) from exc
                kwargs = dict(kwargs, messages=kwargs["messages"] + [
                    # Replay the assistant turn as content blocks so any
                    # thinking blocks are passed back intact.
                    {"role": "assistant", "content": message.content},
                    {"role": "user", "content": (
                        f"That response could not be used ({problem}). Return the same "
                        "answer as one JSON object matching the output schema, and "
                        "nothing else."
                    )},
                ])
                continue

            usage = getattr(message, "usage", None)
            info = {
                "stop_reason": message.stop_reason,
                "attempts": attempt,
                "input_tokens": getattr(usage, "input_tokens", None),
                "output_tokens": getattr(usage, "output_tokens", None),
                "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", None),
                "cache_creation_input_tokens": getattr(
                    usage, "cache_creation_input_tokens", None),
                "temperature": kwargs.get("temperature"),
            }
            if truncated:
                self._note(f"{stage} {label}: response hit max_tokens and may be "
                           "truncated; re-run with a larger --max-tokens")
            with self._lock:
                self.usage.setdefault(stage, Usage()).add(info)
            return payload, info

        raise RuntimeError("unreachable")

    def usage_report(self) -> dict[str, dict[str, int]]:
        return {stage: usage.as_dict() for stage, usage in sorted(self.usage.items())}


@dataclass
class _TextBlock:
    """One content block, shaped like an Anthropic text block."""

    text: str
    type: str = "text"


@dataclass
class _ResponseUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None


@dataclass
class _Response:
    """An OpenAI chat completion in the shape `ModelCaller.call` expects."""

    content: list[_TextBlock]
    stop_reason: str | None
    usage: _ResponseUsage
    stop_details: Any = None


class OpenAICompatCaller(ModelCaller):
    """`ModelCaller` against an OpenAI-compatible endpoint (vLLM, LiteLLM, Ollama).

    Everything above this class stays the same: one request per unit of work,
    one repair round-trip on unparseable or schema-failing JSON, the same usage
    tally. Only the transport differs, in four ways that were measured against
    a Qwen3.8-27B served behind LiteLLM rather than assumed:

    - **Thinking is on by default and is charged against max_tokens.** Left on,
      the model spent all 600 tokens of a probe in `reasoning_content` and
      returned empty `content`, so every stage would fail on unparseable JSON.
      It is therefore disabled through `chat_template_kwargs`. Pass
      `thinking=True` to leave it on, and raise `--max-tokens` if you do,
      because the budget is then shared with the reasoning.
    - **Unenforced, these models do not honour the stage schema.** A probe with
      no guided decoding answered `"fit": "high"` where the enum is
      full/lossy/none. The repair round-trip catches that, but it costs a call,
      so `--structured-output` is worth more here than on the Anthropic path.
      The `open_objects` guard still applies and still exempts stage 2: with
      the schema enforced, a probe returned a `camo_record` whose edges were
      empty objects, which is the failure that guard exists to prevent.
    - **There is no `cache_control`.** Servers of this kind do prefix caching
      themselves, so the system prompt is sent as an ordinary message and the
      cache counters stay empty. Cached-token totals are read from
      `prompt_tokens_details` where the server reports them.
    - **`max_tokens` is bounded by the whole context, not by an output limit.**
      The probe endpoint refuses anything above a combined 131,072. Rather than
      guess a ceiling, a refusal naming the limit is caught and the request
      retried once with a smaller budget, the way a rejected temperature
      already is.
    """

    # Guided decoding enforces the schema as a grammar, so an open object can
    # stay open rather than vetoing enforcement for the whole stage.
    veto_open_objects = False

    def __init__(self, *args: Any, thinking: bool = False, backend: str = "openai",
                 **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.thinking = thinking
        self.backend = backend
        self._max_tokens_capped = False

    # -- capability answers, replacing the SDK signature check -------------- #

    def _supports(self, name: str) -> bool:
        return name == "temperature"

    def _enforcement_available(self) -> bool:
        return True

    # -- request assembly --------------------------------------------------- #

    def _kwargs(self, system: str, user: str,
                schema: dict[str, Any] | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
        )
        if self.temperature is not None and not self._temperature_rejected:
            kwargs["temperature"] = self.temperature
        if schema and self.structured_output(schema):
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "stage_output",
                                "schema": grammar_schema(schema),
                                "strict": True},
            }
        if self.backend == "ollama":
            # Ollama does not use vLLM's chat_template_kwargs. Its OpenAI
            # compatibility API maps "none" to thinking=false.
            kwargs["reasoning_effort"] = "medium" if self.thinking else "none"
        elif not self.thinking:
            # Qwen3 and other hybrid-reasoning models read this from the chat
            # template. Servers that do not know the key ignore it.
            kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
        return kwargs

    # -- the request -------------------------------------------------------- #

    @staticmethod
    def _flatten(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Turn any replayed content blocks back into plain strings.

        `call` appends the assistant turn as `message.content` for the repair
        round-trip, which on this path is a list of `_TextBlock`.
        """
        out = []
        for message in messages:
            content = message.get("content")
            if isinstance(content, list):
                text = "".join(getattr(b, "text", "") or "" for b in content)
                message = dict(message, content=text)
            out.append(message)
        return out

    def _stream(self, kwargs: dict[str, Any]) -> Any:
        kwargs = dict(kwargs, messages=self._flatten(kwargs["messages"]))
        try:
            completion = self.client.chat.completions.create(**kwargs)
        except Exception as exc:  # noqa: BLE001 - narrowed by the message tests below
            text = str(exc)
            low = text.lower()
            retry = False

            if "temperature" in low and "temperature" in kwargs:
                with self._lock:
                    first = not self._temperature_rejected
                    self._temperature_rejected = True
                if first:
                    self._note("this model rejected temperature; running at its "
                               f"default for the rest of the run ({text.strip()[:120]})")
                kwargs.pop("temperature", None)
                retry = True

            limit = re.search(r"max_model_len=(?:max_total_tokens=)?(\d+)", text)
            if limit or "context" in low and "max_tokens" in low:
                room = int(limit.group(1)) if limit else self.max_tokens
                # Leave the prompt its share: it is already counted in the
                # limit the server quoted.
                budget = max(1024, min(kwargs["max_tokens"], room) // 2)
                with self._lock:
                    first = not self._max_tokens_capped
                    self._max_tokens_capped = True
                if first:
                    self._note(f"this endpoint caps the combined prompt and reply "
                               f"(it reported {room if limit else 'a context limit'}); "
                               f"retrying this call with max_tokens {budget}")
                kwargs["max_tokens"] = budget
                retry = True

            if (kwargs.get("response_format") and any(
                    word in low for word in ("response_format", "schema", "guided"))):
                with self._lock:
                    first = not self._format_rejected
                    self._format_rejected = True
                if first:
                    self._note("this endpoint would not take the output schema as a "
                               "response_format; relying on the copy in the prompt "
                               f"instead ({text.strip()[:160]})")
                kwargs.pop("response_format", None)
                retry = True

            if not retry:
                raise
            completion = self.client.chat.completions.create(**kwargs)

        choice = completion.choices[0]
        message = choice.message
        text = message.content or ""
        if not text.strip():
            reasoning = getattr(message, "reasoning_content", None)
            if reasoning:
                # Thinking consumed the budget and left no answer. Say so here:
                # the caller would otherwise report only "no valid JSON".
                self._note(
                    "the reply was all reasoning and no content "
                    f"({len(reasoning):,} chars of it). Thinking is "
                    f"{'on' if self.thinking else 'off'} for this run; "
                    "raise --max-tokens, or leave thinking off.")

        usage = getattr(completion, "usage", None)
        cached = None
        details = getattr(usage, "prompt_tokens_details", None) if usage else None
        if details is not None:
            cached = getattr(details, "cached_tokens", None)

        return _Response(
            content=[_TextBlock(text=text)],
            stop_reason={"length": "max_tokens",
                         "stop": "end_turn",
                         "content_filter": "refusal"}.get(
                             choice.finish_reason, choice.finish_reason),
            usage=_ResponseUsage(
                input_tokens=getattr(usage, "prompt_tokens", None) if usage else None,
                output_tokens=getattr(usage, "completion_tokens", None) if usage else None,
                cache_read_input_tokens=cached,
            ),
            stop_details=getattr(choice, "finish_reason", None),
        )


class DryRunCaller(ModelCaller):
    """Stands in during --dry-run, where the stages assemble prompts and stop."""

    def __init__(self, model: str) -> None:
        super().__init__(client=None, model=model, max_tokens=0, verbose=False)

    def call(self, stage, system, user, schema, label=""):  # noqa: D102
        raise RuntimeError(
            f"--dry-run reached a model call in stage {stage} ({label}); that is a bug")

    def structured_output(self, schema):  # noqa: D102
        return None


class MockCaller(ModelCaller):
    """Offline stand-in, for exercising the plumbing without spending anything.

    The responses are mechanical, not sensible: they are there so the code
    checks, the Rosetta round trip and the report can be run and tested without
    an API key. Never use a mock run as a result.
    """

    def __init__(self, handlers: dict[str, Callable[[str], dict[str, Any]]]) -> None:
        super().__init__(client=None, model="mock", max_tokens=0, verbose=False)
        self.handlers = handlers

    def call(self, stage, system, user, schema, label=""):  # noqa: D102
        payload = self.handlers[stage](user)
        problems = validate_against(payload, schema)
        if problems:
            raise RuntimeError(f"mock output for {stage} is invalid: {problems}")
        info = {"stop_reason": "end_turn", "attempts": 1, "mock": True}
        with self._lock:
            self.usage.setdefault(stage, Usage()).add(info)
        return payload, info


# --------------------------------------------------------------------------- #
# LinkML validation                                                           #
# --------------------------------------------------------------------------- #

class LinkmlChecker:
    """`linkml-validate -s <schema> -C CausalGraph`, through the Python API.

    The CLI recompiles the schema on every call, which is about eight seconds a
    record; the API builds the validator once and reuses it. `closed=True`
    matches what the CLI reports, and is what catches an invented slot.
    """

    def __init__(self, schema_path: Path, target_class: str = "CausalGraph") -> None:
        self.schema_path = schema_path
        self.target_class = target_class
        self._validator: Any = None
        self._lock = threading.Lock()
        self.unavailable: str | None = None

    def _ensure(self) -> Any:
        with self._lock:
            if self._validator is None and self.unavailable is None:
                try:
                    from linkml.validator import Validator
                    from linkml.validator.plugins import JsonschemaValidationPlugin
                except ImportError as exc:
                    self.unavailable = f"linkml is not installed ({exc})"
                    return None
                self._validator = Validator(
                    str(self.schema_path),
                    validation_plugins=[JsonschemaValidationPlugin(closed=True)],
                )
            return self._validator

    def check(self, graph: dict[str, Any]) -> tuple[bool | None, list[str]]:
        """(True | False | None, messages). None means the check could not run."""
        validator = self._ensure()
        if validator is None:
            return None, [self.unavailable or "linkml unavailable"]
        report = validator.validate(graph, target_class=self.target_class)
        messages = [str(r.message) for r in report.results]
        return (not messages), messages[:20]


# --------------------------------------------------------------------------- #
# Text helpers                                                                #
# --------------------------------------------------------------------------- #

def normalize(text: str) -> str:
    """Lowercase, fold unicode punctuation, collapse whitespace (as extract_findings)."""
    text = unicodedata.normalize("NFKD", text)
    text = (text
            .replace("‘", "'").replace("’", "'")
            .replace("“", '"').replace("”", '"')
            .replace("–", "-").replace("—", "-")
            .replace("−", "-").replace(" ", " "))
    text = re.sub(r"[^\w\s%<>=.,;:()\-/'\"+]", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()
