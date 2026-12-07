# Reliability Test Report

Generated 2026-12-07 09:12 UTC by `python tests/reliability_harness.py`.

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
| happy_path | `exe_65b4509d82d3` | `req_3010bb4aca0f` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.07s |
| batch_of_five | `exe_5d9351930b07` | `req_d0394db8d032` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.06s |
| batch_of_five | `exe_0093b96b6a21` | `req_8c647b045aa2` | 3 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.07s |
| batch_of_five | `exe_cda5c8c1a189` | `req_693ae392a2a5` | 4 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.07s |
| batch_of_five | `exe_469abe0e3555` | `req_2d26847c4d7f` | 5 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.08s |
| batch_of_five | `exe_64ac909b9df9` | `req_232ad00d095f` | 6 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.07s |
| validation_empty_title | `exe_d02cb85a4c23` | `req_36c83da1d09d` | 2 | new | 1 | FAILED | validation | validation: Blog title (column A) cannot be empty. |  | 0 | $0.0000 | 0.01s |
| validation_missing_tone_audience | `exe_7dd4af1f3fec` | `req_79251429c114` | 2 | new | 1 | FAILED | validation | validation: Audience (column B) must be provided. Tone (column C) must be provided |  | 0 | $0.0000 | 0.01s |
| validation_missing_keywords | `exe_febbc6a01cca` | `req_af21a56fd01c` | 2 | new | 1 | FAILED | validation | validation: At least one keyword (column M, comma-separated) must be provided. |  | 0 | $0.0000 | 0.01s |
| validation_website | `exe_6bf1f7a24925` | `req_12083d64a5f7` | 2 | new | 1 | FAILED | validation | validation: Website (column N) must be provided. |  | 0 | $0.0000 | 0.01s |
| validation_website | `exe_7034b6326c5c` | `req_8ca3aec34f48` | 3 | new | 1 | FAILED | validation | validation: Website other-site.org does not match the configured WordPress site bl |  | 0 | $0.0000 | 0.00s |
| validation_bad_source_url | `exe_7b852eebfd04` | `req_557c027c27a8` | 2 | new | 1 | FAILED | validation | validation: Source URL (column K) 'javascript:alert(1)' is not an http(s) URL. |  | 0 | $0.0000 | 0.01s |
| duplicate_rows_same_batch | `exe_cd42a5b79b4a` | `req_1e5b1a5afa2d` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.06s |
| duplicate_rows_same_batch | `exe_ad3e74be7aa3` | `req_d247fd626c88` | 3 | new | 1 | FAILED | validation | duplicate: Duplicate of row 2 (req_1e5b1a5afa2d): same title, audience, tone, key |  | 0 | $0.0000 | 0.00s |
| duplicate_of_finished_request | `exe_34d880e8aff6` | `req_6d1f425f1ab3` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.05s |
| duplicate_of_finished_request | `exe_312029e6eef3` | `req_f62f09851854` | 3 | new | 1 | FAILED | validation | duplicate: Duplicate of request req_6d1f425f1ab3 (row 2), which already has WordP |  | 0 | $0.0000 | 0.02s |
| llm_timeout_recovers_in_run | `exe_fcb388f6102d` | `req_7e4b98588832` | 2 | new | 1 | COMPLETED | complete |  |  | 9706 | $0.0230 | 0.05s |
| llm_failures_across_runs | `exe_cc1c4569cce2` | `req_e0369f599c08` | 2 | new | 1 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.01s |
| llm_failures_across_runs | `exe_661bc9125dba` | `req_e0369f599c08` | 2 | auto_retry | 2 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.07s |
| retry_alerts_opt_in | `exe_f2c8147c8712` | `req_854b20947731` | 2 | new | 1 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.01s |
| llm_auth_error_permanent | `exe_d973160c7e8f` | `req_3ebbe65bbc8d` | 2 | new | 1 | FAILED | content_generation | auth: OpenRouter HTTP 401: {"error":"invalid api key sk-***"} |  | 900 | $0.0003 | 0.01s |
| llm_invalid_output_recovers | `exe_f67854a63216` | `req_469796365730` | 2 | new | 1 | COMPLETED | complete |  |  | 9706 | $0.0230 | 0.05s |
| wp_response_lost_after_create | `exe_72d2d885e988` | `req_a49ea1532851` | 2 | new | 1 | COMPLETED | complete |  | wordpress_draft(found by marker) | 8806 | $0.0227 | 0.05s |
| wp_server_errors_recover | `exe_c8cc9644079e` | `req_2b8f3819ebaf` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.05s |
| wp_down_across_runs | `exe_7c51288d4bde` | `req_435de0532512` | 2 | new | 1 | RETRY_REQUIRED | wordpress_draft | wordpress_http: WordPress HTTP 503 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 8806 | $0.0227 | 0.05s |
| wp_down_across_runs | `exe_f7ab4097abaa` | `req_435de0532512` | 2 | auto_retry | 2 | COMPLETED | complete |  | content, featured_image, wordpress_media | 0 | $0.0000 | 0.04s |
| wp_auth_error_permanent | `exe_6d0cd3fb852b` | `req_718ec6d301b4` | 2 | new | 1 | FAILED | wordpress_draft | auth: WordPress HTTP 401 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 8806 | $0.0227 | 0.04s |
| process_crash_after_draft | `exe_37a3b2b2e303` | `req_f6ce7b4da611` | 2 | new | 1 | INTERRUPTED | audit_log |  |  | 8806 | $0.0227 | 0.04s |
| process_crash_after_draft | `exe_561fe51dff60` | `req_f6ce7b4da611` | 2 | resume | 2 | COMPLETED | complete |  | content, featured_image, wordpress_media, wordpress_draft | 0 | $0.0000 | 0.03s |
| discord_ack_lost | `exe_e1f1c23a9ae0` | `req_571b6332c44d` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.05s |
| retries_exhausted | `exe_6092822688a5` | `req_364fb42c7be0` | 2 | new | 1 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.01s |
| retries_exhausted | `exe_7a21c9fa467e` | `req_364fb42c7be0` | 2 | auto_retry | 2 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.02s |
| retries_exhausted | `exe_41b7116613ba` | `req_364fb42c7be0` | 2 | auto_retry | 3 | FAILED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.03s |
| manual_retry_same_row | `exe_84c66923570c` | `req_ce26f847c43a` | 2 | new | 1 | RETRY_REQUIRED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.01s |
| manual_retry_same_row | `exe_42abf2920a82` | `req_ce26f847c43a` | 2 | auto_retry | 2 | FAILED | content_generation | timeout: timed out |  | 1800 | $0.0006 | 0.02s |
| manual_retry_same_row | `exe_182e6c2350c1` | `req_ce26f847c43a` | 2 | manual_retry | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.06s |
| failure_isolated_in_batch | `exe_e5e2c216b49d` | `req_ca95fc3d1635` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.06s |
| failure_isolated_in_batch | `exe_f67250745659` | `req_055e5fb33f7c` | 3 | new | 1 | FAILED | wordpress_draft | auth: WordPress HTTP 403 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 8806 | $0.0227 | 0.06s |
| failure_isolated_in_batch | `exe_5f9a63df9398` | `req_d49207868bca` | 4 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.07s |
| failure_isolated_in_batch | `exe_0f707c93426b` | `req_80b0bc3eefad` | 5 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.07s |
| stale_processing_resumed | `exe_96f9215e07d7` | `req_fce420e7aafd` | 2 | new | 1 | RETRY_REQUIRED | wordpress_draft | wordpress_http: WordPress HTTP 503 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 8806 | $0.0227 | 0.04s |
| stale_processing_resumed | `exe_af7944c2026b` | `req_fce420e7aafd` | 2 | resume | 2 | COMPLETED | complete |  | content, featured_image, wordpress_media | 0 | $0.0000 | 0.04s |
| alert_outage_does_not_block | `exe_d61ef8fe90c0` | `req_a43a1a905021` | 2 | new | 1 | FAILED | validation | validation: Blog title (column A) cannot be empty. |  | 0 | $0.0000 | 0.01s |
| alert_outage_does_not_block | `exe_331dbb586bf2` | `req_bd93f96911ef` | 3 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.07s |
| sheet_write_failure_recovers | `exe_ef0f3b9a9a5c` | `req_1af111b7d68b` | 2 | new | 1 | RETRY_REQUIRED | content_generation | network: Simulated Google Sheets outage (connection reset) |  | 4680 | $0.0050 | 0.03s |
| sheet_write_failure_recovers | `exe_9d9c3d15e980` | `req_f2ea55b9f76b` | 3 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.07s |
| sheet_write_failure_recovers | `exe_d62517a5c9f9` | `req_1af111b7d68b` | 2 | auto_retry | 2 | COMPLETED | complete |  | content | 4126 | $0.0177 | 0.06s |
| fixed_row_manual_retry | `exe_d78b72fd67dd` | `req_0f92a6fee5da` | 2 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| fixed_row_manual_retry | `exe_d663ea4c5662` | `req_0f92a6fee5da` | 2 | manual_retry | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.06s |
| state_lost_recovery | `exe_389c0df789a5` | `req_a7bbb0993f18` | 2 | new | 1 | RETRY_REQUIRED | discord_approval_card | network: Discord gateway connection reset |  | 8806 | $0.0227 | 0.06s |
| state_lost_recovery | `exe_670fb92a7695` | `req_a7bbb0993f18` | 2 | auto_retry | 2 | COMPLETED | complete |  | wordpress_media(found by request id), wordpress_draft(found by marker), audit_log(found) | 8806 | $0.0227 | 0.06s |
| copied_row_request_id | `exe_984f7420fb40` | `req_4b57af091dbb` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.05s |
| copied_row_request_id | `exe_743356fc711a` | `req_4b57af091dbb` | 3 | new | 0 | FAILED | validation | duplicate: Row 3 has the same Request ID as row 2 (was the row copied?). Clear th |  | 0 | $0.0000 | 0.00s |
| planted_marker_ignored | `exe_45814c753bcc` | `req_f955efa2e0ac` | 2 | new | 1 | RETRY_REQUIRED | wordpress_draft | wordpress_http: WordPress HTTP 503 (endpoint=https://blog.example.com/wp-json/wp/v2/po |  | 8806 | $0.0227 | 0.04s |
| planted_marker_ignored | `exe_b225dc0a3dc6` | `req_f955efa2e0ac` | 2 | auto_retry | 2 | COMPLETED | complete |  | content, featured_image, wordpress_media | 0 | $0.0000 | 0.04s |
| rerun_keeps_approval_decision | `exe_e7092fd86cbb` | `req_88029a346f5b` | 2 | new | 1 | COMPLETED | complete |  |  | 8806 | $0.0227 | 0.05s |
| rerun_keeps_approval_decision | `exe_b6dd3c4f900f` | `req_88029a346f5b` | 2 | manual_retry | 1 | COMPLETED | complete |  | content, featured_image, wordpress_media, wordpress_draft, audit_log, approval_card | 0 | $0.0000 | 0.03s |
| alert_flood_capped | `exe_272f7e57b7c8` | `req_4e107a6b49c6` | 2 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_07ecedee3e6a` | `req_dc5a8a30f24d` | 3 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_9c8c06d450fd` | `req_d219a138ec87` | 4 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_f01355667748` | `req_8a40f6344d10` | 5 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_321e140cc2d2` | `req_2b423f2f24f2` | 6 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_0e11b7ad0621` | `req_ddf933ba76e0` | 7 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_efaa6ccf589f` | `req_0b557b566356` | 8 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_1b2abe41ab8c` | `req_12f08d619f5c` | 9 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_e7c04bafece0` | `req_df124fc848f6` | 10 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_1e5a93c2b22d` | `req_ac73139c5c57` | 11 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_387ac4fe1a47` | `req_9399378616bb` | 12 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_f729bf43665d` | `req_b6bc0553838c` | 13 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_4e1656fd3f41` | `req_36a26a6995ea` | 14 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_6d4c459f1477` | `req_7611eeb280db` | 15 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_a56564267051` | `req_ae617c3cfb25` | 16 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_ec41eff9e137` | `req_8881c8c5b3ea` | 17 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.00s |
| alert_flood_capped | `exe_6a3e440ecf2d` | `req_f36d7b3ab5a7` | 18 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_82afd9a283da` | `req_dbc761aa6842` | 19 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_445f9924e27f` | `req_c3a3e9d5e94d` | 20 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| alert_flood_capped | `exe_0686a801c4ac` | `req_34ccc400dc88` | 21 | new | 1 | FAILED | validation | validation: Tone (column C) must be provided. |  | 0 | $0.0000 | 0.01s |
| oversized_and_malformed_cells | `exe_a8c532910c6b` | `req_5459548a4b70` | 2 | new | 1 | FAILED | validation | validation: Audience is 5000 characters; the limit is 200. |  | 0 | $0.0000 | 0.01s |
| oversized_and_malformed_cells | `exe_f9412d99f37c` | `req_51438b991ad8` | 3 | new | 1 | FAILED | validation | validation: Website 'https://[::1' is not a valid URL or domain. |  | 0 | $0.0000 | 0.01s |
| oversized_and_malformed_cells | `exe_beb5b3afd39c` | `req_2cf78a235d8b` | 4 | new | 1 | FAILED | validation | validation: Source URL (column K) 'https://***:***@example.com/post' is not an htt |  | 0 | $0.0000 | 0.01s |
| oversized_and_malformed_cells | `exe_deead9275a2d` | `req_6c0f288e5a90` | 5 | new | 1 | FAILED | validation | validation: The row contains invisible control characters; retype the affected cel |  | 0 | $0.0000 | 0.00s |
| image_failure_retried_across_runs | `exe_ed99ea42d8bd` | `req_a3c9f61e54e1` | 2 | new | 1 | RETRY_REQUIRED | featured_image | timeout: image read timed out |  | 4680 | $0.0050 | 0.03s |
| image_failure_retried_across_runs | `exe_390739e7db94` | `req_a3c9f61e54e1` | 2 | auto_retry | 2 | COMPLETED | complete |  | content | 4126 | $0.0177 | 0.05s |
| image_refused_permanent | `exe_59323cd75d1f` | `req_077eba3622e6` | 2 | new | 1 | FAILED | featured_image | image_generation: Image model refused the request (HTTP 400) |  | 4680 | $0.0050 | 0.04s |
| media_upload_response_lost | `exe_1728d5f7aee1` | `req_e0249fc1f6d0` | 2 | new | 1 | COMPLETED | complete |  | wordpress_media(found by request id) | 8806 | $0.0227 | 0.05s |
| planted_media_not_reused | `exe_88e07b71b2b6` | `req_0961262baa75` | 2 | new | 1 | RETRY_REQUIRED | featured_image | timeout: t |  | 4680 | $0.0050 | 0.03s |
| planted_media_not_reused | `exe_74cd24fcc3ba` | `req_0961262baa75` | 2 | auto_retry | 2 | COMPLETED | complete |  | content | 4126 | $0.0177 | 0.05s |
| existing_draft_gets_featured_image | `exe_0dd1b0a416bf` | `req_7168b143acbe` | 2 | new | 1 | INTERRUPTED | audit_log |  |  | 4680 | $0.0050 | 0.03s |
| existing_draft_gets_featured_image | `exe_117c113a9fc4` | `req_7168b143acbe` | 2 | resume | 2 | COMPLETED | complete |  | content, wordpress_draft | 4126 | $0.0177 | 0.05s |

## Sample Discord alerts

**llm_auth_error_permanent** — 🛑 Manual Intervention Required

    **How small teams ship reliable automations**
    Permanent auth error; retrying automatically would not help.
    Request ID: `req_3ebbe65bbc8d`
    Execution ID: `exe_d973160c7e8f`
    Sheet Row: [Row 2](https://docs.google.com/spreadsheets/d/FAKE/edit#gid=0&range=A2)
    Status: `FAILED`
    Attempt: 1 of 3
    Failed Stage: content\_generation
    Error: **RuntimeError** · kind `auth` · not retryable
    ```OpenRouter HTTP 401: {"error":"invalid api key sk-***"}```
    Next Step: The LLM provider rejected the API key. Check OPENROUTER\_API\_KEY in .env, then retry.
    Execution: 0.0s · openrouter:deepseek/deepseek-v4.1-flash · $0.0003
    [footer] Request ID: req_3ebbe65bbc8d • Execution ID: exe_d973160c7e8f
    [Retry button] req_3ebbe65bbc8d

**validation_missing_tone_audience** — 🛑 Manual Intervention Required

    **How small teams ship reliable automations**
    The request failed validation.
    Request ID: `req_79251429c114`
    Execution ID: `exe_7dd4af1f3fec`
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
    [footer] Request ID: req_79251429c114 • Execution ID: exe_7dd4af1f3fec
    [Retry button] req_79251429c114
