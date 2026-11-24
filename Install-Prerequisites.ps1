<#
    .SYNOPSIS
        Installs the latest Python 3 and LibreOffice for all users, for Office Signage.
    .DESCRIPTION
        Looks up the latest stable versions on python.org and documentfoundation.org,
        skips what is already installed at that version or newer, downloads the official
        installers, checks their digital signatures and installs them silently for all
        users (the Office Signage service account cannot use per-user installs).
        Python is needed to run Office Signage; LibreOffice converts PowerPoint uploads.
        Run it before Install-OfficeSignage.ps1. Use -WhatIf to only see what it would do.
    .EXAMPLE
        .\Install-Prerequisites.ps1
    .EXAMPLE
        .\Install-Prerequisites.ps1 -WhatIf
    .EXAMPLE
        .\Install-Prerequisites.ps1 -SkipLibreOffice
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch]$SkipPython,

    [switch]$SkipLibreOffice,

    [string]$DownloadPath = "$($env:TEMP)\OfficeSignagePrerequisites"
)

$ErrorActionPreference = "Stop"
# Invoke-WebRequest is many times slower with the progress bar on Windows PowerShell 5.1.
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

function Get-LatestPythonVersion {
    <#
        .SYNOPSIS
            Returns the latest stable Python 3 version from python.org, e.g. 3.15.2.
        .EXAMPLE
            $pythonVersion = Get-LatestPythonVersion
    #>
    [CmdletBinding()]
    param()

    $page = Invoke-WebRequest -Uri "https://www.python.org/downloads/windows/" -UseBasicParsing
    $match = [regex]::Match($page.Content, "Latest Python 3 Release - Python (3\.\d+\.\d+)")
    if(-not $match.Success) {
        throw "Could not find the latest Python version on python.org"
    }

    return [version]$match.Groups[1].Value
}

function Get-LatestLibreOfficeVersion {
    <#
        .SYNOPSIS
            Returns the latest stable LibreOffice version from documentfoundation.org, e.g. 25.8.3.
        .EXAMPLE
            $libreOfficeVersion = Get-LatestLibreOfficeVersion
    #>
    [CmdletBinding()]
    param()

    $page = Invoke-WebRequest -Uri "https://download.documentfoundation.org/libreoffice/stable/" -UseBasicParsing
    $versions = [regex]::Matches($page.Content, 'href="(\d+\.\d+\.\d+)/"') |
        ForEach-Object { [version]$_.Groups[1].Value } |
        Sort-Object -Descending
    if($null -eq $versions) {
        throw "Could not find the latest LibreOffice version on documentfoundation.org"
    }

    return @($versions)[0]
}

function Get-InstalledPythonVersion {
    <#
        .SYNOPSIS
            Returns the newest Python 3 installed for all users, or $null.
        .EXAMPLE
            $installedPython = Get-InstalledPythonVersion
    #>
    [CmdletBinding()]
    param()

    $newest = $null
    $candidates = Get-ChildItem -Path "$($env:ProgramFiles)\Python3*\python.exe" -ErrorAction SilentlyContinue
    foreach($candidate in $candidates) {
        $text = & $candidate.FullName -c "import sys; print('%d.%d.%d' % sys.version_info[:3])" 2>$null
        if([string]::IsNullOrWhiteSpace($text)) {
            continue
        }

        $version = [version]$text.Trim()
        if($null -eq $newest -or $version -gt $newest) {
            $newest = $version
        }

    }

    return $newest
}

function Get-InstalledLibreOfficeVersion {
    <#
        .SYNOPSIS
            Returns the installed LibreOffice version (major.minor.patch), or $null.
        .EXAMPLE
            $installedLibreOffice = Get-InstalledLibreOfficeVersion
    #>
    [CmdletBinding()]
    param()

    $uninstallKeys = @(
        "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
    )
    $entry = Get-ItemProperty -Path $uninstallKeys -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -like "LibreOffice*" -and -not [string]::IsNullOrEmpty($_.DisplayVersion) } |
        Select-Object -First 1
    if($null -eq $entry) {
        return $null
    }

    # DisplayVersion has four parts (25.8.3.2); the download site uses three.
    $parts = $entry.DisplayVersion.Split(".")
    return [version]("$($parts[0]).$($parts[1]).$($parts[2])")
}

function Save-Installer {
    <#
        .SYNOPSIS
            Downloads an installer and checks its Authenticode signature.
        .EXAMPLE
            $file = Save-Installer -Uri $url -FileName "python.exe" -Publisher "Python Software Foundation"
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [string]$Uri,

        [Parameter(Mandatory = $true)]
        [string]$FileName,

        [Parameter(Mandatory = $true)]
        [string]$Publisher
    )

    New-Item -ItemType Directory -Path $DownloadPath -Force | Out-Null
    $file = Join-Path -Path $DownloadPath -ChildPath $FileName
    Write-Host "Downloading $($Uri)"
    Invoke-WebRequest -Uri $Uri -OutFile $file -UseBasicParsing

    # Refuse anything not signed by the expected publisher.
    $signature = Get-AuthenticodeSignature -FilePath $file
    $signedBy = if($null -ne $signature.SignerCertificate) { $signature.SignerCertificate.Subject } else { "nobody" }
    if($signature.Status -ne "Valid" -or $signedBy -notlike "*$($Publisher)*") {
        Remove-Item -Path $file -Force
        throw "The downloaded file is not validly signed by $($Publisher) (status $($signature.Status), signed by $($signedBy))"
    }

    Write-Host "Signature OK: $($signedBy)"
    return $file
}

function Install-Python {
    <#
        .SYNOPSIS
            Installs the given Python version for all users, silently.
        .EXAMPLE
            Install-Python -Version ([version]"3.15.2")
    #>
    [CmdletBinding(SupportsShouldProcess = $true)]
    param(
        [Parameter(Mandatory = $true)]
        [version]$Version
    )

    $uri = "https://www.python.org/ftp/python/$($Version)/python-$($Version)-amd64.exe"
    if(-not $PSCmdlet.ShouldProcess("Python $($Version) (all users)", "Install from $($uri)")) {
        return
    }

    $installer = Save-Installer -Uri $uri -FileName "python-$($Version)-amd64.exe" -Publisher "Python Software Foundation"
    $installArguments = @(
        "/quiet",
        "InstallAllUsers=1",
        "PrependPath=1",
        "Include_launcher=1",
        "Include_test=0",
        "Shortcuts=0"
    )
    Write-Host "Installing Python $($Version)..."
    $process = Start-Process -FilePath $installer -ArgumentList $installArguments -Wait -PassThru
    if($process.ExitCode -ne 0) {
        throw "The Python installer failed with exit code $($process.ExitCode)"
    }

    Write-Host "Python $($Version) installed." -ForegroundColor Green
}

function Install-LibreOffice {
    <#
        .SYNOPSIS
            Installs the given LibreOffice version for all users, silently.
        .EXAMPLE
            Install-LibreOffice -Version ([version]"25.8.3")
    #>
    [CmdletBinding(SupportsShouldProcess = $true)]
    param(
        [Parameter(Mandatory = $true)]
        [version]$Version
    )

    $fileName = "LibreOffice_$($Version)_Win_x86-64.msi"
    $uri = "https://download.documentfoundation.org/libreoffice/stable/$($Version)/win/x86_64/$($fileName)"
    if(-not $PSCmdlet.ShouldProcess("LibreOffice $($Version) (all users)", "Install from $($uri)")) {
        return
    }

    $installer = Save-Installer -Uri $uri -FileName $fileName -Publisher "The Document Foundation"
    $logFile = Join-Path -Path $DownloadPath -ChildPath "LibreOffice-install.log"
    # Only the program is needed for converting; no desktop icon, quick starter or file associations.
    $msiArguments = @(
        "/i", "`"$($installer)`"",
        "/qn", "/norestart",
        "ALLUSERS=1",
        "CREATEDESKTOPLINK=0",
        "REGISTER_ALL_MSO_TYPES=0",
        "REGISTER_NO_MSO_TYPES=1",
        "QUICKSTART=0",
        "ADDLOCAL=ALL",
        "/l*v", "`"$($logFile)`""
    )
    Write-Host "Installing LibreOffice $($Version) (this takes a few minutes)..."
    $process = Start-Process -FilePath "msiexec.exe" -ArgumentList $msiArguments -Wait -PassThru
    # 3010 = success, restart required later
    if($process.ExitCode -notin @(0, 3010)) {
        throw "The LibreOffice installer failed with exit code $($process.ExitCode); see $($logFile)"
    }

    Write-Host "LibreOffice $($Version) installed." -ForegroundColor Green
}

# Installing needs an elevated prompt; -WhatIf only looks things up.
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if(-not $isAdmin -and -not $WhatIfPreference) {
    throw "Run this script in an elevated PowerShell (Run as administrator), or add -WhatIf to only check."
}

if(-not $SkipPython) {
    $latestPython = Get-LatestPythonVersion
    $installedPython = Get-InstalledPythonVersion
    Write-Host "Python: latest $($latestPython), installed for all users: $(if($null -eq $installedPython) { 'none' } else { $installedPython })"
    if($null -ne $installedPython -and $installedPython -ge $latestPython) {
        Write-Host "Python is up to date." -ForegroundColor Green
    } else {
        Install-Python -Version $latestPython
    }

}

if(-not $SkipLibreOffice) {
    $latestLibreOffice = Get-LatestLibreOfficeVersion
    $installedLibreOffice = Get-InstalledLibreOfficeVersion
    Write-Host "LibreOffice: latest $($latestLibreOffice), installed: $(if($null -eq $installedLibreOffice) { 'none' } else { $installedLibreOffice })"
    if($null -ne $installedLibreOffice -and $installedLibreOffice -ge $latestLibreOffice) {
        Write-Host "LibreOffice is up to date." -ForegroundColor Green
    } else {
        Install-LibreOffice -Version $latestLibreOffice
    }

}

if(-not $WhatIfPreference -and (Test-Path -Path $DownloadPath)) {
    Get-ChildItem -Path $DownloadPath -Filter "*.exe" | Remove-Item -Force
    Get-ChildItem -Path $DownloadPath -Filter "*.msi" | Remove-Item -Force
}

Write-Host ""
Write-Host "Done. Next: .\Install-OfficeSignage.ps1 (open a new PowerShell window first so the updated PATH is used)."
