param(
    [Parameter(Mandatory = $true, Position = 0)] [string] $Request,
    [Parameter(Mandatory = $true, Position = 1)] [string] $Output,
    [string] $Arial = (Join-Path $env:SystemRoot 'Fonts\arial.ttf'),
    [switch] $Batch
)

$ErrorActionPreference = 'Stop'
$thinkDrawPython = Join-Path $PSScriptRoot 'runtime\python\python.exe'
$thinkDrawJava = Join-Path $PSScriptRoot 'runtime\java\bin\java.exe'
$thinkDrawOpsin = Join-Path $PSScriptRoot 'runtime\opsin\opsin-cli-2.10.0-jar-with-dependencies.jar'
$thinkDrawEntry = Join-Path $PSScriptRoot 'run.py'

$thinkDrawMissing = @($thinkDrawPython, $thinkDrawJava, $thinkDrawOpsin, $thinkDrawEntry, $Arial) |
    Where-Object { !(Test-Path -LiteralPath $_ -PathType Leaf) }
if ($thinkDrawMissing) {
    [ordered]@{ status = 'environment_error'; missing = @($thinkDrawMissing) } | ConvertTo-Json -Compress
    exit 1
}

$thinkDrawOptions = @()
if ($Batch) { $thinkDrawOptions += '--batch' }
& $thinkDrawPython -I -B $thinkDrawEntry $Request $Output --arial $Arial --opsin-jar $thinkDrawOpsin --java $thinkDrawJava @thinkDrawOptions
exit $LASTEXITCODE
