# Re-runnable installer for Zuxxy. Run:  powershell -ExecutionPolicy Bypass -File setup_tidy.ps1
$ErrorActionPreference = "Stop"
$here  = Split-Path -Parent $MyInvocation.MyCommand.Path
$data  = Join-Path $env:LOCALAPPDATA "TidyBot"
$venv  = Join-Path $data "venv"
$model = "qwen3:4b-instruct"

Write-Host "1/5  Ollama (local AI engine)"
$ollama = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
if (-not (Test-Path $ollama)) {
    winget install --id Ollama.Ollama -e --silent --accept-package-agreements --accept-source-agreements
}
# keep RAM use low: one model, one request at a time
[Environment]::SetEnvironmentVariable("OLLAMA_NUM_PARALLEL", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_MAX_LOADED_MODELS", "1", "User")
# Zuxxy starts Ollama itself when you open it, so it doesn't need to run at Windows startup
$startup = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup\Ollama.lnk"
if (Test-Path $startup) { Remove-Item $startup -Force }

Write-Host "2/5  Python environment ($venv)"
New-Item -ItemType Directory -Force $data | Out-Null
if (-not (Test-Path (Join-Path $venv "Scripts\python.exe"))) { python -m venv $venv }
& (Join-Path $venv "Scripts\python.exe") -m pip install --quiet --upgrade pip
& (Join-Path $venv "Scripts\python.exe") -m pip install --quiet -r (Join-Path $here "requirements.txt")

Write-Host "3/5  AI model $model (~2.5 GB, one time)"
$running = $true
try { Invoke-RestMethod http://127.0.0.1:11434/api/version -TimeoutSec 2 | Out-Null } catch { $running = $false }
if (-not $running) { Start-Process $ollama -ArgumentList "serve" -WindowStyle Hidden; Start-Sleep 4 }
& $ollama pull $model

Write-Host "4/5  Icon"
& (Join-Path $venv "Scripts\python.exe") -c "import sys; sys.path.insert(0, r'$here'); from PySide6.QtGui import QGuiApplication; app=QGuiApplication([]); from tidy.robot import robot_image; from tidy.config import ICON_FILE; robot_image(256).save(str(ICON_FILE))"

Write-Host "5/5  Shortcuts (Desktop + Start menu)"
$shell = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath("Desktop"), (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"))) {
    $old = Join-Path $dir "Tidy.lnk"            # the app's previous name
    if (Test-Path $old) { Remove-Item $old -Force }
    $lnk = $shell.CreateShortcut((Join-Path $dir "Zuxxy.lnk"))
    $lnk.TargetPath = Join-Path $venv "Scripts\pythonw.exe"
    $lnk.Arguments = '"' + (Join-Path $here "run_tidy.pyw") + '"'
    $lnk.WorkingDirectory = $here
    $lnk.IconLocation = Join-Path $data "tidy.ico"
    $lnk.Description = "Zuxxy - your local file organizer robot"
    $lnk.Save()
}
Write-Host "Done! Double-click 'Zuxxy' on your Desktop, then press Win + O anytime."
