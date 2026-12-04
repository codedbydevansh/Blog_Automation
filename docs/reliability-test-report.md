# Reliability Test Report

Generated 2026-12-04 16:04 UTC by `python tests/reliability_harness.py`.

The scenarios run the real runner, pipeline, validation, WordPress client, quality evaluator and execution logger. Google Sheets, the WordPress REST API, the LLM and Discord are replaced by in-memory fakes that inject the failures listed below, so no network calls are made and no real drafts are created.

## Summary

| Measure | Result |
|---|---|
| Scenarios passed | **32 / 32** |
| Failure / edge-case scenarios | 30 |
| Executions run | **80** |
| Unique execution IDs | 80 |
| Execution outcomes | COMPLETED: 30, FAILED: 40, INTERRUPTED: 1, RETRY_REQUIRED: 9 |
| Checks passed | 221 / 221 |
| Total simulated LLM cost logged | $0.1645 |

## Acceptance criteria

| Criterion | Evidence |
|---|---|
| Failed jobs are visible and identifiable | validation_*, retries_exhausted, wp_auth_error_permanent: FAILED in column D, error in J, Request ID in O, Execution_Log row, Discord alert |
| Retry works without duplicate content | llm_failures_across_runs, wp_down_across_runs, process_crash_after_draft, manual_retry_same_row, state_lost_recovery + the one-post / one-card invariants |
| Every request has a unique execution ID | invariant checked in every scenario; batch_of_five |
| API costs and execution times are recorded | happy_path, wp_down_across_runs; cost/tokens/duration columns below |
| Discord alerts contain useful error details | llm_auth_error_permanent, wp_auth_error_permanent, retries_exhausted, validation_missing_tone_audience |
| One failed request does not interrupt others | failure_isolated_in_batch, alert_outage_does_not_block, sheet_write_failure_recovers |
| At least 20 test executions, including failures | 80 executions across 32 scenarios, 30 of them failure scenarios |

## Scenarios

| # | Scenario | Category | What it proves | Executions | Result |
|---|---|---|---|---|---|
| 1 | `happy_path` | success | One valid request goes NEW -> COMPLETED with a draft, audit record and approval card. | COMPLETED | ✅ pass |
| 2 | `batch_of_five` | success | Five valid requests in one batch all complete with unique request and execution IDs. | COMPLETED → COMPLETED → COMPLETED → COMPLETED → COMPLETED | ✅ pass |
| 3 | `validation_empty_title` | validation | A row with audience/tone but no title is FAILED before any LLM call. | FAILED | ✅ pass |
| 4 | `validation_missing_tone_audience` | validation | Missing tone and audience are both reported in one alert. | FAILED | ✅ pass |
| 5 | `validation_missing_keywords` | validation | A request without keywords is rejected. | FAILED | ✅ pass |
| 6 | `validation_website` | validation | Missing website and a website that is not the configured WordPress site are rejected. | FAILED → FAILED | ✅ pass |
| 7 | `validation_bad_source_url` | validation | A source URL that is not http(s) is rejected. | FAILED | ✅ pass |
| 8 | `duplicate_rows_same_batch` | duplicate | Two identical rows: the first completes, the second is flagged as a duplicate. | COMPLETED → FAILED | ✅ pass |
| 9 | `duplicate_of_finished_request` | duplicate | Re-adding a finished request (its row deleted) is detected from stored request state. | COMPLETED → FAILED | ✅ pass |
| 10 | `llm_timeout_recovers_in_run` | llm_failure | LLM times out once; the in-run retry succeeds in the same execution. | COMPLETED | ✅ pass |
| 11 | `llm_failures_across_runs` | llm_failure | LLM fails twice in run 1 (RETRY_REQUIRED + alert); run 2 completes on the same row and request ID. | RETRY_REQUIRED → COMPLETED | ✅ pass |
| 12 | `llm_auth_error_permanent` | llm_failure | An LLM 401 is permanent: FAILED at once, alert with auth guidance and a Retry button. | FAILED | ✅ pass |
| 13 | `llm_invalid_output_recovers` | llm_failure | Model returns invalid JSON once (pydantic ValidationError); regenerated in the same run. | COMPLETED | ✅ pass |
| 14 | `wp_response_lost_after_create` | wordpress_failure | WordPress creates the post but the response times out; the retry finds it by marker, no duplicate. | COMPLETED | ✅ pass |
| 15 | `wp_server_errors_recover` | wordpress_failure | WordPress returns 500 then 503, then succeeds within the in-call retry. | COMPLETED | ✅ pass |
| 16 | `wp_down_across_runs` | wordpress_failure | WordPress is down for a whole run; the next run reuses the generated content (no second LLM run). | RETRY_REQUIRED → COMPLETED | ✅ pass |
| 17 | `wp_auth_error_permanent` | wordpress_failure | WordPress 401 is permanent: FAILED with the error details in the alert. | FAILED | ✅ pass |
| 18 | `process_crash_after_draft` | service_failure | The Python process dies after the draft exists; the next run resumes without a second draft or generation. | INTERRUPTED → COMPLETED | ✅ pass |
| 19 | `discord_ack_lost` | service_failure | The approval card is posted but the connection drops; the retry detects it, no second card. | COMPLETED | ✅ pass |
| 20 | `retries_exhausted` | retry | A request that fails every time goes RETRY_REQUIRED twice, then FAILED with a manual-intervention alert. | RETRY_REQUIRED → RETRY_REQUIRED → FAILED | ✅ pass |
| 21 | `manual_retry_same_row` | retry | After retries are exhausted, a person sets RETRY: same row and request ID, fresh attempt budget, no duplicates. | RETRY_REQUIRED → FAILED → COMPLETED | ✅ pass |
| 22 | `failure_isolated_in_batch` | isolation | Row 3 hits a permanent WordPress error; rows 2, 4 and 5 still complete. | COMPLETED → FAILED → COMPLETED → COMPLETED | ✅ pass |
| 23 | `stale_processing_resumed` | service_failure | A row left in PROCESSING with saved content is resumed without regenerating. | RETRY_REQUIRED → COMPLETED | ✅ pass |
| 24 | `alert_outage_does_not_block` | isolation | Discord alerts are down: failures are still recorded and the batch continues. | FAILED → COMPLETED | ✅ pass |
| 25 | `sheet_write_failure_recovers` | service_failure | A Google Sheets outage mid-request fails only that request; the next run finishes it from checkpoints. | RETRY_REQUIRED → COMPLETED → COMPLETED | ✅ pass |
| 26 | `fixed_row_manual_retry` | retry | A row FAILED for a missing tone is fixed by a person and retried on the same row. | FAILED → COMPLETED | ✅ pass |
| 27 | `state_lost_recovery` | idempotency | Local checkpoints are wiped after a crash; the WordPress marker, deterministic approval ID and card check still prevent duplicates. | RETRY_REQUIRED → COMPLETED | ✅ pass |
| 28 | `copied_row_request_id` | duplicate | A row copied together with its Request ID is refused instead of sharing the request. | COMPLETED → FAILED | ✅ pass |
| 29 | `planted_marker_ignored` | security | Another WordPress author plants a post carrying the request's marker; the agent ignores it and creates its own draft. | RETRY_REQUIRED → COMPLETED | ✅ pass |
| 30 | `rerun_keeps_approval_decision` | security | Typing RETRY on a COMPLETED, already-published row does not reset its approval status or repeat any step. | COMPLETED → COMPLETED | ✅ pass |
| 31 | `alert_flood_capped` | security | Twenty invalid rows post at most the per-run alert limit plus one summary, and every row is still marked FAILED. | FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED | ✅ pass |
| 32 | `oversized_and_malformed_cells` | security | Oversized cells and malformed URLs are rejected as validation errors, not crashes. | FAILED → FAILED → FAILED → FAILED | ✅ pass |

<details><summary>Every check</summary>

**happy_path**
- ✅ status COMPLETED
- ✅ sheet status COMPLETED
- ✅ approval status set
- ✅ request id written to sheet
- ✅ one draft, one audit, one card
- ✅ cost, tokens and model recorded
- ✅ social posts written to the row
- ✅ no failure alerts
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**batch_of_five**
- ✅ 5 COMPLETED
- ✅ 5 unique request IDs
- ✅ 5 unique execution IDs
- ✅ 5 drafts, 5 cards
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**validation_empty_title**
- ✅ FAILED with kind validation
- ✅ no LLM call, no draft
- ✅ manual-intervention alert sent
- ✅ alert names the empty title
- ✅ failed request is identifiable by request id
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**validation_missing_tone_audience**
- ✅ FAILED
- ✅ both fields listed
- ✅ alert tells the person how to retry
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**validation_missing_keywords**
- ✅ FAILED: keywords required
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**validation_website**
- ✅ missing website rejected
- ✅ mismatched website rejected
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**validation_bad_source_url**
- ✅ bad source URL rejected
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**duplicate_rows_same_batch**
- ✅ first row completes
- ✅ second row FAILED as duplicate of row 2
- ✅ only one draft created
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**duplicate_of_finished_request**
- ✅ duplicate of stored request
- ✅ still one draft
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**llm_timeout_recovers_in_run**
- ✅ completed after 2 generation calls
- ✅ failed call counted in usage (1 failed + 2 successful)
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**llm_failures_across_runs**
- ✅ run 1 RETRY_REQUIRED
- ✅ retry alert sent
- ✅ no Retry button while automatic retries remain
- ✅ run 2 completes, same request id, attempt 2
- ✅ trigger auto_retry
- ✅ no new sheet row, one draft
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**llm_auth_error_permanent**
- ✅ FAILED without retrying
- ✅ guidance names the credential
- ✅ Retry button attached
- ✅ API key redacted from alert and log
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**llm_invalid_output_recovers**
- ✅ completed after regenerating
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**wp_response_lost_after_create**
- ✅ completed
- ✅ exactly one post; no second create call
- ✅ draft recovered by marker
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**wp_server_errors_recover**
- ✅ completed on 3rd create call, one post
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**wp_down_across_runs**
- ✅ run 1 RETRY_REQUIRED at wordpress_draft
- ✅ social posts already saved after run 1
- ✅ run 2 completes from the content checkpoint
- ✅ LLM called once in total; run 2 cost nothing
- ✅ one post
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**wp_auth_error_permanent**
- ✅ FAILED after one call
- ✅ alert shows HTTP 401 and what to check
- ✅ alert names the failed stage
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**process_crash_after_draft**
- ✅ row left in WP_DRAFT_CREATED
- ✅ resumed and completed
- ✅ one draft, one generation, one card
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**discord_ack_lost**
- ✅ one card after 2 attempts
- ✅ second attempt saw the card already posted
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**retries_exhausted**
- ✅ statuses ['RETRY_REQUIRED', 'RETRY_REQUIRED', 'FAILED']
- ✅ final alert: manual intervention, attempt 3 of 3
- ✅ Retry button attached
- ✅ FAILED row is not retried automatically
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**manual_retry_same_row**
- ✅ FAILED after 2 attempts
- ✅ completed, same id, attempt reset
- ✅ no new row, one draft, one card
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**failure_isolated_in_batch**
- ✅ statuses ['COMPLETED', 'FAILED', 'COMPLETED', 'COMPLETED']
- ✅ three drafts
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**stale_processing_resumed**
- ✅ resumed from checkpoint
- ✅ content generated once
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**alert_outage_does_not_block**
- ✅ failure recorded, alert marked undelivered
- ✅ next row completes
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**sheet_write_failure_recovers**
- ✅ row 2 RETRY_REQUIRED (network)
- ✅ row 3 unaffected
- ✅ row 2 completes without regenerating
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**fixed_row_manual_retry**
- ✅ same request completes after the fix
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**state_lost_recovery**
- ✅ run 1 fails at the card
- ✅ run 2 completes; attempt count kept from the sheet
- ✅ one draft, one audit record
- ✅ one card
- ✅ recovered by marker and audit lookup
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**copied_row_request_id**
- ✅ copied request id refused
- ✅ original request's state untouched
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**planted_marker_ignored**
- ✅ request completes
- ✅ planted posts were not reused
- ✅ approval card points at the agent's own draft
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**rerun_keeps_approval_decision**
- ✅ PUBLISHED kept
- ✅ nothing repeated
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**alert_flood_capped**
- ✅ all 20 FAILED
- ✅ 5 alerts + 1 summary posted (got 6)
- ✅ summary alert last
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

**oversized_and_malformed_cells**
- ✅ all validation failures: [('FAILED', 'validation'), ('FAILED', 'validation'), ('FAILED', 'validation'), ('FAILED', 'validation')]
- ✅ no LLM spend
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request

</details>

## Execution log

Every execution the scenarios produced (raw records with tracebacks: [reliability-executions.jsonl](test-evidence/reliability-executions.jsonl)).

| Scenario | Execution ID | Request ID | Row | Trigger | Attempt | Status | Stage reached | Error | Reused | Tokens | Cost | Duration |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| happy_path | `exe_0e2065ec3a36` | `req_b49433cf577a` | 2 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.04s |
| batch_of_five | `exe_77a9c853a692` | `req_933288de3eaf` | 2 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.05s |
| batch_of_five | `exe_0b4451840e36` | `req_844620bb77dc` | 3 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.05s |
| batch_of_five | `exe_b69e424de0d2` | `req_c5bd7f3b6469` | 4 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.06s |
| batch_of_five | `exe_28ee87bec8d4` | `req_948461b485b1` | 5 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.06s |
| batch_of_five | `exe_8dd540c64a02` | `req_3c40026cda8e` | 6 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.07s |
| validation_empty_title | `exe_144639b58ee1` | `req_3d6bfdd23e7f` | 2 | new | 1 | FAILED | validation | validation: Blog title (column A) cannot be empty. |  | 0 | $0.0000 | 0.01s |
| validation_missing_tone_audience | `exe_a44e28047068` | `req_e49ae62f2ee5` | 2 | new | 1 | FAILED | validation | validation: Audience (column B) must be provided. Tone (column C) must be provided |  | 0 | $0.0000 | 0.01s |
| validation_missing_keywords | `exe_874e16163dc4` | `req_b7d4f07c5387` | 2 | new | 1 | FAILED | validation | validation: At least one keyword (column M, comma-separated) must be provided. |  | 0 | $0.0000 | 0.01s |
| validation_website | `exe_cb3fc04e2e4e` | `req_48705066a5a0` | 2 | new | 1 | FAILED | validation | validation: Website (column N) must be provided. |  | 0 | $0.0000 | 0.00s |
| validation_website | `exe_b0f0e242a49c` | `req_198e590126d5` | 3 | new | 1 | FAILED | validation | validation: Website other-site.org does not match the configured WordPress site bl |  | 0 | $0.0000 | 0.00s |
| validation_bad_source_url | `exe_8756380a7a91` | `req_f6217db13a71` | 2 | new | 1 | FAILED | validation | validation: Source URL (column K) 'javascript:alert(1)' is not an http(s) URL. |  | 0 | $0.0000 | 0.01s |
| duplicate_rows_same_batch | `exe_f94270438eba` | `req_c4eae25d235c` | 2 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.04s |
| duplicate_rows_same_batch | `exe_a7dc720fc886` | `req_bd446e4babe8` | 3 | new | 1 | FAILED | validation | duplicate: Duplicate of row 2 (req_c4eae25d235c): same title, audience, tone, key |  | 0 | $0.0000 | 0.00s |
| duplicate_of_finished_request | `exe_17709fe87e25` | `req_8245eb60db0b` | 2 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.04s |
| duplicate_of_finished_request | `exe_8781497efbb2` | `req_de011c2c82ca` | 3 | new | 1 | FAILED | validation | duplicate: Duplicate of request req_8245eb60db0b (row 2), which already has WordP |  | 0 | $0.0000 | 0.02s |
| llm_timeout_recovers_in_run | `exe_6e67612a6e5d` | `req_c38466f1da0a` | 2 | new | 1 | COMPLETED | complete |  |  | 5580 | $0.0053 | 0.04s |
| llm_failures_across_runs | `exe_3714c65b275d` | `req_babf183215d9` | 2 | new | 1 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.01s |
| llm_failures_across_runs | `exe_da5dc0f62425` | `req_babf183215d9` | 2 | auto_retry | 2 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.05s |
| llm_auth_error_permanent | `exe_f9a4e6430738` | `req_788034c24d8d` | 2 | new | 1 | FAILED | content_generation | auth: OpenRouter HTTP 401: {"error":"invalid api key sk-***"} |  | 900 | $0.0003 | 0.01s |
| llm_invalid_output_recovers | `exe_51a59e70c48e` | `req_35ae0161f3b9` | 2 | new | 1 | COMPLETED | complete |  |  | 5580 | $0.0053 | 0.04s |
| wp_response_lost_after_create | `exe_50dd069e23d0` | `req_f7c77f7a4569` | 2 | new | 1 | COMPLETED | complete |  | wordpress_draft(found by marker) | 4680 | $0.0050 | 0.04s |
| wp_server_errors_recover | `exe_45146374ec29` | `req_22893abca7df` | 2 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.04s |
| wp_down_across_runs | `exe_a1b32a44fff1` | `req_80a44c17fd6b` | 2 | new | 1 | RETRY_REQUIRED | wordpress_draft | wordpress_http: WordPress HTTP 503 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 4680 | $0.0050 | 0.03s |
| wp_down_across_runs | `exe_b9603ebc54dc` | `req_80a44c17fd6b` | 2 | auto_retry | 2 | COMPLETED | complete |  | content | 0 | $0.0000 | 0.04s |
| wp_auth_error_permanent | `exe_6c5807e772b8` | `req_1de873393b93` | 2 | new | 1 | FAILED | wordpress_draft | auth: WordPress HTTP 401 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 4680 | $0.0050 | 0.04s |
| process_crash_after_draft | `exe_4799a2cd7eee` | `req_e309b0faeb76` | 2 | new | 1 | INTERRUPTED | audit_log |  |  | 4680 | $0.0050 | 0.03s |
| process_crash_after_draft | `exe_16dd45490851` | `req_e309b0faeb76` | 2 | resume | 2 | COMPLETED | complete |  | content, wordpress_draft | 0 | $0.0000 | 0.04s |
| discord_ack_lost | `exe_18cf790b0512` | `req_25ec7d42fdd4` | 2 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.04s |
| retries_exhausted | `exe_44901a4c0825` | `req_6906d5a2c412` | 2 | new | 1 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.01s |
| retries_exhausted | `exe_d4c2d03c3c09` | `req_6906d5a2c412` | 2 | auto_retry | 2 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.02s |
| retries_exhausted | `exe_7903f3e44790` | `req_6906d5a2c412` | 2 | auto_retry | 3 | FAILED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.02s |
| manual_retry_same_row | `exe_56f02c5f8274` | `req_62c60881a017` | 2 | new | 1 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.01s |
| manual_retry_same_row | `exe_3b5803778aa4` | `req_62c60881a017` | 2 | auto_retry | 2 | FAILED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.02s |
| manual_retry_same_row | `exe_bb37b8a97784` | `req_62c60881a017` | 2 | manual_retry | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.05s |
| failure_isolated_in_batch | `exe_fb1c1dab8d9a` | `req_6db1a009cdfe` | 2 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.04s |
| failure_isolated_in_batch | `exe_f22e1d0d548c` | `req_a0c3c9a1b37a` | 3 | new | 1 | FAILED | wordpress_draft | auth: WordPress HTTP 403 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 4680 | $0.0050 | 0.04s |
| failure_isolated_in_batch | `exe_c4dcaa1788f4` | `req_2d6b0b77591b` | 4 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.07s |
| failure_isolated_in_batch | `exe_196e8fd26860` | `req_d316eabd54f3` | 5 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.06s |
| stale_processing_resumed | `exe_d6eff7ee885d` | `req_2d478b91644d` | 2 | new | 1 | RETRY_REQUIRED | wordpress_draft | wordpress_http: WordPress HTTP 503 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 4680 | $0.0050 | 0.03s |
| stale_processing_resumed | `exe_1f956b145872` | `req_2d478b91644d` | 2 | resume | 2 | COMPLETED | complete |  | content | 0 | $0.0000 | 0.04s |
| alert_outage_does_not_block | `exe_11fb8daec3b3` | `req_bb097f5dd1cc` | 2 | new | 1 | FAILED | validation | validation: Blog title (column A) cannot be empty. |  | 0 | $0.0000 | 0.01s |
| alert_outage_does_not_block | `exe_970245190ceb` | `req_f793e399dae2` | 3 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.05s |
| sheet_write_failure_recovers | `exe_5ca3f2d671f2` | `req_779cf4207b82` | 2 | new | 1 | RETRY_REQUIRED | content_generation | network: Simulated Google Sheets outage (connection reset) |  | 4680 | $0.0050 | 0.03s |
| sheet_write_failure_recovers | `exe_d34174b79bcd` | `req_cdc250faecce` | 3 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.05s |
| sheet_write_failure_recovers | `exe_6406f62ce7b9` | `req_779cf4207b82` | 2 | auto_retry | 2 | COMPLETED | complete |  | content | 0 | $0.0000 | 0.05s |
| fixed_row_manual_retry | `exe_0c12451cf531` | `req_14bd5e0cd212` | 2 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| fixed_row_manual_retry | `exe_e28487957192` | `req_14bd5e0cd212` | 2 | manual_retry | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.05s |
| state_lost_recovery | `exe_4023440ab43f` | `req_a78c08fb6004` | 2 | new | 1 | RETRY_REQUIRED | discord_approval_card | network: Discord gateway connection reset |  | 4680 | $0.0050 | 0.04s |
| state_lost_recovery | `exe_ac00417c078b` | `req_a78c08fb6004` | 2 | auto_retry | 2 | COMPLETED | complete |  | wordpress_draft(found by marker), audit_log(found) | 4680 | $0.0050 | 0.04s |
| copied_row_request_id | `exe_3b0597bf0d8b` | `req_9bdcc59031c0` | 2 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.04s |
| copied_row_request_id | `exe_28c1150dcaff` | `req_9bdcc59031c0` | 3 | new | 0 | FAILED | validation | duplicate: Row 3 has the same Request ID as row 2 (was the row copied?). Clear th |  | 0 | $0.0000 | 0.00s |
| planted_marker_ignored | `exe_5b397d70c03f` | `req_25527c89a946` | 2 | new | 1 | RETRY_REQUIRED | wordpress_draft | wordpress_http: WordPress HTTP 503 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 4680 | $0.0050 | 0.03s |
| planted_marker_ignored | `exe_a40d958efa35` | `req_25527c89a946` | 2 | auto_retry | 2 | COMPLETED | complete |  | content | 0 | $0.0000 | 0.03s |
| rerun_keeps_approval_decision | `exe_e6478b9b81e8` | `req_2abff45d5a81` | 2 | new | 1 | COMPLETED | complete |  |  | 4680 | $0.0050 | 0.04s |
| rerun_keeps_approval_decision | `exe_2ae04ddc400e` | `req_2abff45d5a81` | 2 | manual_retry | 1 | COMPLETED | complete |  | content, wordpress_draft, audit_log, approval_card | 0 | $0.0000 | 0.03s |
| alert_flood_capped | `exe_10a578ed3fdd` | `req_c2350ad4b4e7` | 2 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_10f010df1997` | `req_34bab95ef9f3` | 3 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_93b8d7533c9c` | `req_c6ca4a81f310` | 4 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_bb2b5f633625` | `req_6925744e4f71` | 5 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_811a10ac81ef` | `req_0ba84c8d7184` | 6 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_29f404b0d6f2` | `req_fb667f05675c` | 7 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_a1a668005ac1` | `req_84fe4c04d97c` | 8 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_420013f21df7` | `req_15befd95b806` | 9 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_a06149a97b77` | `req_b50d453758c0` | 10 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_da05dc959a63` | `req_aa9bc3273a27` | 11 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_8fce59d08ab1` | `req_23248f399b0d` | 12 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_8b837d5e3a6f` | `req_464b74822459` | 13 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_106250992b55` | `req_c66e0650fe92` | 14 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_1b06768e1d3a` | `req_b8fe9575229d` | 15 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_53fe77be03c5` | `req_42c1d2515147` | 16 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_693b1164d172` | `req_ba0996d2b5b3` | 17 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_3b4a7c2caaae` | `req_ebccb146f4f6` | 18 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_1ddcee0150c2` | `req_21534c6ebdbc` | 19 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_e890d0850272` | `req_3c39035c75bd` | 20 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_6c2b3e20b0ec` | `req_04bb42353124` | 21 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| oversized_and_malformed_cells | `exe_34c9077cc619` | `req_09adedb180e4` | 2 | new | 1 | FAILED | validation | validation: Audience is 5000 characters; the limit is 200. |  | 0 | $0.0000 | 0.01s |
| oversized_and_malformed_cells | `exe_e37b9d8c2ca0` | `req_b61d6f155d59` | 3 | new | 1 | FAILED | validation | validation: Website 'https://[::1' is not a valid URL or domain. |  | 0 | $0.0000 | 0.00s |
| oversized_and_malformed_cells | `exe_f09b780f4b70` | `req_c8f681be4fda` | 4 | new | 1 | FAILED | validation | validation: Source URL (column K) 'https://***:***@example.com/post' is not an htt |  | 0 | $0.0000 | 0.00s |
| oversized_and_malformed_cells | `exe_7c52061cf6b7` | `req_39575712e833` | 5 | new | 1 | FAILED | validation | validation: The row contains invisible control characters; retype the affected cel |  | 0 | $0.0000 | 0.00s |

## Sample Discord alerts

**llm_auth_error_permanent** — 🛑 Manual Intervention Required

    **How small teams ship reliable automations**
    Permanent auth error; retrying automatically would not help.
    Request ID: `req_788034c24d8d`
    Execution ID: `exe_f9a4e6430738`
    Sheet Row: [Row 2](https://docs.google.com/spreadsheets/d/FAKE/edit#gid=0&range=A2)
    Status: `FAILED`
    Attempt: 1 of 3
    Failed Stage: content\_generation
    Error: **RuntimeError** · kind `auth` · not retryable
    ```OpenRouter HTTP 401: {"error":"invalid api key sk-***"}```
    Next Step: The LLM provider rejected the API key. Check OPENROUTER\_API\_KEY in .env, then retry.
    Execution: 0.0s · openrouter:deepseek/deepseek-v4.1-flash · $0.0003
    [footer] Request ID: req_788034c24d8d • Execution ID: exe_f9a4e6430738
    [Retry button] req_788034c24d8d

**llm_failures_across_runs** — ❌ Execution Failed — Retrying Automatically

    **How small teams ship reliable automations**
    Request ID: `req_babf183215d9`
    Execution ID: `exe_3714c65b275d`
    Sheet Row: [Row 2](https://docs.google.com/spreadsheets/d/FAKE/edit#gid=0&range=A2)
    Status: `RETRY_REQUIRED`
    Attempt: 1 of 3
    Failed Stage: content\_generation
    Error: **Timeout** · kind `timeout` · retryable
    ```timed out```
    Next Step: A service did not answer in time. Will retry automatically on the next run (attempt 2 of 3); completed steps are not repeated.
    Execution: 0.0s · openrouter:deepseek/deepseek-v4.1-flash · $0.0006
    [footer] Request ID: req_babf183215d9 • Execution ID: exe_3714c65b275d
    [Retry button] none

**validation_missing_tone_audience** — 🛑 Manual Intervention Required

    **How small teams ship reliable automations**
    The request failed validation.
    Request ID: `req_e49ae62f2ee5`
    Execution ID: `exe_a44e28047068`
    Sheet Row: [Row 2](https://docs.google.com/spreadsheets/d/FAKE/edit#gid=0&range=A2)
    Status: `FAILED`
    Attempt: 1 of 3
    Failed Stage: validation
    Error: **RequestValidationError** · kind `validation` · not retryable
    ```Audience (column B) must be provided. Tone (column C) must be provided.```
    Problems Found: • Audience (column B) must be provided.
    • Tone (column C) must be provided.
    Next Step: Fix the fields listed above in the sheet row, then set Status (column D) to RETRY.
    Execution: 0.0s · $0.0000
    [footer] Request ID: req_e49ae62f2ee5 • Execution ID: exe_a44e28047068
    [Retry button] req_e49ae62f2ee5
