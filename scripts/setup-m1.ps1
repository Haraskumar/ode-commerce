# Windows x64; no service, admin install, real credentials, or external database.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) {
        py -3.14 -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Install 64-bit CPython 3.14, then retry.' }
    }
    & .venv/Scripts/python.exe -m pip install --only-binary=:all: --require-hashes -r requirements-m1.lock
    if ($LASTEXITCODE -ne 0) { throw 'Pinned dependency installation failed.' }

    $toolsDir = '.tmp/m1-tools'
    $archive = Join-Path $toolsDir 'pg17.zip'
    New-Item -ItemType Directory -Force $toolsDir | Out-Null
    if (-not (Test-Path -LiteralPath $archive)) {
        curl.exe -fLsS --retry 2 -o $archive https://get.enterprisedb.com/postgresql/postgresql-17.12-3-windows-x64-binaries.zip
        if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL download failed.' }
    }
    $expectedHash = '6AE2465747D38647B156AD2465B16A3E463E88E4B22BD8E154333144C7B04EF4'
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $expectedHash) {
        throw 'PostgreSQL archive differs from the tested EDB build; do not extract it.'
    }
    tar.exe -xf $archive -C $toolsDir pgsql/bin pgsql/share pgsql/lib
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL extraction failed.' }
    & .tmp/m1-tools/pgsql/bin/postgres.exe --version
    if ($LASTEXITCODE -ne 0) { throw 'Cannot execute PostgreSQL.' }
} finally {
    Pop-Location
}
