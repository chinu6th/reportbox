# ReportBox Error Codes

Every failure shown to a user or written to a log carries one of these codes, in the `error_code` field of the JSON log line. Codes are registered in `src/observability/errors.py`. A unit test makes sure every registered code is listed here.

Format: `RB-<AREA>-<NNN>`. Areas are added as phases are built: `INTAKE` (Phase 3), `RAG` (Phase 3), `SQL` and `DB` (Phase 2), `VERIFY` (Phase 5), `APPROVAL` (Phase 4).

## Configuration

| Code | Meaning | What to do |
|---|---|---|
| RB-CFG-001 | Configuration is invalid (bad value, unknown key, YAML error, missing file) | Fix the file and key named in the message, then restart |
| RB-CFG-002 | A required secret environment variable is not set | Add the named variable to `.env` and restart |
| RB-CFG-003 | The database adapter named in the profile is not available in this build | Use an adapter listed in `docs/adapter_matrix.md` |
| RB-CFG-004 | The application profile does not exist | Create `config/apps/<app>.yaml` or fix `active_app` |
| RB-CFG-005 | An agent asked for an LLM but has no entry under `agents:` | Add the agent to `config/llm.yaml` |

## LLM

| Code | Meaning | What to do |
|---|---|---|
| RB-LLM-001 | LLM calls are disabled in this environment (`llm.enabled: false`) | Expected in PROD; run LLM steps in DEV/UAT |
| RB-LLM-002 | The model answered but its output did not match the expected schema, even after retries | Check the prompt version and model in the log line; retry or escalate |
| RB-LLM-003 | The provider call failed after all retries (network, key, quota, timeout) | Check the API key, quota, network and provider status |
| RB-LLM-004 | The provider is unknown or its package is not installed | Install the named package or fix `config/llm.yaml` |

## Prompts

| Code | Meaning | What to do |
|---|---|---|
| RB-PROMPT-001 | The prompt id is not in the application's prompt set or `prompts/default` | Add the prompt file or fix the id |
| RB-PROMPT-002 | A variable declared by the prompt was not supplied | Pass every variable in the prompt's `variables` list |
| RB-PROMPT-003 | A prompt file is invalid (YAML, fields, id ≠ file name, undeclared variable) | Fix the prompt file named in the message |

## System

| Code | Meaning | What to do |
|---|---|---|
| RB-SYS-001 | Unexpected internal error (an exception without a ReportBox code) | See the `exception` field in the request log; report a defect |
