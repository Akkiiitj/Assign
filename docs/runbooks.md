# Alert notification runbook

The local `default-log` Alertmanager receiver intentionally has no external integration. It starts without service credentials; alerts remain visible in Prometheus and Alertmanager while running locally.

## Add Slack or PagerDuty in a deployment

Store notification credentials in the deployment secret manager. Alertmanager does not expand arbitrary environment variables inside its YAML config, so do not add `${SLACK_WEBHOOK_URL}` or `${PAGERDUTY_ROUTING_KEY}` as literal config values. If the deployment exposes secrets as environment variables, have its startup wrapper write them to permission-restricted temporary files and mount those files read-only into Alertmanager. Configure the file-backed PagerDuty `routing_key_file` or Slack `api_url_file` field supported by the pinned Alertmanager version. Keep credentials out of the image, repository, ordinary Compose environment, and logs. [Alertmanager configuration reference](https://prometheus.io/docs/alerting/latest/configuration/)

Add named receivers in `monitoring/prometheus/alertmanager.yml`, route by the alert labels already defined here, and validate the config with `amtool check-config` before reloading or restarting Alertmanager. A useful starting route is `severity=critical` to PagerDuty and `severity=warning` to Slack. Do not paste production URLs or keys into this repository.

## Simulate an incident

1. Start the monitoring profile: `docker compose --profile monitoring up -d --build`.
2. Check Prometheus targets at <http://localhost:9090/targets> and confirm `api` is up.
3. Run `./scripts/fire_incident.sh`. It sends sustained invalid-token traffic through Nginx. The API request rate is capped at the proxy limit, so the demo volume alert is configured above 8 requests per second rather than above the inaccessible 15 requests per second.
4. Watch <http://localhost:9090/alerts> and the **EduAd Studio — Ops & Security Overview** dashboard at <http://localhost:3001>.

The incident script requires at least 65 seconds of traffic so the one-minute `for` window can elapse. It does not modify Redis, job data, or user credits.
