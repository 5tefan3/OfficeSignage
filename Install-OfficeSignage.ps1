<#
    .SYNOPSIS
        Installs or updates the Office Signage server on Windows Server.
    .DESCRIPTION
        Copies the app to the install folder, creates a Python virtual environment,
        installs headless Chromium for screenshot mode, writes data\config.json on first install, opens the firewall port on the
        Domain and Private profiles, and registers a scheduled task that starts the
        server at boot as LOCAL SERVICE and restarts it if it stops.
        Running it again updates the code and keeps content, settings and password.
        Requires Python 3.11 or later installed for all users.
    .EXAMPLE
        .\Install-OfficeSignage.ps1
    .EXAMPLE
        .\Install-OfficeSignage.ps1 -Port 8090 -PythonPath "C:\Program Files\Python313\python.exe"
    .EXAMPLE
        .\Install-OfficeSignage.ps1 -Uninstall
#>
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [string]$InstallPath = "$($env:ProgramFiles)\OfficeSignage",

    [ValidateRange(1, 65535)]
    [int]$Port = 8080,

    [string]$PythonPath,

    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$taskName = "OfficeSignage"
$firewallRuleName = "Office Signage (TCP $($Port))"
$sourcePath = $PSScriptRoot

function Find-Python {
    <#
        .SYNOPSIS
            Returns the path of a Python 3.11+ interpreter that LOCAL SERVICE can run.
        .EXAMPLE
            $python = Find-Python -PythonPath "C:\Program Files\Python313\python.exe"
    #>
    [CmdletBinding()]
    param(
        [string]$PythonPath
    )

    $candidates = @()
    if(-not [string]::IsNullOrWhiteSpace($PythonPath)) {
        $candidates += $PythonPath
    } else {
        $candidates += Get-ChildItem -Path "$($env:ProgramFiles)\Python3*\python.exe" -ErrorAction SilentlyContinue |
            Sort-Object -Property FullName -Descending |
            Select-Object -ExpandProperty FullName
        $command = Get-Command -Name "python.exe" -ErrorAction SilentlyContinue
        # The WindowsApps python.exe is only a Microsoft Store shortcut, not a real interpreter.
        if($null -ne $command -and $command.Source -notlike "*\WindowsApps\*") {
            $candidates += $command.Source
        }
    }

    foreach($candidate in $candidates) {
        if(-not (Test-Path -Path $candidate)) {
            continue
        }

        $version = & $candidate -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if($null -eq $version) {
            continue
        }

        if([version]$version -lt [version]"3.11") {
            Write-Warning "Skipping $($candidate): Python $($version) is older than 3.11"
            continue
        }

        # LOCAL SERVICE cannot read a per-user install under C:\Users.
        if($candidate -like "$($env:SystemDrive)\Users\*") {
            Write-Warning "Skipping $($candidate): installed per user. Install Python for all users."
            continue
        }

        return $candidate
    }

    throw "Python 3.11 or later (installed for all users) was not found. Install it from python.org and tick 'Install for all users', or pass -PythonPath."
}

function Test-PortAvailable {
    <#
        .SYNOPSIS
            Throws with a clear reason if the server cannot listen on the TCP port.
        .EXAMPLE
            Test-PortAvailable -Port 8080
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [ValidateRange(1, 65535)]
        [int]$Port
    )

    $listener = New-Object -TypeName System.Net.Sockets.TcpListener -ArgumentList ([System.Net.IPAddress]::Any), $Port
    try {
        $listener.Start()
    } catch {
        $owner = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        if($null -ne $owner) {
            $process = Get-Process -Id $owner.OwningProcess -ErrorAction SilentlyContinue
            throw "Port $($Port) is already used by $($process.ProcessName) (PID $($owner.OwningProcess)). Run again with -Port <another port>."
        }

        # Hyper-V, WSL and containers reserve port ranges; binding inside one fails with WinError 10013.
        $excluded = & netsh.exe interface ipv4 show excludedportrange protocol=tcp | Out-String
        throw "Windows does not allow port $($Port) (probably a reserved port range). Run again with -Port <another port>.`nReserved ranges:`n$($excluded)"
    } finally {
        $listener.Stop()
    }

}

if($Uninstall) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Get-NetFirewallRule -DisplayName "Office Signage (TCP *)" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Write-Host "Removed the scheduled task and firewall rule. Files and content are kept in $($InstallPath)."
    return
}

$python = Find-Python -PythonPath $PythonPath
Write-Host "Using Python: $($python)"

# Stop a running copy so its files can be replaced.
if($null -ne (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue)) {
    Stop-ScheduledTask -TaskName $taskName
    Start-Sleep -Seconds 2
}

Test-PortAvailable -Port $Port

Write-Host "Copying application to $($InstallPath)"
$dataPath = Join-Path -Path $InstallPath -ChildPath "data"
New-Item -ItemType Directory -Path $dataPath -Force | Out-Null
$appPath = Join-Path -Path $InstallPath -ChildPath "signage"
if(Test-Path -Path $appPath) {
    Remove-Item -Path $appPath -Recurse -Force
}

Copy-Item -Path (Join-Path -Path $sourcePath -ChildPath "signage") -Destination $InstallPath -Recurse -Force
Copy-Item -Path (Join-Path -Path $sourcePath -ChildPath "requirements.txt") -Destination $InstallPath -Force
Get-ChildItem -Path $appPath -Filter "__pycache__" -Directory -Recurse | Remove-Item -Recurse -Force

Write-Host "Installing Python packages"
$venvPath = Join-Path -Path $InstallPath -ChildPath ".venv"
$venvPython = Join-Path -Path $venvPath -ChildPath "Scripts\python.exe"
if(-not (Test-Path -Path $venvPython)) {
    & $python -m venv $venvPath
    if($LASTEXITCODE -ne 0) {
        throw "Could not create the virtual environment"
    }

}

& $venvPython -m pip install --quiet --upgrade pip
& $venvPython -m pip install --quiet --upgrade -r (Join-Path -Path $InstallPath -ChildPath "requirements.txt")
if($LASTEXITCODE -ne 0) {
    throw "pip install failed"
}

# Screenshot mode needs a headless Chromium. It goes inside the install folder
# because LOCAL SERVICE cannot see the per-user default location.
Write-Host "Installing headless Chromium for screenshot mode"
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path -Path $InstallPath -ChildPath "browsers"
New-Item -ItemType Directory -Path $env:PLAYWRIGHT_BROWSERS_PATH -Force | Out-Null
& $venvPython -m playwright install --only-shell chromium
if($LASTEXITCODE -ne 0) {
    Write-Warning "Chromium could not be installed. Screenshot mode will not work; everything else will."
}

# PowerPoint uploads are converted with LibreOffice; PDF uploads work without it.
$sofficePaths = @(
    "$($env:ProgramFiles)\LibreOffice\program\soffice.exe",
    "$(${env:ProgramFiles(x86)})\LibreOffice\program\soffice.exe"
)
$soffice = $sofficePaths | Where-Object { Test-Path -Path $_ } | Select-Object -First 1
if($null -eq $soffice) {
    Write-Warning "LibreOffice was not found, so PowerPoint uploads can't be converted (PDF uploads work). Install it from https://www.libreoffice.org or with: winget install TheDocumentFoundation.LibreOffice"
} else {
    Write-Host "LibreOffice found: $($soffice)"
}

$configFile = Join-Path -Path $dataPath -ChildPath "config.json"
$newPassword = $null
if(Test-Path -Path $configFile) {
    $config = Get-Content -Path $configFile -Raw | ConvertFrom-Json
    $config | Add-Member -NotePropertyName "port" -NotePropertyValue $Port -Force
} else {
    $bytes = New-Object -TypeName byte[] -ArgumentList 12
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $newPassword = [Convert]::ToBase64String($bytes).Replace("+", "").Replace("/", "").Replace("=", "")
    $config = [ordered]@{
        host           = "0.0.0.0"
        port           = $Port
        admin_user     = "admin"
        admin_password = $newPassword
        max_upload_mb  = 2048
    }
}

$utf8NoBom = New-Object -TypeName System.Text.UTF8Encoding -ArgumentList $false
[System.IO.File]::WriteAllText($configFile, ($config | ConvertTo-Json), $utf8NoBom)

# Only admins and the service may touch the code, and only the service may write
# data. config.json holds the admin password, so ordinary users get no access.
Write-Host "Setting folder permissions"
& icacls.exe $InstallPath /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-19:(OI)(CI)RX" | Out-Null
& icacls.exe $dataPath /grant:r "*S-1-5-19:(OI)(CI)M" | Out-Null

Write-Host "Opening firewall port $($Port) (Domain and Private networks)"
Get-NetFirewallRule -DisplayName "Office Signage (TCP *)" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
$firewallParams = @{
    DisplayName = $firewallRuleName
    Direction   = "Inbound"
    Protocol    = "TCP"
    LocalPort   = $Port
    Action      = "Allow"
    Profile     = @("Domain", "Private")
}

New-NetFirewallRule @firewallParams | Out-Null

Write-Host "Registering scheduled task '$($taskName)'"
$actionParams = @{
    Execute          = $venvPython
    Argument         = "-m signage"
    WorkingDirectory = $InstallPath
}

$settingsParams = @{
    AllowStartIfOnBatteries    = $true
    DontStopIfGoingOnBatteries = $true
    StartWhenAvailable         = $true
    RestartCount               = 999
    RestartInterval            = New-TimeSpan -Minutes 1
    ExecutionTimeLimit         = [TimeSpan]::Zero
    MultipleInstances          = "IgnoreNew"
}

$taskParams = @{
    TaskName    = $taskName
    Description = "Office Signage server (http://$($env:COMPUTERNAME):$($Port)/admin)"
    Action      = New-ScheduledTaskAction @actionParams
    Trigger     = New-ScheduledTaskTrigger -AtStartup
    Principal   = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\LOCAL SERVICE" -LogonType ServiceAccount
    Settings    = New-ScheduledTaskSettingsSet @settingsParams
    Force       = $true
}

Register-ScheduledTask @taskParams | Out-Null
Start-ScheduledTask -TaskName $taskName

Write-Host "Waiting for the server to start"
$started = $false
foreach($attempt in 1..20) {
    Start-Sleep -Seconds 1
    try {
        $response = Invoke-WebRequest -Uri "http://localhost:$($Port)/api/playlist" -UseBasicParsing -TimeoutSec 2
        if($response.StatusCode -eq 200) {
            $started = $true
            break
        }

    } catch {
        continue
    }

}

if(-not $started) {
    Write-Warning "The server did not answer. Check $($dataPath)\logs\signage.log"
    return
}

Write-Host ""
Write-Host "Office Signage is running." -ForegroundColor Green
Write-Host "  Admin:  http://$($env:COMPUTERNAME):$($Port)/admin"
Write-Host "  Player: http://$($env:COMPUTERNAME):$($Port)/player   (open this on the TV)"
if($null -ne $newPassword) {
    Write-Host "  Login:  admin / $($newPassword)" -ForegroundColor Yellow
    Write-Host "  The password is stored in $($configFile)."
}
