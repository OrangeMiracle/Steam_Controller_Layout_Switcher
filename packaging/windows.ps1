param([Parameter(Mandatory)][string]$GtkRoot, [string]$PulseDll)
$ErrorActionPreference = 'Stop'
$gtk = (Resolve-Path -LiteralPath $GtkRoot).Path
if ($PulseDll) {
    $pulse = (Resolve-Path -LiteralPath $PulseDll).Path
    if ((Get-FileHash -LiteralPath $pulse).Hash -ne '2586748029f52eb103311f79fa1b7563ca670abe804f3a65504a89dd0e219dcc') {
        throw 'Unexpected SwitcherSDL3.dll digest'
    }
}
Set-Location "$PSScriptRoot/.."
$env:Path = "$gtk/bin;$env:Path"
$env:PKG_CONFIG_PATH = "$gtk/lib/pkgconfig"
$env:LIB = "$gtk/lib;$env:LIB"
# Rust embeds dependency source locations in panic messages. Encode each
# argument separately so checkout and Cargo paths may contain spaces.
$separator = [char]31
$flags = if ($env:CARGO_ENCODED_RUSTFLAGS) {
    $env:CARGO_ENCODED_RUSTFLAGS
} elseif ($env:RUSTFLAGS) {
    ($env:RUSTFLAGS.Trim() -split ' +') -join $separator
}
$cargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { "$HOME\.cargo" }
$env:CARGO_ENCODED_RUSTFLAGS = (@(
    if ($flags) { $flags }
    "--remap-path-prefix=$($PWD.Path)=/src"
    "--remap-path-prefix=$((Resolve-Path -LiteralPath $cargoHome).Path)=/cargo"
) -join $separator)
cargo build --locked --release
if ($LASTEXITCODE) { throw 'CLI build failed' }
cargo build --locked --release --manifest-path desktop/Cargo.toml
if ($LASTEXITCODE) { throw 'GUI build failed' }

# Use a new staging directory so incremental builds cannot pick up a stale DLL.
$dest = Join-Path $PWD "build/scs-win-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory -Path "$dest/bin","$dest/share","$dest/lib" | Out-Null
Copy-Item target/release/scs.exe,desktop/target/release/scs-desktop.exe "$dest/bin/"
Copy-Item LICENSE $dest
if ($PulseDll) {
    Copy-Item -LiteralPath $pulse -Destination "$dest/bin/SwitcherSDL3.dll"
    Copy-Item native/SDL3-LICENSE.txt $dest
}
Copy-Item "$gtk/share/doc","$gtk/share/licenses","$gtk/share/glib-2.0","$gtk/share/icons" "$dest/share/" -Recurse
Copy-Item "$gtk/lib/gdk-pixbuf-2.0" "$dest/lib/" -Recurse
if (Test-Path "$gtk/share/locale/zh_CN") {
    New-Item -ItemType Directory "$dest/share/locale" | Out-Null
    Copy-Item "$gtk/share/locale/zh_CN" "$dest/share/locale/" -Recurse
}
# Include only GTK runtime dependencies used by the EXE and the SVG loader.
$dump = (Get-Command dumpbin.exe -ErrorAction SilentlyContinue).Source
if (!$dump) {
    $vs = & "${env:ProgramFiles(x86)}/Microsoft Visual Studio/Installer/vswhere.exe" -latest -products '*' -property installationPath
    $dump = (Get-ChildItem "$vs/VC/Tools/MSVC/*/bin/Hostx64/x64/dumpbin.exe" | Sort-Object FullName | Select-Object -Last 1).FullName
}
if (!$dump) { throw 'VS Build Tools dumpbin is required' }
function Copy-GtkDependencies([string]$File) {
    $imports = & $dump /nologo /dependents $File
    if ($LASTEXITCODE) { throw "dumpbin failed for $File" }
    foreach ($line in $imports) {
        $dll = $line.Trim()
        if ($dll -match '^[a-zA-Z0-9_.-]+\.dll$' -and (Test-Path "$gtk/bin/$dll") -and !(Test-Path "$dest/bin/$dll")) {
            Copy-Item -LiteralPath "$gtk/bin/$dll" -Destination "$dest/bin/"
            Copy-GtkDependencies "$dest/bin/$dll"
        }
    }
}
Copy-GtkDependencies "$dest/bin/scs-desktop.exe"
Get-ChildItem "$dest/lib" -Recurse -Filter *.dll | ForEach-Object { Copy-GtkDependencies $_.FullName }
New-Item -ItemType Directory -Force dist | Out-Null
tar.exe -a -cf dist/scs-windows-x64.zip -C $dest .
if ($LASTEXITCODE) { throw 'Archive failed' }
Write-Output $dest
