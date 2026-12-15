param(
    [Parameter(Position = 0)] [string] $Request,
    [Parameter(Position = 1)] [string] $Output,
    [string] $Arial = (Join-Path $env:SystemRoot 'Fonts\arial.ttf'),
    [switch] $Batch,
    [string] $ProjectRoot = (Get-Location).ProviderPath,
    [ValidateSet('official', 'mirror', 'cancel')] [string] $Source,
    [switch] $NoPrompt,
    [switch] $Check,
    [switch] $Setup,
    [switch] $Offline
)

$ErrorActionPreference = 'Stop'
$saved = @{}
try {
    . (Join-Path $PSScriptRoot 'scripts\runtime.ps1')
    if ($env:OS -ne 'Windows_NT' -or ![Environment]::Is64BitOperatingSystem -or
        ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64' -and $env:PROCESSOR_ARCHITEW6432 -ne 'AMD64')) {
        throw 'ThinkDraw requires Windows x64.'
    }
    if (!(Test-Path -LiteralPath $ProjectRoot -PathType Container)) { throw 'ProjectRoot must be an existing directory.' }
    $ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot).ProviderPath
    $entry = Join-Path $PSScriptRoot 'run.py'
    if (!(Test-Path -LiteralPath $entry -PathType Leaf)) { throw 'Missing run.py. Restore the Skill files.' }
    if (!(Test-Path -LiteralPath $Arial -PathType Leaf)) { throw 'Arial Regular is required. Supply -Arial with the installed arial.ttf path.' }
    $Arial = (Resolve-Path -LiteralPath $Arial).ProviderPath
    if (!$Check -and !$Setup) {
        if (!$Request -or !$Output -or !(Test-Path -LiteralPath $Request -PathType Leaf)) {
            throw 'Supply an existing request and a new output directory, or use -Check or -Setup.'
        }
        if (Test-Path -LiteralPath $Output) { throw 'Output already exists.' }
        $Request = (Resolve-Path -LiteralPath $Request).ProviderPath
        $Output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
    }
    # Restrict native DLL lookup and ignore host JVM configuration for this invocation only.
    foreach ($name in 'PATH','JAVA_HOME','CLASSPATH','JAVA_TOOL_OPTIONS','JDK_JAVA_OPTIONS','_JAVA_OPTIONS') {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $null, 'Process')
    }
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    $spec = Get-ThinkDrawRuntime -Skill $PSScriptRoot -Project $ProjectRoot -Font $Arial -Probe ($Check -or $Setup)
    if (!$spec.ready) {
        if ($Offline -or $Check -or $Source -eq 'cancel') {
            Write-ThinkDrawChoice $spec $Source
            exit 2
        }
        if (!$Source -and !$NoPrompt -and ![Console]::IsInputRedirected -and
            [Environment]::GetCommandLineArgs() -notcontains '-NonInteractive') {
            try {
                $answer = Read-Host "ThinkDraw 将下载约 93 MiB，装入 $($spec.home) 后约占 213 MiB。输入 1 选国内镜像（华为云和阿里云），输入 2 选官方源（Python、PyPI 和 Maven Central），直接回车取消"
                $Source = switch ($answer) { '1' { 'mirror' } '2' { 'official' } default { 'cancel' } }
            } catch { $Source = $null }
        }
        if (!$Source -or $Source -eq 'cancel') {
            Write-ThinkDrawChoice $spec $Source
            exit 2
        }
        $spec = Install-ThinkDrawRuntime -Spec $spec -DownloadSource $Source.ToLowerInvariant() -Font $Arial
    }
    if ($Check -or $Setup) {
        [ordered]@{status='ready'; kind=$spec.kind; runtime=$spec.root} | ConvertTo-Json -Compress
        exit 0
    }
    $options = @()
    if ($Batch) { $options += '--batch' }
    & $spec.python -I -B $entry $Request $Output --arial $Arial --opsin-jar $spec.jar --java $spec.java @options
    exit $LASTEXITCODE
} catch {
    [ordered]@{status='environment_error'; code='runtime_error'; message=$_.Exception.Message} | ConvertTo-Json -Compress
    exit 1
} finally {
    foreach ($name in $saved.Keys) {
        [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process')
    }
}
