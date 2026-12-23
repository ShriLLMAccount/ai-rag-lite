# Batch 5 verification

Baseline 5666943c75917bc09278e8d6a2389622fa75c745 on main passed 68 tests. The two existing independent review files were preserved. All data used here was synthetic. No dependency changes, production schema migration, external inference, cloud resources or physical deployment.

## Executed

- 73 pytest cases passed, including the original 68. Both standalone Node behavioral harnesses, shell syntax and Git whitespace checks passed.
- On WSL2 Linux with Python 3.14.4 and SQLite 3.46.1, the setup script created a disposable virtual environment and ran again successfully. Package downloads were disabled and installed dependencies were supplied through the test environment. Fresh network installation and other distributions remain untested.
- A temporary loopback Waitress process passed HTTP liveness. Live backup worked, active restore was refused and SIGTERM stopped the process cleanly. Offline restore created a recovery snapshot and diagnostics verified integrity, foreign keys and FTS. Overwrite protection rejected a reused filename during a repeated smoke run. The harness then passed with an isolated working directory.
- Integration tests covered open WAL and uncommitted writes, documents, retrieval, history, preferences, owner login, invalidated sessions, permissions, empty initialized databases, damaged snapshots, incompatible schema, broken foreign keys and index corruption. Injected post-publication failure restored the original. The storage-full response was simulated.
- Standard benchmark with 20 synthetic documents and 30 queries measured 64.89 ms startup, 42.00 ms total ingestion, 2.230 ms mean retrieval, 2.541 ms reported p95 and 0.659 ms mean mock response. Idle RSS was 40,570,880 bytes and peak RSS 57,049,088 bytes for app and driver together. Browser memory excluded. Standalone RSS and the earlier large-corpus test were not repeated.
- The repository evaluation retained 96.15% evidence Recall@4 across 52 answerable questions. Five of ten negatives retrieved evidence. This is separate from the independent 40-question baseline.

## Static checks and remaining risks

Docker was unavailable. Compose YAML parsed and the configured loopback port and volume were checked. The build allowlist, non-root UID, production dependencies, health command and foreground entry point were reviewed. Docker Compose schema validation, image build, runtime permissions and volume migration still require an engine.

Railway compatibility is preparatory. No cloud deployment, volume provisioning, proxy, TLS, sleep or restart testing was performed. Confirm UID 10001 write access on the actual volume and all trusted hosts before use. No live Gemini, new Chromium or physical laptop tests were run.

Next, rehearse native-to-container restore and rollback on disposable storage, verify the updated Settings page in a browser, and measure memory on target hardware. Keep separate backups and confirm cloud retention terms before considering a hosted trial.
