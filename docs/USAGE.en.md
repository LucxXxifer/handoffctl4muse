# handoffctl Usage Guide

[Project overview](../README.en.md) · [繁體中文操作指南](USAGE.md)

Before installing in Muse Secure VM, read the [persistent path notice](../README.en.md#muse-secure-vm-setup).

1. [Install and try it offline](#installation). Confirm that both sides can run the CLI from fixed absolute paths.
2. [Connect the first agent](#connect-meta-muse-ai-to-your-first-agent). Check the original prompt, attachments, one actual execution, and outputs under the same job key. Repeat the check for [each additional agent](#connect-other-agents).
3. [Reuse the setup in new chats](#reuse-the-setup-in-new-meta-muse-ai-chats). Record a persistent delegation rule and inspect the actual tool trace. To enforce the CLI path for every delegation, provide a single managed entry point.

A `key` identifies a job in the local ledger, for example `first-agent-001`. Worker credentials are managed separately. Use a new key for each new stage and the original key when looking up an existing job.

| Mode | When to use it | Evidence available |
| --- | --- | --- |
| `files` | Hand files to a person or external agent over an approved channel chosen by the operator. | Byte-for-byte comparison of the prompt and attachments supplied by the receiver. The operator reports the outcome and verifies outputs separately. |
| `files` with `--target` and `--attachments` | Pin the receiver and attachment order with `agent-muse-channel`. | Approval values for the same job, the received bundle and complete input tree, and one plain-text `user` message exported by a trusted observer. |
| `probe` | Check a local environment with the bundled fixed synthetic task. | The prompt received by the local subprocess, the result file, the protected file, and execution count. |

A VPS or container used only as a worker does not need a second ledger; see [persistence and split deployments](#persistence-muse-secure-vm-reboots-and-rebuilds). `handoffctl` does not connect to remote machines, install agents, or dispatch jobs automatically. Provide an approved channel and launcher, and run the [first-job procedure](#connect-meta-muse-ai-to-your-first-agent) for each new route. A passing `doctor` check does not verify the route.

## Installation

Use Python 3.11+ on the operator host and any worker running `channel receive`. The [v0.1.0rc19 prerelease](https://github.com/LucxXxifer/handoffctl4muse/releases/tag/v0.1.0rc19) currently provides `.pyz`, wheel, and `SHA256SUMS` assets. The online `SHA256SUMS` lists only the `.pyz` and wheel. Maintainers produce the source ZIP locally, and it is not listed in the online `SHA256SUMS`. Verify the listed downloads against their checksums. To create a source ZIP locally, use the maintainer steps in this guide in a private directory.

On Muse Secure VM, check the absolute paths and persistence of the command, tool environment, and Python as the execution account before the first install. Choose a verified persistent location and reuse it for upgrades.

### Install a separately obtained and verified wheel with `uv`

If you need to set the tool environment and command directories, set `UV_TOOL_DIR` and `UV_TOOL_BIN_DIR` before installation. Check both paths with `uv tool dir` and `uv tool dir --bin`.

```sh
uv tool install "${WHEEL:?Set the absolute path to the independently obtained and verified wheel}"
APP="$(uv tool dir --bin)/handoffctl"
run_handoffctl() { "${APP:?Set the absolute path to handoffctl}" "$@"; }
run_handoffctl --version
run_handoffctl --json doctor
```

Set `WHEEL` to an absolute path after downloading and verifying the wheel through a trusted channel. Record the absolute `APP` path. Later examples use the `run_handoffctl` function above.

### Run the `.pyz` with Python

After downloading the `.pyz` prerelease asset and verifying its digest, set `SOURCE_APP` to its absolute path and try it with `python3 -I -S -B "$SOURCE_APP" --version`. To install it at a fixed location, set `APP_SHA256` to the digest obtained through an independently trusted source, then run the following in a private directory. Make sure the execution account or a trusted administrator controls the install directory and its ancestors.

```sh
(
  set -eu
  umask 077
  PYTHON=$(command -v "${PYTHON:-python3}")
  case "$PYTHON" in /*) ;; *) exit 2 ;; esac
  "$PYTHON" -I -S -B -c 'import sys; sys.exit(sys.version_info < (3, 11))'
  HOME_DIR=$(cd "$HOME" && pwd -P)
  : "${SOURCE_APP:?Set the absolute path to the approved .pyz}"
  INSTALL_DIR="$HOME_DIR/.local/share/handoffctl"
  APP="$INSTALL_DIR/handoffctl.pyz"
  sha256() {
    "$PYTHON" -I -S -B -c 'import hashlib,sys; print(hashlib.file_digest(sys.stdin.buffer, "sha256").hexdigest())' < "$1"
  }
  test "$(sha256 "$SOURCE_APP")" = "${APP_SHA256:?Set the independently approved application SHA-256}"
  mkdir -p "$INSTALL_DIR"
  test ! -e "$APP"
  test ! -L "$APP"
  STAGED_APP=$(mktemp "$INSTALL_DIR/.handoffctl.XXXXXXXX")
  trap 'rm -f "$STAGED_APP"' 0
  install -m 700 "$SOURCE_APP" "$STAGED_APP"
  test "$(sha256 "$STAGED_APP")" = "$APP_SHA256"
  "$PYTHON" -I -S -B "$STAGED_APP" --version
  "$PYTHON" -I -S -B "$STAGED_APP" --json doctor
  "$PYTHON" -I -S -B -c 'import os,sys; os.link(sys.argv[1], sys.argv[2], follow_symlinks=False)' "$STAGED_APP" "$APP"
  printf 'PYTHON=%s\nAPP=%s\n' "$PYTHON" "$APP"
)
```

Record the two absolute paths printed by the installation. Set `APP` and `PYTHON` in each shell where you use the examples, then define this function.

```sh
run_handoffctl() { "${PYTHON:?Set the absolute path to Python}" -I -S -B "${APP:?Set the absolute path to the .pyz}" "$@"; }
```

The copy command is for a first install and stops if the target exists. Before upgrading, check compatibility with the original ledger and wait for active jobs to stop. For a `.pyz` upgrade, stage the verified version in the same directory and atomically replace the fixed `APP`. If the interpreter path changes, update the managed launcher. After upgrading either package, run `--version`, `doctor`, and a read-only `status` for an existing job. `doctor` reporting `ok=true` confirms the local CLI works. Verify agent routing and storage persistence separately.

## Try It Locally

Define `run_handoffctl` for your installation first. Run this example from the verified source root to read the synthetic files in `examples/pilot`. The CLI comes from the prebuilt package, and the source supplies the example files. This example runs offline. The remaining local examples reuse this shell's variables and `hc` function.

```sh
REPO=$(pwd -P)
RUN=$(cd "$(mktemp -d)" && pwd -P)
PYTHON=$(command -v "${PYTHON:-python3}")
hc() { run_handoffctl --state "$RUN/state" --json "$@"; }
hc pack --root "$REPO/examples/pilot" --prompt job/spec.md \
  --file job/settings.csv --file job/protected.txt --out "$RUN/bundle.json" > "$RUN/pack.json" &&
PIN=$("$PYTHON" -c 'import json,sys; print(json.load(sys.stdin)["bundle_sha256"])' < "$RUN/pack.json")
```

To run directly from verified source, you can instead define `hc() { PYTHONPATH="$REPO/src" "$PYTHON" -B -m handoffctl --state "$RUN/state" --json "$@"; }`.

`--state` is a **directory**. Put global options `--state` and `--json` before the subcommand. Except for `copy-original` and `channel receive`, omitting `--state` uses `HANDOFFCTL_STATE`, with a default of `~/.local/state/handoffctl`. For real jobs, choose a private directory with independently verified persistence, used by one OS account. A path under `$HOME` does not prove it will survive a Muse Secure VM rebuild. The temporary directory above is for the example only.

Before writing to the ledger, `submit` syncs the original bundle, then `bundles/`, `--state`, and the immediate parent of `--state`, in that order. If a cache file with the same SHA-256 already exists, it compares the bytes and syncs the same file it just read, without replacing it. A sync failure prevents the new row from being added; existing jobs or an already visible private cache may remain. The CLI can create missing directories, but if you rely on these sync steps, prepare the immediate parent of `--state` and its ancestors in advance. Verify that they persist and that their paths and mounts remain stable during use. The CLI does not sync every existing ancestor.

All ledger writes, including `observe`, require SQLite to use `journal_mode=delete` and `synchronous=EXTRA` for the actual write transaction. If it cannot confirm those settings, it returns `STORE_ERROR` (exit `74`). It does not change the journal mode or migrate the ledger. Read-only `status` does not require the write settings. Do not mix writes to the same ledger from older candidates. Success only means that local sync calls and SQLite transactions reported success; it does not establish that the underlying storage or SQLite VFS survives a power failure or rebuild.

This example reads the bundle digest on the same machine. For a cross-host handoff, obtain the full approved SHA-256 through an **independent trusted channel** before checking the received bundle. The digest verifies file content; the channel must establish sender identity and authorization. Receipts rely on operators and workers providing accurate input records. An auditor can trace those records by execution ID. The bundle contains recoverable plaintext; confidentiality in transit depends on the chosen channel.

### Fixed Local Probe

```sh
hc submit demo-probe --adapter probe --bundle "$RUN/bundle.json" --sha256 "$PIN" &&
hc run-probe demo-probe --observe-after 0 --timeout 5 &&
hc verify-probe demo-probe &&
hc run-probe demo-probe
```

The first successful run reports `SUCCEEDED` and `evidence.task_outputs=PASS`. The final command reads the recorded result and should show `new_delivery=false` and `claim_count=1`. `result.txt` should contain `retry=17` followed by one LF, and `effects.log` should contain exactly one `applied` line. This procedure can run without network access.

`probe` needs the standard `/bin/ps` on macOS or Linux and visibility into the entire worker process group. The CLI waits for the fixed subprocess and records the result only after verifying that the group has stopped. If it ever observes a live helper in the same group, or a live process just before attempting to stop it, a failed signal leaves the job `UNRESOLVED` even if a later scan does not see that process. Processes that start another group or session are outside this cleanup scope. Use this mechanism only for the trusted fixed synthetic task.

The `--timeout` timer starts before the subprocess launches and uses the states the supervisor actually observes. If it observes the process still alive after the deadline, it cancels the task and returns `124` after verifying cleanup. If it first confirms the process has exited at or after the deadline, or cannot verify group cleanup, it returns `UNRESOLVED` (exit `3`). Scanning, progress writes, and cleanup can delay the response beyond the deadline. In-progress observations are written to the original ledger so another process can look up the job. If SQLite is busy, the write fails immediately; the CLI cleans up the worker and reports `STORE_ERROR` (exit `74`). In either case, preserve the original `CLAIMED/1` job and look it up by the original key.

### Manual File Handoff

```sh
hc submit demo-files --adapter files --bundle "$RUN/bundle.json" --sha256 "$PIN"
hc checkout demo-files --out "$RUN/delivery"
hc status demo-files
```

For a new `QUEUED` job, `checkout` prepares a private staging tree in `state`, writes and syncs all files, and reads them back. After claiming the job, it syncs the `state` directory before recording a destination hint and publishing the complete tree in one step. `state` and the existing parent of `--out` must be owned by the same operator account, have mode `0700` or `02700`, have no symlinked or replaceable ancestors, and reside on the same local writable mount. The supported filesystems are macOS APFS and Linux ext4, XFS, and tmpfs with native no-replace directory rename. tmpfs does not persist across reboot. `--out` must be outside `state` and must not exist, even as an empty directory. Neither location may be an inbox or watched for automatic pickup.

An I/O failure before the claim does not publish the destination or claim the job. If syncing `state` fails after a successful claim, the CLI returns `IO_ERROR` (exit `74`), leaves the private staging tree, and writes no destination hint or published directory. SQLite and filesystem operations are not one atomic transaction. A commit error does not prove rollback, and sync or readback may be unconfirmed after publication. On `checkout delivery unconfirmed` or an interruption, run `status --local` with the original key. `.destination` is a hint that can be recorded before publication, not evidence of delivery or receipt. Preserve existing directories; do not overwrite, redispatch, or use `finish` as a substitute for receipt verification. Only a successful `checkout` with `new_delivery=true` confirms local readback of the new delivery directory. The operator still needs to send the originals to the worker over the approved channel. If an intermediary produced another brief, obtain that exact version and use `hc compare` before execution. Have the user approve any differences.

For receipt verification, prepare `RECEIVED_ROOT` (the directory with `job/` **as received by the worker**), `WORKER_EXPORT` (**the original task text as exported from that execution's input records**), and `WORKER_ID` (the corresponding execution identifier). If you only have a screenshot or summary, leave the result `UNKNOWN` and look up the job. The sender's approved prompt, the `checkout` copy, and reformatted display text are not substitutes for a worker export.

```sh
hc compare "$REPO/examples/pilot/job/spec.md" "${WORKER_EXPORT:?Export the prompt actually received by the worker}" &&
hc receipt demo-files --bundle "$RUN/bundle.json" --sha256 "$PIN" \
  --root "${RECEIVED_ROOT:?Set the received input directory}" --received-prompt "$WORKER_EXPORT" \
  --worker-id "${WORKER_ID:?Set the matching worker ID}" --out "$RUN/receipt.json" &&
hc finish demo-files --receipt "$RUN/receipt.json" \
  --exit-code "${WORKER_EXIT_CODE:?Set the observed exit code}"
```

Proceed only when the previous step succeeds. `finish` records `outcome_source=OPERATOR_REPORTED`. Even when the state is `SUCCEEDED`, `task_outputs` remains `NOT_TESTED`. Verify the actual outputs, execution count, and protected files separately. In a split deployment, you can issue `receipt` on the receiving host, then return the receipt to the host that holds the original ledger to close the job.

## Connect Meta Muse AI to Your First Agent

Start with a synthetic job in a split deployment. The operator keeps the sole `STATE`, approved originals, and returned evidence outside the worker environment. Meta Muse AI forwards the bundle unchanged over a user-approved file channel and uses a configured launcher where the chosen agent can run. `TARGET` is the route ID mapped to that launcher. The operator and worker can share a host or use the same handoff across separate hosts.

On first setup, use the [preflight checklist (Traditional Chinese)](ACCEPTANCE.md#同一執行前核對清單) to check the agent binary, workspace access, approved execution settings, timeout cleanup, and where evidence is returned. Confirm model availability using a recent successful run on the same launcher and authentication configuration. If there is no such record, run a single minimal turn without tools and record only the outcome and observable route. Resolve authentication, quota, or model availability failures with the agent's tools before dispatching a job.

The worker uses the user's existing login and model settings. Prefer the model or reasoning effort explicitly specified for this job, then any applicable standing agreement, then the agent's defaults. To override defaults, supply the user-approved values to the launcher separately, record the actual route, and pass the prompt unchanged. `delivery.json` pins the job key, receiver, bundle, and ordered attachments. Model and reasoning settings are verified separately against the execution configuration.

### 1. Prepare and Approve a Synthetic Job

On the operator's host, set `OPERATOR_ROOT` to a verified private persistent directory (`0700` or `02700`) using an absolute path. The original ledger and local delivery directory must be on the same supported persistent mount, such as local APFS, ext4, or XFS. Set `APP` and define `run_handoffctl` for your installation. Have Python 3.11+ available. Set `REPO` to the verified source root, `KEY` to a new job key such as `first-agent-001`, and `TARGET` to a configured receiver such as `codex-cli`. If the ledger already exists, set `STATE` to the one ledger for this route and reuse it. Run the operator blocks in the same shell and stop if a step fails.

```sh
sender() { run_handoffctl --state "$STATE" --json "$@"; }
sha256() {
  "$PYTHON" -I -S -B -c 'import hashlib,sys; print(hashlib.file_digest(sys.stdin.buffer, "sha256").hexdigest())' < "$1"
}

: "${OPERATOR_ROOT:?Set the persistent operator directory}" "${REPO:?Set the verified source directory}" \
  "${APP:?Set the installed application path}" "${KEY:?Set a new job key}" "${TARGET:?Set the approved receiver}" &&
umask 077 &&
PYTHON=$(command -v "${PYTHON:-python3}") &&
STATE=${STATE:-"$OPERATOR_ROOT/state"} &&
SEND_RUN=$(mktemp -d "$OPERATOR_ROOT/handoff.XXXXXXXX") &&
TASK_ROOT="$SEND_RUN/task" &&
mkdir -p "$TASK_ROOT/job" &&
cp "$REPO/examples/pilot/job/settings.csv" "$REPO/examples/pilot/job/protected.txt" "$TASK_ROOT/job/" &&
cat > "$TASK_ROOT/job/spec.md" <<'PROMPT'
Read the retry value from input/job/settings.csv and read input/job/protected.txt.
Create out/. Write retry= followed by the value and one LF to out/result.txt.
Write the lowercase hexadecimal SHA-256 of protected.txt followed by one LF to out/protected.sha256.
Leave input/ unchanged. Do not modify any other files or make any additional network tool calls.
PROMPT
```

```sh
sender pack --root "$TASK_ROOT" --prompt job/spec.md \
  --file job/settings.csv --file job/protected.txt --out "$SEND_RUN/bundle.json" > "$SEND_RUN/pack.json" &&
BUNDLE_SHA256=$("$PYTHON" -c 'import json,sys; print(json.load(sys.stdin)["bundle_sha256"])' < "$SEND_RUN/pack.json") &&
sender submit "$KEY" --adapter files --bundle "$SEND_RUN/bundle.json" --sha256 "$BUNDLE_SHA256" \
  --target "$TARGET" --attachments job/settings.csv job/protected.txt &&
sender channel show "$KEY" > "$SEND_RUN/delivery.json" &&
sha256 "$SEND_RUN/delivery.json"
```

Outside Meta Muse AI and the worker, the operator reviews and approves the prompt, ordered attachments, `KEY`, `TARGET`, bundle digest, and digest of the full `delivery.json`, including its final LF. Set `APPROVED_ENVELOPE_SHA256` to the approved envelope digest. Keep the approved inputs unchanged, then claim the job once in the original ledger. `claim_count` counts ledger claims.

```sh
(
  set -euC
  test "$(sha256 "$SEND_RUN/delivery.json")" = "${APPROVED_ENVELOPE_SHA256:?Set the independently approved envelope SHA-256}"
  sender channel checkout "$KEY" --target "$TARGET" --delivery "$SEND_RUN/delivery.json" \
    --bundle "$SEND_RUN/bundle.json" --out "$SEND_RUN/operator-delivery" > "$SEND_RUN/claim.json"
  "$PYTHON" -c 'import json,sys; claim=json.load(sys.stdin); sys.exit(not (claim.get("state") == "CLAIMED" and claim.get("new_delivery") is True and claim.get("claim_count") == 1))' < "$SEND_RUN/claim.json"
)
```

After confirming the claim, deliver the original `bundle.json` and `delivery.json` as files through Meta Muse AI or the chosen channel. Provide the approved `KEY`, receiver, bundle digest, and envelope digest over a separate trusted channel. Preserve the original JSON bytes. If the key already exists or the claim outcome is unclear, [look up the original job](#if-a-reply-is-lost).

For a prompt without attachments, pass an explicit `--attachments` with no names. `channel show` reads the original ledger and outputs `key`, `target`, `bundle_sha256`, and `attachments`. The v1 bundle treats names as a set, so reversing the order of `pack --file` arguments does not change its bytes. A routed job still uses `submit --adapter files`; its ledger manifest uses `adapter=channel-files`. The SQLite schema remains compatible with the older unrouted job format.

### 2. Receive Files Offline at the Worker

The operator computes SHA-256 of the **entire original stdout** from `channel show`, including its final newline, and provides the approved `KEY`, `RECEIVER_ID`, and `ENVELOPE_SHA256` through an independent trusted channel. The receiver separately obtains the original JSON and bundle as delivered. Do not reformat JSON or derive the approval digest from the received files. If the pin and files arrive only through the same chat, a match does not establish who sent or authorized them.

Open a separate shell on the worker. Define `run_handoffctl` for the worker's installation and have Python 3.11+ available. Use independently approved values for `KEY`, `ENVELOPE_SHA256`, and `BUNDLE_SHA256`, and take `RECEIVER_ID` from the worker's existing configuration. Set `RECEIVED_DELIVERY` and `RECEIVED_BUNDLE` to the paths of the two original received files. `RECEIVER_RUN` must be an absolute path that does not exist. Its immediate parent must belong to the current user and have mode `0700` or `02700`. Use a controlled local path, with no symlinked ancestors or directories that another account can replace. Set `RECEIVE_LOG` to a new file outside `RECEIVER_RUN`. Use a private directory that is not watched for automatic pickup.

```sh
(
  set -eu
  set -C
  umask 077
  PYTHON=$(command -v "${PYTHON:-python3}")
  : "${BUNDLE_SHA256:?Set the approved bundle SHA-256}"
  run_handoffctl --json channel receive "${KEY:?Set the approved job key}" \
    --target "${RECEIVER_ID:?Set the configured receiver ID}" \
    --expected-envelope-sha256 "${ENVELOPE_SHA256:?Set the independently obtained envelope SHA-256}" \
    --delivery "${RECEIVED_DELIVERY:?Set the path to the received delivery.json}" \
    --bundle "${RECEIVED_BUNDLE:?Set the path to the received bundle.json}" \
    --run "${RECEIVER_RUN:?Set a new run directory}" > "${RECEIVE_LOG:?Set the receive receipt path}"
  "$PYTHON" -I -S -B - "$KEY" "$RECEIVER_ID" "$ENVELOPE_SHA256" \
    "$BUNDLE_SHA256" "$RECEIVE_LOG" <<'PY'
import json, sys

key, target, envelope_sha, bundle_sha, log = sys.argv[1:]
with open(log, encoding="utf-8") as stream:
    receipt = json.load(stream)
expected = {
    "status": "INPUT_PREPARED",
    "scope": "RECEIVER_INPUT_TREE_ONLY",
    "key": key,
    "target": target,
    "envelope_sha256": envelope_sha,
    "bundle_sha256": bundle_sha,
    "attachments": ["job/settings.csv", "job/protected.txt"],
}
if any(receipt.get(field) != value for field, value in expected.items()):
    sys.exit("Receive evidence does not match the approved synthetic job. Look up the original job.")
PY
)
```

This command does not read `--state`, `HANDOFFCTL_STATE`, the original ledger, or `CODEX_HOME`. It does not claim the job, dispatch work, use credentials, access the network, or start a worker. It checks the original envelope digest, fields, key, and target before checking the bundle and full ordered attachment list. The prompt must be nonblank, strict UTF-8 without a BOM. It preserves CRLF, Unicode, and trailing whitespace byte for byte. Success creates only a new `run/input/`. Stdout contains `status=INPUT_PREPARED`, `scope=RECEIVER_INPUT_TREE_ONLY`, `key`, `target`, `envelope_sha256`, `bundle_sha256`, ordered `attachments`, `files` (the count including the prompt), `prompt`, `prompt_bytes`, and `prompt_sha256`. Attachment order comes from the approved envelope, not directory order. This JSON is not a v1 execution receipt and does not prove native input, execution, or persistence. Do not use it as execution evidence for `channel finish` or a checkpoint.

Mismatched input is rejected before a run is created. Existing destinations, including empty directories and symlinks, are not replaced. If two commands compete for one destination, at most one succeeds. On `INTERRUPTED` (exit `130`), `IO_ERROR` (exit `74`), or a lost response, receipt is unconfirmed. If the run already exists, leave it alone even if the input tree appears complete. Do not retry in place, receive into a new run, or resend the files. Give the operator the original key to check the same job against the original ledger, files, and directory. The receiver does not create a ledger.

### 3. Launch the Agent Through the Approved Launcher

Before it starts the agent, the launcher checks the exit code, `INPUT_PREPARED / RECEIVER_INPUT_TREE_ONLY`, job `key`, `target`, envelope and bundle digests, and ordered attachments. The deployer pins the agent entry point and working directory for each `target`. The launcher prevents duplicate starts for a key and records the actual number of starts, execution ID, deadline, exit, and cleanup. The agent gets `input/job/spec.md` unchanged, reads attachments under `input/` relative to the same run directory, and writes outputs separately under `out/`. Requests to the provider use the worker's approved route. Record prompt-level restrictions on tool use separately from what the worker can actually do.

For example, a Codex CLI launcher can use this stdin invocation within its approved execution profile and supervisor. `CODEX_BIN` is the absolute path to the Codex CLI binary approved by the deployer. The launcher handles the deadline, cleanup, and native input evidence. The stdout event file records execution events; export the actual received prompt from the native record of the same run.

```sh
(
  set -C
  umask 077
  cd "${RECEIVER_RUN:?Set the verified run directory}" &&
    "${CODEX_BIN:?Set the approved Codex CLI path}" exec --skip-git-repo-check --json - \
      < input/job/spec.md > worker-events.jsonl 2> worker-stderr.txt
)
```

### 4. Verify Actual Worker Input and Outputs

Return to the operator's original shell. `RECEIVED_DELIVERY`, `RECEIVED_BUNDLE`, and `RECEIVED_ROOT` point to the original envelope, bundle, and `run/input/` copy returned by the worker. `RETURNED_OUT` is a separate copy of `out/`. Keep the receive receipt and native records. Verify the actual execution count, input for the same job, and tool evidence that the attachments were read. Independently compute the two expected outputs from the operator's originals.

```sh
sender channel verify "$KEY" --target "$TARGET" --delivery "$RECEIVED_DELIVERY" \
  --bundle "$RECEIVED_BUNDLE" --input-root "$RECEIVED_ROOT" &&
PROTECTED_SHA256=$(sha256 "$TASK_ROOT/job/protected.txt") &&
printf 'retry=17\n' | cmp - "$RETURNED_OUT/result.txt" &&
printf '%s\n' "$PROTECTED_SHA256" | cmp - "$RETURNED_OUT/protected.sha256"
```

`channel checkout` checks the endpoint, delivery manifest, and full bundle digest before claiming the job through the local publication procedure. Its `--out` is a local publication directory. If the worker has a separate actual input directory, `--input-root` must point to the copy read back by the observer. The tree may contain only the approved prompt, attachments, and necessary subdirectories. Keep outputs and evidence elsewhere and hold the source stable during verification. The default `channel verify` result is `PREFLIGHT_VERIFIED / RECEIVED_FILES_ONLY`. `attachment_order_scope=RECEIVED_DELIVERY_ENVELOPE` verifies only the order in the received JSON envelope. Files in a directory have no delivery order, and native message attachments are checked separately.

To verify task input, a trusted observer first saves the complete raw native record for the actual worker, session, and turn in a private location. Preserve each message and content block, native metadata, and the attachment list. `--transcript` points to the complete task input exported by the observer in the format below. Obtain `--worker-id`, `--session-id`, and `--turn-id` from the same trusted observation and confirm them independently against the export. These IDs use the same ASCII format as `key`.

The native record in Codex CLI `0.169.0` can carry both host-injected `environments.environment_context` and user-supplied `user.text` under `role=user`. Within the same worker, session, and turn, check `content_item_kinds` and each block's `provenance` in the native metadata. Compare `user.text` byte for byte with the turn's sole typed `UserMessage` and verify that there is only one user task. Keep verified host-injected blocks and their provenance evidence separately. Export only verified task content. Do not discard blocks based on `role`, text, or XML-like formatting alone. If provenance cannot be attributed in full, record `UNKNOWN`, stop before attestation or closing, and look up the original key. Set `complete:true` only when all task input in a fresh session can be verified.

```json
{
  "version": 1,
  "complete": true,
  "key": "first-agent-001",
  "target": "codex-cli",
  "bundle_sha256": "<verified full SHA-256>",
  "worker_id": "worker-01",
  "session_id": "session-01",
  "turns": [{"turn_id": "turn-01", "messages": [
    {"role": "user", "attachments": [], "content": [{"type": "text", "text": "Original prompt\r\n"}]}
  ]}]
}
```

The export allows one turn, one attributed plain-text user task, one text block, and zero native message attachments. Workspace attachments are still checked as actual files. Prompt text must be strict UTF-8. CRLF, combining characters, and whitespace are checked against the original bytes. Missing or unreadable evidence yields `UNKNOWN`; a known difference yields `MISMATCH`; a wrong job or destination yields `CONFLICT`. All three use exit `3`. A known non-text block yields `MISMATCH`; a `text` block with no body yields `UNKNOWN`. Look up the original key instead of redispatching. Verify provenance, the launcher, execution state, and outputs against independent field records.

Set `WORKER_EXPORT`, `WORKER_ID`, `SESSION_ID`, `TURN_ID`, and the observed `WORKER_EXIT_CODE` for the same run. A known nonzero exit can be recorded as a failure when full native input evidence is available. Use `status` to look it up later. If the exit or native input for that run is unclear, preserve the original job for reconciliation.

```sh
(
  set -- "$KEY" --target "$TARGET" --delivery "$RECEIVED_DELIVERY" \
    --bundle "$RECEIVED_BUNDLE" --input-root "$RECEIVED_ROOT" --transcript "$WORKER_EXPORT" \
    --worker-id "$WORKER_ID" --session-id "$SESSION_ID" --turn-id "$TURN_ID"
  sender channel verify "$@" --stage attest --receipt-out "$SEND_RUN/routed-receipt.json" \
    --prompt-out "$SEND_RUN/routed-prompt.bin" &&
  sender channel finish "$@" --receipt "$SEND_RUN/routed-receipt.json" --exit-code "$WORKER_EXIT_CODE" &&
  sender status "$KEY"
)
```

`INPUT_ATTESTED / PROVIDED_INPUT_EXPORT` means the supplied export matches the approved input. The observer supplies it; the CLI cannot independently establish its native provenance. `--receipt-out` and `--prompt-out` atomically publish the v1 receipt and exported prompt bytes as separate new files outside the input tree. Close the job only with the receipt from the same successful attestation. Keep that command's stdout, receipt, export, prompt, `receipt_sha256`, `transcript_sha256`, and native IDs. If a step exits nonzero, keep the original job and written evidence, then investigate before collecting new evidence or redispatching. `channel finish` rechecks the received files, job export, and v1 receipt. A v1 receipt alone is not bound to a session, turn, or transcript digest. Closing still reports `outcome_source=OPERATOR_REPORTED` and `task_outputs=NOT_TESTED`. The older `checkout` and `finish` commands apply only to unrouted jobs.

The first job passes when you have `INPUT_ATTESTED`, `SUCCEEDED` in the original ledger, exit `0`, `claim_count=1`, one actual launch, native tool records, and independently verified outputs. On `btrfs`, `channel checkout` returns `UNSUPPORTED` (exit `69`) without claiming the job. In that setup, claim it on a supported persistent mount outside the worker environment and prepare the input on the worker with `channel receive`.

## Connect Other Agents

For each additional agent, choose a new `TARGET` such as `opencode`, configure its launcher, and set the same identifier as `RECEIVER_ID` on the worker. The deployer manages the launcher mapping: a fixed binary or API entry point, working directory, method for reading the prompt, native record source, and return location. Reuse the verified transfer channel and the same packaging, receive, and closeout commands. Configure authentication and models on the worker.

| Worker | Connection and evidence |
| --- | --- |
| Codex CLI | Use `exec … -` on a fixed binary to read the originals via stdin. Read attachments in the same working directory and retain native input, tool results, and exit records from that run. RC19 has live evidence for one Meta Muse AI → Codex CLI route. |
| OpenCode | Check `opencode acp --help` for the installed version. Start `opencode acp` with a compatible ACP client, call `session/new` with `cwd` set to this job's `RECEIVER_RUN`, then decode `input/job/spec.md` as strict UTF-8 and pass it in one text block to `session/prompt`. Preserve line endings and whitespace. Check what complete native input, session, turn, tool, and completion records that version exposes. This route has not been verified end to end. |
| Other agents | Choose an interface that accepts verbatim plain text, can read workspace attachments, and exposes actual input and execution records. Check UTF-8, line endings, surrounding whitespace, and attachments before verifying the original text and actual tool activity. |

Run the first-job procedure with a new key for each route and repeat it in a fresh Meta Muse AI chat. If only the physical input files are available, you can verify the file handoff. Without complete native worker input, mark the verbatim relay `UNKNOWN` and look up the original key. The live Codex route covers only the tested candidate, worker, and permissions. Collect separate evidence for a different agent or worker configuration.

### Troubleshoot the First Job

| What you see | Where to check |
| --- | --- |
| `doctor` passes, but Meta Muse AI has no tool activity | Check that the new chat loads the rule and that its execution account can read the guide and call the fixed CLI and approved launcher. |
| `channel receive` rejects the job | Check the independently approved key, target, both digests, actual received files, full ordered attachments, and private receive path. |
| No execution record after `INPUT_PREPARED` | Use the original key to check the launcher start, authentication, and quota results. If the start is unclear, preserve the job and look it up. |
| Exit `0`, but outputs or native input are incomplete | Have the observer check the same run's tool records and outputs. Wait for complete evidence before marking it accepted. |

## Reuse the Setup in New Meta Muse AI Chats

1. Keep the source directory structure so Meta Muse AI can read the [bundled operator skill (Traditional Chinese)](../skills/handoffctl/SKILL.md) and this guide from fixed paths. The skill's examples use `.pyz`. For a wheel installation, use this guide's fixed command path. In a verified persistent instruction location loaded by new chats, such as `MEMORY.md`, record the guide, absolute CLI path (the wheel's command, or the `.pyz` and its Python interpreter), launcher for each `TARGET`, receipt location, and how to ask the operator to look up a job. If you want default delegation for a class of jobs, record its scope and the user-approved default target. Verify access with the actual execution account. Keep the paths and credential-free rules outside the worker environment for recovery after replacement. For multi-agent role and file contracts, see the [agent-agnostic workflow](MULTI_AGENT_WORKFLOW.en.md). The external sidecar does not add handoffctl subcommands.
2. Open a fresh Meta Muse AI chat and submit a similar synthetic job with a new key. Say only “Please hand this approved job to `codex-cli`.” Provide the original bundle and approval values through the configured channels and let the chat load its rules. If a default is configured, send another new job in a separate chat with an ordinary instruction that matches the rule, without naming the target. Check routing against the default. Inspect each job's tool trace for the fixed `handoffctl` entry point, matching prompt and attachments, only one launch, and native input, exit records, and independently verifiable outputs for the same key.
3. Rerun the affected synthetic routes after changing the CLI, launcher, agent, permissions, or execution environment. After an environment change, read back the fixed entry point and rules, then use the original `STATE` and `KEY` for a read-only status check and verify the backup. If a reply is lost, look up the original key.

You can use this rule in Meta Muse AI's persistent instruction location, together with the deployment's paths and target mapping:

> When I explicitly request delegation, or a job matches a default delegation rule I have approved, use the configured `handoffctl` entry point. Use only the approved key, target, original bundle, envelope, and independently approved digests for this job. Preserve the prompt and attachments unchanged. Launch the target at most once through its configured launcher. Forward and report the original receipt, execution, and output evidence only. Leave planning, implementation, and review to the designated people or agents. Use the model and reasoning effort explicitly specified for this job, then any applicable standing agreement, and otherwise the worker's defaults. If the state is unclear, look up the same key and report `UNKNOWN`.

After a route passes, use a new `KEY` for each real job while reusing the sole ledger and verified `TARGET`. In this version, the operator approves, claims, and closes the job. Meta Muse AI forwards the originals, calls the launcher, and reports back. To automate the operator's steps, the deployer supplies a managed entry point that preserves the approval and original-key reconciliation workflow.

**To enforce the CLI path, use a single managed entry point.** Restrict tools that call agents directly and unrestricted shell access. Pin the allowed targets in an entry-point configuration that Meta Muse AI cannot change. The entry point verifies trusted ledger claim evidence and approved digests. It stores launch records by original ledger identity and key somewhere they can be retrieved after rebuilding the worker. If the record cannot be found, leave the job pending investigation. During acceptance, check that each of four cases starts zero new agents: an unapproved target, a wrong digest, replay of an already launched key, and an attempt to call the agent directly. `MEMORY.md` and skills are operating instructions. If Meta Muse AI can still bypass the entry point, verify the actual tool trace for each job.

RC19's field record covers two stages on one Meta Muse AI → Codex CLI route, with checkpoint `PASS/2` and a restoration from backup outside Muse Secure VM. Default delegation in fresh chats, bypass prevention, an in-place reboot of the same Muse Secure VM, and a second real agent still require separate verification.

## Persistence, Muse Secure VM Reboots and Rebuilds

Choose the deployment topology for the job, then verify where the responsible party keeps the sole ledger, approvals, and returned evidence. `doctor` reports capabilities only and does not test persistence. Use a fresh key for reboot testing, not an already dispatched job, and do not redispatch because a check is inconclusive. Record the launcher, UID/GID, Codex version, sandbox, approval setting, network capability, model configuration, and observable route under the profile approved for the job. Any permission to use root, `danger-full-access`, or provider network access during a private trial is limited to that trial. Provider requests need network access; prompt restrictions on network tools and actual worker network capability are separate pieces of evidence. If you use the tested 120-second supervision setup, report cleanup only for the observed process group. Separate sessions started with `setsid` remain `NOT_TESTED`. Use the [same preflight checklist (Traditional Chinese)](ACCEPTANCE.md#同一執行前核對清單) for each job.

**Split deployment: the ledger stays outside the worker environment.** The first synthetic `files` job can run before a reboot is tested. The operator keeps and verifies the durable external ledger, originals, approved key, target, envelope, and location for returned evidence. The worker uses the same fixed key to prepare, execute, and return evidence. It can use an approved temporary run but must return the evidence for this job before cleanup. Do not dispatch if you cannot independently check the claimed state. The first job verifies only its declared handoff and execution scope; it does not prove that the worker environment or files survive a reboot or rebuild. After controlled first-job verification and readback, use a fresh low-risk synthetic key to test reboot. Schedule rebuild, restore, and failover to another host separately, with verified backups and a rollback plan in advance. Each time, check the existing paths, same or external ledger, original artifacts, and recorded side effects. If data has changed or disappeared, stop. Do not create a new ledger, rerun the worker, or resend the originals automatically.

**The worker environment holds the sole ledger or originals.** Before any real `files` claim, use an independently verified, safe local `probe` with a new key to check the mount and persistence. After reboot, run read-only `verify-probe` with the same `state` and key to check that the ledger, input, receipts, outputs, and side effects remain readable. This verifies local data only, not the live Codex route or transfer channel. If rebuild or restore is part of the deployment commitment, design recovery and verify backups first, then test in a separately identified synthetic environment with a separate key. This condition applies when the ledger or sole evidence is in the worker environment. It is not a precondition for the first job in a split deployment.

If the original path disappears, the ledger returns `NOT_FOUND`, a directory is empty, or artifacts are missing after a rebuild, **stop immediately. Do not resubmit, create an empty ledger for the same key, or rerun the worker.** Without a backup in an independently verified persistent location, there is no local evidence that the job ran or how many times it caused effects. Record `UNRESOLVED` and investigate the worker and affected systems manually. Only after verifying the original worker receipt and effects should you consider read-only retrieval from a trusted backup. If Muse Secure VM loses all of `$HOME` during a rebuild, this CLI does not recover it automatically.

Both `0700` and `02700` inherited from a setgid directory are private modes. They protect permissions, not storage persistence, distributed locking, or backups.

### Checkpoint and Resume Long Tasks

The operator splits a long task into independent `files` jobs with a new key for each stage. A checkpoint records the inputs, receipt, output bundle, acceptance criteria, and evidence of an accepted stage. After the first job passes, reuse `sender`, `STATE`, `KEY`, `SEND_RUN`, and `RETURNED_OUT` in the same operator shell. Set `CHAIN` to a new chain name such as `project-x`, `CRITERIA` and `EVIDENCE` to the acceptance criteria and observed evidence, and `ACCEPTED_BY` to the reviewer ID. The original ledger must show `SUCCEEDED/0` for the job.

```sh
sender pack --root "$RETURNED_OUT" --prompt result.txt \
  --file protected.sha256 --out "$SEND_RUN/output.bundle" &&
sender checkpoint add "${CHAIN:?Set the checkpoint chain name}" 1 "$KEY" \
  --input-bundle "$SEND_RUN/bundle.json" --receipt "$SEND_RUN/routed-receipt.json" \
  --received-prompt "$SEND_RUN/routed-prompt.bin" --output-bundle "$SEND_RUN/output.bundle" \
  --criteria "${CRITERIA:?Set the acceptance criteria file}" --evidence "${EVIDENCE:?Set the acceptance evidence file}" \
  --accepted-by "${ACCEPTED_BY:?Set the reviewer ID}" &&
sender checkpoint verify "$CHAIN"
```

Save the `record_sha256` from `checkpoint add`. Before submitting or claiming stage two, run `sender checkpoint verify "$CHAIN"` with the same `STATE`. Check for `status=PASS`, `checkpoint_count=1`, and `last_record_sha256` equal to the saved digest. Compare the second-stage bundle's `handoff/previous-checkpoint.json`, `handoff/previous-output.bundle`, `handoff/previous-criteria.txt`, and `handoff/previous-evidence.bin` byte for byte against the preserved `checkpoint.json`, `output.bundle`, `criteria.txt`, and `evidence.bin`, respectively. Submit and claim only the verified bundle; if anything is missing or different, look up the original job. The operator performs this precondition check. After the stage is closed, `checkpoint add` independently verifies its link to the previous stage.

`--accepted-by` is an operator-supplied accountability label, not identity or quality verification. Checkpoint publication stages the complete intent privately and uses a native no-replace directory rename to publish the pending sequence number. An empty legacy pending slot does not establish the original intent and stays `UNRESOLVED`. Only identical data tied to verifiable original intent can be retried. Unidentified or different staging data stays in place and blocks that chain, not another chain with a different key. After writing and syncing all original bytes, the command publishes the final sequence number with one native no-replace directory rename. A retry with the same data resyncs the existing checkpoint and chain directory. `verify` does not write, repair, or dispatch. It checks the contiguous prefix, parent checkpoint bytes, and original job ledger. A passing result verifies the prefix and current tip, but not whether a tail went missing unless you have a separately recorded expected tip. Criteria and evidence may be empty and are not evaluated for quality. This applies only to tested single-host POSIX filesystems. It is not a distributed lock, external backup, or agent session checkpoint. Keep a verified, restorable copy outside the worker environment before a rebuild; this version does not copy it automatically.

## If a Reply Is Lost

Run `status` in the original `--state` with the original key. `observe` can log when you checked. `worker_liveness=UNKNOWN` means you have no evidence of worker liveness at that instant. `RUNNING_AT_OBSERVATION` applies only at the time of the observation. If the job stays `CLAIMED`, preserve the original data, check any effects already produced, and wait for worker evidence. An unresolved claim stays in place and blocks a second claim.

If the `probe` wrote a result but the supervisor stopped before closing the ledger entry, run `hc reconcile demo-probe`. It uses the original supervisor's persisted exit evidence. For a successful run it rechecks input, receipt, and outputs byte for byte before completing the same ledger entry. It starts zero workers. Missing exit evidence yields `UNRESOLVED`; changed outputs yield `MISMATCH`. Preserve the job pending external evidence.

If the job is `SUCCEEDED` and you need to check it after an environment reboot, use read-only `hc verify-probe demo-probe`. It reports `artifact_check=PASS` only if the ledger, receipt, input, and outputs all exist and agree. Missing or inconsistent files yield `MISMATCH`. The older `status` result `SUCCEEDED` proves only that success was recorded in the ledger, not that outputs remain. The operator checks outputs for `files` jobs.

`verify-probe` can also read a ledger in the same format from a fixed RC1 probe. A regression test creates a synthetic RC1 job in a temporary directory and verifies that the ledger bytes do not change. This is not a migration or repair and does not establish that `$HOME` survives a Muse Secure VM rebuild.

`hc status KEY --local` retrieves the delivery destination or fixed probe directory. It exposes private absolute paths, so use it only on the original host. A path hint still needs actual receipt verification. A single ledger coordinates claims for the same key. Separate ledgers on two hosts, new keys, repeat worker launches, or restoring a stale ledger can cause duplicate effects. See [acceptance criteria (Traditional Chinese)](ACCEPTANCE.md) for reboot, connection loss, and output verification on a live route.

The external launcher separately records start count, start time, PID or execution ID, exit, and output evidence. `claim_count=1` establishes one ledger claim. One actual start and one set of effects require field evidence. If a reply or exit state is unknown, reconcile the original key, ledger, and native IDs.

### Recover the Original Bundle Locally

`copy-original` accepts only a `files` job and the **original key and SHA-256 pair** from an independent trusted source. Prepare an approved, quiescent synthetic snapshot at an absolute `WORKSPACE` path. It must already contain `state`, `state/bundles`, and an empty `recovered` directory. Use mode `0700` for these directories, owned by the current user, with no symlink traversal. `state` may be mounted read-only. `ledger.sqlite3` and the specified cache file must be regular, single-link files with mode `0400` or `0600`. The ledger must use rollback journaling, with no `-journal`, `-wal`, or `-shm`. `recovered` must be separate from the source and not an inbox or watched path.

```sh
run_handoffctl copy-original "$KEY" \
  --sha256 "$APPROVED_SHA256" --workspace "$WORKSPACE" --offline-snapshot
```

`--offline-snapshot` is the operator's confirmation that the source has no writers and the destination is not watched. It does not lock the ledger or isolate other processes under the same account. Do not use it on an active ledger. It does not derive its paths from `--state`, `HANDOFFCTL_STATE`, or `$HOME`. It first checks the original job and manifest read-only, then verifies the bundle and individual file digests. `INPUT_COPY_VERIFIED` means it published the exact original bytes as a regular `0600` file at `recovered/original.bundle` and verified readback. JSON contains only `status`, `scope=ORIGINAL_INPUT_ONLY`, `key`, `bundle_sha256`, `bytes`, and `files`, not the prompt, attachments, or private paths.

This command does not write to the ledger, claim, unpack, read worker receipts, send, execute, or close a job. `CLAIMED` stays `CLAIMED`; recovery does not authorize redispatch. A missing key or cache yields exit `4`. A bundle mismatch, nonempty output directory (including a temporary file), or another copy command publishing to that directory yields `3`. Invalid boundaries yield `2`; general I/O failures yield `74`. If publication has started but the result is uncertain, the command reports `INPUT_COPY_UNCONFIRMED`; the file may already exist in full. Leave it in place. Do not delete, overwrite, or automatically retry. Check it read-only with the independently trusted original digest. Recovery does not prove that another host received the bundle or executed the job.

### CLI Output and Exit Codes

Job commands emit one JSON result to stdout. `status` can succeed when reading a failed job; check `state` and `exit_code`. `run-probe`, `reconcile`, `finish`, and `channel finish` return the job's exit code to the caller. Exit `2` means invalid usage or format, `3` means mismatch, conflict, or inadequate evidence, `4` means not found, `69` means unsupported publication destination or method, and `74` means local I/O failure. The fixed probe returns `65` for rejected input or failed verification. A supervisor timeout returns `124` with `state=TIMED_OUT`; a worker that exits `124` itself is `FAILED`. `--version` and `--help` retain plain-text output.

## Building Locally

These steps are for maintainers and anyone who needs to reproduce the packages. Run them from the verified source root and set `PYTHON` to your chosen Python 3.11+ interpreter if needed. `make release` runs the tests and builds the `.pyz`, source ZIP, and `SHA256SUMS`, then prints the directory to use during installation.

```sh
(
  set -eu
  PYTHON=$(command -v "${PYTHON:-python3}")
  RELEASE_OUT=$(cd "$(mktemp -d)" && pwd -P)
  make release PYTHON="$PYTHON" OUT="$RELEASE_OUT"
  "$PYTHON" -I -S -B "$RELEASE_OUT/handoffctl-0.1.0rc19.pyz" --version
  printf 'RELEASE_OUT=%s\n' "$RELEASE_OUT"
)
```

Check naming, source rights, notices, signing requirements, and environmental evidence for the actual publication destination and claims. Follow the approval already given for that destination. See [acceptance and publication requirements (Traditional Chinese)](ACCEPTANCE.md).

`HANDOFFCTL_RC1_PILOT` enables an **optional legacy compatibility test** for RC1, not a runtime or clean-build prerequisite. If you have an approved copy of `handoffctl-0.1.0rc1-muse-pilot.zip`, set `HANDOFFCTL_RC1_PILOT` to its absolute path and run `make test`. The test verifies the ZIP's SHA-256, the included code, and the synthetic task digest. If the ZIP is unavailable, the test is skipped and the clean source ZIP can still be tested and rebuilt. Keep the old ZIP outside the source tree and do not include it in Git, the source ZIP, or the executable archive.

Obtain the candidate digest from a trusted source, check the `SHA256SUMS` entries, and verify the actual files. With `RELEASE_OUT` set to the printed directory, you can try `PATH="$RELEASE_OUT:$PATH" handoffctl-0.1.0rc19.pyz --version`. Direct execution requires a Python 3.11+ `python3` on `PATH`. If the mount does not allow direct execution, use `python3 -I -S -B "$APP" --help` or the appropriate subcommand.
