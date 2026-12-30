param(
  [switch]$SkipChecks,
  [switch]$Development,
  [string]$VerificationRecord = $env:MOKU_VERIFICATION_RECORD,
  [string]$ReleaseKey = $env:MOKU_RELEASE_KEY,
  [string]$CodeSignThumbprint = $env:MOKU_CODESIGN_THUMBPRINT,
  [uri]$TimestampUrl
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root
if (-not $Development) {
  if (-not $VerificationRecord) { throw 'Formal builds require -VerificationRecord (or MOKU_VERIFICATION_RECORD) from the engineering verification run. Use -Development for local builds.' }
  $VerifiedSource = python -B release_verification.py verify $VerificationRecord
  if ($LASTEXITCODE -ne 0) { throw 'Engineering verification failed; run the source-matched checks again.' }
  $VerifiedSource = "$VerifiedSource".Trim()
  if (-not $ReleaseKey) { throw 'Signed build requires -ReleaseKey (or MOKU_RELEASE_KEY). Use -Development explicitly for an unsigned local build.' }
  python -B packaging/sign-release.py check-key --key $ReleaseKey
  if ($LASTEXITCODE -ne 0) { throw 'Release signing key preflight failed' }
}
if ($CodeSignThumbprint -and -not $TimestampUrl) { throw 'Windows signing requires -TimestampUrl' }
if (-not $SkipChecks) {
  $SyntaxSource = @'
from pathlib import Path
paths = [*Path(".").glob("*.py"), *Path("moku").rglob("*.py"),
         *Path("packaging").rglob("*.py"), Path("packaging/MOKU.spec")]
for path in paths:
    compile(path.read_text(encoding="utf-8-sig"), str(path), "exec")
print(f"Python syntax verified: {len(paths)} files")
'@
  $SyntaxSource | python -I -B -
  if ($LASTEXITCODE -ne 0) { throw 'Python syntax check failed' }
  foreach ($script in Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.ps1') {
    $parseTokens = $null
    $parseErrors = $null
    [System.Management.Automation.Language.Parser]::ParseFile($script.FullName, [ref]$parseTokens, [ref]$parseErrors) | Out-Null
    if ($parseErrors.Count) { throw "PowerShell syntax: $($script.Name): $parseErrors" }
  }
  foreach ($script in Get-ChildItem -LiteralPath (Join-Path $Root 'web') -Recurse -Filter '*.js') {
    node --check $script.FullName
    if ($LASTEXITCODE -ne 0) { throw "JavaScript syntax: $($script.Name)" }
  }
}
$SourceBefore = (python -B build_manifest.py source).Trim()
if ($LASTEXITCODE -ne 0) { throw 'Source fingerprint failed' }
if (-not $Development -and $SourceBefore -ne $VerifiedSource) { throw 'Source inputs changed after verification; run verification again.' }
$PreviousPolicy = $env:MOKU_SIGNED_BUILD
try {
  $env:MOKU_SIGNED_BUILD = $(if ($Development) { '0' } else { '1' })
  python -B -m PyInstaller --noconfirm packaging/MOKU.spec
  if ($LASTEXITCODE -ne 0) { throw 'Package build failed' }
} finally {
  $env:MOKU_SIGNED_BUILD = $PreviousPolicy
}
$Dist = Join-Path $Root 'dist\MOKU'
$Exe = Join-Path $Dist 'MOKU.exe'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'MOKU.exe.config') -Destination (Join-Path $Dist 'MOKU.exe.config')
Copy-Item -LiteralPath (Join-Path $Root 'LICENSE') -Destination $Dist
$Docs = Join-Path $Root 'docs'
foreach ($name in @('RELEASE_NOTES.md','PRIVACY.md','SECURITY.md','THIRD_PARTY_NOTICES.md')) {
  Copy-Item -LiteralPath (Join-Path $Docs $name) -Destination (Join-Path $Dist $name)
}
$LegalRoot = Join-Path $Dist '_internal\legal'
New-Item -ItemType Directory -Path $LegalRoot -Force | Out-Null
foreach ($name in @('NOTICE.md','USAGE.md','RELEASE_SIGNING.md')) {
  Copy-Item -LiteralPath (Join-Path $Docs $name) -Destination (Join-Path $LegalRoot $name)
}
python -B packaging/generate-third-party-licenses.py (Join-Path $Dist 'THIRD_PARTY_LICENSES.txt')
if ($LASTEXITCODE -ne 0) { throw 'Third-party notices failed' }
if ($CodeSignThumbprint) {
  & (Join-Path $PSScriptRoot 'sign-windows.ps1') -Files @($Exe) -CertificateThumbprint $CodeSignThumbprint -TimestampUrl $TimestampUrl
} elseif (-not $Development) {
  Write-Output 'Ed25519 release protection enabled; Windows publisher certificate is not configured.'
}
$Hash = (Get-FileHash -LiteralPath $Exe -Algorithm SHA256).Hash
[IO.File]::WriteAllText((Join-Path $Dist 'SHA256.txt'), "$Hash  MOKU.exe`r`n", [Text.UTF8Encoding]::new($false))
$ManifestOptions = @()
if (-not $Development) {
  New-Item -ItemType Directory -Path (Join-Path $Dist '_internal\security') -Force | Out-Null
  $ManifestOptions = @('--signed')
}
python -B build_manifest.py write (Join-Path $Dist 'BUILD_MANIFEST.json') $Exe --expected-source-generation $SourceBefore @ManifestOptions
if ($LASTEXITCODE -ne 0) { throw 'Package fingerprint failed' }
if (-not $Development) {
  python -B packaging/sign-release.py sign-manifest --key $ReleaseKey --root $Dist
  if ($LASTEXITCODE -ne 0) { throw 'Manifest signing failed' }
}
python -B build_manifest.py verify (Join-Path $Dist 'BUILD_MANIFEST.json') $Exe
if ($LASTEXITCODE -ne 0) { throw 'Package verification failed' }
Write-Output "Built MOKU: $Exe"
