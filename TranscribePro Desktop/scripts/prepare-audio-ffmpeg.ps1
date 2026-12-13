$ErrorActionPreference = 'Stop'

$project = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
# Git for Windows and GNU Make use POSIX paths when building FFmpeg.
$cache = Join-Path (Split-Path -Parent $project) '.runtime/audio-ffmpeg'
$gitBin = Join-Path $env:ProgramFiles 'Git/usr/bin'
$toolchain = Join-Path $cache 'tools/w64devkit/bin'
$makeBin = Join-Path $cache 'make/usr/bin'
$build = Join-Path $cache 'build-w64devkit'
$source = Join-Path $cache 'ffmpeg-9.0.3'
$recipe = Join-Path $PSScriptRoot 'build-audio-ffmpeg.sh'
$python = Join-Path $project '.runtime/python314/python.exe'
$sevenZip = Join-Path $project 'node_modules/electron-winstaller/vendor/7z.exe'

if (-not (Test-Path $python) -or -not (Test-Path "$gitBin/bash.exe") -or -not (Test-Path $sevenZip)) {
    throw 'Prepare the embedded Python runtime and install Git for Windows and the project Node dependencies first.'
}
New-Item -ItemType Directory -Force $cache, $build | Out-Null

function Get-VerifiedArchive($Url, $Name, $Sha256) {
    $archive = Join-Path $cache $Name
    if (-not (Test-Path -LiteralPath $archive)) {
        Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $archive
    }
    if ((Get-FileHash -LiteralPath $archive).Hash -ne $Sha256) { throw "SHA256 mismatch for $Name" }
    return $archive
}

# Source authenticity verified against FFmpeg's published release signing key.
$sourceArchive = Get-VerifiedArchive 'https://ffmpeg.org/releases/ffmpeg-9.0.3.tar.xz' 'ffmpeg-9.0.3.tar.xz' 'CA9648B3ADD91F598AE8FECDDDC18D8E58ADC210EFFF22FD14A3ED39664AA7DA'
$stamp = (Get-FileHash -LiteralPath $recipe).Hash + '-ffmpeg-9.0.3-w64devkit-2.11.0'
$ready = Join-Path $build '.ready'
if (-not (Test-Path $ready) -or (Get-Content -Raw $ready).Trim() -ne $stamp) {
    if (-not (Test-Path "$source/configure")) {
        & "$env:SystemRoot/System32/tar.exe" -xf $sourceArchive -C $cache
        if ($LASTEXITCODE -ne 0) { throw 'Could not extract FFmpeg source.' }
    }
    $toolArchive = Get-VerifiedArchive 'https://github.com/skeeto/w64devkit/releases/download/v2.11.0/w64devkit-x64-2.11.0.7z.exe' 'w64devkit-x64-2.11.0.7z.exe' '54C2BB9962E8A30C8270E34C5EFC3D5FEE579F53087FA7D435B95FBBA2AF7B2B'
    if (-not (Test-Path "$toolchain/gcc.exe")) {
        & $sevenZip x -y "-o$cache/tools" $toolArchive
        if ($LASTEXITCODE -ne 0) { throw 'Could not extract the Windows compiler.' }
    }
    $makeArchive = Get-VerifiedArchive 'https://repo.msys2.org/msys/x86_64/make-4.4.1-3-x86_64.pkg.tar.zst' 'make-4.4.1-3-x86_64.pkg.tar.zst' 'AF0BDBA17F06FE037F0194069ADAA31A8FE45F1A11381501896AEA1FAE37BD5D'
    if (-not (Test-Path "$makeBin/make.exe")) {
        New-Item -ItemType Directory -Force "$cache/make" | Out-Null
        & "$env:SystemRoot/System32/tar.exe" -xf $makeArchive -C "$cache/make" usr/bin/make.exe
        if ($LASTEXITCODE -ne 0) { throw 'Could not extract GNU Make.' }
    }
    # Do not duplicate msys-2.0.dll into $makeBin: having two MSYS2 roots causes
    # make.exe to lose /bin/sh or fail cygheap handoff on Windows Server 2025.
    # Instead, let make.exe resolve the single msys-2.0.dll from $gitBin on PATH.
    Get-ChildItem -LiteralPath $makeBin -Filter 'msys-*.dll' -ErrorAction SilentlyContinue | Remove-Item -Force
    $previousPath = $env:Path
    Push-Location $build
    try {
        $env:Path = "$gitBin;$makeBin;$toolchain;$previousPath"
        $unixRecipe = & "$gitBin/cygpath.exe" -u $recipe
        $unixSource = & "$gitBin/cygpath.exe" -u $source
        & "$gitBin/bash.exe" --noprofile --norc -c 'which make && make --version | head -n 2'
        if ($LASTEXITCODE -ne 0) { throw 'GNU Make verification failed.' }
        & "$gitBin/bash.exe" --noprofile --norc $unixRecipe $unixSource ([Math]::Min(8, [Environment]::ProcessorCount))
        if ($LASTEXITCODE -ne 0) { throw 'Audio-only FFmpeg compilation failed.' }
    } finally {
        Pop-Location
        $env:Path = $previousPath
    }
    Set-Content -LiteralPath $ready -Value $stamp -Encoding ASCII
}

& $python -I -B (Join-Path $PSScriptRoot 'stage-audio-ffmpeg.py') $source $sourceArchive $build
if ($LASTEXITCODE -ne 0) { throw 'Audio-only FFmpeg runtime validation failed.' }
