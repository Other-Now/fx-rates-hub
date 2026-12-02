#!/usr/bin/env bash
# Deploy fx-rates-hub to an existing kind cluster and verify it. Used by CI (.github/workflows/ci.yml).
#   deploy/kind/e2e.sh            (cluster name from KIND_CLUSTER, default "fxhub")
# Writes a markdown report to ${OUT:-results/kind}/report.md.
set -euo pipefail
cd "$(dirname "$0")/../.."
NS=fxhub
CLUSTER=${KIND_CLUSTER:-fxhub}
OUT=${OUT:-results/kind}
mkdir -p "$OUT"
REPORT="$OUT/report.md"
k() { kubectl -n "$NS" "$@"; }
ts() { date +%s; }

docker build -q -f deploy/docker/api.Dockerfile -t fxhub-api:dev .
docker build -q -f deploy/docker/ingest.Dockerfile -t fxhub-ingest:dev .
kind load docker-image fxhub-api:dev fxhub-ingest:dev --name "$CLUSTER"

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f -
k create configmap pg-bootstrap --from-file=bootstrap.sql=db/bootstrap.sql --dry-run=client -o yaml | kubectl apply -f -
k create configmap prometheus-rules --from-file=rules.yml=deploy/prometheus/rules.yml --dry-run=client -o yaml | kubectl apply -f -
k create configmap fxhub-check --from-file=check.py=deploy/kind/check.py --dry-run=client -o yaml | kubectl apply -f -
t0=$(ts)
kubectl apply -f deploy/k8s/fxhub.yaml
k rollout status statefulset/postgres --timeout=300s
k rollout status deploy/fxhub-ingest --timeout=300s
k rollout status deploy/fxhub-api --timeout=300s
k rollout status deploy/jaeger --timeout=300s
k rollout status deploy/prometheus --timeout=300s
deploy_s=$(( $(ts) - t0 ))

# Live data: full ECB history (quarantined by the CHF-2015 move check, so released explicitly) + 10 days of fawaz.
k exec deploy/fxhub-ingest -- fxhub ingest ecb --history hist --accept-moves > "$OUT/ingest-ecb.json"
k exec deploy/fxhub-ingest -- fxhub backfill fawaz --days 10 > "$OUT/ingest-fawaz.json"
k exec deploy/fxhub-ingest -- fxhub status > "$OUT/status-before.jsonl"

# In-cluster checks (tenancy, latency, traces, Prometheus).
k delete pod fxhub-check --ignore-not-found
k run fxhub-check --image=fxhub-ingest:dev --image-pull-policy=Never --restart=Never \
  --overrides='{"spec":{"containers":[{"name":"fxhub-check","image":"fxhub-ingest:dev","imagePullPolicy":"Never",
    "command":["python","/check/check.py"],
    "env":[{"name":"FXHUB_DB","valueFrom":{"secretKeyRef":{"name":"fxhub-secrets","key":"owner-dsn"}}},
           {"name":"SECONDS_LOAD","value":"30"}],
    "volumeMounts":[{"name":"check","mountPath":"/check"}]}],
    "volumes":[{"name":"check","configMap":{"name":"fxhub-check"}}]}}'
for _ in $(seq 1 120); do
  phase=$(k get pod fxhub-check -o jsonpath='{.status.phase}')
  [[ "$phase" == Succeeded || "$phase" == Failed ]] && break
  sleep 5
done
k logs fxhub-check > "$OUT/check.md"
check_phase=$phase

# Structured logs: one API log line for a conversion must be JSON carrying the trace id.
log_line=$(k logs deploy/fxhub-api --all-containers --tail=2000 | grep '"conversion id=' | head -1 || true)
log_ok=$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print("yes" if d.get("traceId") and d.get("tenant") else "no")' "$log_line" 2>/dev/null || echo no)

# Staleness drill: point fawaz at a dead address, shorten its grace window, time until the alert fires.
k exec statefulset/postgres -- psql -U postgres -d fxhub -c "update provider set stale_after = interval '30 seconds' where id = 'fawaz'"
t_break=$(ts)
k set env deploy/fxhub-ingest FXHUB_URL_FAWAZ=http://127.0.0.1:9
k rollout status deploy/fxhub-ingest --timeout=300s
fired=no
for _ in $(seq 1 60); do
  if k exec deploy/prometheus -- wget -qO- 'http://localhost:9090/api/v1/alerts' \
      | python3 -c 'import json,sys; a=json.load(sys.stdin)["data"]["alerts"]; sys.exit(0 if any(x["labels"].get("alertname")=="FxSourceStale" and x["labels"].get("provider")=="fawaz" and x["state"]=="firing" for x in a) else 1)'; then
    fired=yes; break
  fi
  sleep 5
done
t_fire=$(( $(ts) - t_break ))
api_stale=$(k exec deploy/fxhub-ingest -- fxhub status | python3 -c 'import json,sys; print([json.loads(l)["stale"] for l in sys.stdin if json.loads(l)["provider"]=="fawaz"][0])')

{
  echo "# kind deployment (CI)"
  echo
  echo "- deploy (apply -> all rollouts ready): ${deploy_s} s; images built and loaded into kind by this script"
  echo "- ECB ingest: \`$(cat "$OUT/ingest-ecb.json")\`"
  echo "- fawaz backfill: \`$(cat "$OUT/ingest-fawaz.json")\`"
  echo "- JSON log line for a conversion carries traceId + tenant: **${log_ok}**"
  echo "- staleness drill: fawaz pointed at a dead address with stale_after 30 s -> FxSourceStale firing: **${fired}** after ${t_fire} s; \`fxhub status\` stale=${api_stale}"
  echo
  cat "$OUT/check.md"
} > "$REPORT"
cat "$REPORT"
[[ "$check_phase" == Succeeded && "$fired" == yes && "$log_ok" == yes ]]
