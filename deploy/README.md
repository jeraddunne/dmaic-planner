# Deploying the DMAIC Planner app to Google Cloud Run

The app runs from the `Dockerfile` at the repository root. Cloud Run builds that file
on Google's servers (`gcloud run deploy --source .`) and gives it a public HTTPS link.
Running and testing the app locally is covered in [`app/README.md`](../app/README.md).

Settings the scripts use: project `dmaic-planner-ari510`, service name `dmaic-planner`,
region `us-central1`, model `c2`, 1 CPU, 2 GiB memory, 0 to 2 instances, public (no
sign-in), session affinity on.

## One-time setup

Already done for `dmaic-planner-ari510` (project created, billing linked, the three
services enabled); kept here for anyone setting up their own project. Steps 2 to 4
happen in the browser.

1. Install the Google Cloud CLI and check it works: `gcloud --version`
2. Redeem the course coupon (from Lab 4). It creates a billing account that holds the credits.
3. In the [Cloud console](https://console.cloud.google.com/projectcreate), create a project
   and write down its **project ID** (not the name).
4. Link the project to the coupon's billing account: Billing > My projects > Change billing.
   Optional but sensible: Billing > Budgets & alerts > create a small budget with an email
   alert, so a mistake cannot quietly use the credits.
5. Sign in and point the CLI at the project:

   ```
   gcloud auth login
   gcloud config set project PROJECT_ID
   ```

6. Turn on the three services the deploy uses:

   ```
   gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
   ```

## Deploy

From the repository root, after `gcloud auth login`:

```powershell
# Windows PowerShell
.\deploy\cloudrun_deploy.ps1
```

```bash
# macOS, Linux, Cloud Shell
bash deploy/cloudrun_deploy.sh
```

The first deploy asks to create an Artifact Registry repository named
`cloud-run-source-deploy`; answer **Y**. The build takes several minutes the first
time (it installs CPU-only PyTorch and bakes the sentence encoder into the image).
The script ends by printing the public URL. Open it, click an example, then
**Recommend a route**.

Options: `-ProjectId` (default `dmaic-planner-ari510`), `-Region` (default
`us-central1`), `-Model`, `-MinInstances` (default 0), `-MaxInstances` (default 2),
`-Memory` (default `2Gi`), `-Cpu` (default 1). In the bash script:
`deploy/cloudrun_deploy.sh [PROJECT_ID] [REGION] [MODEL]`, and `MIN_INSTANCES=1`,
`MAX_INSTANCES`, `MEMORY`, `CPU` as environment variables.

Only these files are uploaded (`.gcloudignore` is an allowlist): `Dockerfile`,
`.dockerignore`, `app/`, `src/`, `rules/` and `models/phase3/c2/model.json`. The tests,
`docs/`, `data/` and any local virtual environment stay on your computer.

## Which model runs

The app loads whatever `DMAIC_MODEL` names. The deploy scripts default it to the
`DEFAULT_MODEL` line in `app/predictor.py` (now `c2`), so switching for good is one line
in that file, then deploy again. For a one-off deploy without changing the file:
`-Model placeholder` deploys the keyword-rules placeholder, which is useful only to check
a deployment without the model. See `app/README.md` for the accepted values.

## The paid LLM (`-Model llm`)

`-Model llm` makes a frontier model on the U-M AI gateway score each narrative, with c2
answering whenever the gateway fails, the reply is unusable, or the daily cap is reached
(`app/llm_predictor.py`). The page shows the 50/50 blend of the LLM's and c2's probabilities (`DMAIC_LLM_BLEND`, default 0.5), the setting the paired validation found best calibrated (`docs/llm_validation.md`). Every result says which model answered.

**The key lives in Secret Manager, never in the image, the repo, the command line or a
plain environment variable.** Local key files are kept out of the build by `.gcloudignore`
and `.dockerignore`, and the container never reads them.

One-time setup (PowerShell; the default secret name is `umich-api-key`):

```
gcloud services enable secretmanager.googleapis.com

# Reads the key from stdin, so it never lands in shell history: paste it, press
# Enter, then Ctrl+Z and Enter. (A trailing newline is harmless; the app strips it.)
gcloud secrets create umich-api-key --replication-policy=automatic --data-file=-

# Let the Cloud Run runtime service account read this one secret, nothing else.
$PN = gcloud projects describe dmaic-planner-ari510 --format "value(projectNumber)"
gcloud secrets add-iam-policy-binding umich-api-key `
  --member "serviceAccount:${PN}-compute@<developer-service-account-domain>" `
  --role roles/secretmanager.secretAccessor
```

Deploy with `.\deploy\cloudrun_deploy.ps1 -Model llm` (options: `-LlmModel`, `-LlmDailyCap`,
`-LlmApi chat|responses`, `-LlmSecret`; `python -m app.llm_predictor --probe` tells you which API your key and model need). Deploying any other model runs `--clear-secrets`, so that revision does not
hold the key.

**After you rotate the key** on the U-M toolkit page, add it as a new version and redeploy
so new instances pick it up:

```
gcloud secrets versions add umich-api-key --data-file=-
.\deploy\cloudrun_deploy.ps1 -Model llm
```

**Cost guard.** The app is public, so every visitor spends your gateway allowance.
`DMAIC_LLM_DAILY_CAP` (default 200) limits gateway calls per instance per UTC day, and
`--max-instances 2` keeps the total to about 400 a day. Past the cap, c2 answers and the
page says so. `-LlmDailyCap 0` turns the LLM off while keeping the LLM deployment. The count
lives in each instance's memory, so it starts again whenever Cloud Run starts a new instance (for
example after scaling to zero). Steady traffic stays within the cap, but bursty traffic spread over
a day can exceed it. If that matters, set a quota or alert on the Toolkit side.

## Current deployment

| | |
|---|---|
| Revision | `dmaic-planner-00005-tvq`, deployed 2026-11-28, serving 100% of traffic (00004-6n8 was the same model without the gateway disclosure) |
| Mode | `DMAIC_MODEL=llm`: `gpt-5.6-terra` (chat API), shown blended 50/50 with c2; c2 alone as fallback |
| Key | `UMICH_API_KEY` from Secret Manager `umich-api-key` (latest; version 1, created 2026-11-28). Only the Cloud Run runtime service account (the project's default compute account) can read it |
| Cap | 200 gateway calls per instance per UTC day, at most 2 instances |
| Roll back to c2 only | `gcloud run services update-traffic dmaic-planner --region us-central1 --to-revisions dmaic-planner-00003-bdx=100` |

Update this table after every deploy.

## Availability window (Dec 8 to Dec 10)

The app must work from the start of presentations (Tue Dec 8, 1:30 PM EST) until at
least 48 hours after they end (Thu Dec 10, 4:00 PM EST).

With 0 minimum instances (the default) the app costs nothing while idle, but the first
visit after a quiet spell waits for a cold start while a container boots and loads the
model. To keep one instance warm during the live demo only:

```
# before 1:30 PM EST on Dec 8
gcloud run services update dmaic-planner --region us-central1 --min-instances 1
# after the presentations end
gcloud run services update dmaic-planner --region us-central1 --min-instances 0
```

This is a cost tradeoff, and your call: a warm instance is billed for its CPU and
memory the whole time it is up, even with no visitors (current rates at
<https://cloud.google.com/run/pricing>). A few hours during the presentations is
small against the course credits; the full 48 hours costs proportionally more.
Running the deploy script again resets the minimum to 0 unless you pass
`-MinInstances 1`.

After Dec 10, 4:00 PM EST you may shut it down:
`gcloud run services delete dmaic-planner --region us-central1`.

## If something goes wrong

- **Permission error during the build** naming the project's default compute service account (its name ends in
  `-compute` at `developer.gserviceaccount.com`): newer projects build with that account, and it needs the Cloud Run Builder role.
  Grant it, using the exact account from the error message, then deploy again:

  ```
  gcloud projects add-iam-policy-binding dmaic-planner-ari510 --member=serviceAccount:ACCOUNT_FROM_ERROR --role=roles/run.builder
  ```

- **The page loads but predictions fail, or the service restarts**: Cloud console >
  Cloud Run > dmaic-planner > Logs. A "memory limit exceeded" line means raising
  `-Memory` to `4Gi`.
- **An API call that worked once says the session was not found**: with two instances
  running, the two requests of the curl call (see `app/README.md`) reached different
  instances. Browsers and `gradio_client` keep the session-affinity cookie and are not
  affected. Retry, or deploy with `-MaxInstances 1`.
