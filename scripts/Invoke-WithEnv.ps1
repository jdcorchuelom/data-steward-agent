# Carga las variables de .env (KEY=VALUE) en este proceso y ejecuta un comando, sin imprimir valores.
# Uso:  powershell -File scripts\Invoke-WithEnv.ps1 <exe> [args...]
#   ej. powershell -File scripts\Invoke-WithEnv.ps1 services\agent_api\.venv\Scripts\python.exe scripts\check_real.py
param([Parameter(Mandatory = $true, Position = 0)][string]$Exe,
      [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $Root ".env"
if (-not (Test-Path $EnvFile)) { Write-Error "No existe .env en $Root"; exit 2 }
$names = @(); $dups = @(); $empties = @()
foreach ($line in Get-Content -LiteralPath $EnvFile -Encoding UTF8) {
    $t = $line.Trim()
    if ($t -eq "" -or $t.StartsWith("#")) { continue }
    $i = $t.IndexOf("=")
    if ($i -lt 1) { continue }
    $k = $t.Substring(0, $i).Trim()
    $v = $t.Substring($i + 1).Trim()
    if ($v.Length -ge 2 -and (($v.StartsWith('"') -and $v.EndsWith('"')) -or ($v.StartsWith("'") -and $v.EndsWith("'")))) {
        $v = $v.Substring(1, $v.Length - 2)
    }
    if ($names -contains $k) { $dups += $k }
    if ($v -eq "") {
        # una linea vacia no pisa un valor ya cargado (p. ej. la plantilla repetida de .env.example)
        if ($names -notcontains $k) { $empties += $k }
    } else {
        [Environment]::SetEnvironmentVariable($k, $v, "Process")
        $empties = @($empties | Where-Object { $_ -ne $k })
    }
    if ($names -notcontains $k) { $names += $k }
}
Write-Host ("Variables cargadas de .env: " + (($names | Sort-Object) -join ", "))
if ($dups.Count) { Write-Warning ("Claves repetidas en .env (se usa el valor no vacio): " + (($dups | Sort-Object -Unique) -join ", ")) }
if ($empties.Count) { Write-Warning ("Claves vacias en .env: " + (($empties | Sort-Object -Unique) -join ", ")) }
Set-Location $Root
& $Exe @Rest
exit $LASTEXITCODE
