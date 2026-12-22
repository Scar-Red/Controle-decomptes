[CmdletBinding()]
param(
    [ValidateSet("mtp", "transformers")]
    [string]$Mode = "mtp"
)

$ErrorActionPreference = "Stop"
Push-Location -LiteralPath $PSScriptRoot
$originalBackend = $env:GLM_OCR_BACKEND
$originalBatch = $env:GLM_OCR_BATCH_SIZE
$originalMemory = $env:VLLM_GPU_MEMORY_UTILIZATION

function Invoke-OcrCompose {
    param([string[]]$Options)
    & docker compose @Options
    if ($LASTEXITCODE -ne 0) { throw "La commande Docker Compose a échoué (code $LASTEXITCODE)." }
}

function Start-OcrServices {
    param([string]$Backend, [int]$Batch)
    $env:GLM_OCR_BACKEND = $Backend
    $env:GLM_OCR_BATCH_SIZE = "$Batch"
    Invoke-OcrCompose ($application + @("up", "-d", "--no-deps", "--wait", "ai", "invoice"))
}

function Set-OcrMemoryLimit {
    # Windows and other applications also use the laptop GPU. Leave 512 MiB free.
    $config = & docker compose @server config --format json | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw "Configuration GPU invalide." }
    $arguments = $config.services.'ocr-mtp'.command
    $target = [double]$arguments[([Array]::IndexOf($arguments, "--gpu-memory-utilization") + 1)]
    if ($target -le 0 -or $target -gt 1) { throw "Limite de mémoire GPU invalide." }
    if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) { return }
    $memory = & nvidia-smi -i 0 --query-gpu=memory.total,memory.free --format=csv,noheader,nounits
    if ($LASTEXITCODE -ne 0 -or $memory -notmatch '^\s*(\d+)\s*,\s*(\d+)\s*$') { return }
    $available = [Math]::Floor(100 * ([int]$Matches[2] - 512) / [int]$Matches[1]) / 100
    if ($available -le 0) { throw "Mémoire GPU libre insuffisante." }
    $limit = [Math]::Min($target, $available)
    $env:VLLM_GPU_MEMORY_UTILIZATION = $limit.ToString([Globalization.CultureInfo]::InvariantCulture)
    Write-Output "Plafond de VRAM pour vLLM : $($limit * 100) % ($($Matches[2]) Mio libres)."
}

try {
    $application = @("-f", "compose.yaml", "-f", "compose.gpu.yaml")
    if (Test-Path -LiteralPath "compose.api-test.yaml") {
        $application += @("-f", "compose.api-test.yaml")
    }
    $server = @("-f", "compose.mtp.yaml")
    if ($Mode -eq "transformers") {
        Invoke-OcrCompose ($server + @("down"))
        Start-OcrServices "transformers" 1
        return
    }

    # Resolve the image before interrupting a working CUDA service.
    Invoke-OcrCompose ($server + @("pull", "--policy", "missing"))
    Invoke-OcrCompose ($application + @("build", "ai", "invoice"))
    try {
        Invoke-OcrCompose ($application + @("stop", "invoice", "ai"))
        Invoke-OcrCompose ($server + @("stop", "ocr-mtp"))
        Set-OcrMemoryLimit
        Invoke-OcrCompose ($server + @("up", "-d", "--wait", "--wait-timeout", "600"))
        Start-OcrServices "mtp" 2
        $probe = @'
from io import BytesIO
from PIL import Image, ImageDraw
from app.services.glm_ocr import GlmOcr
page = Image.new("RGB", (512, 128), "white")
ImageDraw.Draw(page).text((32, 30), "TEST 123", fill="black", font_size=48)
out = BytesIO()
page.save(out, "PNG")
model = GlmOcr.connect()
assert model and model.use_mtp
rows = model.read(out.getvalue(), table=False, timeout=120, required=True)
assert "123" in " ".join(" ".join(row) for row in rows), "Le test OCR ne retrouve pas les chiffres attendus."
'@
        $probe | & docker compose @application exec -T ai python -
        if ($LASTEXITCODE -ne 0) { throw "Échec du test GLM-OCR MTP." }
        Write-Output "GLM-OCR MTP opérationnel."
    } catch {
        Write-Warning "Échec du serveur MTP. Rétablissement de GLM-OCR CUDA."
        & docker compose @server logs --tail 35 ocr-mtp
        & docker compose @server down
        Start-OcrServices "transformers" 1
        throw
    }
} finally {
    $env:GLM_OCR_BACKEND = $originalBackend
    $env:GLM_OCR_BATCH_SIZE = $originalBatch
    $env:VLLM_GPU_MEMORY_UTILIZATION = $originalMemory
    Pop-Location
}
