param([string]$DistPath = "dist\Speaking Lab")

# Сборка Speaking Lab.exe (один файл) в папку dist\Speaking Lab
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$py = ".\.venv\Scripts\python.exe"

& $py -m PyInstaller --noconfirm --clean --onefile --windowed `
    --icon "testovichok/assets/speaking_lab.ico" `
    --name "Speaking Lab" `
    --hidden-import testovichok.teacher `
    --add-data "testovichok/assets;testovichok/assets" `
    --exclude-module tkinter `
    --distpath $DistPath `
    run.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller завершился с ошибкой" }

Copy-Item "ИНСТРУКЦИЯ.md", "TELEGRAM.md", "ПОЧТА-ЯНДЕКС.md" $DistPath -Force
Write-Host (Join-Path $DistPath "Speaking Lab.exe")
