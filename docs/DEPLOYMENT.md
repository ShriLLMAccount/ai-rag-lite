# Optional deployment

Native installation remains the default. Use one foreground Waitress process and one persistent SQLite directory per installation. Keep a separate verified backup before moving or redeploying.

## Docker Compose on a local machine

Use an existing Docker engine and Compose v2. Store private files outside the checkout. Compose can read .env for interpolation, so use a clean checkout. The image runs as UID 10001 and uses a named volume at /data. The volume must allow this UID to create files, change directory permissions, lock and rename. For a bind mount, arrange ownership of a dedicated empty directory before use. Never give the application access to the Docker socket.

```sh
docker compose config
docker compose build
docker compose run --rm lite python scripts/init_owner.py
docker compose up
```

Open http://127.0.0.1:8080. The container listens on all interfaces internally and Compose publishes only IPv4 loopback. Use Ctrl+C or `docker compose stop`. The named volume survives ordinary container removal. Keep the Compose project name stable and avoid volume removal flags. Rebuild after updates. Use `docker compose exec lite python scripts/health.py` to check liveness.

For native migration export a snapshot first. Skip owner creation and run the following from a shell with SNAPSHOT set to its absolute path. UID 10001 must have read access to the mounted file. Use a protected transfer copy with appropriate ownership.

```sh
docker compose stop
docker compose run --rm -v "$SNAPSHOT:/import.sqlite3:ro" lite python scripts/restore.py /import.sqlite3
docker compose up
```

Add --replace only for intentional replacement. For exports mount a private writable destination directory at /export with the same run command and use `python scripts/backup.py /export`. Do not store your only backup on the application volume.

## Railway preparation checklist

Cloud-hosted files, logs, credentials and backups reside on third-party infrastructure. Evaluate provider access, account security, billing, deletion and retention policies before using private material. This configuration has not been deployed.

1. Use the Dockerfile and one instance. Attach a persistent volume at /data. Confirm that the attached volume is writable by UID 10001. Railway documents root-owned mounts. If necessary use an isolated one-time administrative maintenance command on the verified dedicated volume to set ownership to 10001 and mode 0700. Remove any temporary UID override before running the app. If appropriate ownership cannot be arranged, stop. Volumes are attached at runtime, so initialization must happen there. See [volume permissions](https://docs.railway.com/guides/volumes).
2. Use deployment.env.example as a variable checklist. Set AI_RAG_LITE_HOST=0.0.0.0, AI_RAG_LITE_DATA_DIR=/data, AI_RAG_LITE_REQUIRE_DB=1 and AI_RAG_LITE_COOKIE_SECURE=1. Leave AI_RAG_LITE_PORT unset so the platform PORT is used. Set AI_RAG_LITE_TRUSTED_HOSTS to the exact public hostname, healthcheck.railway.app and 127.0.0.1, comma-separated without schemes or ports. Configure HTTPS at the edge. The application does not trust forwarded headers. Proxy clients may share a throttling address.
3. Supply a long random AI_RAG_LITE_SECRET_KEY through managed secrets. Keep Gemini variables absent for offline use. Never put passwords or keys in image layers, commands or source control.
4. Before enabling public access, use a private maintenance session with the volume attached. For example, temporarily use a bounded maintenance start command such as `sleep 1800` without an HTTP health check, then use an interactive service shell to inspect the mount and run `python scripts/init_owner.py` or restore a transferred trusted snapshot. Return to the image start command and enable [deployment health checks](https://docs.railway.com/deployments/healthchecks) at /health. If private shell access is unavailable, resolve provisioning before startup. Never open an owner-registration endpoint.
5. Verify sign-in, persistence across a restart and a test backup. Before upgrades, export with scripts/backup.py to a protected location and transfer off-platform. Stop serving and use the maintenance procedure for restore. Retain the original volume and recovery copy until verified. A missing initialized database blocks normal container startup.
6. Choose AI_RAG_LITE_STORAGE_MB for the actual volume capacity, for example 500 decimal MB, and AI_RAG_LITE_WARN_PERCENT for an early warning. Leave room for WAL growth, indexes and recovery copies. Review [current volume limits](https://docs.railway.com/volumes/reference) and [pricing](https://railway.com/pricing) for the account. Free or trial allowances, access and retention can change. Export before cancellation or service deletion.
7. Where supported, enable [serverless sleeping](https://docs.railway.com/deployments/serverless). Traffic can keep an instance awake. Avoid periodic external polling. Expect cold starts and loss of in-memory previews on restart. Reopen and preview again if necessary. Never automatically retry a provider submission after an interrupted connection.
