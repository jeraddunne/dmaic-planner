#!/usr/bin/env bash
# Build this repository on Cloud Build and deploy it to Cloud Run as "dmaic-planner",
# then print the public URL. Do the one-time setup in deploy/README.md first.
#
#   deploy/cloudrun_deploy.sh [PROJECT_ID] [REGION] [MODEL]
#   MIN_INSTANCES=1 deploy/cloudrun_deploy.sh
#   deploy/cloudrun_deploy.sh another-project us-east1 placeholder
#   deploy/cloudrun_deploy.sh dmaic-planner-ari510 us-central1 llm
#       Paid LLM on the U-M gateway, c2 as fallback. Key from the Secret Manager
#       secret LLM_SECRET (default umich-api-key); see deploy/README.md. Also
#       LLM_MODEL (default gpt-5.6-terra) and LLM_DAILY_CAP (default 200).
#
# PROJECT_ID defaults to dmaic-planner-ari510, REGION to us-central1, and MODEL to the
# DEFAULT_MODEL line in app/predictor.py. Every deploy sets the environment variables
# from scratch (--set-env-vars), so nothing is left over from an earlier revision.
set -euo pipefail

PROJECT_ID="${1:-dmaic-planner-ari510}"
REGION="${2:-us-central1}"
MODEL="${3:-}"
MIN_INSTANCES="${MIN_INSTANCES:-0}"
MAX_INSTANCES="${MAX_INSTANCES:-2}"
MEMORY="${MEMORY:-2Gi}"
CPU="${CPU:-1}"
SERVICE="${SERVICE:-dmaic-planner}"
LLM_MODEL="${LLM_MODEL:-gpt-5.6-terra}"
LLM_DAILY_CAP="${LLM_DAILY_CAP:-200}"
LLM_API="${LLM_API:-chat}"
LLM_SECRET="${LLM_SECRET:-umich-api-key}"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
command -v gcloud >/dev/null || {
  echo "gcloud is not on PATH. Install the Google Cloud CLI and do the one-time setup in deploy/README.md." >&2
  exit 1
}
if [[ -z "$MODEL" ]]; then
  MODEL="$(sed -n 's/^DEFAULT_MODEL = "\([^"]*\)".*/\1/p' "$REPO/app/predictor.py")"
  [[ -n "$MODEL" ]] || { echo "Could not read the DEFAULT_MODEL line in app/predictor.py." >&2; exit 1; }
fi

ENV_VARS="DMAIC_MODEL=$MODEL,DMAIC_THREADS=$CPU"
if [[ "$MODEL" == "llm" ]]; then
  ENV_VARS+=",DMAIC_LLM_MODEL=$LLM_MODEL,DMAIC_LLM_DAILY_CAP=$LLM_DAILY_CAP,DMAIC_LLM_API=$LLM_API"
  SECRET_ARGS=(--set-secrets "UMICH_API_KEY=${LLM_SECRET}:latest")
  echo "LLM mode: $LLM_MODEL, at most $LLM_DAILY_CAP gateway calls per instance per UTC day, key from secret $LLM_SECRET"
else
  SECRET_ARGS=(--clear-secrets)  # a non-LLM revision should not hold the key at all
fi

echo "Deploying $SERVICE to project $PROJECT_ID, region $REGION, DMAIC_MODEL=$MODEL"
echo "(instances $MIN_INSTANCES-$MAX_INSTANCES, $CPU CPU, $MEMORY). The first build takes several minutes."
cd "$REPO"
gcloud run deploy "$SERVICE" \
  --source . \
  --project "$PROJECT_ID" \
  --region "$REGION" \
  --allow-unauthenticated \
  --memory "$MEMORY" \
  --cpu "$CPU" \
  --cpu-boost \
  --min-instances "$MIN_INSTANCES" \
  --max-instances "$MAX_INSTANCES" \
  --session-affinity \
  --set-env-vars "$ENV_VARS"   "${SECRET_ARGS[@]}"

URL="$(gcloud run services describe "$SERVICE" --project "$PROJECT_ID" --region "$REGION" --format 'value(status.url)')"
echo
echo "Live at: $URL"
