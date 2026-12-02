param([int]$Port = 8000)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'Create .venv and install backend/requirements.txt; see README.md.'
}
if (-not (Test-Path -LiteralPath (Join-Path $Root 'frontend/dist/index.html') -PathType Leaf)) {
    throw 'Build the frontend first; see README.md.'
}
Push-Location -LiteralPath $Root
$OpenCvLogLevel = $env:OPENCV_LOG_LEVEL
$FfmpegLogLevel = $env:OPENCV_FFMPEG_LOGLEVEL
try {
    if ($env:PARKVIEW_MODE -eq 'live') {
        # Set before starting Python so the native libraries do not log camera URLs.
        $env:OPENCV_LOG_LEVEL = 'SILENT'
        $env:OPENCV_FFMPEG_LOGLEVEL = '-8'
    }
    & $Python -m uvicorn backend.main:app --host 127.0.0.1 --port $Port
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
} finally {
    $env:OPENCV_LOG_LEVEL = $OpenCvLogLevel
    $env:OPENCV_FFMPEG_LOGLEVEL = $FfmpegLogLevel
    Pop-Location
}
