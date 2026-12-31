# EduAd Studio Lite

Milestones 1 and 2 provide the PostgreSQL and Redis core, tenant-scoped FastAPI service, RQ worker, and one-page React frontend behind Nginx. The worker currently produces a synthetic JSON artifact to demonstrate the job and credit lifecycle.

## Run locally

1. Copy `.env.example` to `.env` and replace every `CHANGE_ME_...` value with a strong local secret.
2. Start the stack with `docker compose up -d --build`.
3. Open <http://localhost:8080> and sign in with `alice@demo.local` / `DemoPass123!`.
4. Submit a job. The account starts with 100 demo credits; each job reserves the configured `GENERATION_CREDIT_COST` and releases the reservation if the job cannot complete.

The API, worker, and edge images build from the Compose command. PostgreSQL and Redis have no host port bindings; Nginx listens on the loopback interface using `EDGE_HTTP_PORT`.

The demo accounts and passwords are for local development only. PostgreSQL initialization scripts run only when the `pgdata` volume is first created. To initialize a clean local database, stop the stack and remove its database volume before starting it again.

## Monitoring

Start Prometheus, Alertmanager, and Grafana with `docker compose --profile monitoring up -d --build`. Prometheus is at <http://localhost:9090>, Grafana is at <http://localhost:3001>, and the provisioned dashboard is **EduAd Studio — Ops & Security Overview**. Run `./scripts/fire_incident.sh` to generate sustained invalid-token traffic and observe the security alerts. See [docs/runbooks.md](docs/runbooks.md) for notification setup and incident steps.

## Load test

Run `./loadtest/run_phase.sh before` then `./loadtest/run_phase.sh after`. The scripts save measured k6 output and peak queue depth in `loadtest/`; fill in [loadtest/RESULTS.md](loadtest/RESULTS.md) from those files. The tuned run uses an internal benchmark proxy that is not exposed to the host and should not be used as a production edge.

## Security checks

Run the tenant/RLS check with `docker compose exec -T -e BASE_URL=http://127.0.0.1:8000 api python - < security/test_rls_idor.py`, then run `python3 security/scrape_test.py` and `python3 security/agent_exposure_audit.py` from the host. Results and remaining trust-boundary notes are recorded in [security/findings_register.md](security/findings_register.md). The DevSecOps workflow scans secrets, the production frontend bundle, Python dependencies, and API/worker images on pushes to `main` and pull requests.
