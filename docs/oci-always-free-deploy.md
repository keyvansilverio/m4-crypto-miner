# OCI Always Free Control-Plane Deployment Guide

## OCI Acceptable Use Policy (AUP) Compliance

**CRITICAL:** Oracle Cloud Infrastructure (OCI) strictly prohibits cryptocurrency mining on OCI compute instances (especially Always Free tiers).

In this architecture:
1. **All mining (`xmrig`) executes 100% locally on your Mac Mini M4** at home/office.
2. **OCI `VM.Standard.E2.1.Micro` (1/8 OCPU, 1 GB RAM)** runs **only**:
   - The FastAPI observability/telemetry ingestion server (`m4miner control-plane`)
   - Caddy reverse proxy with automatic HTTPS, 1 MiB request cap, and hardened HTTP headers
   - Encrypted backups / audit ledger snapshots pushed over HTTPS from the Mac Mini M4

The `infra/docker/control-plane.Dockerfile` image does **not** contain `xmrig` or any mining software.

## Container Hardening

`infra/compose/docker-compose.oci.yml` enforces:
- Non-root user (`appuser`, UID `10001`)
- `APP_ENV=production` (disables `/docs`, `/redoc`, `/openapi.json`)
- `read_only: true` root filesystem with bounded `tmpfs` (`/tmp`)
- `no-new-privileges:true` and `cap_drop: [ALL]`
- Memory and CPU limits sized for `VM.Standard.E2.1.Micro` (`384m` for `control-plane`, `128m` for `caddy`)
- Bearer token authentication (`secrets.compare_digest`) on `/api/v1/telemetry/ingest` and `/api/v1/control/*`

## Deploy Steps on OCI Micro VM

1. Generate a strong Bearer token on your Mac:
   ```bash
   openssl rand -hex 32
   ```
2. On the OCI VM, configure `.env` with `CONTROL_PLANE_TOKEN` and `CONTROL_PLANE_DOMAIN` (pointing DNS A-record to your OCI Reserved Public IP).
3. Start the control-plane stack:
   ```bash
   cd infra/compose
   docker compose -f docker-compose.oci.yml up -d --build
   ```
4. Verify health locally on the VM:
   ```bash
   curl -fsS https://<your-domain>/health/live
   curl -fsS https://<your-domain>/health/ready
   ```
5. On your Mac Mini M4, enable `oci_push.enabled: true` in `config/settings.yaml`, set `oci_push.url: "https://<your-domain>"`, and store `CONTROL_PLANE_TOKEN` in macOS Keychain:
   ```bash
   m4miner keychain-set CONTROL_PLANE_TOKEN
   ```
