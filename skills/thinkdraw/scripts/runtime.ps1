# Windows PowerShell 5.1 and PowerShell 7. Do not trust an executable just
# because a directory in the caller's project happens to have the right name.
function Assert-ThinkDrawLocalPath([string] $Path) {
    if (([IO.File]::Exists($Path) -or [IO.Directory]::Exists($Path)) -and
        ([IO.File]::GetAttributes($Path) -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Unexpected link in ThinkDraw storage: $Path"
    }
}

function Get-ThinkDrawFileHash([string] $Path) {
    # Works in hosts that expose only the built-in Windows PowerShell cmdlets.
    $hash = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Path)
    try { return [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','') }
    finally { $stream.Dispose(); $hash.Dispose() }
}

function Get-ThinkDrawTreeHash([string] $Root) {
    $hash = [Security.Cryptography.SHA256]::Create()
    $lines = [Collections.Generic.List[string]]::new()
    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($Root)
    try {
        while ($pending.Count) {
            foreach ($item in [IO.DirectoryInfo]::new($pending.Pop()).EnumerateFileSystemInfos()) {
                if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected link inside runtime.' }
                if ($item.Attributes -band [IO.FileAttributes]::Directory) {
                    $pending.Push($item.FullName)
                    continue
                }
                $relative = $item.FullName.Substring($Root.Length + 1).Replace('\','/')
                $stream = $item.OpenRead()
                try { $hex = [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','') }
                finally { $stream.Dispose() }
                $lines.Add("$relative $hex")
            }
        }
        $lines.Sort([StringComparer]::Ordinal)
        $bytes = [Text.Encoding]::UTF8.GetBytes([string]::Join([char]10, $lines.ToArray()))
        return [BitConverter]::ToString($hash.ComputeHash($bytes)).Replace('-','').ToLowerInvariant()
    } finally { $hash.Dispose() }
}

function Write-ThinkDrawChoice($Spec, [string] $Choice) {
    $code = if ($Choice -eq 'cancel') { 'cancelled' } else { 'source_required' }
    [ordered]@{
        status='environment_error'; code=$code; reason=$Spec.reason
        runtime=$Spec.root; choices=@('mirror','official','cancel')
        message='Choose -Source mirror (Huawei Cloud and Aliyun) or -Source official (Python, PyPI and Maven Central). No download started.'
    } | ConvertTo-Json -Compress
}

function Invoke-ThinkDrawProbe($Spec, [string] $Font) {
    $result = & $Spec.python -I -B $Spec.helper probe $Spec.java $Spec.jar $Font
    if ($LASTEXITCODE -ne 0) { throw "ThinkDraw runtime probe failed. $result" }
}

function Get-ThinkDrawRuntime([string] $Skill, [string] $Project, [string] $Font, [bool] $Probe) {
    $helper = Join-Path $Skill 'scripts\prepare_runtime.py'
    $lock = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $Skill 'runtime.lock.json') | ConvertFrom-Json
    if ($lock.tree_sha256 -notmatch '^[0-9a-f]{64}$' -or ![IO.File]::Exists($helper)) {
        throw 'Missing runtime installer or checksum. Restore the Skill files.'
    }
    $homePath = Join-Path $Project '.thinkdraw'
    $target = Join-Path $homePath ('r-' + $lock.tree_sha256.Substring(0,12))
    $spec = @{
        kind='project'; root=$target; home=$homePath; helper=$helper; lock=$lock
        python=(Join-Path $target 'python\python.exe'); java=(Join-Path $target 'java\bin\java.exe')
        jar=(Join-Path $target 'opsin\opsin-cli-2.10.0.jar'); ready=$false; reason='missing'
    }
    $bundle = Join-Path $Skill 'runtime'
    if ([IO.Directory]::Exists($bundle)) {
        $original = @{
            kind='bundled'; root=$bundle; helper=$helper; ready=$true
            python=(Join-Path $bundle 'python\python.exe'); java=(Join-Path $bundle 'java\bin\java.exe')
            jar=(Join-Path $bundle 'opsin\opsin-cli-2.10.0-jar-with-dependencies.jar')
        }
        if ([IO.File]::Exists($original.python) -and [IO.File]::Exists($original.java) -and [IO.File]::Exists($original.jar)) {
            try {
                Invoke-ThinkDrawProbe $original $Font
                return $original
            } catch { $spec.reason = 'bundled_runtime_failed' }
        } else { $spec.reason = 'bundled_runtime_incomplete' }
    }
    Assert-ThinkDrawLocalPath $homePath
    Assert-ThinkDrawLocalPath $target
    if ([IO.Directory]::Exists($target)) {
        if ((Get-ThinkDrawTreeHash $target) -eq $lock.tree_sha256) {
            $spec.ready = $true
            if ($Probe) { Invoke-ThinkDrawProbe $spec $Font }
        } else { $spec.reason = 'integrity_check_failed' }
    }
    return $spec
}

function Get-ThinkDrawPython([string] $Cache, $Item, [string] $DownloadSource) {
    $url = if ($DownloadSource -eq 'mirror') { 'https://mirrors.huaweicloud.com/python/' }
           else { 'https://www.python.org/ftp/python/' }
    $archive = Join-Path $Cache ([IO.Path]::GetFileName($Item.path))
    Assert-ThinkDrawLocalPath $archive
    if ([IO.File]::Exists($archive) -and (Get-ThinkDrawFileHash $archive) -eq $Item.sha256) {
        return $archive
    }
    $part = Join-Path $Cache ([guid]::NewGuid().ToString('N') + '.part')
    try {
        $curl = Join-Path $env:SystemRoot 'System32\curl.exe'
        if (![IO.File]::Exists($curl)) { throw 'The Windows curl.exe component is required for initial setup.' }
        & $curl -q --fail --silent --show-error --proto '=https' --connect-timeout 20 --max-time 5400 --retry 2 --speed-limit 1024 --speed-time 90 --output $part ($url + $Item.path)
        if ($LASTEXITCODE -ne 0) { throw "Python download failed (curl $LASTEXITCODE, $DownloadSource)." }
        if ((Get-ThinkDrawFileHash $part) -ne $Item.sha256) { throw 'Python archive SHA-256 mismatch.' }
        if ([IO.File]::Exists($archive)) { [IO.File]::Delete($archive) }
        [IO.File]::Move($part, $archive)
        return $archive
    } finally { if ([IO.File]::Exists($part)) { [IO.File]::Delete($part) } }
}

function Install-ThinkDrawRuntime($Spec, [string] $DownloadSource, [string] $Font) {
    $dir = $Spec.home
    $null = [IO.Directory]::CreateDirectory($dir)
    $guard = Join-Path $dir 'install.lock'
    Assert-ThinkDrawLocalPath $guard
    try { $handle = [IO.File]::Open($guard, 'OpenOrCreate', 'ReadWrite', 'None') }
    catch [IO.IOException] { throw 'ThinkDraw setup is busy or storage is locked. Retry after the other setup finishes.' }
    $stage = Join-Path $dir ('stage-' + [guid]::NewGuid().ToString('N').Substring(0,12))
    $created = $false
    try {
        if ([IO.Directory]::Exists($Spec.root) -and (Get-ThinkDrawTreeHash $Spec.root) -eq $Spec.lock.tree_sha256) {
            $Spec.ready = $true
            return $Spec
        }
        $ignore = Join-Path $dir '.gitignore'
        if (!(Test-Path -LiteralPath $ignore)) {
            $newFile = [IO.File]::Open($ignore, 'CreateNew', 'Write', 'None')
            try { $newFile.WriteByte(42); $newFile.WriteByte(10) } finally { $newFile.Dispose() }
        }
        $cache = Join-Path $dir 'downloads'
        Assert-ThinkDrawLocalPath $cache
        $null = [IO.Directory]::CreateDirectory($cache)
        $zip = Get-ThinkDrawPython $cache $Spec.lock.python $DownloadSource
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $pythonDir = Join-Path $stage 'python'
        if (Test-Path -LiteralPath $stage) { throw 'Staging path already exists.' }
        $null = [IO.Directory]::CreateDirectory($stage)
        $created = $true
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $pythonDir)
        $python = Join-Path $pythonDir 'python.exe'
        $result = & $python -I -B $Spec.helper install $cache $DownloadSource
        if ($LASTEXITCODE -ne 0) { throw "ThinkDraw setup failed ($DownloadSource). $result" }
        if ((Get-ThinkDrawTreeHash $stage) -ne $Spec.lock.tree_sha256) { throw 'Installed tree SHA-256 mismatch.' }
        $candidate = @{
            python=$python; helper=$Spec.helper; java=(Join-Path $stage 'java\bin\java.exe')
            jar=(Join-Path $stage 'opsin\opsin-cli-2.10.0.jar')
        }
        Invoke-ThinkDrawProbe $candidate $Font
        # Publish only after the probe succeeds. Keep a damaged copy for recovery.
        if ([IO.Directory]::Exists($Spec.root)) {
            $backup = Join-Path $dir ('damaged-' + [guid]::NewGuid().ToString('N'))
            [IO.Directory]::Move($Spec.root, $backup)
        }
        [IO.Directory]::Move($stage, $Spec.root)
        $Spec.ready = $true
        foreach ($item in @($Spec.lock.python) + $Spec.lock.wheels + $Spec.lock.jars) {
            $file = Join-Path $cache ([IO.Path]::GetFileName($item.path))
            try { [IO.File]::Delete($file) } catch { Write-Verbose 'A download is still in use.' }
        }
        return $Spec
    } finally {
        $handle.Dispose()
        if ($created -and [IO.Directory]::Exists($stage)) {
            Assert-ThinkDrawLocalPath $dir
            Assert-ThinkDrawLocalPath $stage
            if ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($stage)) -eq $dir) {
                [IO.Directory]::Delete($stage, $true)
            }
        }
    }
}
