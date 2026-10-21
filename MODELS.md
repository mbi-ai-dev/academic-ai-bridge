# Models and capabilities

Verified against the live APIs on **2026-10-21**. The `oeaw` and `univie` deployments returned
the same 16 models and behaved identically for every parameter tested. The per-model rules live in
`src/academic_ai_bridge/profiles/*.toml`; `GET /v1/bridge/info` returns the live list.
Re-verify when the model list changes (`scripts/probe_upstream.py`).

| Model | Context | Max output | temperature | reasoningEffort | maxCompletionTokens | Tool emulation |
|---|---|---|---|---|---|---|
| gpt-4o | 128,000 | 16,384 | yes | no | no | yes |
| gpt-5 | 400,000 | 128,000 | yes | low, medium, high | yes | yes |
| gpt-5-mini | 400,000 | 128,000 | yes | low, medium, high | yes | yes |
| gpt-5-nano | 400,000 | 128,000 | yes | low, medium, high | yes | yes |
| gpt-5.2 | 400,000 | 128,000 | no¹ | none, low, medium, high | yes | yes |
| gpt-5.5 | 1,050,000 | 128,000 | no¹ | none, low, medium, high | yes | yes |
| o3 | 200,000 | 100,000 | yes | low, medium, high | yes | yes |
| gemini-2.5-pro | 1,048,576 | 65,535 | yes | no | no | yes |
| gemini-3.1-pro-preview | 1,048,576 | 65,535 | yes | low, medium, high | no | yes |
| gemini-3.1-flash-lite | 1,048,576 | 65,535 | yes | low, medium, high | no | yes |
| gemini-3.5-flash | 1,048,576 | 65,535 | yes | low, medium, high | no | yes |
| claude-opus-4-6 | 1,000,000 | 128,000 | no¹ | none, low, medium, high | no | yes |
| claude-opus-4-8 | 1,000,000 | 128,000 | yes | low, medium, high | no | yes |
| Mistral-Large-3 | 256,000 | 4,096 | yes | no | no | yes |
| sonar-pro | 200,000 | 8,192 | yes | no | no | no² |
| sonar-reasoning-pro | 128,000 | 4,096 | yes | no | no | no² |

¹ Rejected unless `reasoningEffort` is `none`.
² Answers from its own web search and ignores the emulated tool prompt.

Notes:

- `reasoningEffort: none` is rejected by every model not listed with `none`.
- Unsupported parameters are rejected by the upstream with HTTP 400; the bridge rejects them first.
- Tool emulation was tested with one simple tool and a follow-up tool result, not with parallel calls
  or complex schemas.
- Upstream `finishReason` is normalized (`STOP` becomes `stop`, `MAX_TOKENS` becomes `length`).
