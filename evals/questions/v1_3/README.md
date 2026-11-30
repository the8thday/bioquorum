# v1.3 hypothesis ranking evaluation

The protocol fixes the worker, source split, per-case call count, limits and primary judgment in advance. One development case exercises the format. Three separate confirmation cases cover a discriminating observation, an unresolved confounder and an invalid rerun. Only the question, currently visible observations and optional previous draft enter worker context.

## Local engineering result

The 2026-11-30 fixed-response run produced one complete development pair and three complete confirmation pairs. The single-pass arm used one fixed reply per case. The revision arm used two. Model calls and external expenditure were zero. Provider token counts, latency and pricing have no measurements in this simulation. The reviewed endpoint tests also exercise reference validation, concurrent duplicate requests, cost rejection, draft confirmation and a subsequent revision.

The frozen OpenAI API worker had no available API key in this run. BioQuorum's ChatGPT account reported disconnected. Live output quality, blind scientific scores and incremental value remain unmeasured. The independent assistance switch defaults to false.

Run each split in a new directory:

```sh
uv run python evals/v1_3_hypotheses.py --split development --out /tmp/bq-ranking-dev
uv run python evals/v1_3_hypotheses.py --split confirmation --out /tmp/bq-ranking-confirm
```

For an author-approved live run, add `--live --config <provider.toml> --approved-usd <approved-limit>`. Configure the exact worker in the frozen protocol, its full context window and current input/output prices. The runner reserves the quote for the entire requested split before calling the API. A fixed output ceiling, a timeout and single-route pinning apply to each logical call. Actual provider billing is separately verifiable. A cassette is rejected in live CLI mode.

## Recovering an interrupted run

Add `--resume` to the original command and use the same output directory. Live recovery requires the original split, provider, model, context window, prices and approved cap. Only one generator may write a run at a time. A completed run can be opened again with `--resume` to restore missing reports from the checkpoint. Existing reports with different content cause an error. Directories produced by earlier runner versions support their original blind scoring procedure and have no recovery checkpoint.

The private `checkpoint.json` fixes the A/B assignments, evidence identifiers and session identifiers before the first call. It saves the request identifier and UTC time before dispatch, then the recordable raw response and reported usage before parsing. A resumed process uses available receipts exactly once. A request with no receipt is recorded as `unconfirmed`; its answer stays incomplete and any dependent second pass is skipped. The other cases and independent arms can continue. Keep the checkpoint with the investigator. Use the recorded times and the provider account for charge reconciliation.

In `summary.json`, `model_calls` counts live dispatch intents, `model_receipts` counts provider responses recorded locally, and `unconfirmed_requests` counts attempts with an unknown outcome. If any cost is missing, that arm's total `usd` stays null. `known_usd` reports the available subtotal, or null when no costs were recorded. Each missing cost consumes a full per-call reservation when checking the remaining cap. The runner does not retry that call or increase the original allowance.

The blind reviewer takes `reviewer.json` and `ballot-template.json`. The investigator retains `investigator.json`, which contains the random arm assignment, exact answers and observed usage per attempt. For every pair, compare the final ranking against the disclosed observation. Choose A, B, tie, insufficient or incomplete. Record the count of falsifiable predictions, omitted supplied counterevidence and whether uncertainty was retained in each available answer. Branch identity is hidden in labels and metadata; model wording can still suggest the condition. Complete the ballot independently before opening the investigator output.

```sh
uv run python evals/v1_3_hypotheses.py --out /tmp/bq-ranking-confirm --ballot /path/to/completed-ballot.json
```

Joining checks the review packet digest, case coverage, available responses and explanation counts. The report retains every pair, including ties, insufficient evidence and failures. Use `summary.json` and the investigator file for provider usage. Keep development and confirmation reports separate.
