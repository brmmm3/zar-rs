param([switch]$SkipCzarlibBuild)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
$Project = $PSScriptRoot

if (-not $SkipCzarlibBuild) {
    & cargo build --manifest-path (Join-Path $Root "Cargo.toml") --release -p czarlib
    if ($LASTEXITCODE -ne 0) { throw "czarlib build failed" }
}

if (-not $env:JAVA_HOME) {
    $javac = Get-Command javac
    $env:JAVA_HOME = (Resolve-Path (Join-Path $javac.Source "../..")).Path
}

$Release = Join-Path $Root "target/release"
$ImportLibrary = Join-Path $Release "czarlib.dll.lib"
$Czarlib = Join-Path $Release "czarlib.dll"
foreach ($File in @($ImportLibrary, $Czarlib)) {
    if (-not (Test-Path -LiteralPath $File -PathType Leaf)) {
        throw "Missing native library: $File"
    }
}

$Native = Join-Path $Project "target/native"
New-Item -ItemType Directory -Force -Path $Native | Out-Null
$JdkInclude = Join-Path $env:JAVA_HOME "include"
$JniInclude = Join-Path $JdkInclude "win32"
$CHeaders = Join-Path $Root "bindings/czarlib/include"
$CSource = Join-Path $Project "src/main/c/jzarlib_jni.c"
$Output = Join-Path $Native "zarlib_jni.dll"

$Arguments = @(
    "/nologo", "/O2", "/W4", "/WX", "/LD",
    "/I$JdkInclude", "/I$JniInclude", "/I$CHeaders",
    $CSource, $ImportLibrary,
    "/link", "/OUT:$Output"
)
& cl.exe @Arguments
if ($LASTEXITCODE -ne 0) { throw "JNI compilation failed" }
Copy-Item -LiteralPath $Czarlib -Destination $Native -Force
Write-Output "Built $Output"
