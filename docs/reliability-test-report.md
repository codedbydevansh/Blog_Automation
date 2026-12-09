# Reliability Test Report

Generated 2026-12-09 05:11 UTC by `python tests/reliability_harness.py`.

The scenarios run the real runner, pipeline, validation, WordPress client, quality evaluator and execution logger. Google Sheets, the WordPress REST API, the LLM and Discord are replaced by in-memory fakes that inject the failures listed below, so no network calls are made and no real drafts are created.

## Summary

| Measure | Result |
|---|---|
| Scenarios passed | **38 / 38** |
| Failure / edge-case scenarios | 36 |
| Executions run | **89** |
| Unique execution IDs | 89 |
| Execution outcomes | COMPLETED: 34, FAILED: 41, INTERRUPTED: 2, RETRY_REQUIRED: 12 |
| Checks passed | 304 / 304 |
| Total simulated LLM cost logged | $0.8273 |

## Acceptance criteria

| Criterion | Evidence |
|---|---|
| Failed jobs are visible and identifiable | validation_*, retries_exhausted, wp_auth_error_permanent: FAILED in column D, error in J, Request ID in O, Execution_Log row, Discord alert |
| Retry works without duplicate content | llm_failures_across_runs, wp_down_across_runs, process_crash_after_draft, manual_retry_same_row, state_lost_recovery + the one-post / one-card invariants |
| Every request has a unique execution ID | invariant checked in every scenario; batch_of_five |
| API costs and execution times are recorded | happy_path, wp_down_across_runs; cost/tokens/duration columns below |
| Discord alerts contain useful error details | llm_auth_error_permanent, wp_auth_error_permanent, retries_exhausted, validation_missing_tone_audience |
| One failed request does not interrupt others | failure_isolated_in_batch, alert_outage_does_not_block, sheet_write_failure_recovers |
| At least 20 test executions, including failures | 89 executions across 38 scenarios, 36 of them failure scenarios |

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
| 12 | `retry_alerts_opt_in` | retry | With ALERT_ON_RETRY on, an automatic retry posts a Discord alert without a Retry button. | RETRY_REQUIRED | ✅ pass |
| 13 | `llm_auth_error_permanent` | llm_failure | An LLM 401 is permanent: FAILED at once, alert with auth guidance and a Retry button. | FAILED | ✅ pass |
| 14 | `llm_invalid_output_recovers` | llm_failure | Model returns invalid JSON once (pydantic ValidationError); regenerated in the same run. | COMPLETED | ✅ pass |
| 15 | `wp_response_lost_after_create` | wordpress_failure | WordPress creates the post but the response times out; the retry finds it by marker, no duplicate. | COMPLETED | ✅ pass |
| 16 | `wp_server_errors_recover` | wordpress_failure | WordPress returns 500 then 503, then succeeds within the in-call retry. | COMPLETED | ✅ pass |
| 17 | `wp_down_across_runs` | wordpress_failure | WordPress is down for a whole run; the next run reuses the generated content (no second LLM run). | RETRY_REQUIRED → COMPLETED | ✅ pass |
| 18 | `wp_auth_error_permanent` | wordpress_failure | WordPress 401 is permanent: FAILED with the error details in the alert. | FAILED | ✅ pass |
| 19 | `process_crash_after_draft` | service_failure | The Python process dies after the draft exists; the next run resumes without a second draft or generation. | INTERRUPTED → COMPLETED | ✅ pass |
| 20 | `discord_ack_lost` | service_failure | The approval card is posted but the connection drops; the retry detects it, no second card. | COMPLETED | ✅ pass |
| 21 | `retries_exhausted` | retry | A request that fails every time goes RETRY_REQUIRED twice, then FAILED with a manual-intervention alert. | RETRY_REQUIRED → RETRY_REQUIRED → FAILED | ✅ pass |
| 22 | `manual_retry_same_row` | retry | After retries are exhausted, a person sets RETRY: same row and request ID, fresh attempt budget, no duplicates. | RETRY_REQUIRED → FAILED → COMPLETED | ✅ pass |
| 23 | `failure_isolated_in_batch` | isolation | Row 3 hits a permanent WordPress error; rows 2, 4 and 5 still complete. | COMPLETED → FAILED → COMPLETED → COMPLETED | ✅ pass |
| 24 | `stale_processing_resumed` | service_failure | A row left in PROCESSING with saved content is resumed without regenerating. | RETRY_REQUIRED → COMPLETED | ✅ pass |
| 25 | `alert_outage_does_not_block` | isolation | Discord alerts are down: failures are still recorded and the batch continues. | FAILED → COMPLETED | ✅ pass |
| 26 | `sheet_write_failure_recovers` | service_failure | A Google Sheets outage mid-request fails only that request; the next run finishes it from checkpoints. | RETRY_REQUIRED → COMPLETED → COMPLETED | ✅ pass |
| 27 | `fixed_row_manual_retry` | retry | A row FAILED for a missing tone is fixed by a person and retried on the same row. | FAILED → COMPLETED | ✅ pass |
| 28 | `state_lost_recovery` | idempotency | Local checkpoints are wiped after a crash; the WordPress marker, deterministic approval ID and card check still prevent duplicates. | RETRY_REQUIRED → COMPLETED | ✅ pass |
| 29 | `copied_row_request_id` | duplicate | A row copied together with its Request ID is refused instead of sharing the request. | COMPLETED → FAILED | ✅ pass |
| 30 | `planted_marker_ignored` | security | Another WordPress author plants a post carrying the request's marker; the agent ignores it and creates its own draft. | RETRY_REQUIRED → COMPLETED | ✅ pass |
| 31 | `rerun_keeps_approval_decision` | security | Typing RETRY on a COMPLETED, already-published row does not reset its approval status or repeat any step. | COMPLETED → COMPLETED | ✅ pass |
| 32 | `alert_flood_capped` | security | Twenty invalid rows post at most the per-run alert limit plus one summary, and every row is still marked FAILED. | FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED → FAILED | ✅ pass |
| 33 | `oversized_and_malformed_cells` | security | Oversized cells and malformed URLs are rejected as validation errors, not crashes. | FAILED → FAILED → FAILED → FAILED | ✅ pass |
| 34 | `image_failure_retried_across_runs` | image_failure | Image generation times out for a whole run: no draft is created without an image; the next run reuses the content and completes with one. | RETRY_REQUIRED → COMPLETED | ✅ pass |
| 35 | `image_refused_permanent` | image_failure | The image model refuses the prompt (HTTP 400): FAILED at once with image guidance. | FAILED | ✅ pass |
| 36 | `media_upload_response_lost` | wordpress_failure | WordPress stores the image but the upload response is lost; the retry finds it by request ID, no duplicate upload. | COMPLETED | ✅ pass |
| 37 | `planted_media_not_reused` | security | Media uploaded by another author with the request's filename is never used as the featured image. | RETRY_REQUIRED → COMPLETED | ✅ pass |
| 38 | `existing_draft_gets_featured_image` | image_failure | A draft created before featured images were enabled gets one attached when the request resumes. | INTERRUPTED → COMPLETED | ✅ pass |

<details><summary>Every check</summary>

**happy_path**
- ✅ status COMPLETED
- ✅ sheet status COMPLETED
- ✅ approval status set
- ✅ request id written to sheet
- ✅ one draft, one audit, one card
- ✅ cost, tokens and models (text + image) recorded
- ✅ social posts written to the row
- ✅ no failure alerts
- ✅ draft created with featured_media set
- ✅ alt text built from the blog title
- ✅ media titled and tagged with request + image hash
- ✅ approval card carries the image file and media id
- ✅ card shows one combined cost (got '$0.0227 (OpenRouter, 3 calls)')
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**batch_of_five**
- ✅ 5 COMPLETED
- ✅ 5 unique request IDs
- ✅ 5 unique execution IDs
- ✅ 5 drafts, 5 cards
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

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
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**validation_missing_tone_audience**
- ✅ FAILED
- ✅ both fields listed
- ✅ alert tells the person how to retry
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**validation_missing_keywords**
- ✅ FAILED: keywords required
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**validation_website**
- ✅ missing website rejected
- ✅ mismatched website rejected
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**validation_bad_source_url**
- ✅ bad source URL rejected
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**duplicate_rows_same_batch**
- ✅ first row completes
- ✅ second row FAILED as duplicate of row 2
- ✅ only one draft created
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**duplicate_of_finished_request**
- ✅ duplicate of stored request
- ✅ still one draft
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**llm_timeout_recovers_in_run**
- ✅ completed after 2 generation calls
- ✅ failed call counted in usage (1 failed + 2 successful + 1 image)
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**llm_failures_across_runs**
- ✅ run 1 RETRY_REQUIRED
- ✅ automatic retry is logged, not posted to Discord
- ✅ run 2 completes, same request id, attempt 2
- ✅ trigger auto_retry
- ✅ no new sheet row, one draft
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**retry_alerts_opt_in**
- ✅ RETRY_REQUIRED
- ✅ retry alert posted
- ✅ no Retry button while automatic retries remain
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**llm_auth_error_permanent**
- ✅ FAILED without retrying
- ✅ guidance names the credential
- ✅ Retry button attached
- ✅ API key redacted from alert and log
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**llm_invalid_output_recovers**
- ✅ completed after regenerating
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**wp_response_lost_after_create**
- ✅ completed
- ✅ exactly one post; no second create call
- ✅ draft recovered by marker
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**wp_server_errors_recover**
- ✅ completed on 3rd create call, one post
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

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
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**wp_auth_error_permanent**
- ✅ FAILED after one call
- ✅ alert shows HTTP 401 and what to check
- ✅ alert names the failed stage
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**process_crash_after_draft**
- ✅ row left in WP_DRAFT_CREATED
- ✅ resumed and completed
- ✅ one draft, one generation, one card
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**discord_ack_lost**
- ✅ one card after 2 attempts
- ✅ second attempt saw the card already posted
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**retries_exhausted**
- ✅ statuses ['RETRY_REQUIRED', 'RETRY_REQUIRED', 'FAILED']
- ✅ final alert: manual intervention, attempt 3 of 3
- ✅ Retry button attached
- ✅ FAILED row is not retried automatically
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**manual_retry_same_row**
- ✅ FAILED after 2 attempts
- ✅ completed, same id, attempt reset
- ✅ no new row, one draft, one card
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**failure_isolated_in_batch**
- ✅ statuses ['COMPLETED', 'FAILED', 'COMPLETED', 'COMPLETED']
- ✅ three drafts
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**stale_processing_resumed**
- ✅ resumed from checkpoint
- ✅ content generated once
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**alert_outage_does_not_block**
- ✅ failure recorded, alert marked undelivered
- ✅ next row completes
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**sheet_write_failure_recovers**
- ✅ row 2 RETRY_REQUIRED (network)
- ✅ row 3 unaffected
- ✅ row 2 completes without regenerating
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**fixed_row_manual_retry**
- ✅ same request completes after the fix
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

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
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**copied_row_request_id**
- ✅ copied request id refused
- ✅ original request's state untouched
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**planted_marker_ignored**
- ✅ request completes
- ✅ planted posts were not reused
- ✅ approval card points at the agent's own draft
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**rerun_keeps_approval_decision**
- ✅ PUBLISHED kept
- ✅ nothing repeated
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**alert_flood_capped**
- ✅ all 20 FAILED
- ✅ 5 alerts + 1 summary posted (got 6)
- ✅ summary alert last
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**oversized_and_malformed_cells**
- ✅ all validation failures: [('FAILED', 'validation'), ('FAILED', 'validation'), ('FAILED', 'validation'), ('FAILED', 'validation')]
- ✅ no LLM spend
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**image_failure_retried_across_runs**
- ✅ run 1 RETRY_REQUIRED at featured_image
- ✅ no draft and no upload without an image
- ✅ run 2 completes from the content checkpoint
- ✅ image generated once successfully, one upload
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**image_refused_permanent**
- ✅ FAILED without retrying
- ✅ guidance explains the switch
- ✅ no draft without an image
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**media_upload_response_lost**
- ✅ completed
- ✅ exactly one media item; no second upload
- ✅ upload recovered by request id
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**planted_media_not_reused**
- ✅ agent's own upload used
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

**existing_draft_gets_featured_image**
- ✅ draft starts without an image
- ✅ resumed, still one draft
- ✅ featured image attached to the existing draft
- ✅ invariant: execution IDs unique
- ✅ invariant: every execution has start, end and status
- ✅ invariant: at most one WordPress post per request
- ✅ invariant: at most one approval card per request
- ✅ invariant: every draft sent for approval has a featured image with alt text, shown on its card

</details>

## Execution log

Every execution the scenarios produced (raw records with tracebacks: [reliability-executions.jsonl](test-evidence/reliability-executions.jsonl)).

| Scenario | Execution ID | Request ID | Row | Trigger | Attempt | Status | Stage reached | Error | Reused | Tokens | Cost | Duration |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| happy_path | `exe_56c9ede30d03` | `req_677f7eff3be6` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.13s |
| batch_of_five | `exe_28da7e0bcd76` | `req_0088a9fabc15` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.11s |
| batch_of_five | `exe_7ff26f03c965` | `req_b22d87bf8d7a` | 3 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.16s |
| batch_of_five | `exe_07f7f1d7874c` | `req_16276506090b` | 4 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.14s |
| batch_of_five | `exe_5d1f6d4bd461` | `req_69639628ca82` | 5 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.13s |
| batch_of_five | `exe_09085bdeb640` | `req_f4ff1d22f962` | 6 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.13s |
| validation_empty_title | `exe_468433fc572f` | `req_adad5919ae74` | 2 | new | 1 | FAILED | validation | validation: Blog title (column A) cannot be empty. |  | 0 | $0.0000 | 0.01s |
| validation_missing_tone_audience | `exe_9b8b40aff53c` | `req_9bd30d6a3f3f` | 2 | new | 1 | FAILED | validation | validation: Audience (column B) must be provided. Tone (column C) must be provided |  | 0 | $0.0000 | 0.01s |
| validation_missing_keywords | `exe_e4c65e2c672d` | `req_f5b60ff5abac` | 2 | new | 1 | FAILED | validation | validation: At least one keyword (column M, comma-separated) must be provided. |  | 0 | $0.0000 | 0.01s |
| validation_website | `exe_0baef880fb75` | `req_8d7c9be8478f` | 2 | new | 1 | FAILED | validation | validation: Website (column N) must be provided. |  | 0 | $0.0000 | 0.01s |
| validation_website | `exe_11c77a7607aa` | `req_b0bd97e781af` | 3 | new | 1 | FAILED | validation | validation: Website other-site.org does not match the configured WordPress site bl |  | 0 | $0.0000 | 0.01s |
| validation_bad_source_url | `exe_791583889219` | `req_2a4026eb7c69` | 2 | new | 1 | FAILED | validation | validation: Source URL (column K) 'javascript:alert(1)' is not an http(s) URL. |  | 0 | $0.0000 | 0.01s |
| duplicate_rows_same_batch | `exe_b58f06718769` | `req_42382c50caa3` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.11s |
| duplicate_rows_same_batch | `exe_67f1bad85685` | `req_e2e832f8f0c3` | 3 | new | 1 | FAILED | validation | duplicate: Duplicate of row 2 (req_42382c50caa3): same title, audience, tone, key |  | 0 | $0.0000 | 0.01s |
| duplicate_of_finished_request | `exe_bfc224248a52` | `req_bc46c1946888` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.12s |
| duplicate_of_finished_request | `exe_f2a26ada8448` | `req_9d9a9505bb7b` | 3 | new | 1 | FAILED | validation | duplicate: Duplicate of request req_bc46c1946888 (row 2), which already has WordP |  | 0 | $0.0000 | 0.03s |
| llm_timeout_recovers_in_run | `exe_ee1e819449cd` | `req_a1c0281935a9` | 2 | new | 1 | COMPLETED | complete |  |  | 9706 | $0.0230 | 0.12s |
| llm_failures_across_runs | `exe_df5d0d5cff04` | `req_c7a316814432` | 2 | new | 1 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.01s |
| llm_failures_across_runs | `exe_4a3adb6aac31` | `req_c7a316814432` | 2 | auto_retry | 2 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.13s |
| retry_alerts_opt_in | `exe_7c3ce96dca40` | `req_b66192076de5` | 2 | new | 1 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.02s |
| llm_auth_error_permanent | `exe_c48b92ceaa9e` | `req_4f895bf76d26` | 2 | new | 1 | FAILED | content_generation | auth: OpenRouter HTTP 401: {"error":"invalid api key sk-***"} |  | 900 | $0.0003 | 0.02s |
| llm_invalid_output_recovers | `exe_c45dbcf8574f` | `req_c9e31ac71688` | 2 | new | 1 | COMPLETED | complete |  |  | 9706 | $0.0230 | 0.12s |
| wp_response_lost_after_create | `exe_c51708988e73` | `req_006aa9334d1e` | 2 | new | 1 | COMPLETED | complete |  | wordpress_draft(found by marker) | 8806 | $0.0227 | 0.12s |
| wp_server_errors_recover | `exe_68b55ab673e8` | `req_d176c98f7c31` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.11s |
| wp_down_across_runs | `exe_28cc22a4cd51` | `req_753056aa49b7` | 2 | new | 1 | RETRY_REQUIRED | wordpress_draft | wordpress_http: WordPress HTTP 503 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 8806 | $0.0227 | 0.08s |
| wp_down_across_runs | `exe_c72dd2307c97` | `req_753056aa49b7` | 2 | auto_retry | 2 | COMPLETED | complete |  | content, featured_image, wordpress_media | 0 | $0.0000 | 0.05s |
| wp_auth_error_permanent | `exe_1be202a147f8` | `req_ec5a9e6f4589` | 2 | new | 1 | FAILED | wordpress_draft | auth: WordPress HTTP 401 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 8806 | $0.0227 | 0.09s |
| process_crash_after_draft | `exe_d5a427b892a1` | `req_1629e2acce2a` | 2 | new | 1 | INTERRUPTED | audit_log |  |  | 8806 | $0.0227 | 0.09s |
| process_crash_after_draft | `exe_2286ad740284` | `req_1629e2acce2a` | 2 | resume | 2 | COMPLETED | complete |  | content, featured_image, wordpress_media, wordpress_draft | 0 | $0.0000 | 0.04s |
| discord_ack_lost | `exe_14cfd4664fc3` | `req_dadf5f916fd1` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.11s |
| retries_exhausted | `exe_7c4b2d20e966` | `req_95ddf3dab454` | 2 | new | 1 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.01s |
| retries_exhausted | `exe_ab60457583c0` | `req_95ddf3dab454` | 2 | auto_retry | 2 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.03s |
| retries_exhausted | `exe_6bc5a293767c` | `req_95ddf3dab454` | 2 | auto_retry | 3 | FAILED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.03s |
| manual_retry_same_row | `exe_29f15de5c5eb` | `req_f873c4dced7b` | 2 | new | 1 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.01s |
| manual_retry_same_row | `exe_c3a71b990b83` | `req_f873c4dced7b` | 2 | auto_retry | 2 | FAILED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.03s |
| manual_retry_same_row | `exe_d5c9ae6543b2` | `req_f873c4dced7b` | 2 | manual_retry | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.12s |
| failure_isolated_in_batch | `exe_75feae800e24` | `req_ea5d87dd2c69` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.11s |
| failure_isolated_in_batch | `exe_e9e3543dc926` | `req_8e4d755a23c6` | 3 | new | 1 | FAILED | wordpress_draft | auth: WordPress HTTP 403 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 8806 | $0.0227 | 0.10s |
| failure_isolated_in_batch | `exe_8b94b827a27a` | `req_cdfbb0721fe2` | 4 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.12s |
| failure_isolated_in_batch | `exe_20a8581caee0` | `req_02106bd27980` | 5 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.12s |
| stale_processing_resumed | `exe_0ee63b2c459b` | `req_7ff0b66e4181` | 2 | new | 1 | RETRY_REQUIRED | wordpress_draft | wordpress_http: WordPress HTTP 503 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 8806 | $0.0227 | 0.09s |
| stale_processing_resumed | `exe_f212af571825` | `req_7ff0b66e4181` | 2 | resume | 2 | COMPLETED | complete |  | content, featured_image, wordpress_media | 0 | $0.0000 | 0.06s |
| alert_outage_does_not_block | `exe_a3f48bef549a` | `req_6cebb0de0a30` | 2 | new | 1 | FAILED | validation | validation: Blog title (column A) cannot be empty. |  | 0 | $0.0000 | 0.01s |
| alert_outage_does_not_block | `exe_31458130c7f8` | `req_66fa0a933497` | 3 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.13s |
| sheet_write_failure_recovers | `exe_7ff40a7e4aab` | `req_da8e85aa0739` | 2 | new | 1 | RETRY_REQUIRED | content_generation | network: Simulated Google Sheets outage (connection reset) |  | 4680 | $0.0050 | 0.07s |
| sheet_write_failure_recovers | `exe_b5baff45c815` | `req_dc92102bd6b1` | 3 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.12s |
| sheet_write_failure_recovers | `exe_266d567a62a0` | `req_da8e85aa0739` | 2 | auto_retry | 2 | COMPLETED | complete |  | content | 4126 | $0.0177 | 0.08s |
| fixed_row_manual_retry | `exe_96127540fc9f` | `req_584148830e69` | 2 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| fixed_row_manual_retry | `exe_9b0eae557260` | `req_584148830e69` | 2 | manual_retry | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.12s |
| state_lost_recovery | `exe_4e95b1f6ed8a` | `req_b78fd3f3ba78` | 2 | new | 1 | RETRY_REQUIRED | discord_approval_card | network: Discord gateway connection reset |  | 8806 | $0.0227 | 0.10s |
| state_lost_recovery | `exe_7211fc9c69d2` | `req_b78fd3f3ba78` | 2 | auto_retry | 2 | COMPLETED | complete |  | wordpress_media(found by request id), wordpress_draft(found by marker), audit_log(found) | 8806 | $0.0227 | 0.11s |
| copied_row_request_id | `exe_adaa883e822d` | `req_fb10a228435c` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.10s |
| copied_row_request_id | `exe_20ad69075bfc` | `req_fb10a228435c` | 3 | new | 0 | FAILED | validation | duplicate: Row 3 has the same Request ID as row 2 (was the row copied?). Clear th |  | 0 | $0.0000 | 0.00s |
| planted_marker_ignored | `exe_7c2c4154f311` | `req_b7b0cc0bf839` | 2 | new | 1 | RETRY_REQUIRED | wordpress_draft | wordpress_http: WordPress HTTP 503 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 8806 | $0.0227 | 0.09s |
| planted_marker_ignored | `exe_fd6405e6553c` | `req_b7b0cc0bf839` | 2 | auto_retry | 2 | COMPLETED | complete |  | content, featured_image, wordpress_media | 0 | $0.0000 | 0.06s |
| rerun_keeps_approval_decision | `exe_93ed13e08ad7` | `req_eaa1c9dcbee5` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.10s |
| rerun_keeps_approval_decision | `exe_759780265b6c` | `req_eaa1c9dcbee5` | 2 | manual_retry | 1 | COMPLETED | complete |  | content, featured_image, wordpress_media, wordpress_draft, audit_log, approval_card | 0 | $0.0000 | 0.03s |
| alert_flood_capped | `exe_3a789dafbf3f` | `req_7d20c18557df` | 2 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_b51973a3c1a1` | `req_56610a82afcc` | 3 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_e502fa172563` | `req_30cfd9db562f` | 4 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_74284b7210df` | `req_81374c434c99` | 5 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_bb9635961bbe` | `req_fa71478e58b5` | 6 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_8e973c81c4af` | `req_5595e4366712` | 7 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_449da1ab2cef` | `req_cdcbf0535bc7` | 8 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_a48ac23677f4` | `req_d1e4ac93acbf` | 9 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_bb6a1b2347dd` | `req_ecbc5c90741b` | 10 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_e0005237e939` | `req_50163c9f3801` | 11 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_806bafd32879` | `req_4c9f8d12399f` | 12 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_268f55ca2546` | `req_9e08b5313b68` | 13 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_dc33fbc6809b` | `req_06e77a5f5570` | 14 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_c3b18d1c569e` | `req_e5d0e056c7f2` | 15 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_08ec30dade5e` | `req_df84f3104401` | 16 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_f6e579bb7edc` | `req_e83586eb9a9a` | 17 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_722e17a68fe3` | `req_7890cac23e2a` | 18 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_7acc3fb3abfe` | `req_887626cc1424` | 19 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_7d2b30f1bfea` | `req_14439f3699fb` | 20 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_b6427b913247` | `req_eb24eddf5f1a` | 21 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| oversized_and_malformed_cells | `exe_5ba30eca9da2` | `req_d85520f35809` | 2 | new | 1 | FAILED | validation | validation: Audience is 5000 characters; the limit is 200. |  | 0 | $0.0000 | 0.01s |
| oversized_and_malformed_cells | `exe_2164c6b6bf6e` | `req_9c17d551ab9d` | 3 | new | 1 | FAILED | validation | validation: Website 'https://[::1' is not a valid URL or domain. |  | 0 | $0.0000 | 0.01s |
| oversized_and_malformed_cells | `exe_81294c0da870` | `req_b11b11d4fbe3` | 4 | new | 1 | FAILED | validation | validation: Source URL (column K) 'https://***:***@example.com/post' is not an htt |  | 0 | $0.0000 | 0.01s |
| oversized_and_malformed_cells | `exe_e262263b9950` | `req_be290f200e10` | 5 | new | 1 | FAILED | validation | validation: The row contains invisible control characters; retype the affected cel |  | 0 | $0.0000 | 0.01s |
| image_failure_retried_across_runs | `exe_cb1ba0c7b04f` | `req_0056e7785c7b` | 2 | new | 1 | RETRY_REQUIRED | featured_image | timeout: image read timed out |  | 4680 | $0.0050 | 0.07s |
| image_failure_retried_across_runs | `exe_5f1e8c7c4655` | `req_0056e7785c7b` | 2 | auto_retry | 2 | COMPLETED | complete |  | content | 4126 | $0.0177 | 0.07s |
| image_refused_permanent | `exe_a72ee85d08e3` | `req_5a4a4a442487` | 2 | new | 1 | FAILED | featured_image | image_generation: Image model refused the request (HTTP 400) |  | 4680 | $0.0050 | 0.07s |
| media_upload_response_lost | `exe_4b9436801aa6` | `req_0f5911dd11ad` | 2 | new | 1 | COMPLETED | complete |  | wordpress_media(found by request id) | 8806 | $0.0227 | 0.11s |
| planted_media_not_reused | `exe_111df88ad9c8` | `req_14969d214a9d` | 2 | new | 1 | RETRY_REQUIRED | featured_image | timeout: t |  | 4680 | $0.0050 | 0.07s |
| planted_media_not_reused | `exe_828de209668d` | `req_14969d214a9d` | 2 | auto_retry | 2 | COMPLETED | complete |  | content | 4126 | $0.0177 | 0.07s |
| existing_draft_gets_featured_image | `exe_4eafce59e075` | `req_e4b784e57774` | 2 | new | 1 | INTERRUPTED | audit_log |  |  | 4680 | $0.0050 | 0.07s |
| existing_draft_gets_featured_image | `exe_b18df40b6cd5` | `req_e4b784e57774` | 2 | resume | 2 | COMPLETED | complete |  | content, wordpress_draft | 4126 | $0.0177 | 0.08s |

## Sample Discord alerts

**llm_auth_error_permanent** — 🛑 Manual Intervention Required

    **How small teams ship reliable automations**
    Permanent auth error; retrying automatically would not help.
    Request ID: `req_4f895bf76d26`
    Execution ID: `exe_c48b92ceaa9e`
    Sheet Row: [Row 2](https://docs.google.com/spreadsheets/d/FAKE/edit#gid=0&range=A2)
    Status: `FAILED`
    Attempt: 1 of 3
    Failed Stage: content\_generation
    Error: **RuntimeError** · kind `auth` · not retryable
    ```OpenRouter HTTP 401: {"error":"invalid api key sk-***"}```
    Next Step: The LLM provider rejected the API key. Check OPENROUTER\_API\_KEY in .env, then retry.
    Execution: 0.0s · openrouter:deepseek/deepseek-v4.1-flash · $0.0003
    [footer] Request ID: req_4f895bf76d26 • Execution ID: exe_c48b92ceaa9e
    [Retry button] req_4f895bf76d26

**validation_missing_tone_audience** — 🛑 Manual Intervention Required

    **How small teams ship reliable automations**
    The request failed validation.
    Request ID: `req_9bd30d6a3f3f`
    Execution ID: `exe_9b8b40aff53c`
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
    [footer] Request ID: req_9bd30d6a3f3f • Execution ID: exe_9b8b40aff53c
    [Retry button] req_9bd30d6a3f3f
