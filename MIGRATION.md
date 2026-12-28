# Switch a pip installation — UNMAINTAINED fork

The pinned commands below are only for a healthy **open-webui 0.13.5** installation on Python 3.11 or 3.12. Do not downgrade a newer database. This wheel replaces the existing `open-webui` distribution in the same environment. It keeps the `open-webui serve` entry point, upstream branding, schema, and dependencies. No export/import or second server is required. Do not uninstall first.

## Before switching

1. As the service user, activate the exact Python environment used to run the service. Check `command -v open-webui`, `python -m pip show open-webui` and `python -m pip check`. Check the service's working directory, environment files, `DATA_DIR`, `DATABASE_URL`, storage and key settings. An interactive shell may not inherit them.
2. Let current generations and queues finish. Unsent browser drafts and browser-only queues cannot be recovered by the fork. Stop **all** service workers. Make a private, verified backup outside the installation: the whole data directory including uploads, SQLite database and sidecars, vector storage, `.webui_secret_key` from the service working directory or existing `WEBUI_SECRET_KEY`, and configuration. Separately snapshot any external database, object store and vector store. With no override, locate the pip data directory using `python -c 'from importlib.metadata import distribution; print(distribution("open-webui").locate_file("open_webui/data"))'`. Confirm the actual path before copying. Do not proceed without a backup.
3. Keep the same user, interpreter, data paths, database, key and working directory. Do not run both packages against the database concurrently.

## Install the 0.13.5 re-release (Linux, Bash)

Run after those checks, in the existing environment. The version guard intentionally rejects other installations.

```bash
(
  set -euo pipefail
  python -c 'from importlib.metadata import version; assert version("open-webui") == "0.13.5"'
  dir=$(mktemp -d)
  cd "$dir"
  base=https://github.com/Jefferderp/open-webui/releases/download/v0.13.5-queue.2
  wheel=open_webui-0.13.5+queue.2-py3-none-any.whl
  curl -fLsS --retry 3 "$base/SHA256SUMS" -o SHA256SUMS
  curl -fLsS --retry 3 "$base/${wheel/+/%2B}" -o "$wheel"
  sha256sum --check SHA256SUMS
  python -m pip install --upgrade --no-deps "./$wheel"
  python -m pip check
  python -c 'from importlib.metadata import version; assert version("open-webui") == "0.13.5+queue.2"'
)
```

Restart with the original service command. Hard-refresh the UI on each client. Check login, old chats, files, models and settings before resuming normal use. If you see the first-run setup page, stop immediately and check paths and environment; do not create another admin.

## Upgrading to Fork Settings (0.14.3+queue.11)

The 0.13.5 commands above are for the older queue-only release. For the new features, use the backup and shutdown steps above. Test on a **copy** before crossing upstream versions: 0.14.3 can migrate your database. Use Python supported by the target version and allow dependency upgrades.

```bash
(
  set -euo pipefail
  cd "$(mktemp -d)"
  base=https://github.com/Jefferderp/open-webui/releases/download/v0.14.3-queue.11
  wheel=open_webui-0.14.3+queue.11-py3-none-any.whl
  curl -fLsS --retry 3 "$base/SHA256SUMS" -o SHA256SUMS
  curl -fLsS --retry 3 "$base/${wheel/+/%2B}" -o "$wheel"
  sha256sum --check SHA256SUMS
  python -m pip install --upgrade "./$wheel"
  python -m pip check
)
```

Restart and hard-refresh every browser. Visit **Settings → Fork Settings**. Check draft storage preferences before composing sensitive messages. To return to stock **0.14.3** from this same base, first clear or copy drafts and drain queues. Stop all workers and back up data, then run `python -m pip install --force-reinstall --no-deps 'open-webui==0.14.3'`. Restore the entire previous snapshot and environment instead when rolling back across upstream versions.

## Recovering a queue

If a stream ends without a successful finish, the enhanced queue holds the next
instruction for review. A provider returning only `[DONE]` is not proof of success.
Check whether the previous action actually ran before choosing **Resume queue**.
Resume sends the next waiting turn, not a retry of the interrupted one.

**Pause queue** lets the current turn finish. **Stop** holds pending work and
requests cancellation. It cannot guarantee remote tools have stopped or undo
their changes. Inspect the target system before resuming.

A truncated plain-text answer remains available for follow-up questions.
Explicitly cancelled turns, errors and interrupted turns with empty or tool output
remain visible but are omitted as pairs during enhanced replay. This does not erase
provider memory. Use Regenerate only if you mean to retry the original request.

After upgrading, reload all clients before managing queues. A control request without
the current queue revision returns 409; review the latest queue rather than retrying
the old action. Existing queues need no database migration.

Each new queued item records the selected model and supported generation options.
It does not inherit variables or system instructions from the preceding request.
The model label is the selection, not a guarantee about a router's downstream choice.
Keep the same `WEBUI_SECRET_KEY` across restarts. If a saved selection cannot be
read, copy the pending text, remove the item and queue it again with the intended model.
Archive holds queued work; duplicating a chat copies the transcript, not pending work.

Shares and Continue links exclude pending instructions, even with sequential queues
turned off. Revoke and recreate older sensitive shares; prior access cannot be undone.
Treat private exports as sensitive: they can include waiting prompts and attachment
names. Import restores the transcript, not pending jobs. Save pending work separately.

Dispatching, removing or clearing a managed item now records its submission ID as
an opaque receipt until chat deletion. Replaying that submission returns 409 even
after switching modes. This cannot detect submissions already retired before the
upgrade or a new submission with the same text. It does not guarantee exactly-once
execution by a remote service.

For expired sessions, sign back in to the **same account in the same tab** and reopen
the chat. If a recovery copy differs, compare it with the server version before choosing.
Local recovery is text-only. Choosing local replaces the remote draft, including its
attachments. Browser storage is not a secure vault; use separate browser profiles on
shared machines. Copy important unsent text before closing the tab or clearing site data.

After a restart the single-worker `open-webui serve` launcher can pause stranded
fork queues on local SQLite. Only run one instance per database. Distributed
workers, external ASGI launchers, Redis and shared databases cannot infer
ownership at startup and skip this recovery. Pending tool approvals remain pending.

## Verify the queue

Enable message queuing in settings. In a saved chat you own, start a long reply. Press Escape in the composer; the reply should continue. Queue `first` and `second` separately, then open the same account and chat in another browser and close the first. Expect separate replies in order, including after closing and reopening both windows. The explicit Stop button still stops generation. Pending messages are stored with chat history; treat them as chat data for privacy and backups. Temporary chats and pre-save drafts are not durable. Finish uploads before queuing. Machine attachments still require the machine to be available. This is not a restart recovery worker for interrupted inference.

## Update or roll back

For future fork releases use the matching wheel and checksum from [GitHub Releases](https://github.com/Jefferderp/open-webui/releases), not a plain PyPI upgrade, which can replace the fork. `--no-deps` is appropriate only for the exact matching upstream base. The latest release may be a different base. For a different base, read the upstream migration notes, test with a backup, and install the verified wheel **without** `--no-deps` to allow dependency changes. A newer base may migrate your database; do not use the 0.13.5 rollback below on that database. Roll back across versions only with the corresponding pre-upgrade data and environment.

To switch back from a **0.13.5-based** wheel, drain the queue, stop all workers again and back up the current data. In the same environment run:

```bash
python -m pip install --no-deps --force-reinstall 'open-webui==0.13.5'
python -m pip check
```

Restart and hard-refresh. If necessary restore the matching pre-switch backup while stopped; restoring a snapshot discards subsequent changes. Once back on upstream you can resume `pip install --upgrade open-webui` after reviewing upstream migration notes.
