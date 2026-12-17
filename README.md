<!-- mcp-name: io.github.christianclaudio/snowflake -->
# ❄️ mcp-server-snowflake

[![CI](https://github.com/christianclaudio/mcp-server-snowflake/actions/workflows/ci.yml/badge.svg)](https://github.com/christianclaudio/mcp-server-snowflake/actions/workflows/ci.yml)
[![GHCR](https://img.shields.io/badge/ghcr.io-mcp--server--snowflake-blue)](https://github.com/christianclaudio/mcp-server-snowflake/pkgs/container/mcp-server-snowflake)
[![GitHub Release](https://img.shields.io/github/v/release/christianclaudio/mcp-server-snowflake)](https://github.com/christianclaudio/mcp-server-snowflake/releases)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![Coverage](https://img.shields.io/badge/coverage-100%25-brightgreen.svg)](https://github.com/christianclaudio/mcp-server-snowflake)
[![CodeRabbit Reviews](https://img.shields.io/coderabbit/prs/github/christianclaudio/mcp-server-snowflake?labelColor=171717&color=FF570A&label=CodeRabbit+Reviews)](https://coderabbit.ai)

> **Supercharge AI Agents with Native Snowflake Data Cloud & Cortex AI Superpowers!** ⚡  
> An enterprise-grade Model Context Protocol (MCP) server providing **245 tools** across 19 domain modules, dynamic profile switching, zero-config connection resolution, safe SQL execution, virtual warehouse management, object inspection, Horizon data lineage, and Cortex AI integrations straight to your favorite AI assistant.

---

## 🏛️ System Architecture

```mermaid
flowchart TD
    subgraph Clients["AI Clients & Hosts"]
        Claude["Claude Desktop / Claude Code"]
        Antigravity["Antigravity / Gemini CLI"]
        CortexClient["Snowflake Cortex Agent"]
        Cursor["Cursor / VS Code"]
    end

    subgraph Protocol["MCP Protocol Boundary (Spec 2026-07-28)"]
        STDIO["stdio Transport"]
        HTTP["Streamable HTTP Transport"]
    end

    subgraph Server["snowflake-mcp (FastMCP 4)"]
        CLI["CLI & Arg Parser (Allowed Hosts & DNS Rebinding Protection)"]
        Auth["Multi-Auth & Profile Resolver (~/.snowflake/connections.toml / Key-Pair / PAT / SSO)"]
        Registry["Tool Registry (245 Tools across 19 Modules)"]
        Safety["Safety Gates (confirm=True, Read-Only Guard, Row Limits)"]
    end

    subgraph Cloud["Snowflake Data Cloud"]
        SQL["SQL & Transaction Engine"]
        Warehouses["Virtual Warehouses & Scaling"]
        Horizon["Horizon Lineage, Tags & Policies"]
        Cortex["Cortex AI (Search, Complete, Analyst)"]
        SPCS["SPCS Compute Pools & Services"]
        Storage["Stages, Pipes, Streams & Iceberg"]
    end

    Clients --> STDIO & HTTP
    STDIO & HTTP --> CLI
    CLI --> Auth
    Auth --> Registry
    Registry --> Safety
    Safety --> SQL & Warehouses & Horizon & Cortex & SPCS & Storage
```

---

## 🛡️ Enterprise Disclaimers & Safety

> [!IMPORTANT]
> **Community Project Disclaimer**  
> `mcp-server-snowflake` is an independent open-source project licensed under **Apache 2.0**. It is **not** affiliated with, sponsored by, endorsed by, or supported by Snowflake Inc. *"Snowflake"* and *"Cortex"* are trademarks of Snowflake Inc.

> [!WARNING]
> **Safety Guardrails**  
> - **Read-Only Safety Mode:** Set `SNOWFLAKE_MCP_READONLY=1`, pass `--readonly`, or pass `--profile readonly` to block mutating tools. Startup read-only (`SNOWFLAKE_MCP_READONLY=1`, `--readonly`, `--profile readonly`, or `read_only = true` in the startup connection) hides mutating tools and refuses a mutating tool if it is called. On the default flat catalog (every domain, no tool search or Code Mode), `tools/list` then lists the 126 read-only tools; that count applies only to startup read-only. The tool list is fixed for the life of the process, because MCP 2026-07-28 forbids `tools/list` from changing after another request. A later `governance_use_connection` switch to a profile with `read_only = true` keeps the list and refuses mutating tools at call time, and switching away from that connection needs a restart. A single-domain profile lists only that domain's read-only tools, and with tool search or Code Mode, `tools/list` keeps their entry points while the catalog behind them holds only read-only tools. The profile sets the same read-only flag the gate reads. On each new session, read-only mode runs `USE SECONDARY ROLES NONE` before any tool SQL and closes the connection if that pin fails. Write mode does not run that statement. Objects readable only through a secondary role's grants are not visible under `--readonly` until the read-only primary role is granted `SELECT` on them directly. Set `DEFAULT_SECONDARY_ROLES = ()` on the read-only user, or use a dedicated user that holds only that role. Prefer a programmatic access token with `ROLE_RESTRICTION` set to the read-only role so Snowflake evaluates privileges under that role ([programmatic access tokens](https://docs.snowflake.com/en/user-guide/programmatic-access-tokens)). `ROLE_RESTRICTION` does not replace the session pin. See FAQ / Troubleshooting.  
> - **Caller SQL:** `queries_query`, `queries_get_query_plan`, and the `query` arguments of `recipes_warehouse_scale_and_execute` and `recipes_export_query_to_stage` refuse anything that is not one read-only statement, whether or not read-only mode is on. Allowed forms are one `SELECT` (no `INTO`), `SHOW`, `DESCRIBE`/`DESC`, or `EXPLAIN SELECT`. `SYSTEM$` calls are refused except `SYSTEM$TYPEOF` and `SYSTEM$CLUSTERING_INFORMATION`. `IDENTIFIER(...)` in call position and `TABLE(IDENTIFIER(...))` are refused. User-defined functions inside `SELECT` are not inspected.  
> - **Destructive Safety Gates:** Dropping databases, schemas, or tables requires explicit `confirm=True`.  
> - **Object names follow Snowflake's [identifier rules](https://docs.snowflake.com/en/sql-reference/identifiers-syntax):** unquoted names resolve to uppercase (`mydb.public.orders` is `MYDB.PUBLIC.ORDERS`), and a double-quoted part keeps its exact case and may contain `.` (`"My.Db".PUBLIC."Orders"`; write a literal `"` as `""`). Pass an object created with a lowercase or mixed-case quoted name in double quotes. Every object row a `SHOW`-based list tool returns also carries `quoted_name`, its `name` already in double quotes with any `"` doubled (`my_table` gives `"my_table"`), ready to pass back as an object name argument; a row that has a `database_name` and a `schema_name` also carries `quoted_qualified_name`, the full `"database"."schema"."name"`, which names the object from any session database and schema. An unterminated quote, an empty part, or a stray `"` in an unquoted part is refused before any SQL runs.  
> - **Name lookups through `SHOW ... LIKE`:** `warehouses_describe_warehouse`, `governance_describe_role` and `tags_describe_tag` find their object with `SHOW ... LIKE`, which matches case-insensitively and treats `_` and `%` as wildcards, with no documented escape ([SHOW WAREHOUSES](https://docs.snowflake.com/en/sql-reference/sql/show-warehouses)). A name in double quotes, such as a list row's `quoted_name` (or the tag part of `quoted_qualified_name`), is unquoted, sent to `LIKE` as is, and only the row whose name matches it exactly, case-sensitively, is returned; with no exact match the call fails with the usual not-found error rather than returning a near match. An unquoted name keeps the case-insensitive lookup. The `SHOW WAREHOUSES LIKE` fallback of `warehouses_get_warehouse_load_history` matches a quoted name the same way, and fails with the not-found error when no warehouse is left. **Row cap:** because `_` and `%` widen the match, look-alike names count against the limits, in that fallback too, since it matches names the same way (a quoted name exactly and case-sensitively, an unquoted one case-insensitively): only the first `SNOWFLAKE_MAX_ROWS` rows (1,000 by default) are read, and `SHOW` returns at most 10,000 rows ([SHOW WAREHOUSES](https://docs.snowflake.com/en/sql-reference/sql/show-warehouses); [SHOW TAGS](https://docs.snowflake.com/en/sql-reference/sql/show-tags) fails instead when there are more), so with enough look-alikes the target can be cut off and reported as not found. When no database resolves and the rows reach the row cap, a match in another database can be cut off too, so `tags_describe_tag` fails with the ambiguity error instead of returning the first row, even if every row it read comes from one database.  
> - **Query Limits:** Default execution limits prevent context window overflow (`SNOWFLAKE_MAX_ROWS=1000`, `SNOWFLAKE_QUERY_TIMEOUT=120`).

---

## ❓ FAQ / Troubleshooting

### Read-only secondary-roles pin

In read-only mode (`--readonly`, `--profile readonly`, `SNOWFLAKE_MCP_READONLY=1`, or an active `read_only = true` connection), each new session runs `USE SECONDARY ROLES NONE` before any tool SQL. If that pin fails, the server fails closed: the connection is closed and not served. Write mode does not run the statement. Startup read-only also hides mutating tools from `tools/list` and refuses them if called. A switch to a read-only connection later keeps `tools/list` unchanged and refuses mutating tools at call time.

Objects readable only through a secondary role's grants need `SELECT` granted on the primary role (the read-only role) directly. Set `DEFAULT_SECONDARY_ROLES = ()` on the read-only user, or use a dedicated user that holds only that role.

### Empty success vs a rejected missing object

Some describe and lineage tools return an empty success for a missing name. That result is the tool behavior. The live harness records it as `expect: success`. An empty success here is not a harness bug:

- `warehouses_describe_warehouse`
- `governance_describe_role`
- `horizon_get_object_lineage`

`warehouses_describe_warehouse` and `governance_describe_role` run `SHOW ... LIKE` and return `status: success` with empty details when an unquoted name matches nothing; a quoted name with no exact match is the not-found error. `tags_describe_tag` never returns an empty success: a tag with no match, quoted or not, is the not-found error. When no database resolves (for example `schema.tag`, or a bare tag with no database), `SHOW TAGS LIKE` runs with `IN ACCOUNT` — an explicit account scope, since without an `IN` clause the scope depends on the session: in a database context "Objects with the same name are only displayed once if no IN clause is used", and with no database in use it has "the same effect as specifying IN ACCOUNT" ([SHOW TAGS](https://docs.snowflake.com/en/sql-reference/sql/show-tags)) — and rows are filtered to the resolved schema client-side; with no database resolved it fails with an ambiguity error, asking for `database.schema.tag`, when the tag is found in more than one database or when `SHOW TAGS` returns as many rows as the row limit. `horizon_get_object_lineage` returns `status: success` when its `OBJECT_DEPENDENCIES` query succeeds, with empty upstream and downstream lists when the named object is absent.

`horizon_get_column_lineage` returns `status: success` when its `SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY` query succeeds. The query filters on the supplied table and column (`BASE_OBJECTS_ACCESSED`, `DIRECT_OBJECTS_ACCESSED`, and `OBJECTS_MODIFIED`, including `baseSources` and `directSources`), so a missing name yields an empty `access_history_records` list. The view lags up to 3 hours and requires Enterprise Edition (or higher) ([ACCESS_HISTORY](https://docs.snowflake.com/en/sql-reference/account-usage/access_history)). The live harness uses `expect: success` because the call succeeds.

Most other missing-object describe tools still reject: the call is a tool error result (`isError: true`) whose text is the `{"status": "error", "error": ...}` JSON, and the live harness records `expect: rejected`. The fixture table and marker lists are in [TESTING.md](TESTING.md) under **Live e2e expect policy**.

### Programmatic access tokens and `ROLE_RESTRICTION`

Prefer `ROLE_RESTRICTION` on a programmatic access token set to the read-only role, so Snowflake evaluates privileges under that role ([programmatic access tokens](https://docs.snowflake.com/en/user-guide/programmatic-access-tokens)).

`ROLE_RESTRICTION` does not replace the session pin. Read-only mode still runs `USE SECONDARY ROLES NONE` on every new session. Live checks showed an unrestricted programmatic access token can still surface secondary roles until that statement runs.

---

## 🔌 Connection & Multi-Auth Resolution

`mcp-server-snowflake` automatically resolves credentials across all enterprise Snowflake configurations:

1. **Snowflake CLI Inheritance (`~/.snowflake/connections.toml`)**:
   Zero-configuration connection. If you have configured connections via `snow`, the server automatically connects to your default or specified profile (`-c <conn_name>`).
2. **Dynamic Profile Switching**:
   Switch active connection profiles on the fly via `governance_use_connection(connection_name)` and inspect available profiles with `governance_list_connections`.
3. **Programmatic Access Tokens (PAT) / OAuth**:
   Set `token` in connections profile or `SNOWFLAKE_TOKEN`.
4. **RSA Key-Pair JWT Authentication**:
   Set `SNOWFLAKE_PRIVATE_KEY_PATH` (and optional `SNOWFLAKE_PRIVATE_KEY_PASSPHRASE`).
5. **SSO / Browser Authentication**:
   Set `SNOWFLAKE_AUTHENTICATOR=externalbrowser`.
6. **Environment Variables**:
   Standard `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`, `SNOWFLAKE_PASSWORD`, `SNOWFLAKE_WAREHOUSE`, `SNOWFLAKE_DATABASE`, `SNOWFLAKE_SCHEMA`, `SNOWFLAKE_ROLE`.

### Recommended authentication: PAT or key-pair, not a password

For new setups, authenticate with a programmatic access token (PAT) or key-pair authentication instead of a password:

- **PAT:** set `SNOWFLAKE_TOKEN` to the token. If `SNOWFLAKE_AUTHENTICATOR` is unset, the server uses `PROGRAMMATIC_ACCESS_TOKEN`; set `SNOWFLAKE_AUTHENTICATOR=oauth` to present the token as an OAuth token ([programmatic access tokens](https://docs.snowflake.com/en/user-guide/programmatic-access-tokens)). If you switch to a PAT, unset `SNOWFLAKE_PRIVATE_KEY_PATH`, `SNOWFLAKE_PRIVATE_KEY_RAW` and `SNOWFLAKE_PRIVATE_KEY_PASSPHRASE`, and remove `private_key_path`, `private_key_raw` and `private_key_passphrase` from your `connections.toml` profile (the server falls back to them when the variables are unset): REST-backed tools use a configured private key ahead of `SNOWFLAKE_TOKEN`, and SQL connections open `SNOWFLAKE_PRIVATE_KEY_PATH` when it is set and `SNOWFLAKE_PRIVATE_KEY_RAW` is not, so a leftover key path that points to a missing file fails the connection.
- **Key-pair:** set `SNOWFLAKE_PRIVATE_KEY_PATH` to the PEM private key file, or `SNOWFLAKE_PRIVATE_KEY_RAW` to the PEM key itself, plus `SNOWFLAKE_PRIVATE_KEY_PASSPHRASE` if the key is encrypted ([key-pair authentication](https://docs.snowflake.com/en/user-guide/key-pair-auth)).

`SNOWFLAKE_PASSWORD` still works for SQL tools, but it is discouraged. Snowflake is deprecating single-factor password sign-ins: in phase 3, enforced on a rolling basis beginning August 2026; the estimated dates are August 2026 - October 2026, and these dates are subject to change. In this phase, human users cannot authenticate with a password alone, and service users are blocked from password authentication ([planning for the deprecation of single-factor password sign-ins](https://docs.snowflake.com/en/user-guide/security-mfa-rollout)). The phases described in that topic don't apply to reader accounts, trial accounts, or Snowflake Postgres. REST-backed tools already refuse password authentication; they need key-pair, PAT or OAuth-token authentication ([REST authentication](https://docs.snowflake.com/en/developer-guide/snowflake-rest-api/authentication)).

---

## 📦 Installation & Quickstart

```bash
# PyPI publication is pending dispute #11989.
# Install from GitHub
uvx --from git+https://github.com/christianclaudio/mcp-server-snowflake snowflake-mcp

# Or run the GHCR image
docker run -i --rm ghcr.io/christianclaudio/mcp-server-snowflake

# Interactive setup wizard
snowflake-mcp --init

# Run with a specific Snowflake CLI connection profile
snowflake-mcp -c my_connection

# Run in startup read-only mode (lists only read-only tools; a mutating tool is refused if called)
snowflake-mcp -c my_connection --readonly

# List one domain, or only read-only tools
snowflake-mcp --profile cortex
snowflake-mcp --profile readonly
# Startup read-only (`--readonly`, `SNOWFLAKE_MCP_READONLY=1`, `--profile readonly`) hides mutating tools,
# refuses them if called, and pins USE SECONDARY ROLES NONE on each session. A later switch to a read_only connection keeps the list and refuses writes at call time.
# Set DEFAULT_SECONDARY_ROLES = () on that user, or use a dedicated user that holds only the read-only role.

# Opt in to tool search instead of the flat 245-tool tools/list.
# Search attaches on every profile, including a single domain and readonly,
# because some hosts only surface search_tools and call_tool.
snowflake-mcp --enable-tool-search
snowflake-mcp --enable-tool-search --tool-search-backend bm25
# SNOWFLAKE_MCP_ENABLE_TOOL_SEARCH=1
# SNOWFLAKE_MCP_TOOL_SEARCH_BACKEND=regex   # or bm25

# Opt in to Code Mode on the full profile only. Mutually exclusive with tool search.
# Install the extra (mcp-server-snowflake[code-mode]) first. Without the sandbox
# package the server logs a warning and keeps the flat catalog.
snowflake-mcp --enable-code-mode
# SNOWFLAKE_MCP_ENABLE_CODE_MODE=1

# Build a local image (the published image is ghcr.io/christianclaudio/mcp-server-snowflake)
docker build -t mcp-server-snowflake .
docker run -i --rm mcp-server-snowflake
```

---

## 🛠️ Complete Tool Suite (245 Enterprise Tools)

| Domain Suite | Count | Key Tools |
|---|---|---|
| **1. SQL Queries & Transactions** | 9 | `queries_query`, `queries_execute_dml`, `queries_cancel_query`, `queries_get_query_history`, `queries_get_query_plan`, `queries_get_query_operator_stats`, `queries_begin_transaction`, `queries_commit_transaction`, `queries_rollback_transaction` |
| **2. Databases & Clones** | 14 | `databases_list_databases`, `databases_describe_database`, `databases_create_database`, `databases_drop_database`, `databases_clone_database`, `databases_undrop_database`, `databases_get_database_ddl`, `databases_list_replication_databases`, `databases_enable_database_replication`, `databases_disable_database_replication`, `databases_enable_database_failover`, `databases_disable_database_failover`, `databases_refresh_database`, `databases_promote_database` |
| **3. Schemas & Clones** | 6 | `schemas_list_schemas`, `schemas_describe_schema`, `schemas_create_schema`, `schemas_drop_schema`, `schemas_clone_schema`, `schemas_undrop_schema` |
| **4. Tables, Views & Partitions** | 13 | `tables_list_tables`, `tables_list_views`, `tables_describe_table`, `tables_get_table_ddl`, `tables_sample_table`, `tables_create_table`, `tables_drop_table`, `tables_undrop_table`, `tables_truncate_table`, `tables_clone_table`, `tables_create_view`, `tables_describe_view`, `tables_drop_view` |
| **5. Virtual Warehouses & Scaling** | 8 | `warehouses_list_warehouses`, `warehouses_describe_warehouse`, `warehouses_create_warehouse`, `warehouses_drop_warehouse`, `warehouses_resume_warehouse`, `warehouses_suspend_warehouse`, `warehouses_resize_warehouse`, `warehouses_get_warehouse_load_history` |
| **6. Stages & File Operations** | 7 | `stages_list_stages`, `stages_describe_stage`, `stages_create_stage`, `stages_drop_stage`, `stages_list_stage_files`, `stages_remove_stage_file`, `stages_get_presigned_url` |
| **7. Tasks & DAG Pipelines** | 10 | `tasks_list_tasks`, `tasks_describe_task`, `tasks_create_task`, `tasks_drop_task`, `tasks_resume_task`, `tasks_suspend_task`, `tasks_execute_task`, `tasks_list_task_dependents`, `tasks_list_current_task_graphs`, `tasks_list_complete_task_graphs` |
| **8. Streams & Change Data Capture** | 5 | `streams_list_streams`, `streams_describe_stream`, `streams_create_stream`, `streams_drop_stream`, `streams_read_stream_changes` |
| **9. Dynamic & Iceberg Tables** | 13 | `dynamic_tables_list_dynamic_tables`, `dynamic_tables_describe_dynamic_table`, `dynamic_tables_refresh_dynamic_table`, `dynamic_tables_resume_dynamic_table`, `dynamic_tables_suspend_dynamic_table`, `dynamic_tables_list_iceberg_tables`, `dynamic_tables_describe_iceberg_table`, `dynamic_tables_list_external_volumes`, `dynamic_tables_list_catalog_integrations`, `dynamic_tables_create_iceberg_table`, `dynamic_tables_create_iceberg_table_from_catalog`, `dynamic_tables_refresh_iceberg_table`, `dynamic_tables_convert_iceberg_table_to_managed` |
| **10. Snowpipe & Ingestion** | 5 | `pipes_list_pipes`, `pipes_describe_pipe`, `pipes_create_pipe`, `pipes_drop_pipe`, `pipes_get_pipe_status` |
| **11. Alerts & Notifications** | 6 | `alerts_list_alerts`, `alerts_describe_alert`, `alerts_create_alert`, `alerts_drop_alert`, `alerts_resume_alert`, `alerts_suspend_alert` |
| **12. Governance, RBAC & Users** | 36 | `governance_get_current_context`, `governance_list_connections`, `governance_use_connection`, `governance_list_roles`, `governance_describe_role`, `governance_create_role`, `governance_drop_role`, `governance_list_users`, `governance_describe_user`, `governance_create_user`, `governance_list_grants_to_role`, `governance_list_grants_to_user`, `governance_grant_privileges`, `governance_revoke_privileges`, `governance_grant_future_privileges`, `governance_revoke_future_privileges`, `governance_list_future_grants`, `governance_list_grants_to_database_role`, `governance_list_grants_of_role`, `governance_list_grants_on_object`, `governance_list_database_roles`, `governance_create_database_role`, `governance_drop_database_role`, `governance_grant_database_role`, `governance_revoke_database_role`, `governance_grant_role_to_user`, `governance_revoke_role_from_user`, `governance_alter_user`, `governance_drop_user`, `governance_list_accounts`, `governance_create_account`, `governance_drop_account`, `governance_undrop_account`, `governance_list_managed_accounts`, `governance_create_managed_account`, `governance_drop_managed_account` |
| **13. Network & Password Policies** | 6 | `network_list_network_policies`, `network_describe_network_policy`, `network_list_network_rules`, `network_describe_network_rule`, `network_list_password_policies`, `network_describe_password_policy` |
| **14. SPCS, Notebooks & Streamlit** | 33 | `compute_services_list_streamlits`, `compute_services_describe_streamlit`, `compute_services_list_compute_pools`, `compute_services_describe_compute_pool`, `compute_services_resume_compute_pool`, `compute_services_suspend_compute_pool`, `compute_services_list_services`, `compute_services_list_image_repositories`, `compute_services_describe_service`, `compute_services_create_service`, `compute_services_alter_service`, `compute_services_suspend_service`, `compute_services_resume_service`, `compute_services_drop_service`, `compute_services_execute_job_service`, `compute_services_list_service_endpoints`, `compute_services_get_service_logs`, `compute_services_list_images`, `compute_services_add_streamlit_live_version`, `compute_services_commit_streamlit_version`, `compute_services_abort_streamlit_live_version`, `compute_services_pull_streamlit_from_git`, `compute_services_push_streamlit_to_git`, `compute_services_list_notebooks`, `compute_services_describe_notebook`, `compute_services_create_notebook`, `compute_services_execute_notebook`, `compute_services_drop_notebook`, `compute_services_add_notebook_live_version`, `compute_services_commit_notebook_version`, `compute_services_list_notebook_projects`, `compute_services_create_notebook_project`, `compute_services_execute_notebook_project` |
| **15. Object Tags & Classifications** | 6 | `tags_list_tags`, `tags_describe_tag`, `tags_get_object_tag_references`, `tags_set_object_tag`, `tags_unset_object_tag`, `tags_list_tag_assignments` |
| **16. Horizon Lineage & Governance** | 6 | `horizon_get_object_lineage`, `horizon_get_column_lineage`, `horizon_list_masking_policies`, `horizon_describe_masking_policy`, `horizon_list_row_access_policies`, `horizon_describe_row_access_policy` |
| **17. Programmability, UDFs & Secrets** | 27 | `programmability_list_procedures`, `programmability_describe_procedure`, `programmability_list_functions`, `programmability_describe_function`, `programmability_list_secrets`, `programmability_describe_secret`, `programmability_list_sequences`, `programmability_list_integrations`, `programmability_list_event_tables`, `programmability_list_notification_integrations`, `programmability_list_code_bundles`, `programmability_create_code_bundle`, `programmability_execute_code_bundle`, `programmability_list_code_bundle_executions`, `programmability_get_code_bundle_execution`, `programmability_cancel_code_bundle_execution`, `programmability_list_artifact_repositories`, `programmability_describe_artifact_repository`, `programmability_create_artifact_repository`, `programmability_drop_artifact_repository`, `programmability_create_sequence`, `programmability_drop_sequence`, `programmability_create_function`, `programmability_invoke_function`, `programmability_drop_function`, `programmability_create_api_integration`, `programmability_describe_api_integration` |
| **18. Cortex AI & NLP Extensions** | 27 | `cortex_complete`, `cortex_summarize`, `cortex_sentiment`, `cortex_extract_answer`, `cortex_translate`, `cortex_search`, `cortex_embed_text_768`, `cortex_analyst_query`, `cortex_run_agent`, `cortex_list_agents`, `cortex_list_search_services`, `cortex_describe_search_service`, `cortex_create_search_service`, `cortex_suspend_search_service`, `cortex_resume_search_service`, `cortex_drop_search_service`, `cortex_suggest_search`, `cortex_list_models`, `cortex_chat_completion`, `cortex_message_completion`, `cortex_generate_response`, `cortex_suggest_verified_queries`, `cortex_generate_semantic_model`, `cortex_preselect_semantic_model_tables`, `cortex_suggest_semantic_model_metrics`, `cortex_list_semantic_model_optimizations`, `cortex_get_semantic_model_optimization` |
| **19. Composite Agent Workflows** | 8 | `recipes_health_check`, `recipes_inspect_table_with_sample`, `recipes_profile_table`, `recipes_warehouse_scale_and_execute`, `recipes_clone_table_recipe`, `recipes_export_query_to_stage`, `recipes_account_usage_summary`, `recipes_discover_schema_lineage` |

### Interactive view for `queries_query`

Clients that advertise the MCP Apps extension (`io.modelcontextprotocol/ui`) and list `text/html;profile=mcp-app` in its `mimeTypes` get an interactive view of `queries_query`: a sortable table of the returned rows, and a bar chart above the table when the result has exactly two columns, one label column and one numeric column, and at least one row.

Clients that do not advertise that extension, and clients that advertise it without `text/html;profile=mcp-app`, get the same text and the same structured result as before. A handshake before 2026-07-28 does not repeat extension settings on each request. When that handshake's session capabilities still list `text/html;profile=mcp-app`, the view is returned; when they do not, the result stays the plain one. Apps clients get those same result fields in the structured result, with the view beside them. The structured result also carries a Prefab `state` object: `q_rows` is a view-only copy of the rows under synthetic keys `c0`, `c1`, … (a dict or list cell is a JSON string), and `q_h0`, `q_h1`, … are the real column names. The table rows, each header, the chart data, and the chart series label are a single `{{ }}` reference to that state, so the renderer returns the value instead of treating cell text as a template or a dotted name as a path.

The renderer is bundled and served by this server, so the UI resource declares no external domains. The bundled page is 7,062,377 bytes. `PREFAB_RENDERER_URL`, when set, overrides bundled delivery and adds that origin to the resource content security policy. An empty `PREFAB_BUNDLED_RENDERER` also selects CDN delivery; this server sets bundled delivery only when that variable is unset.

That page is one `resources/read` result. Over stdio the read is a normal message. Over streamable HTTP, the MCP Python client (mcp 2.3.0) buffers each server-sent event and stops at 1 MiB (`DEFAULT_MAX_SSE_EVENT_SIZE` in `mcp/client/streamable_http.py`). That limit is passed into the event source at lines 240, 289, 482, and 567. httpx2 2.12.0's default is `DEFAULT_MAX_EVENT_SIZE_BYTES` in `httpx2/_config.py`. The `SSE stream failed` message is at lines 315, 505, and 600 of `mcp/client/streamable_http.py`. `fastmcp dev apps` reads the renderer with that default (`fastmcp/cli/apps_dev.py`, `_read_mcp_resource`) and, when the read fails, answers the iframe with HTTP 502. No server setting raises the client's buffer. A FastMCP client config can set `max_sse_event_size` (`fastmcp/mcp_config.py`); `None` removes the limit. `fastmcp dev apps` does not take that setting.

---

## 🔌 Integration Guides for AI Assistants & IDEs

`mcp-server-snowflake` works seamlessly with all major AI assistants, IDEs, and CLI tools via standard `stdio` or `streamable-http`.

<details open>
<summary><b>🧡 Claude Desktop & Claude Code</b></summary>

Add to `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or `%APPDATA%\Claude\claude_desktop_config.json` (Windows):

```json
{
  "mcpServers": {
    "snowflake": {
      "command": "snowflake-mcp",
      "args": ["-c", "my_connection"],
      "env": {
        "SNOWFLAKE_DEFAULT_CONNECTION_NAME": "my_connection"
      }
    }
  }
}
```

For **Claude Code CLI**:
```bash
claude mcp add snowflake -- snowflake-mcp -c my_connection
```
</details>

<details>
<summary><b>♊ Google Antigravity & Gemini CLI</b></summary>

Add to `.agents/mcp_config.json` (or global `~/.gemini/config/mcp_config.json`):

```json
{
  "mcpServers": {
    "snowflake": {
      "command": "snowflake-mcp",
      "args": ["-c", "my_connection"],
      "env": {
        "SNOWFLAKE_DEFAULT_CONNECTION_NAME": "my_connection"
      }
    }
  }
}
```
</details>

<details>
<summary><b>❄️ Snowflake Cortex Agent</b></summary>

Add to `~/.snowflake/cortex/mcp.json`:

```json
{
  "mcpServers": {
    "snowflake": {
      "command": "snowflake-mcp",
      "args": ["-c", "my_connection"]
    }
  }
}
```
</details>

<details>
<summary><b>💻 Cursor & Windsurf</b></summary>

Add to `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "snowflake": {
      "command": "snowflake-mcp",
      "args": ["-c", "my_connection"]
    }
  }
}
```
</details>

<details>
<summary><b>⚡ VS Code (Cline, Roo Code, GitHub Copilot Agent Mode)</b></summary>

Add to `cline_mcp_settings.json`:

```json
{
  "mcpServers": {
    "snowflake": {
      "command": "snowflake-mcp",
      "args": ["-c", "my_connection"]
    }
  }
}
```
</details>

<details>
<summary><b>🌐 Streamable HTTP Transport</b></summary>

Launch `snowflake-mcp` as a long-running Streamable HTTP service:

```bash
snowflake-mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

Connect your HTTP client or proxy to endpoint `http://127.0.0.1:8000/mcp`.

**HTTP authentication.** Set `SNOWFLAKE_MCP_AUTH_TOKEN` to require `Authorization: Bearer <token>` on every HTTP request; a missing or wrong token gets `401`. The token is stripped, and a blank value counts as unset. It is attached when the server is built, so `snowflake-mcp`, `fastmcp run` and an ASGI host mounting `mcp.http_app()` all enforce it when it is set. stdio never uses it.

With no token, `snowflake-mcp` still starts an HTTP bind to `127.0.0.1`, `::1` or `localhost`, unauthenticated, and logs a warning. A tokenless bind to any other host exits with code 2. Set the token, bind to localhost, or set `SNOWFLAKE_MCP_ALLOW_UNAUTHENTICATED_BIND` to `1`, `true`, `yes` or `on` to accept an unauthenticated public bind (any other value refuses). Other entry points get the token but not the localhost check: `fastmcp run` and `http_app()` do not go through `snowflake-mcp`'s `main()`, so a bind to `0.0.0.0` with no token there is not refused and serves without authentication. The host or its process manager owns the bind address, so set `SNOWFLAKE_MCP_AUTH_TOKEN` there.

To serve the image over HTTP, pass credentials and the token from your environment or an env file, never on the command line:

```bash
# export SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_TOKEN and SNOWFLAKE_MCP_AUTH_TOKEN first, or use --env-file .env
docker run --rm -p 8000:8000 \
  -e SNOWFLAKE_ACCOUNT -e SNOWFLAKE_USER -e SNOWFLAKE_TOKEN -e SNOWFLAKE_MCP_AUTH_TOKEN \
  ghcr.io/christianclaudio/mcp-server-snowflake \
  --transport streamable-http --host 0.0.0.0 --allowed-host mcp.example.com
```

Replace `mcp.example.com` with the host name clients use to reach the server.

**Known limits.**
* Only `snowflake-mcp` refuses a tokenless public bind (exit code 2). `fastmcp run` and `mcp.http_app()` enforce the token when it is set but do not refuse a tokenless public bind.
* A token changed after the server is built is not picked up; restart the server.
* In the default (stateful) HTTP mode, a session idle for 30 minutes expires: its next request gets HTTP 404 and the client must start a new session. Change this with FastMCP's `session_idle_timeout` (on `http_app()`) or `FASTMCP_HTTP_SESSION_IDLE_TIMEOUT` (seconds, or `none` to never expire); see the [FastMCP 4.1.0 release](https://github.com/PrefectHQ/fastmcp/releases/tag/v4.1.0) and [#5229](https://github.com/PrefectHQ/fastmcp/pull/5229).
* Streamable HTTP rejects a request body larger than 4 MiB (`MAX_REQUEST_BODY_SIZE` in `server.py`, in bytes) with HTTP 413 before any tool runs; `http_app(max_request_body_size=...)` overrides it per app. The cap applies to `streamable-http` only: the legacy `sse` transport keeps the MCP SDK's own fixed 4 MiB limit. Needs FastMCP 4.2.7 or later.
</details>

---

## 🧪 Verification Runbook

All changes are strictly verified with automated safety and contract gates before release:

```bash
# 1. Format and lint checks
uv run ruff check .
uv run ruff format --check .

# 2. Strict static typing
uv run mypy src/

# 3. Unit and mocked test suite
uv run pytest

# 4. Tool contract verification (builds the server; 245 tools)
uv run python scripts/check_tool_contract.py

# 5. MCP protocol conformance suite (Spec 2026-07-28)
./scripts/check_conformance.sh

# 6. Release notes preview since the last tag (needs full history and tags)
python3 scripts/release_notes.py
```

---

## 📜 License

[Apache 2.0](LICENSE). Copyright (c) 2026 Christian Claudio.
