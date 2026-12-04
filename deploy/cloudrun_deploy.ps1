<#
.SYNOPSIS
  Build this repository on Cloud Build and deploy it to Cloud Run as "dmaic-planner".

.DESCRIPTION
  Runs `gcloud run deploy --source .` from the repository root, then prints the
  public URL. Do the one-time setup in deploy/README.md first. Every deploy sets
  the environment variables from scratch (--set-env-vars), so nothing is left
  over from an earlier revision.

.EXAMPLE
  .\deploy\cloudrun_deploy.ps1
.EXAMPLE
  .\deploy\cloudrun_deploy.ps1 -MinInstances 1
.EXAMPLE
  .\deploy\cloudrun_deploy.ps1 -Model llm
  Paid LLM on the U-M gateway, c2 as fallback. The key comes from the Secret
  Manager secret named by -LlmSecret (one-time setup in deploy/README.md); it is
  never passed on the command line or stored as a plain environment variable.
.EXAMPLE
  .\deploy\cloudrun_deploy.ps1 -ProjectId another-project -Region us-east1 -Model placeholder
#>
param(
    [string]$ProjectId = "dmaic-planner-ari510",
    [string]$Region = "us-central1",
    # Empty = the DEFAULT_MODEL line in app/predictor.py.
    [string]$Model = "",
    [int]$MinInstances = 0,
    [int]$MaxInstances = 2,
    [string]$Memory = "2Gi",
    [int]$Cpu = 1,
    [string]$Service = "dmaic-planner",
    # Only used with -Model llm.
    [string]$LlmModel = "gpt-5.6-terra",
    [int]$LlmDailyCap = 200,
    [ValidateSet("chat", "responses")][string]$LlmApi = "chat",
    [string]$LlmSecret = "umich-api-key"
)
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot

if (-not (Get-Command gcloud -ErrorAction SilentlyContinue)) {
    throw "gcloud is not on PATH. Install the Google Cloud CLI and do the one-time setup in deploy/README.md."
}
if (-not $Model) {
    $match = Select-String -Path (Join-Path $repo "app/predictor.py") -Pattern '^DEFAULT_MODEL = "([^"]+)"'
    if (-not $match) { throw "Could not read the DEFAULT_MODEL line in app/predictor.py." }
    $Model = $match.Matches[0].Groups[1].Value
}

$envVars = "DMAIC_MODEL=$Model,DMAIC_THREADS=$Cpu"
if ($Model -eq "llm") {
    $envVars += ",DMAIC_LLM_MODEL=$LlmModel,DMAIC_LLM_DAILY_CAP=$LlmDailyCap,DMAIC_LLM_API=$LlmApi"
    # --set-secrets replaces the service's secret list, so nothing stale survives.
    $secretArgs = @("--set-secrets", "UMICH_API_KEY=${LlmSecret}:latest")
    Write-Host "LLM mode: $LlmModel, at most $LlmDailyCap gateway calls per instance per UTC day, key from secret $LlmSecret"
} else {
    # A non-LLM revision should not hold the key at all.
    $secretArgs = @("--clear-secrets")
}

Write-Host "Deploying $Service to project $ProjectId, region $Region, DMAIC_MODEL=$Model"
Write-Host "(instances $MinInstances-$MaxInstances, $Cpu CPU, $Memory). The first build takes several minutes."
Push-Location $repo
try {
    gcloud run deploy $Service `
        --source . `
        --project $ProjectId `
        --region $Region `
        --allow-unauthenticated `
        --memory $Memory `
        --cpu $Cpu `
        --cpu-boost `
        --min-instances $MinInstances `
        --max-instances $MaxInstances `
        --session-affinity `
        --set-env-vars $envVars `
        @secretArgs
    if ($LASTEXITCODE -ne 0) { throw "gcloud run deploy failed (exit code $LASTEXITCODE)." }

    $url = gcloud run services describe $Service --project $ProjectId --region $Region --format "value(status.url)"
    Write-Host ""
    Write-Host "Live at: $url"
}
finally {
    Pop-Location
}
