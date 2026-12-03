# Local daily runner: exact-run monitoring and public proof

## Scope and release gate

The runner collects a complete seven-day county source, invokes the strict publisher once, correlates the exact GitHub processing run, and verifies repository and public Pages records. **Dispatch acceptance is not completion.** Exit zero requires `completed`, with both `processing_complete` and `downstream_complete` true; a verified same-operating-day completion is also a successful no-op.

This describes implementation, not a live deployment certification. **Do not install or enable the task until parent review and CI pass and the parent/operator authorizes installation.** Offline tests do not establish live county collection, GitHub processing, public deployment, or scheduler operation.

## Prerequisites and pinned runtime

- Existing native Python/dependencies, normal Edge UI automation, and authenticated GitHub CLI. Windows monitoring uses `C:/Program Files/GitHub CLI/gh.exe`. Processing and deployment run on GitHub.
- A reviewed, source-only runtime containing the complete `scraper` Python package, without any `__pycache__`, `.pyc`, or `.pyo` entries. Copy only approved `.py` sources into a fresh runtime; checkout/test caches are not runtime inputs. Approve its digest after review; never automatically approve a fresh digest on every invocation.
- One fixed, durable, private workspace outside every checkout, the runtime, and the dependencies. Provision Owner's Windows ACL before use; the entrypoint does not set Windows ACLs. Source/checkpoints contain county records; receipts/logs retain status, identities, paths, times, and hashes rather than record payloads.
- The PC must be awake and Owner logged in **and unlocked** for interactive Edge collection. The task does not wake the PC. Locked/inaccessible-desktop invocations defer without consuming the operating day's collection attempt; unlock catch-up can then run normally. Logon/unlock catch-up is not execution while powered off or logged out.
- Retain existing browser/CLI authentication. Do not copy cookies, passwords, tokens, or other secrets into runtime files, workspace, task XML, or logs. No new package installation is required.

Compute the digest read-only from the approved checkout and record its exact output with the reviewed code:

```bash
python -B -c "from scraper.local_daily_runner import runtime_sha256; print(runtime_sha256(r'C:/Users/Owner/AppData/Local/hermes/integrations/county-collector/repo'))"
```

The digest covers relative filenames and bytes of every `scraper/**/*.py` file. The runner captures package bytes, checks the approved digest before workspace creation, and writes a private per-run snapshot. Collector and publisher use `sys.executable`, the snapshot as `cwd`, and its path prepended to inherited `PYTHONPATH`. Checkout mutation during collection cannot switch publisher code. Child bytecode writes are disabled.

Invocation template (**performs real collection and external publication; execute only with explicit authorization**):

```bash
PYTHONPATH='C:/Users/Owner/AppData/Local/hermes/integrations/county-collector/deps' \
python -m scraper.local_daily_runner \
  --runtime-dir 'C:/Users/Owner/AppData/Local/hermes/integrations/county-collector/repo' \
  --runtime-sha256 APPROVED_64_LOWERCASE_HEX_DIGEST \
  --workspace 'C:/Users/Owner/AppData/Local/hermes/integrations/county-collector/private-daily'
```

`--activate-window` is optional and opt-in. The collector opens its own normal Edge window without a fixed/stale handle and retains challenge/403/error stops. Seven-day lookback and `--latest-published` are fixed. The wrapper does not bypass security, change county date semantics, renew capture timestamps, reserialize source JSON, or loosen publisher validation.

## Exact processing identity and completion

1. Persist publication intent before invoking code that can PUT/POST. The strict publisher uploads the compressed source, verifies immutable remote readback, and durably records progress: source commit/blob SHA, dispatch start, and returned dispatch response when available.
2. Prefer the validated API-returned `workflow_run_id`. Otherwise enumerate bounded candidate runs (at most three pages/300 runs), requiring a complete, stable-count, nonduplicated listing. Never select an arbitrary latest run.
3. Require repository `MavericktheInvestor/Bexar-Scraped-Leads`, workflow `.github/workflows/main.yml`, event `workflow_dispatch`, branch `main`, and creation no earlier than dispatch start. The immutable head must equal the upload commit or contain the identical uploaded source blob. Multiple qualified runs become `ambiguous` and require operator inspection.
4. Poll and revalidate that exact run. Terminal non-success becomes `processing_failed`. Successful processing must produce `dashboard/records.json` with the exact `processing_run_id` and `source_sha256`, `scrape_complete: true`, a records list, and integer `total` equal to its length.
5. Hash the **entire canonical records document**, not just counts or selected fields. Persist the hash and reject later repository changes. Public `records.json` must carry matching provenance/completeness and the identical full canonical hash before `completed` is recorded.

Public reads use the fixed project Pages endpoint, a run-specific query, bounded responses/timeouts, no GitHub credentials/cookies, and no redirects. Repository reads verify immutable blob metadata, length, and Git blob identity.

Monitoring defaults to 30-second polls and a monotonic budget capped at 5,700 seconds (95 minutes). Remote calls use the remaining budget. Read errors or exhaustion retain state for resumption; they do not permit another source upload/main dispatch.

### Pages bridge and one-shot fallback

The existing automatic Pages bridge gets a default 120-second grace period after successful processing without public proof. If proof is still missing, persist `pages_dispatch_started` **before** one fallback `pages.yml` dispatch on `main`. Accept only an actual official repository Actions run URL returned by `gh`, then validate and monitor that exact Pages run.

Once fallback intent is durable, missing/uncertain returned IDs, workflow failure, timeout, or restart never permit another automatic fallback dispatch. A resumed monitor can continue public verification. Workflow success alone is insufficient: public full-document hash/provenance must match. The bridge timer is in-memory and restarts on monitor resumption, but durable fallback intent prevents repeat fallback writes.

No paid tracing, GHL, messaging, cleanup, queue, or SUBTRST dispatch is added by this wrapper; hosted downstream behavior remains separate.

## Operating day and durable recovery

The compatibility field `local_day` is the **UTC operating day with a 12:00 UTC boundary**: subtract 12 hours from UTC, then take the date. It is not machine-local date or county-index date. Scheduling uses the same boundary.

Each attempt has `runs/YYYY-MM-DD-<uuid>/` containing:

- `receipt.json`: atomic replacement with file flush/fsync; durable intent precedes external writes.
- `status.log`: UTC timestamp/state only, no child stdout/stderr or row values.
- `runtime/`: reviewed package snapshot used by the children.
- `source.json` and `checkpoints/`: unchanged collector output/private cache.

Collection defaults to 45 minutes; publication defaults to 10 minutes, followed by monitoring. Child stdout/stderr are captured in memory, not copied to logs. Human-facing errors are sanitized. Before raising a generic collection failure, the runner persists `collection_failed_at` and bounded `collection_failure` evidence: child return code (or null), timeout boolean, complete checkpoint count, and the controlled diagnostic version/category/stage/retryability. Checkpoint counting verifies checksum/schema within a bounded scan; it is diagnostic only and never adopts old rows into a fresh attempt.

The collector emits one `COUNTY_COLLECTOR_FAILURE ` JSON marker on terminal exceptions. Its only fields are `version`, `category`, `stage`, and `retryable`; no exception text, row, person name, URL, or credential is included. Stages are startup, certification, search, pagination, and finalization. The runner accepts only a single bounded, strictly shaped marker from a nonzero child exit. Missing, duplicate, oversized, malformed, unknown-version, or nonallowlisted markers remain nonretryable. A parent/wrapper timeout is **not** a transient-readiness diagnosis, even if partial stderr contains a marker.

Only two controlled normal-owned-window conditions qualify for automatic recovery: Quick Search readiness exhaustion after verifying the normal county root and checking visible access-denial evidence, and settled date/search input read-back exhaustion before Search is submitted after a verified normal read. Neither permits a second click during the failed attempt. Access/security denial, unexpected routes, missing normal headers, invalid date bounds, record validation, pagination exhaustion, and unknown errors fail closed. The original December 3 failure has no retained diagnostic proving either allowlisted condition; this change does not identify its browser cause.

| Persisted state | Later invocation |
|---|---|
| `completed`, both completion booleans true | Same operating day: successful no-op. Older completion allows a new day. |
| `collection_failed` with validated allowlisted retry evidence, no timeout, no accepted source/hash/publication intent, and no conflicting unfinished state | After a ten-minute cooldown, a later invocation may create a **fresh** attempt, at most three collection attempts total per operating day. All failed folders, bytes, and timestamps are preserved. No same-attempt retry or checkpoint reuse across attempts. |
| Legacy/unknown/nonretryable `collection_failed` | HELD, nonzero, not completed and not a successful no-op. No automatic recollection, including on a later day; operator inspection is required. No override CLI/API is provided. |
| `processing_failed` | Same operating day: HELD, nonzero, no repeat publication. A later operating day may start normally unless other unfinished/held evidence blocks it. |
| `dispatch_started`, `dispatch_accepted`, `correlating`, `monitoring`, `processing_verified`, `pages_dispatch_started`, `pages_monitoring` | Validate source identity/dispatch timestamp and resume monitoring, even across days. Never repeat source publication/main dispatch. Pages fallback requires absent durable intent. |
| `collecting`, `publish_started`, `uploaded`, `source_verified`, `ambiguous`, unknown/corrupt/incomplete state | Fail closed for operator inspection; no blind retry. |

Scans cover **all receipts**, not the alphabetically last UUID folder: all same-day attempts count toward the cap, any verified completion today produces a no-op unless conflicting/ambiguous state blocks it, and multiple resumable runs or an active/completed conflict block automatic selection. A failed receipt carrying any unknown/publication field, source digest, source file/partial, or publication state in its status log is not eligible for recollection. A valid known accepted run resumes read-only monitoring, never a new source PUT/main POST. Never edit/delete blocked receipts to force dispatch. Recovery must inspect exact remote source, source commit/blob, processing run, and public result. Uncertain dispatch is not proof of failure.

Exclusive-create `daily.lock` serializes the same workspace and is removed on ordinary exits. Killed processes can leave it behind: never auto-expire it. Inspect its PID and verify no previous parent/child remains active before operator removal. Separate workspaces do not coordinate.

## Windowless Windows task

`scraper.local_daily_task.build_task_xml(...)` generates XML only, not registration. Its task name is `Maverick Bexar County Collector`.

- Native `pythonw.exe` executes `-B "<absolute runtime>\scraper\local_daily_task.py"` as a source script (not `-m scraper.local_daily_task`), with explicit `--runtime-dir`, `--runtime-sha256`, `--workspace`, and `--deps-dir`. Arguments use Windows command-line quoting, including the absolute entry path. Direct script execution avoids cached entrypoint code; `-B` prevents initial package-cache writes. Window activation is explicit opt-in.
- Literal Owner SID, `InteractiveToken`, `LeastPrivilege`: not SYSTEM or elevated; no password embedded/stored by this helper.
- Daily trigger at `12:00:00Z`; Owner logon catch-up after two minutes; Owner session-unlock catch-up after one minute.
- `StartWhenAvailable` enabled, `WakeToRun` false, concurrent instances `IgnoreNew`, execution limit three hours; battery operation allowed.
- Native `RestartOnFailure` requests up to two task relaunches at `PT10M` intervals. These are **invocations**, not unconditional collection retries: the runner rechecks all durable guards each time. Only structured safe prepublication failures can cause another collection, after the cooldown and within the three-attempt operating-day cap. Security/unknown/legacy failures and ambiguous publication remain held without another collector call; accepted runs only resume monitoring.

The entrypoint validates absolute nonlinked local paths, pinned runtime digest, dependency directory, and workspace separation. Before importing the runner it rejects every existing runtime-package `__pycache__`, `.pyc`, or `.pyo` entry, even empty cache directories or timestamp-valid bytecode matching source size. Rejection is nonzero and does not delete caches: preserve them for operator inspection and reprovision a reviewed source-only runtime. `-B` alone does not stop Python from reading existing caches. The caller provisions privacy ACLs. The entrypoint sets explicit runtime/dependency `PYTHONPATH`, disables its own and child bytecode writes, and restores original `sys.path`, `PYTHONPATH`, `PYTHONDONTWRITEBYTECODE`, and `sys.dont_write_bytecode` on exit.

Before runner import/execution or receipt creation, a read-only Windows preflight opens the input desktop with `DESKTOP_READOBJECTS`, reads its `UOI_NAME`, and closes the handle. Only a readable `Default` desktop is ready. An inaccessible, locked, or unidentified desktop appends only `waiting_for_desktop` to the status log and exits nonzero, without creating a run/receipt or recording `collection_failed`. A subsequent unlock trigger may collect normally. No desktop switching, unlocking, foreground activation, or secure-desktop interaction is attempted by this check.

Runner stdout/stderr are discarded. `task-invocations.log` appends only a whitelisted state, safe workspace-contained receipt path when available, or sanitized exception type. Only `completed` (including a completed no-op) returns zero. Registration and exact task readback remain parent/operator actions after review, CI, and authorization.

## Offline verification

```bash
PYTHONPATH='C:/Users/Owner/AppData/Local/hermes/integrations/county-collector/deps' \
  python -m unittest discover -s tests -p test_local_daily_task.py -v
PYTHONPATH='C:/Users/Owner/AppData/Local/hermes/integrations/county-collector/deps' \
  python -m unittest discover -s tests -p test_local_daily_runner.py -v
PYTHONPATH='C:/Users/Owner/AppData/Local/hermes/integrations/county-collector/deps' \
  python -m unittest discover -s tests -q
python -m scraper.local_daily_runner --help
```

Tests use temporary workspaces and controlled subprocess/network seams. They cover pinned snapshots, unchanged source bytes, publication intent, exact-run correlation, full repository/public proof, resumption/duplicate-write prevention, operating-day boundaries, task XML, and process restoration. Recovery tests include actual Python fixture subprocesses failing with a controlled marker, cooldown rejection, a fresh successful attempt, verified-completion no-op, and a new operating day, with frozen clocks; fixtures are not county data or proof of a live run. They are not evidence of live county collection, GitHub processing, Pages deployment, or task installation.
