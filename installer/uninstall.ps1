# 音声入力アプリのアンインストーラー
# 「アンインストール.bat」か、スタートメニューの「（表示名） のアンインストール」から起動される。
# 試験用の引数（ふだんは使わない）:
#   -InstallDir <場所>        消す場所（ふだんは %LOCALAPPDATA%\onsei-nyuryoku）
#   -Quiet                    画面を出さず、決まった答えで進む（消す＝はい）
#   -KeepRecords yes|no       -Quiet の時の「記録と辞書を残すか」の答え（ふだんは yes）
#   -NoShortcuts              ショートカットに触らない
param(
    [string]$InstallDir = '',
    [switch]$Quiet,
    [ValidateSet('yes', 'no')][string]$KeepRecords = 'yes',
    [switch]$NoShortcuts
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms

$HereDir     = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppNames    = [IO.File]::ReadAllText((Join-Path $HereDir 'app-name.json'), [Text.Encoding]::UTF8) | ConvertFrom-Json
$Title       = [string]$AppNames.display
$FolderName  = [string]$AppNames.folder
if (-not $InstallDir) { $InstallDir = Join-Path $env:LOCALAPPDATA $FolderName }
$InstallDir  = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')
$MarkerFile  = Join-Path $InstallDir ".$FolderName-install"
$ProgramsDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$StartupDir  = Join-Path $ProgramsDir 'Startup'
$KeepNames   = @('記録', '辞書.txt')     # 「残す」と答えた時に残す物
$FilesList   = Join-Path $InstallDir 'runtime\installed-files.txt'   # インストーラーが入れたプログラムの一覧
$ModelsList  = Join-Path $InstallDir 'runtime\installed-models.txt'  # インストーラーが取得したモデルのフォルダ名の一覧（models\hub の下）
# インストーラーとアプリが作る、決まった名前の物（プログラムの一覧に加えて、これだけを消す。ほかの物は残す）
$OurNames    = @('__pycache__', 'config.json', 'config.json.tmp', '辞書.txt.tmp')
# runtime の中で、インストーラーが作る物の名前（ほかの物が runtime に置かれていたら残す）
$RuntimeNames = @('python', 'venv', 'venv-new', 'venv-old', 'app-new', 'app-old', 'cache',
                  'installed-files.txt', 'installed-models.txt', 'swap-journal.txt', 'swap-journal.txt.tmp',
                  'config-before-swap.json', 'config-before-swap.json.tmp')
$script:SetupMutex = $null

Set-Location -LiteralPath $env:TEMP   # 消すフォルダの中に居座らない

function Show-Msg([string]$text, [string]$buttons = 'OK', [string]$icon = 'Information', [string]$quietAnswer = 'OK') {
    if ($Quiet) {
        Write-Host "  [画面] $($text -replace "`n", ' / ')  → $quietAnswer" -ForegroundColor DarkGray
        return $quietAnswer
    }
    $owner = New-Object System.Windows.Forms.Form -Property @{ TopMost = $true; ShowInTaskbar = $false }
    try {
        return [string][System.Windows.Forms.MessageBox]::Show($owner, $text, "$Title のアンインストール",
            [System.Windows.Forms.MessageBoxButtons]::$buttons,
            [System.Windows.Forms.MessageBoxIcon]::$icon)
    } finally { $owner.Dispose() }
}

function Stop-WithError([string]$text, [string]$code) {
    Write-Host "× [$code] $text" -ForegroundColor Red
    [void](Show-Msg ("うまくいきませんでした（番号: $code）`n`n" + $text + "`n`n分からない時は、この番号を配ってくれた人に伝えてください。") 'OK' 'Error')
    exit 1
}

# 二重実行止め（インストーラーと同じ名前。インストーラーが動いている間は始めない）
# （PowerShell は .NET の例外を包んで渡すので、中まで見る）
function Test-InnerException($err, [type]$type) {
    $e = $err.Exception
    while ($e) { if ($e -is $type) { return $true }; $e = $e.InnerException }
    return $false
}

# PC 全体で 1 つ（Global）の名前（インストーラーと同じ決め方）。別のユーザーの物が動いている時は使用中とみなす
function Get-SetupLock([string]$name = "$FolderName-setup") {
    try { $lock = New-Object System.Threading.Mutex($false, "Global\$name") }
    catch {
        if (Test-InnerException $_ ([System.UnauthorizedAccessException])) { return $null }
        Write-Host '  （PC 全体の二重実行止めを作れなかったので、この画面の中だけで止めます）' -ForegroundColor Yellow
        $lock = New-Object System.Threading.Mutex($false, "Local\$name")
    }
    try { $got = $lock.WaitOne(0) }
    catch {
        if (-not (Test-InnerException $_ ([System.Threading.AbandonedMutexException]))) { throw }
        $got = $true   # 前の持ち主が途中で落ちた＝取れた
    }
    if (-not $got) { $lock.Dispose(); return $null }
    return $lock
}

# フォルダが空なら消す（中に本人の物があれば残す）
function Remove-IfEmpty([string]$rel) {
    $full = Join-Path $InstallDir $rel
    if ((Test-Path -LiteralPath $full) -and @(Get-ChildItem -LiteralPath $full -Force).Count -eq 0) { Remove-Ours $rel }
}

# モデルの置き場（models）は、インストーラーが取得したモデルのフォルダだけを名指しで消す（本人が置いたモデルは残す）
function Remove-OurModels {
    $names = @()
    if (Test-Path -LiteralPath $ModelsList) {
        $names = @([IO.File]::ReadAllLines($ModelsList, [Text.Encoding]::UTF8) | Where-Object { $_ -match '^models--[A-Za-z0-9._-]+(--[A-Za-z0-9._-]+)+$' })
    }
    foreach ($n in $names) { Remove-Ours "models\hub\$n"; Remove-Ours "models\hub\.locks\$n" }
    Remove-IfEmpty 'models\hub\.locks'
    $hub = Join-Path $InstallDir 'models\hub'
    $hubLeft = @()
    if (Test-Path -LiteralPath $hub) { $hubLeft = @(Get-ChildItem -LiteralPath $hub -Force | Where-Object { @('version.txt', 'CACHEDIR.TAG') -notcontains $_.Name }) }
    if ($hubLeft.Count -eq 0) {   # ほかのモデルが無い時だけ、取得の道具が作った物も片付ける
        Remove-Ours 'models\hub\version.txt'; Remove-Ours 'models\hub\CACHEDIR.TAG'
        Remove-IfEmpty 'models\hub'
        Remove-Ours 'models\xet'   # 取得の時の一時置き場（取得の道具が作る）
    }
    Remove-IfEmpty 'models'
}


# 入れる場所の中の物だけを消す（外は決して消さない）
function Remove-Ours([string]$rel) {
    $full = [IO.Path]::GetFullPath((Join-Path $InstallDir $rel)).TrimEnd('\')
    if (-not $full.StartsWith($InstallDir + '\', [StringComparison]::OrdinalIgnoreCase)) { throw "入れる場所の外を消そうとしました: $full" }
    if (Test-Path -LiteralPath $full) { Remove-Item -LiteralPath $full -Recurse -Force }
}

function Get-AppProcesses {
    $mySession = (Get-Process -Id $PID).SessionId
    $prefix = $InstallDir + '\'
    return @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -and $_.SessionId -eq $mySession })
}

# このアプリの場所を指すショートカットだけを消す（同じ名前でも、別の場所を指す物には触らない）
function Remove-OurShortcut([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return }
    $shell = New-Object -ComObject WScript.Shell
    $lnk = $shell.CreateShortcut($path)
    $points = (([string]$lnk.TargetPath) + ' ' + ([string]$lnk.Arguments) + ' ' + ([string]$lnk.WorkingDirectory))
    if ($points.IndexOf($InstallDir + '\', [StringComparison]::OrdinalIgnoreCase) -ge 0 -or
        ([string]$lnk.WorkingDirectory).TrimEnd('\') -ieq $InstallDir) {
        Remove-Item -LiteralPath $path -Force
        Write-Host "  消しました: $(Split-Path -Leaf $path)"
    } else {
        Write-Host "  別の場所を指しているので残しました: $(Split-Path -Leaf $path)" -ForegroundColor Yellow
    }
}

try {
    Write-Host "==== $Title のアンインストール ====" -ForegroundColor Green
    $script:SetupMutex = Get-SetupLock
    if (-not $script:SetupMutex) {
        Stop-WithError 'インストーラーかアンインストールが動いています。終わるのを待ってから、もう一度試してください。' 'U-BUSY'
    }
    if (-not (Test-Path -LiteralPath $InstallDir)) {
        [void](Show-Msg "「$Title」は入っていないようです。`n場所: $InstallDir" 'OK' 'Information')
        exit 0
    }
    $root = [IO.Path]::GetPathRoot($InstallDir).TrimEnd('\')
    if ($InstallDir -ieq $root -or -not (Test-Path -LiteralPath $MarkerFile)) {
        Stop-WithError ("この場所は「$Title」のインストーラーが入れた場所ではないので、消しません。`n場所: $InstallDir`n`n" +
            "このアプリの残りだと分かっている時は、中身を確かめてから、そのフォルダを手で消してください。") 'E-NOTOURS'
    }

    $ans = Show-Msg "「$Title」を PC から消しますか？" 'YesNo' 'Question' 'Yes'
    if ($ans -ne 'Yes') { Write-Host '中止しました。'; exit 0 }

    $hasRecords = @($KeepNames | Where-Object { Test-Path -LiteralPath (Join-Path $InstallDir $_) }).Count -gt 0
    $keep = $false
    if ($hasRecords) {
        $quietKeep = if ($KeepRecords -eq 'yes') { 'Yes' } else { 'No' }
        $ans = Show-Msg ("記録（録音した声と、文字にした結果）と辞書を残しますか？`n`n" +
            "「はい」＝残す（あとで入れ直すと、そのまま使えます）`n「いいえ」＝一緒に消す") 'YesNo' 'Question' $quietKeep
        $keep = ($ans -eq 'Yes')
    }

    # 1. アプリを閉じる
    $procs = Get-AppProcesses
    if ($procs.Count -gt 0) {
        $procs | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        for ($i = 0; $i -lt 30 -and (Get-AppProcesses).Count -gt 0; $i++) { Start-Sleep -Milliseconds 500 }
        if ((Get-AppProcesses).Count -gt 0) { Stop-WithError "「$Title」を閉じられませんでした。PC を再起動してから、もう一度試してください。" 'E-STOP' }
        Write-Host '  アプリを閉じました'
    }

    # 2. ショートカットを消す
    if (-not $NoShortcuts) {
        Remove-OurShortcut (Join-Path $ProgramsDir "$Title.lnk")
        Remove-OurShortcut (Join-Path $ProgramsDir "$Title のアンインストール.lnk")
        Remove-OurShortcut (Join-Path $StartupDir "$Title.lnk")
    }

    # 3. 入れた物だけを名指しで消す（入れる場所に本人が置いた物は残す）
    $listed = @()
    if (Test-Path -LiteralPath $FilesList) { $listed = @([IO.File]::ReadAllLines($FilesList, [Text.Encoding]::UTF8) | Where-Object { $_ }) }
    $backups = @(Get-ChildItem -LiteralPath $InstallDir -Force -File |
        Where-Object { $_.Name -match '^config\.json\.broken-\d{8}-\d{6}(_\d+)?$' } | ForEach-Object { $_.Name })   # アプリが作る、壊れた設定の控え
    foreach ($rel in @($listed) + $backups) { Remove-Ours $rel }
    Remove-OurModels                                      # 一覧より後（モデルの一覧は runtime の中にある）
    foreach ($rel in $OurNames) { Remove-Ours $rel }
    foreach ($n in $RuntimeNames) { Remove-Ours "runtime\$n" }   # runtime も名指しで（本人が置いた物は残す）
    Remove-IfEmpty 'runtime'
    if (-not $keep) { foreach ($rel in $KeepNames) { Remove-Ours $rel } }
    # プログラムの一覧にあったフォルダ（assets など）は、空になった時だけ消す
    $dirs = @($listed | ForEach-Object { Split-Path -Parent $_ } | Where-Object { $_ } | Sort-Object -Unique -Descending)
    foreach ($rel in $dirs) { Remove-IfEmpty $rel }
    # 「このアプリの物」の印は最後に消す（途中で止まっても、もう一度アンインストールできるように）
    $left = @(Get-ChildItem -LiteralPath $InstallDir -Force | Where-Object { $_.Name -ne ".$FolderName-install" })
    if ($left.Count -eq 0) {
        Remove-Ours ".$FolderName-install"
        Remove-Item -LiteralPath $InstallDir -Force
        $done = '消しました。'
    } else {
        # 物が残る時は、印を「入れ終えていない」形にして残す（このまま入れ直せる・もう一度消せる）
        [IO.File]::WriteAllText($MarkerFile, "$Title`n", (New-Object Text.UTF8Encoding($false)))
        $others = @($left | Where-Object { $KeepNames -notcontains $_.Name } | ForEach-Object { $_.Name })
        $done = '消しました。'
        if ($keep) { $done += "`n`n記録と辞書は、次の場所に残しています（要らなければ、フォルダごと消してかまいません）:`n$InstallDir" }
        if ($others.Count -gt 0) {
            $done += "`n`nこのアプリが入れた物ではないので、次の物は残しました:`n" + (($others | Select-Object -First 10) -join "`n") + "`n場所: $InstallDir"
        }
    }
    [void](Show-Msg $done 'OK' 'Information')
    Write-Host ''
    Write-Host '完了しました。この画面は閉じてかまいません。' -ForegroundColor Green
}
catch {
    $line = if ($_.InvocationInfo) { $_.InvocationInfo.ScriptLineNumber } else { 0 }
    Write-Host "  詳細: $($_.Exception.Message)" -ForegroundColor DarkGray
    Stop-WithError "予期しない問題で止まりました（$($_.Exception.GetType().Name)）。消しきれなかった物があれば、PC を再起動してから、もう一度試してください。" "U-$line"
}
