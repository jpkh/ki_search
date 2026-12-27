# PowerShell 5.1/7. Use -InstallService from an elevated shell for Windows SCM.
param(
    [Parameter(Mandatory=$true)][string]$SourceDb,
    [Parameter(Mandatory=$true)][string]$InstallDir,
    [string]$PythonExe='',
    [string]$Bind='127.0.0.1',
    [int]$Port=18766,
    [switch]$AllowPrivateHttp,
    [switch]$EnableWrite,
    [switch]$InstallPythonIfMissing,
    [switch]$InstallService
)
$ErrorActionPreference='Stop'
function Check-Exit($label) { if($LASTEXITCODE -ne 0){throw "$label failed (exit $LASTEXITCODE)"} }
if(-not [IO.Path]::IsPathRooted($InstallDir)){throw 'Use an absolute installation directory.'}
$InstallDir=[IO.Path]::GetFullPath($InstallDir)
if(-not (Test-Path -LiteralPath $SourceDb -PathType Leaf) -or (Test-Path -LiteralPath $InstallDir)){throw 'Choose an existing source DB and fresh installation directory.'}
if($InstallService) {
    $id=[Security.Principal.WindowsIdentity]::GetCurrent()
    $principal=New-Object Security.Principal.WindowsPrincipal($id)
    if(-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Run an elevated PowerShell for service installation.'}
    if(Get-Service -Name 'KI-SearchInventory' -ErrorAction SilentlyContinue){throw 'Service already exists; review it before modifying.'}
}
function Find-Python {
    foreach($exe in @("$env:ProgramFiles\Python312\python.exe","$env:ProgramFiles\Python313\python.exe","$env:ProgramFiles\Python314\python.exe")) {
        if(Test-Path -LiteralPath $exe -PathType Leaf){return $exe}
    }
    $py=Get-Command py.exe -ErrorAction SilentlyContinue
    if($py){$out=& $py.Source -3 -c 'import sys; print(sys.executable)' 2>$null; if($LASTEXITCODE -eq 0){return ($out | Select-Object -Last 1)}}
    $python=Get-Command python.exe -ErrorAction SilentlyContinue
    if($python){return $python.Source}
    return ''
}
if(-not $PythonExe){$PythonExe=Find-Python}
if(-not $PythonExe -or ($InstallService -and $PythonExe -match '\\Users\\')) {
    if(-not $InstallPythonIfMissing){throw 'Python 3.10+ required; Windows service requires machine-wide accessible Python. Use -InstallPythonIfMissing or -PythonExe.'}
    $winget=Get-Command winget.exe -ErrorAction Stop
    & $winget.Source install --id Python.Python.3.12 --exact --scope machine --silent --accept-package-agreements --accept-source-agreements
    Check-Exit 'Python installation'
    $PythonExe=Find-Python
}
if(-not $PythonExe){throw 'Python not found after installation.'}
$PythonExe=(Resolve-Path -LiteralPath $PythonExe).Path
& $PythonExe -c 'import sys, sqlite3; assert sys.version_info >= (3,10)'
Check-Exit 'Python version/runtime check'
if($InstallService -and $PythonExe -match '\\Users\\'){throw 'Use machine-wide Python accessible to LocalService.'}
$app=Join-Path $InstallDir 'app'
$runtime=Join-Path $app 'runtime'
$data=Join-Path $InstallDir 'data'
New-Item -ItemType Directory -Path $InstallDir | Out-Null
if($InstallService){
    # Restrict secrets before generation; built-in SID forms work across locales.
    & icacls.exe $InstallDir /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-19:(RX)' | Out-Null
    Check-Exit 'Private installation ACL'
} else {
    $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    & icacls.exe $InstallDir /inheritance:r /grant:r "*${sid}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' | Out-Null
    Check-Exit 'Private installation ACL'
}
New-Item -ItemType Directory -Path $app,$runtime -Force | Out-Null
$runtimeSource=Join-Path $PSScriptRoot 'runtime'
if(-not (Test-Path $runtimeSource)){$runtimeSource=Join-Path (Split-Path $PSScriptRoot -Parent) 'plugins'}
foreach($f in @('inventory_server.py','write_api.py','windows_service.py')){Copy-Item -LiteralPath (Join-Path $PSScriptRoot $f) -Destination (Join-Path $app $f)}
foreach($f in @('inventory_backend.py','part_metadata.py','footprint_aliases.py','csv_ingest.py','qrscan_core.py','package_codes.py','config.py','client_config.py')){Copy-Item -LiteralPath (Join-Path $runtimeSource $f) -Destination (Join-Path $runtime $f)}
$argsInit=@('-B',(Join-Path $app 'inventory_server.py'),'init','--source',(Resolve-Path -LiteralPath $SourceDb).Path,'--data-dir',$data,'--bind',$Bind,'--port',"$Port")
if($AllowPrivateHttp){$argsInit+='--allow-private-http'}
if($EnableWrite){$argsInit+='--enable-write'}
& $PythonExe @argsInit; Check-Exit 'Snapshot initialization'
& $PythonExe -B (Join-Path $app 'inventory_server.py') check --data-dir $data
Check-Exit 'Configuration and bind check'
if($InstallService) {
    & icacls.exe $app /grant '*S-1-5-19:(OI)(CI)RX' | Out-Null; Check-Exit 'Service code ACL'
    $perm=if($EnableWrite){'*S-1-5-19:(OI)(CI)M'}else{'*S-1-5-19:(OI)(CI)RX'}
    & icacls.exe $data /grant $perm | Out-Null; Check-Exit 'Service data ACL'
    $entry=Join-Path $app 'inventory_server.py'
    $bin='"'+$PythonExe+'" -B "'+$entry+'" serve --data-dir "'+$data+'" --windows-service'
    & sc.exe create KI-SearchInventory 'binPath=' $bin 'start=' 'auto' 'obj=' 'NT AUTHORITY\LocalService' 'DisplayName=' 'KI-Search Inventory Server'
    Check-Exit 'Windows service creation'
    & sc.exe failure KI-SearchInventory 'reset=' '86400' 'actions=' 'restart/5000/restart/5000/restart/10000'
    Check-Exit 'Service recovery setup'
    Start-Service -Name KI-SearchInventory
    Write-Output 'Service installed. No firewall rules added.'
} else {
    Write-Output "Prepared only. Run: & '$PythonExe' -B '$app\inventory_server.py' serve --data-dir '$data'"
}
Write-Output "Token file: $data\read-token.txt (write-token.txt only if -EnableWrite)."
Write-Output 'No pip dependencies beyond Python standard library.'
