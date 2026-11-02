$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$taskRoot = 'D:\Games\STT_TTS_project'
$source = Join-Path $taskRoot 'tools\gigaam'
$env:PYTHONPATH = Join-Path $projectRoot 'src'
$env:UV_CACHE_DIR = Join-Path $taskRoot 'cache\uv'
$env:TEMP = Join-Path $taskRoot 'tmp'
$env:TMP = $env:TEMP
$env:PYTHONDONTWRITEBYTECODE = '1'
$python = Join-Path $taskRoot 'envs\py312\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Сначала запусти scripts/setup.ps1' }
if (-not (Test-Path -LiteralPath $source)) {
    git clone https://github.com/salute-developers/GigaAM.git $source
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось скачать исходники GigaAM' }
}
$revision = '7447938d791c4f3e643386ee22c33777004293a5'
git -C $source checkout $revision
if ($LASTEXITCODE -ne 0) { throw 'Не удалось выбрать проверенную версию GigaAM' }
uv pip install --python $python 'hydra-core==1.3.2' 'omegaconf==2.3.0'
if ($LASTEXITCODE -ne 0) { throw 'Не удалось установить зависимости GigaAM' }
& $python -m stt_tts.prepare_gigaam
if ($LASTEXITCODE -ne 0) { throw 'Не удалось подготовить веса GigaAM' }
