$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$taskRoot = 'D:\Games\STT_TTS_project'
$source = Join-Path $taskRoot 'tools\t-one'
$env:PYTHONPATH = Join-Path $projectRoot 'src'
$env:UV_CACHE_DIR = Join-Path $taskRoot 'cache\uv'
$env:TEMP = Join-Path $taskRoot 'tmp'
$env:TMP = $env:TEMP
$env:PYTHONDONTWRITEBYTECODE = '1'
$python = Join-Path $taskRoot 'envs\py312\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Сначала запусти scripts/setup.ps1' }
if (-not (Test-Path -LiteralPath $source)) {
    git clone https://github.com/voicekit-team/T-one.git $source
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось скачать код T-one' }
}
git -C $source checkout '3c5b6c015038173840e62cea99e10cdb1c759116'
if ($LASTEXITCODE -ne 0) { throw 'Не удалось выбрать проверенную версию T-one' }
uv pip install --python $python 'pyctcdecode==0.5.0'
if ($LASTEXITCODE -ne 0) { throw 'Не удалось установить зависимости T-one' }
& $python -m stt_tts.prepare_tone
if ($LASTEXITCODE -ne 0) { throw 'Не удалось подготовить веса T-one' }
