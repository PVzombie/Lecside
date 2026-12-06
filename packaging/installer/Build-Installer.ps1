[CmdletBinding()]
param(
    [string]$Payload,
    [string]$OutputFile,
    [switch]$TestBuild,
    [switch]$ReleaseRevision2
)

$ErrorActionPreference = 'Stop'
$base = Split-Path -Parent $PSScriptRoot
if ($ReleaseRevision2 -and -not $Payload) { throw 'r2 构建需要通过 -Payload 指定已经核验的发行目录。' }
if (-not $Payload) { $Payload = Join-Path $base 'build\dist\LessonScribe' }
if (-not $OutputFile) {
    if ($TestBuild -and $ReleaseRevision2) { $OutputFile = Join-Path $base 'build\installer-test\Lecside-课畔-r2-安装测试.exe' }
    elseif ($TestBuild) { $OutputFile = Join-Path $base 'build\installer-test\Lecside-课畔-安装测试.exe' }
    else { $OutputFile = Join-Path $base 'output\Lecside-课畔安装包.exe' }
}

function Resolve-TaskPath([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    $prefix = $base.TrimEnd('\') + '\'
    if (-not $full.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "安装构建路径必须位于本次发布任务目录内：$full"
    }
    return $full
}

$payloadRoot = (Resolve-Path -LiteralPath (Resolve-TaskPath $Payload)).Path.TrimEnd('\')
$OutputFile = Resolve-TaskPath $OutputFile
if ($ReleaseRevision2 -and $OutputFile -eq (Join-Path $base 'output\随堂听写-0.8.2-Windows-x64-安装.exe')) { throw 'r2 安装包需要独立文件名。' }
if ($TestBuild -and $OutputFile.StartsWith((Join-Path $base 'output\'), [StringComparison]::OrdinalIgnoreCase)) {
    throw '测试版安装器不得写入交付 output 目录。'
}
$metadataRoot = Join-Path $base ('build\installer-metadata\' + $(if ($TestBuild) {'test'} else {'release'}))
if ($ReleaseRevision2) { $metadataRoot += '-r2' }
$compiler = Join-Path $base 'installer-tools\nsis-3.13\makensis.exe'
$icon = Join-Path (Split-Path -Parent $base) 'client\assets\refresh\lesson-scribe-taskbar.ico'
$script = Join-Path $PSScriptRoot 'LessonScribe.nsi'
$help = '_internal\使用说明.html'

foreach ($needed in @($compiler, $icon, $script, (Join-Path $payloadRoot 'LessonScribe.exe'), (Join-Path $payloadRoot $help))) {
    if (-not (Test-Path -LiteralPath $needed -PathType Leaf)) { throw "缺少安装构建所需文件：$needed" }
}
if (-not $TestBuild) {
    foreach ($required in @('_internal\models\small.en\model.bin','_internal\extensions\web-companion\manifest.json','_internal\extensions\harness-desktop\lessonscribe-harness-bridge.tgz','_internal\release-template\settings.json','_internal\third-party-licenses')) {
        if (-not (Test-Path -LiteralPath (Join-Path $payloadRoot $required))) { throw "冻结应用缺少发行资源：$required" }
    }
    foreach ($private in @('settings.json','sessions','logs','backups','.venv','_vendor','Start.vbs')) {
        if (Test-Path -LiteralPath (Join-Path $payloadRoot $private)) { throw "发现不应打包的运行时项目：$private" }
        if (Test-Path -LiteralPath (Join-Path $payloadRoot "_internal\$private")) { throw "发现不应打包的内部运行时项目：$private" }
    }
}

New-Item -ItemType Directory -Path $metadataRoot -Force | Out-Null
New-Item -ItemType Directory -Path (Split-Path -Parent $OutputFile) -Force | Out-Null

$items = @(Get-ChildItem -LiteralPath $payloadRoot -Force -Recurse)
$links = @($items | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint })
if ($links.Count) { throw '冻结目录包含重解析点，停止安装构建。' }
$files = @($items | Where-Object { -not $_.PSIsContainer } | Sort-Object FullName)
$bundledRuntime = '^(?:msvcp14\d|vcruntime14\d|concrt14\d|vcomp14\d|ucrtbase|api-ms-win-crt-|libx26[45]|libopenh264).*\.dll$'
if ($ReleaseRevision2) {
    $excluded = @($files | Where-Object { $_.Name -match $bundledRuntime })
    if ($excluded.Count) { throw "r2 目录仍带有已移除的运行库：$($excluded[0].Name)" }
}
$dirs = @($items | Where-Object { $_.PSIsContainer } | Sort-Object FullName)
$payloadBytes = ($files | Measure-Object Length -Sum).Sum
if (-not $files.Count) { throw '冻结目录为空。' }

function To-Relative([string]$full) {
    $prefix = $payloadRoot + '\'
    if (-not $full.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { throw "文件不在冻结目录内：$full" }
    return $full.Substring($prefix.Length)
}

# NSIS uses $ for variables even inside its quoted strings. Keep literal file
# names literal. Windows path names cannot legally contain double quotes.
function Escape-Nsis([string]$value) { return $value.Replace('$', '$$').Replace('"', '$\"') }
function Write-Utf8Bom([string]$path, [string[]]$lines) {
    [IO.File]::WriteAllLines($path, $lines, [Text.UTF8Encoding]::new($true))
}

$installDirectoryChecks = Join-Path $metadataRoot 'install-directory-checks.nsh'
$uninstallDirectoryChecks = Join-Path $metadataRoot 'uninstall-directory-checks.nsh'
$uninstallFiles = Join-Path $metadataRoot 'uninstall-files.nsh'
$uninstallDirs = Join-Path $metadataRoot 'uninstall-dirs.nsh'
$legacyChecks = Join-Path $metadataRoot 'legacy-dll-checks.nsh'
$config = Join-Path $metadataRoot 'build-config.nsh'

$installChecks = foreach ($dir in $dirs) {
    $rel = Escape-Nsis (To-Relative $dir.FullName)
    'Push "$INSTDIR\' + $rel + '"'
    'Call CheckInstallDirectory'
}
$uninstallChecks = foreach ($dir in $dirs) {
    $rel = Escape-Nsis (To-Relative $dir.FullName)
    'Push "$INSTDIR\' + $rel + '"'
    'Call un.CheckDirectory'
}
$fileCommands = foreach ($file in $files) {
    $relative = To-Relative $file.FullName
    if ($relative -in @('.lessonscribe-install','Uninstall.exe','随堂听写.lnk','Lecside · 课畔.lnk','使用说明.lnk')) { throw "冻结目录与安装器保留文件冲突：$relative" }
    $rel = Escape-Nsis $relative
    'IfFileExists "$INSTDIR\' + $rel + '" 0 +2'
    'Delete "$INSTDIR\' + $rel + '"'
}
$dirCommands = foreach ($dir in ($dirs | Sort-Object @{ Expression = { $_.FullName.Length }; Descending = $true }, FullName)) {
    $rel = Escape-Nsis (To-Relative $dir.FullName)
    'RMDir "$INSTDIR\' + $rel + '"'
}
Write-Utf8Bom $installDirectoryChecks @($installChecks)
Write-Utf8Bom $uninstallDirectoryChecks @($uninstallChecks)
Write-Utf8Bom $uninstallFiles @($fileCommands)
Write-Utf8Bom $uninstallDirs @($dirCommands)
if ($ReleaseRevision2) {
    # Compare only known old DLL paths and never change any of those files.
    # The old list was captured while verifying the 0.8.2 installer.
    $oldDlls = Get-Content -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot 'legacy-0.8.2-dlls.txt')
    $checks = foreach ($relative in $oldDlls) {
        if ($relative -notmatch '^_internal\\(?:[^\\/:*?"<>|]+\\)*[^\\/:*?"<>|]+\.dll$' -or $relative.Contains('..')) {
            throw "无效旧版记录：$relative"
        }
        if (-not (Test-Path -LiteralPath (Join-Path $payloadRoot $relative))) {
            'IfFileExists "$INSTDIR\' + (Escape-Nsis $relative) + '" legacy_conflict'
        }
    }
    Write-Utf8Bom $legacyChecks @($checks)
}

$definitions = @(
    ('!define PAYLOAD "' + (Escape-Nsis $payloadRoot) + '"'),
    ('!define OUTPUT_EXE "' + (Escape-Nsis $OutputFile) + '"'),
    ('!define APP_ICON "' + (Escape-Nsis $icon) + '"'),
    ('!define HELP_REL "' + (Escape-Nsis $help) + '"'),
    ('!define INSTALL_DIRECTORY_CHECKS "' + (Escape-Nsis $installDirectoryChecks) + '"'),
    ('!define UNINSTALL_DIRECTORY_CHECKS "' + (Escape-Nsis $uninstallDirectoryChecks) + '"'),
    ('!define UNINSTALL_FILES "' + (Escape-Nsis $uninstallFiles) + '"'),
    ('!define UNINSTALL_DIRS "' + (Escape-Nsis $uninstallDirs) + '"'),
    ('!define APP_SIZE_KB ' + [Math]::Ceiling($payloadBytes / 1024))
)
if ($TestBuild) { $definitions += '!define TEST_BUILD' }
if ($ReleaseRevision2) {
    $definitions += '!define RELEASE_REVISION_2'
    $definitions += ('!define LEGACY_DLL_CHECKS "' + (Escape-Nsis $legacyChecks) + '"')
}
Write-Utf8Bom $config $definitions

Write-Output "NSIS 正在编译：$($files.Count) 个文件，约 $([Math]::Round($payloadBytes / 1MB, 1)) MiB。"
& $compiler '/V3' '/WX' '/INPUTCHARSET' 'UTF8' ("/DBUILD_CONFIG=$config") $script
if ($LASTEXITCODE -ne 0) { throw "NSIS 编译失败：$LASTEXITCODE" }
if (-not (Test-Path -LiteralPath $OutputFile -PathType Leaf)) { throw 'NSIS 未生成预期安装包。' }
Get-Item -LiteralPath $OutputFile | Select-Object Name, Length, FullName
Write-Output ('SHA256: ' + (Get-FileHash -LiteralPath $OutputFile -Algorithm SHA256).Hash.ToLowerInvariant())
