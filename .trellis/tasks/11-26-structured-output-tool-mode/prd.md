# Structured output via forced tool call

## Goal

Let the product runtime work against an OpenAI-compatible relay that drops the Responses API
`text.format` json_schema parameter, by adding an opt-in mode in which every structured request is
sent as a forced strict function tool instead.

## Background (2026-11-26)

The owner switched `.env` to a relay (`OPENAI_BASE_URL=https://api.hzapi.vip/v1`, model `gpt-6.1-sol`).
Probing it with the openai SDK showed:

| request shape | result |
|---|---|
| Responses + `text.format` json_schema (what the product sends today) | plain prose, `response.text.format.type == "text"` |
| Chat Completions + `response_format` json_schema | plain prose |
| same as row 1 on `gpt-6.2-sol`, `gpt-5.6-terra` | plain prose |
| Responses + `tools=[strict function]` + `tool_choice={"type":"function","name":...}` | valid JSON in the `function_call` item's `arguments` |

Every product-path model call parses `output_text` as JSON, so on this relay every turn fails.

## Requirements

- New env variable `SOCIONICS_OPENAI_STRUCTURED_OUTPUT` with values `json_schema` (default, current
  behaviour unchanged) and `tool`. Any other value raises `config.ConfigurationError` with a clear
  message. Add an accessor in `socionics_agent/config.py`, register it in `_VARIABLE_DEFAULTS`
  (连接 group) so `socionics-agent config` lists it, and document it in `.env.example` with a Chinese
  comment in the existing style (what it does, allowed values, default, when to use `tool`).
- One shared client factory used by every product-path `from_env`: `interview/extractor.py`
  (its client is also reused by `ProviderConversationPolicy`), `interview/observation_extractor.py`,
  `interview/judge.py`, `interview/theory.py`, `report/document_typer.py`. In `json_schema` mode it
  returns a plain `OpenAI(**kwargs)`. In `tool` mode it returns a thin wrapper around that client.
- The wrapper's `responses.create(**kwargs)`:
  - When `text.format.type == "json_schema"` and the call has no `tools` and is not streaming:
    remove `format` from `text` (drop `text` if it becomes empty), add one function tool built from the
    format (`type: function`, `name`, `strict`, `parameters` = the schema, a short `description`), and
    `tool_choice={"type": "function", "name": <name>}`. Every other kwarg (model, input, reasoning,
    store, max_output_tokens, ...) passes through unchanged.
  - Returns a response proxy whose `output_text` is the `arguments` string of the first `function_call`
    output item with that name. If there is no such item, `output_text` falls back to the underlying
    response's `output_text`, so the existing parse/validation error paths fire unchanged. All other
    attributes (`usage`, `id`, `model`, `output`, ...) delegate to the real response, so timing, usage
    and trace code keep working.
  - Any other call is forwarded untouched.
  - All other client attributes delegate to the real client.
- Keep the module provider-only and free of interview/report imports; put it next to the other
  OpenAI helpers (a new small module such as `socionics_agent/openai_structured.py` is fine).
- No change to prompts, schemas, validation, retries, or the fake adapter.

## Amendment 2026-11-27: `chat` mode

The owner moved GPT to a second relay, aispot (`OPENAI_BASE_URL=https://aispot.swj0227.icu/v1`, model `gpt-6.1-sol`). Probing it (recorded in `11-27-review-panel/prd.md`) showed:

| request shape | result |
|---|---|
| Responses, plain text | works |
| Responses + `text.format` json_schema | 400 「请求被拒绝」 |
| Responses + forced strict function tool (`tool` mode) | 400 「请求被拒绝」 |
| Chat Completions + `response_format` json_schema (strict) | valid JSON |

So on aispot neither existing mode works, and the owner chose to add a third mode rather than go back to hzapi.

- R-chat-1 `SOCIONICS_OPENAI_STRUCTURED_OUTPUT` accepts a third value, `chat`. Update the accessor, its error message, the `config` describe output and the Chinese comment in `.env.example`, which explains when to use each of the three values.
- R-chat-2 In `chat` mode, `build_openai_client` returns a wrapper whose `responses.create(**kwargs)` translates a json_schema call (`text.format.type == "json_schema"`, no `tools`, not streaming) into `chat.completions.create`:
  - `input` → `messages`: keep `role`. A string `content` passes through; a list `content` is joined from its `input_text`/`text` parts with newlines.
  - `text.format` → `response_format={"type": "json_schema", "json_schema": {"name", "strict", "schema"}}`.
  - `reasoning={"effort": x}` → `reasoning_effort=x`.
  - `max_output_tokens` → `max_completion_tokens`.
  - `store` is dropped.
  - `model` and any other unknown kwargs pass through.
  - The raw Chat Completions response is returned. `interview/extractor._extract_response_text` already reads `choices[0].message.content`, and every product provider parses through it or an equivalent; verify each of the five.
- R-chat-3 Any other call (no json_schema format, with `tools`, or streaming) is forwarded to the real `responses.create` untouched, exactly as in `tool` mode.
- R-chat-4 Same module, no new env variable, no change to prompts, schemas, validation or retries.

Additional acceptance criteria:
- [ ] Unit tests (fake `chat.completions` object, no network) cover:
  - the full kwargs translation, including list content, reasoning, `max_output_tokens` and `store` removal;
  - passthrough for non-json_schema, `tools` and `stream` calls;
  - parsing of the returned shape by each of the five providers;
  - the config accessor accepting `chat`.
- [ ] Each of the five `from_env` constructors returns the chat wrapper in `chat` mode.
- [ ] Live smoke check (main session, owner approval): with `chat` mode against aispot, one interview turn routes, extracts and renders without a schema error, and a report sample validates.

## Out of scope

Calibration scripts (`calibration/*`), the legacy `openai_adapter.py` / `openai_tools_adapter.py` /
LangGraph paths, and streaming calls. (Chat Completions was out of scope until the 2026-11-27 amendment above.)

## Acceptance Criteria

- [ ] With the variable unset or `json_schema`, request kwargs sent by every product-path provider are
      byte-for-byte what they are today (existing tests still pass).
- [ ] Unit tests (stdlib `unittest`, fake `responses` object, no network) cover: format → forced tool
      translation including passthrough of other kwargs and `text` keys other than `format`;
      `output_text` taken from the matching `function_call`; fallback when no function call is
      present; passthrough for calls without json_schema, with `tools`, or with `stream=True`;
      attribute delegation on client and response; config accessor default, both valid values and
      rejection of an invalid one; `config` describe output lists the variable.
- [ ] Each of the five `from_env` constructors returns the wrapped client when the mode is `tool`.
- [ ] `python3 -m unittest discover -s tests` passes in full.
- [ ] Live smoke check (done by the main session, not the sub-agent): with `tool` mode against the
      relay, one interview turn routes, extracts and renders without a schema error.
