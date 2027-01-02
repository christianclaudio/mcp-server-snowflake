# 🧪 Testing Guide for mcp-server-snowflake

This guide explains how to run the full test suite, verify tool contracts, and run live integration tests against Snowflake trial or production accounts.

---

## 🏃 Running Local Automated Tests

```bash
# Run complete test suite with coverage
pytest --cov=src/snowflake_mcp --cov-report=term-missing -q

# Run protocol and transport integration tests
pytest tests/test_protocol.py

# Run specific unit test modules
pytest tests/test_config.py
pytest tests/test_tools.py
pytest tests/test_coverage_full.py

# Optional: live tests against a trial account.
# Skipped unless SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, and one auth method are set
# (SNOWFLAKE_PASSWORD, SNOWFLAKE_PRIVATE_KEY_PATH, SNOWFLAKE_PRIVATE_KEY_RAW,
# SNOWFLAKE_TOKEN, or SNOWFLAKE_AUTHENTICATOR). The skip reason lists names only.
pytest -m live tests/test_live.py
```

---

## 🛡️ Tool Contract Verification

`scripts/check_tool_contract.py` guarantees that all **245 tools** remain registered across all 19 domain modules without silent regression.

```bash
python scripts/check_tool_contract.py
```

---

## ❄️ Live Testing with Snowflake Accounts

To run against a live Snowflake account:

### 1. Zero-Config CLI Inheritance
If you have configured `~/.snowflake/connections.toml`:
```bash
# Test against trial connection
snowflake-mcp -c trial

# Test in read-only mode (safe for prod)
snowflake-mcp -c production --readonly
```

### 2. Interactive MCP Inspector
Inspect and invoke tools visually in your browser:
```bash
npx -y @modelcontextprotocol/inspector snowflake-mcp -c trial
```

---

## Live e2e expect policy

`tests/test_live.py` is the live harness (`pytest -m live tests/test_live.py`). The marker is `live`. Collection skips the test unless `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`, and one auth method are set; the skip reason names the missing variables and does not print their values. `TOOL_FIXTURES` maps every tool name to `(arguments, expect)`. `dispatch_tool_call` scores the call from that `expect` value. The offline catalog test (`test_fixture_catalog_matches_server_tools`) requires every registered tool to appear in `TOOL_FIXTURES` (or `EXPLICIT_TOOL_SKIPS`) and requires each `expect` to be one of the four buckets below.

The live test sets `SNOWFLAKE_MCP_READONLY=1` before it calls tools. Marker checks are case-insensitive substrings.

### Fixture `expect` values

| `expect` | What counts as a pass |
| --- | --- |
| `success` | The tool result is not `isError`. An empty success body passes. |
| `rejected` | The exception text or result body matches that tool's rejection markers. A body that matches none of them fails (`Expected a safe rejection` when the body is not `isError`). |
| `confirm` | The result body or `SafetyViolationError` text matches a confirm marker. Arguments that include `confirm` always pass `confirm: False`. A result without a confirm marker fails as `Destructive safety gate bypassed`. |
| `cortex` | Cortex call. Unavailable Cortex is a skip (below), including when the result or exception text matches the unavailable markers. A result or exception that matches the global safe-rejection markers passes. For the four Cortex Analyst tools below, an exception or `isError` body whose REST error `code` or `error_code` is exactly `390400` or `370001` is a separate skip. Any other non-error success passes. An `isError` body that matches none of these fails. |

### Soft-empty success (`_EMPTY_SUCCESS_TOOLS`)

These four tools use `expect: success`. Each returns an empty success for a missing name. Leave the fixture on `success`:

- `warehouses_describe_warehouse` (`SHOW WAREHOUSES LIKE`, empty `details`)
- `governance_describe_role` (`SHOW ROLES LIKE`, empty `details`)
- `horizon_get_object_lineage` (`OBJECT_DEPENDENCIES` succeeds; empty upstream/downstream when the named object is absent)
- `horizon_get_column_lineage` (`ACCESS_HISTORY` query succeeds and filters on the supplied table and column, so a missing name yields an empty record list; the view lags up to 3 hours and requires Enterprise Edition)

Most other missing-object describe tools stay `rejected`. `tags_describe_tag` is `rejected` too: a tag name with no match fails with the not-found error (`does not exist or not authorized`). The missing-object describe probes for `compute_services_describe_service`, `compute_services_describe_notebook`, `cortex_describe_search_service`, `programmability_describe_api_integration`, `programmability_describe_artifact_repository` and `tables_describe_view` run `DESCRIBE`, which fails with that not-found error, so they are `rejected` as well.

### Lineage without the ACCOUNT_USAGE grant (`_ACCOUNT_USAGE_TOOLS`)

`horizon_get_object_lineage` and `horizon_get_column_lineage` read `SNOWFLAKE.ACCOUNT_USAGE`. With a role that has the grant (IMPORTED PRIVILEGES on database `SNOWFLAKE`), the call runs and must succeed. Without it, the expected result is `isError` with Snowflake's privilege error (`Schema 'SNOWFLAKE.ACCOUNT_USAGE' does not exist or not authorized`); that passes. Any other error fails.

### SHOW ACCOUNTS without ORGADMIN (`_SHOW_ACCOUNTS_TOOLS`)

`governance_list_accounts` runs `SHOW ACCOUNTS`, which needs the ORGADMIN role. With it, the call must succeed. Without it, Snowflake answers `003001` insufficient privileges, raised or as an `isError` body; that passes. `_SHOW_ACCOUNTS_DENIED_MARKERS` are `insufficient privileges` and `003001`. The ACCOUNT_USAGE marker above does not match this error, so the tool is not in `_ACCOUNT_USAGE_TOOLS`. The fixture stays `success`, and this soft pass applies to no other tool. Any other error fails.

### Edition-gated row access policies (`_EDITION_GATED_TOOLS`)

`horizon_list_row_access_policies` (`expect: success`) and `horizon_describe_row_access_policy` (`expect: rejected`) are the allowlist. A 2026-12-17 Standard-edition trial run returned Snowflake error `000002`, SQLSTATE `0A000`, and a message containing `Unsupported feature` for both. When all three are present, on a raised error or an `isError` body, the harness skips with `Snowflake reported unsupported feature 000002 (SQLSTATE 0A000); this account edition does not offer the feature.` That result is a skip, not a pass. The same text on any other tool fails. An error that has `000002` without `0A000`, or `000002` and `0A000` without `Unsupported feature`, fails. `000002` inside a longer number does not count. A successful list still passes. A describe that fails with the not-found error still passes as `rejected`.

### Rejection markers

`_rejection_markers` is the global list plus that tool's extra list. Per-tool markers do not replace the global list.

Global `_SAFE_REJECTION_MARKERS`, applied to every `rejected` tool and also accepted as a `cortex` pass:

- `does not exist`
- `not authorized`
- `insufficient privileges`

Per-tool `_TOOL_REJECTION_MARKERS` has two entries. `queries_get_query_operator_stats`: its fixture calls `GET_QUERY_OPERATOR_STATS` with the non-UUID id `e2e-missing-query-id`, and Snowflake's wording misses the global markers:

- `invalid uuid`
- `invalid query id`
- `invalid value`
- `get_query_operator_stats`

`programmability_get_code_bundle_execution` has one marker, `505167`. Its fixture passes the non-UUID execution id `E2E_MCP_MISSING_OBJECT`, and Snowflake answers HTTP 400 code `505167` (`invalid notebook configuration: query_id is not a valid uuid`). There is no real notebook execution id to use as a fixture, so the row is `rejected`.

### Confirm markers and the destructive gate

`_CONFIRM_MARKERS`:

- `requires_confirmation`
- `denied in read-only`
- `read-only`

`confirm` covers two passes that both mean the mutation did not run: the destructive gate (`confirm=False` returns a confirmation refusal) and a read-only denial (`SafetyViolationError` while the live probe has read-only mode on). The catalog test requires every fixture `confirm` argument to be `False`.

### Cortex skip

The `cortex` fixtures are `cortex_analyst_query`, `cortex_complete`, `cortex_embed_text_768`, `cortex_extract_answer`, `cortex_search`, `cortex_sentiment`, `cortex_summarize`, and `cortex_translate`.

- `SNOWFLAKE_MCP_E2E_SKIP_CORTEX` set to `1`, `true`, or `yes` skips those tools before the call. Skip reason: `Cortex is not available on this account`.
- A result or exception whose text matches `_CORTEX_UNAVAILABLE_MARKERS` (`unknown function`, `cortex not enabled`, `not available`, `399104`, `suggest api is not enabled`) is the same skip when the account does not offer Cortex. The last two match the HTTP 403 `cortex_suggest_search` gets when the Cortex Search Suggest API is not enabled on the account.
- A match on `_SAFE_REJECTION_MARKERS` is a pass for `expect: cortex`, not a skip.
- `_CORTEX_ANALYST_TOOLS` stays `expect: cortex`: `cortex_suggest_verified_queries`, `cortex_preselect_semantic_model_tables`, `cortex_suggest_semantic_model_metrics`, and `cortex_list_semantic_model_optimizations`. No semantic-model fixture objects exist for them.
- `cortex_generate_semantic_model` stays `expect: cortex` with fixture `{"prompt":"e2e"}`. Fast generation answers HTTP 200 with an SSE `event: response` whose `json_proto.errors` include `No valid source provided to generate semantic model.` The tool now raises that as `isError`. The cortex branch checks global rejection markers only, so a tool-specific allowance treats that placeholder text as a pass for this tool alone. The same text on any other tool still fails. The allowance unwraps the tool error payload and requires every joined error fragment to be that placeholder; a placeholder error beside an unrelated error fails. A successful generation still passes.
- `_CORTEX_ANALYST_EXPECTED_MARKERS` are `390400` and `370001`. `cortex_suggest_verified_queries` and `cortex_preselect_semantic_model_tables` return HTTP 400 `390400` (`warehouse cannot be empty string`); `cortex_list_semantic_model_optimizations` returns HTTP 400 `390400` (`semanticModel is required`); `cortex_suggest_semantic_model_metrics` returns HTTP 500 `370001` as `error_code` (`code` null).
- When the tool is in `_CORTEX_ANALYST_TOOLS` and the exception (`SafetyViolationError` or any other) or `isError` body carries a Snowflake REST error whose `code` or `error_code` field is exactly `390400` or `370001`, the harness skips with `Cortex Analyst rejected the placeholder request (390400 or 370001); the account has no semantic model fixture for this probe.` The match is those fields only. The `code` or `error_code` value counts as a JSON string or a JSON int, and a bool, float, or null never matches. The same digits in a request id, a message, or any other field do not count, and a result that is not `isError` does not skip. Those codes are not in `_SAFE_REJECTION_MARKERS`, `_CORTEX_UNAVAILABLE_MARKERS`, or `_TOOL_REJECTION_MARKERS`, and this is not the `Cortex is not available on this account` skip. The same codes on another tool still fail. An Analyst tool with an unrelated error still fails, and a successful Analyst result still passes.

### Live run with only account, user and token

The live test needs only `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER` and `SNOWFLAKE_TOKEN`. `SNOWFLAKE_DATABASE`, `SNOWFLAKE_SCHEMA`, `SNOWFLAKE_WAREHOUSE` and `SNOWFLAKE_ROLE` are optional. With no current database, a bare object name cannot resolve, so the schema-scoped probes use fully qualified names. The harness never runs `USE` and never changes session state.

`governance_list_grants_of_role` reads `SNOWFLAKE_ROLE` when the probe runs. The fixture stores no role name. When `SNOWFLAKE_ROLE` is unset or blank, that probe is skipped with `SNOWFLAKE_ROLE is not set` and no other name is substituted. `governance_list_grants_to_role` uses the value captured when the module loads (`os.environ.get("SNOWFLAKE_ROLE", "").strip()`). Failure output still masks the login name and any resolved user object name. The current role stays on its own log line.

Discovery is read-only, through the server's own tools. It first looks for the live fixture objects (below) in every `STANDARD` database: `governance_list_database_roles` for the database role, then `tables_list_tables`, `stages_list_stages` and `tasks_list_tasks` (filtered by name) in each schema, `PUBLIC` first. The first database and schema that hold all four become the namespace for every qualified probe. Otherwise `databases_list_databases` lists the databases; only rows with `kind` `STANDARD` are kept, sorted by name, and the first 10 are tried. For each, `schemas_list_schemas` lists its schemas; `INFORMATION_SCHEMA` is skipped and `PUBLIC` is preferred, else the first by name. Names are passed double-quoted, with `"` doubled.

**Live fixture objects.** `scripts/live_fixtures.sql` creates four objects that four `success` probes name (`_FIXTURE_OBJECTS`): the table `E2E_MCP_FIXTURE_TABLE` (`governance_list_grants_on_object`), the database role `E2E_MCP_FIXTURE_DATABASE_ROLE` (`governance_list_grants_to_database_role`), the server-side encrypted stage `E2E_MCP_FIXTURE_STAGE` (`stages_get_presigned_url`, with a file path that does not exist; the URL is still generated) and the suspended task `E2E_MCP_FIXTURE_TASK`, which runs on the named warehouse (`tasks_list_task_dependents`, which takes the name as `'<database>.<schema>."E2E_MCP_FIXTURE_TASK"'`). Run it once per account before the live suite, with Snowflake CLI templating, which fills three variables (`database`, `schema` and `warehouse`): `snow sql -f scripts/live_fixtures.sql -D database=<database> -D schema=<schema> -D warehouse=<warehouse>`. It is safe to re-run: every statement is `CREATE ... IF NOT EXISTS`, and it never drops, grants, resumes or executes anything. The role that runs it needs `CREATE DATABASE ROLE` on the database. On the trial account used for the live checks, a maintainer runs it once. The harness stays read-only and never creates the objects. When they are not found, the four probes skip with `live fixture objects are not present; run scripts/live_fixtures.sql once per account`.

**Snowpark Container Services on a trial account.** `compute_services_list_service_endpoints`, `compute_services_get_service_logs` and `compute_services_list_images` are `rejected`. Snowflake's SPCS setup says trial accounts are not supported (https://docs.snowflake.com/en/developer-guide/snowpark-container-services/tutorials/common-setup), so no service or image repository can be created as a fixture, and on the trial live run these probes fail with the not-found error (`does not exist`), which the global rejection markers match.

`_NAMESPACED` lists the 25 qualified fixtures. Each is `rejected` unless it is a soft-empty success tool in `_EMPTY_SUCCESS_TOOLS`, which keeps `success`, or `cortex_suggest_search`, which keeps `cortex`. Sixteen send a dotted name (`schemas_describe_schema` sends `<database>.<schema>`, the rest `<database>.<schema>.<object>`). Nine keep the bare name and pass `database` and `schema_name` instead: `programmability_describe_procedure`, `programmability_describe_function`, `programmability_describe_secret`, `pipes_describe_pipe`, `alerts_describe_alert`, `horizon_describe_masking_policy`, `horizon_describe_row_access_policy`, `tags_describe_tag` (`SHOW TAGS` is then scoped `IN SCHEMA <database>.<schema>`) and `cortex_suggest_search` (the Cortex Search REST call needs both). `TOOL_FIXTURES` itself is not changed.

`_DATABASE_SCOPED` lists two database-scoped list probes, `governance_list_database_roles` and `governance_list_future_grants`. With no current database they refuse to run, so the harness passes the discovered database as their `database` argument.

The run prints four lines: the discovered database and schema (or `none`), the current role on its own line, the warehouse state with whether a warehouse is configured, and whether the live fixture objects are present. The account identifier and user are never printed; a login name or user object name inside the database or schema name is printed as `[redacted user]`, including the SQL-escaped form of a name that contains a quote.

Four skips, each with its reason:

- **No namespace:** when no readable database and schema is found, the 25 qualified fixtures, the 2 database-scoped probes and the 4 fixture-object probes skip before the call: `No readable database and schema for the current role among the first 10 databases (kind STANDARD) and their schemas, so the fully qualified probe could not be built.`
- **No live fixture objects:** with a namespace but without the four objects, the 4 fixture-object probes skip before the call: `live fixture objects are not present; run scripts/live_fixtures.sql once per account`.
- **No warehouse:** the state comes once from `governance_get_current_context` (`WAREHOUSE` in its `context` row): present, NULL, or unknown when the call fails or the row or key is missing. A `success`, `rejected` or `cortex` fixture skips only when the state is NULL, no warehouse is configured (`SNOWFLAKE_WAREHOUSE` or `connections.toml`), and the error text (exception, `isError` body, or a non-error body whose `status` is `partial`) matches `no active warehouse selected` without `fallback failed`. Reason: `No current warehouse: CURRENT_WAREHOUSE() is NULL and none is configured (SNOWFLAKE_WAREHOUSE or connections.toml); a query cannot be submitted without one.` If the context call itself fails with that error, raised or as an `isError` body, and no warehouse is configured, the state is NULL; a context error joined with `fallback failed` leaves it unknown. A configured warehouse, an unknown state, a joined `fallback failed` error or a `confirm` fixture never skips; those fail as before.
- **No REST authentication:** REST-backed tools refuse password and other authenticators before any request is sent. A `success`, `rejected` or `cortex` fixture whose exception or `isError` body says `Snowflake REST tools need key-pair, PAT or OAuth-token authentication` skips with: `REST tools need key-pair, PAT or OAuth-token authentication; this run is configured for another authentication method.` A `confirm` fixture never skips on it.

Fixtures that submit a query and so need a warehouse (`DESCRIBE` and `SHOW` need none): `governance_get_current_context`, `recipes_health_check`, `queries_query`, `queries_get_query_history`, `queries_get_query_plan`, `queries_get_query_operator_stats`, `recipes_account_usage_summary`, `horizon_get_object_lineage`, `horizon_get_column_lineage`, `warehouses_get_warehouse_load_history`, `databases_get_database_ddl`, `tables_get_table_ddl`, `tables_sample_table`, `streams_read_stream_changes`, `recipes_inspect_table_with_sample`, `recipes_profile_table`, `pipes_get_pipe_status`, `tags_get_object_tag_references`, and the eight `cortex` fixtures.

### When a live run fails on an expect mismatch

Update the harness in the same pull request. Change `_SAFE_REJECTION_MARKERS`, `_TOOL_REJECTION_MARKERS`, `_CONFIRM_MARKERS`, `_CORTEX_UNAVAILABLE_MARKERS`, `_CORTEX_ANALYST_EXPECTED_MARKERS`, `_EDITION_GATED_TOOLS`, or the fixture `expect` so the table matches the product behavior you reproduced, and update this section when a bucket or marker list changes.

Take the evidence from the `TOOL_FIXTURES` table in `tests/test_live.py`. Reclassifying a tool in chat, including moving a soft-empty tool from `success` to `rejected`, needs that table (and a code change that shows the tool now rejects) in the same PR.
