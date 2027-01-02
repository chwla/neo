# Installs or updates Neo on Windows, for this user only. No administrator needed.
#   powershell -ExecutionPolicy Bypass -c "irm https://github.com/chwla/neo/releases/latest/download/install.ps1 | iex"
# Program: %LOCALAPPDATA%\Neo\app-*, replaced by an update. Your data: %LOCALAPPDATA%\Neo\data,
# never touched here. Works in the Windows PowerShell every Windows 10 and 11 has.
& {
    $ErrorActionPreference = "Stop"
    $ProgressPreference = "SilentlyContinue"  # its progress bar makes downloads many times slower
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $From = if ($Env:NEO_INSTALL_FROM) { $Env:NEO_INSTALL_FROM } else { "https://github.com/chwla/neo/releases/latest/download" }
    $Python = if ($Env:NEO_INSTALL_PYTHON) { $Env:NEO_INSTALL_PYTHON } else { "3.13" }
    $Root = if ($Env:NEO_INSTALL_ROOT) { $Env:NEO_INSTALL_ROOT } else { Join-Path $Env:LOCALAPPDATA "Neo" }
    $UvVersion = "0.11.26"
    $Uv, $Sum = if ($Env:PROCESSOR_ARCHITECTURE -eq "ARM64" -or $Env:PROCESSOR_ARCHITEW6432 -eq "ARM64") {
        "aarch64-pc-windows-msvc", "98246149741f558e25e45ecf2b0b20f34de0634269f2bf0dcb4012d4b6ba289a"
    } else { "x86_64-pc-windows-msvc", "4e1278ede866be6c0bf32d2f466cc6de7a9fb399ecf20c9ce2d186e52424be47" }

    function Get-File($Source, $Path) {
        if ($Source -like "http*") { Invoke-WebRequest -UseBasicParsing -TimeoutSec 100 -Uri $Source -OutFile $Path } else { Copy-Item -LiteralPath $Source -Destination $Path }
    }
    # .NET's own, here and for the zip: started from PowerShell 7 by way of another program,
    # Windows PowerShell finds 7's modules in place of its own, and has no Get-FileHash.
    function Get-Sum($Path) {
        $Stream = [IO.File]::OpenRead($Path)
        try { [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($Stream)).Replace("-", "").ToLowerInvariant() } finally { $Stream.Dispose() }
    }
    # Runs a program; its error output is text to show, not a reason for PowerShell to stop.
    function Invoke-Program($What, $Exe, [string[]]$Arguments) {
        $ErrorActionPreference = "Continue"
        & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } | Out-Host
        if ($LASTEXITCODE -ne 0) { throw $What }
    }

    $Tools = Join-Path $Root "tools"; $Data = Join-Path $Root "data"
    $New = Join-Path $Tools ("new-" + [guid]::NewGuid().ToString("N").Substring(0, 8)); $App = $null
    try {
        New-Item -ItemType Directory -Force -Path $Tools, $Data, $New | Out-Null
        $Current = Join-Path $Root "app"; $Old = Join-Path $Root "app.before"
        # An update that was cut off in the middle of the switch left only the way to the one before.
        if ((Test-Path -LiteralPath $Old) -and -not (Test-Path -LiteralPath $Current)) { [IO.Directory]::Move($Old, $Current) }
        $UvExe = Join-Path $Tools "uv.exe"
        $Have = if (Test-Path -LiteralPath $UvExe) { (& $UvExe --version) -split " " | Select-Object -Index 1 } else { "" }
        if ($Have -ne $UvVersion) {
            Write-Host "Fetching the package installer (uv $UvVersion)..."
            $Zip = Join-Path $New "uv.zip"
            Get-File "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-$Uv.zip" $Zip
            if ((Get-Sum $Zip) -ne $Sum) { throw "the package installer is damaged; run this again" }
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            [IO.Compression.ZipFile]::ExtractToDirectory($Zip, (Join-Path $New "uv"))
            Move-Item -Force -LiteralPath (Get-ChildItem -Recurse -LiteralPath (Join-Path $New "uv") -Filter "uv.exe" | Select-Object -First 1).FullName -Destination $UvExe
        }

        Write-Host "Fetching Neo..."
        $Packed = Join-Path $New "neo.tar.gz"
        Get-File "$From/neo.tar.gz" $Packed
        Get-File "$From/neo.tar.gz.sha256" "$Packed.sha256"
        if ((Get-Sum $Packed) -ne ((Get-Content -LiteralPath "$Packed.sha256" -TotalCount 1) -split " ")[0]) { throw "the download is damaged; run this again" }
        $Unpacked = Join-Path $Root ("app-" + (Get-Date -Format "yyyyMMdd-HHmmss") + "-$PID")
        New-Item -ItemType Directory -Path $Unpacked | Out-Null; $App = $Unpacked
        # Windows's own tar: another one on PATH (Git's) reads C: as the name of a computer. It cannot
        # read every letter a user name may have, so it runs in the folder and gets a short path.
        Push-Location -LiteralPath $App
        try { Invoke-Program "Neo could not be unpacked" (Join-Path $Env:SystemRoot "System32\tar.exe") @("-xzf", "..\tools\$(Split-Path -Leaf $New)\neo.tar.gz", "--strip-components", "1") } finally { Pop-Location }

        Write-Host "Installing Neo's packages (a few minutes the first time)..."
        $Env:UV_PYTHON_INSTALL_DIR = Join-Path $Tools "python"
        Invoke-Program "its packages could not be installed" $UvExe @("sync", "--quiet", "--frozen", "--no-dev", "--no-install-project", "--compile-bytecode", "--python", $Python, "--project", $App)
        $PythonExe = Join-Path $App ".venv\Scripts\python.exe"
        $Before = $Env:NEO_DATA_DIR; $Env:NEO_DATA_DIR = Join-Path $New "check"
        Push-Location -LiteralPath $App
        try { Invoke-Program "it does not start on this computer" $PythonExe @("-c", "import app.main") } finally { Pop-Location; $Env:NEO_DATA_DIR = $Before }

        # Made before anything is switched over: when this fails, the old Neo is still all there.
        $Next = Join-Path $Root "app.next"
        if (Test-Path -LiteralPath $Next) { [IO.Directory]::Delete($Next) }
        New-Item -ItemType Junction -Path $Next -Value $App | Out-Null

        # Written last and moved into place, so an update that fails leaves the old Neo working.
        # cmd reads a file in the computer's own code page: %~dp0 keeps a user name with accents out of it.
        $Folder = Split-Path -Leaf $App
        $Lines = "@echo off", "rem Starts Neo. Written by Neo's installer.", "title Neo", "if not defined NEO_DATA_DIR set ""NEO_DATA_DIR=%~dp0data""",
            "set START=app.cli.launch", "if ""%~1""==""app"" set START=app.desk", "if ""%~1""==""ask"" set START=app.desk",
            "cd /d ""%~dp0$Folder"" && "".venv\Scripts\python.exe"" -m %START% %*", "if errorlevel 1 pause"
        [IO.File]::WriteAllLines((Join-Path $New "neo.cmd"), $Lines, [Text.Encoding]::ASCII)
        Move-Item -Force -LiteralPath (Join-Path $New "neo.cmd") -Destination (Join-Path $Root "neo.cmd")
        $App = $null
        # The Start menu, and wherever people put its entry, lead through this folder to the newest one.
        # The way to the version before is kept until the new one stands, and put back otherwise.
        if (Test-Path -LiteralPath $Old) { [IO.Directory]::Delete($Old) }
        if (Test-Path -LiteralPath $Current) { [IO.Directory]::Move($Current, $Old) }
        [IO.Directory]::Move($Next, $Current)
        # The new one stands. What is left of the switch goes now, or with the next update.
        try { if (Test-Path -LiteralPath $Old) { [IO.Directory]::Delete($Old) } } catch { }
        # A Neo that is still running loads files from its own version, so none is removed then.
        # The version before this one stays in any case.
        $Data = if ($Env:NEO_DATA_DIR) { $Env:NEO_DATA_DIR } else { Join-Path $Root "data" }
        Push-Location -LiteralPath (Join-Path $Root $Folder)
        try { & $PythonExe -m app.core.server_lock $Data } finally { Pop-Location }
        if ($LASTEXITCODE -ne 0) { Write-Host "Neo is still running. Quit it and start it again to use the new version." }
        else { Get-ChildItem -Directory -Path $Root -Filter "app-*" | Where-Object { $_.Name -ne $Folder } | Sort-Object Name -Descending | Select-Object -Skip 1 | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue }

        if (-not $Env:NEO_INSTALL_ROOT) {
            try {
                $Link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath("Programs")) "Neo.lnk"))
                $Link.TargetPath = Join-Path $Current ".venv\Scripts\pythonw.exe"; $Link.Arguments = "-m app.desk --data ""$(Join-Path $Root "data")"""
                $Link.WorkingDirectory = $Current; $Link.IconLocation = Join-Path $Current "frontend\dist\neo.ico"; $Link.Description = "Your local AI assistant"; $Link.Save()
                Write-Host "Neo is installed. Start it from the Start menu: Neo. Its icon is beside the clock."
            } catch { Write-Host "Neo is installed, but could not be added to the Start menu." }
        }
        Write-Host "Or run:  $(Join-Path $Root "neo.cmd")"
        if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) { Write-Host "Neo needs Ollama to run models on this computer. Get it from https://ollama.com/download" }
    } catch {
        Write-Host "Neo was not installed: $($_.Exception.Message)" -ForegroundColor Red
        if ($Old -and (Test-Path -LiteralPath $Old) -and -not (Test-Path -LiteralPath $Current)) { [IO.Directory]::Move($Old, $Current) }
        if ($Next -and (Test-Path -LiteralPath $Next)) { [IO.Directory]::Delete($Next) }
        if ($App) { Remove-Item -Recurse -Force -LiteralPath $App -ErrorAction SilentlyContinue }
    } finally {
        Remove-Item -Recurse -Force -LiteralPath $New -ErrorAction SilentlyContinue
    }
}
