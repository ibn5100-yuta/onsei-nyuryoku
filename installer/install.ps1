# 音声入力アプリのインストーラー（もう一度開くと「更新」になる）
# 「インストール.bat」から起動される。手でも次の形で動かせる:
#   powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1
# 試験用の引数（ふだんは使わない）:
#   -InstallDir <場所>  入れる場所（ふだんは %LOCALAPPDATA%\onsei-nyuryoku）
#   -NoShortcuts        スタートメニューと PC の起動時のショートカットを作らない
#   -NoStart            終わった後にアプリを起動しない
#   -Quiet              画面（メッセージ箱）を出さず、決まった答えで進む（PC の起動時に立ち上げる＝いいえ）
#   -Update             アプリの中の「更新する」から呼ばれた時に付く。始めますか・閉じますかを聞かない（失敗と終わりは知らせる）
#   -DryRun             入れる場所には何も書かない。GPU の判定と、道具（uv）のダウンロードと確認だけ行う
#   -Device auto|gpu|cpu  GPU 用の部品を入れるか（ふだんは auto＝NVIDIA の GPU があれば入れる）
param(
    [string]$InstallDir = '',
    [switch]$NoShortcuts,
    [switch]$NoStart,
    [switch]$Quiet,
    [switch]$DryRun,
    [switch]$Update,
    [ValidateSet('auto', 'gpu', 'cpu')][string]$Device = 'auto'
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # PowerShell 5.1 はこれが無いとダウンロードが極端に遅い
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
# 外の道具（uv・python）の出力を UTF-8 として読む（英語版などの Windows でも日本語が化けない・止まらない）
try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding($false) } catch { }

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$HereDir      = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoAppDir   = [IO.Path]::GetFullPath((Join-Path (Split-Path -Parent $HereDir) 'app')).TrimEnd('\')
$AppNames     = [IO.File]::ReadAllText((Join-Path $HereDir 'app-name.json'), [Text.Encoding]::UTF8) | ConvertFrom-Json
$Title        = [string]$AppNames.display          # 表示名（ショートカットの名前にも使う）
$FolderName   = [string]$AppNames.folder           # 入れる場所のフォルダ名

# 落とす道具と部品は、作者が確かめた版に固定する（新しい版は、確かめてからここを書き換える）
$UvVersion    = '0.13.9'
$UvUrl        = "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
$UvSha256     = 'EDD61F7F5728A56CC62455386661860BDFC7BAB65872F39B0C25BDCC1D8E1BEB'
$PythonVersion = '3.12.16'                         # uv が中身のハッシュを確かめてから入れる
$GpuModel     = 'large-v3-turbo'                   # NVIDIA の GPU がある PC で使うモデル（約 1.6 GB）
$CpuModel     = 'small'                            # GPU が無い PC で使うモデル（約 0.5 GB・CPU でも 1〜2 秒で返る）

$DefaultDir   = Join-Path $env:LOCALAPPDATA $FolderName
if (-not $InstallDir) { $InstallDir = $DefaultDir }
$InstallDir   = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')
$RuntimeDir   = Join-Path $InstallDir 'runtime'
$PythonDir    = Join-Path $RuntimeDir 'python'
$VenvDir      = Join-Path $RuntimeDir 'venv'
$VenvNewDir   = Join-Path $RuntimeDir 'venv-new'
$VenvOldDir   = Join-Path $RuntimeDir 'venv-old'
$CacheDir     = Join-Path $RuntimeDir 'cache'
$AppNewDir    = Join-Path $RuntimeDir 'app-new'                # 新しい版のプログラム（確かめてから入れ替える）
$AppOldDir    = Join-Path $RuntimeDir 'app-old'                # 入れ替えで外した前の版（入れ替えが済むまで残す）
$SwapJournal  = Join-Path $RuntimeDir 'swap-journal.txt'       # 入れ替えの途中の印。残っていたら前の版へ戻す
$SwapJournalTmp = "$SwapJournal.tmp"                           # 印を一度に置くための書きかけ
$FilesList    = Join-Path $RuntimeDir 'installed-files.txt'    # 入れたプログラムの一覧（アンインストールは、これと決まった名前だけを消す）
$ConfigBackup = Join-Path $RuntimeDir 'config-before-swap.json' # 入れ替えの途中で config.json を書き換える前の控え（前の版に戻す時に戻す）
$MarkerFile   = Join-Path $InstallDir ".$FolderName-install"   # この印がある場所だけを、更新・アンインストールで書き換える（中に installed の行＝最後まで入れ終えた）
$PartsFile    = 'parts-version.txt'                            # venv の中に置く「入れた部品の版」の控え
$ConfigFile   = Join-Path $InstallDir 'config.json'
$DictFile     = Join-Path $InstallDir '辞書.txt'
$WorkDir      = Join-Path $env:TEMP ("$FolderName-setup-" + [Guid]::NewGuid().ToString('N'))   # 毎回新しい名前（前からあるフォルダを使い回して消さない）
# app の下にあっても写さない名前（開発中にできる利用者のデータ。友達の物を上書きしないように）
$UserDataNames = @('記録', '辞書.txt', 'config.json', 'models', '__pycache__', 'runtime', 'sync-manifest.txt')
$ProgramsDir  = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$StartupDir   = Join-Path $ProgramsDir 'Startup'               # アプリの設定の窓（settings.py）と同じ場所
$AppLnkName   = "$Title.lnk"
$UninstallLnkName = "$Title のアンインストール.lnk"

$script:AppStopped = $false
$script:NoAsk = $false       # アプリの中から更新する時だけ $true（押した後なので、もう聞かない）
$script:SetupMutex = $null   # 二重実行止め（取れた時だけ入る。取れていない時は、戻しや片付けをしない）
$script:Owned = $false       # 入れる場所がこのアプリの物と分かった（印があった・自分で印を書いた）時だけ $true。$false の間は、入れる場所の中を何も消さない

function Write-Step([string]$text) {
    Write-Host ''
    Write-Host "■ $text" -ForegroundColor Cyan
}

# 画面の手前に出すメッセージ。-Quiet と -DryRun では画面を出さず、決まった答えを返す
function Show-Msg([string]$text, [string]$buttons = 'OK', [string]$icon = 'Information', [string]$quietAnswer = 'OK') {
    if ($Quiet -or $DryRun) {
        Write-Host "  [画面] $($text -replace "`n", ' / ')  → $quietAnswer" -ForegroundColor DarkGray
        return $quietAnswer
    }
    $owner = New-Object System.Windows.Forms.Form -Property @{ TopMost = $true; ShowInTaskbar = $false }
    try {
        return [string][System.Windows.Forms.MessageBox]::Show($owner, $text, $Title,
            [System.Windows.Forms.MessageBoxButtons]::$buttons,
            [System.Windows.Forms.MessageBoxIcon]::$icon)
    } finally { $owner.Dispose() }
}

function Get-VenvPythonw([string]$venv) { return (Join-Path $venv 'Scripts\pythonw.exe') }
function Get-VenvPython([string]$venv) { return (Join-Path $venv 'Scripts\python.exe') }

# アプリを起動する。-Check の時は、数秒のうちに失敗で終わっていないかも確かめる（落ちたら $false）
function Start-App([switch]$Check) {
    $pyw = Get-VenvPythonw $VenvDir
    if (-not ((Test-Path -LiteralPath $pyw) -and (Test-Path -LiteralPath (Join-Path $InstallDir 'start.pyw')))) { return $false }
    $p = Start-Process -FilePath $pyw -ArgumentList 'start.pyw' -WorkingDirectory $InstallDir -PassThru
    if (-not $Check) { return $true }
    $null = $p.Handle   # 先に握っておくと、終わった後に終了コードを読める
    for ($i = 0; $i -lt 8 -and -not $p.HasExited; $i++) { Start-Sleep -Milliseconds 500 }
    if ($p.HasExited -and $p.ExitCode -ne 0) { return $false }   # 終了コード 0 ＝もう 1 つが動いていたので譲った（失敗ではない）
    return $true
}

# 止める時の画面。番号だけ出す（分からない時、配った人が番号で原因を引ける）
function Stop-WithError([string]$text, [string]$code) {
    Write-Host "× [$code] $text" -ForegroundColor Red
    if (-not $script:SetupMutex) {   # 二重実行止めを取れていない＝もう 1 つが動いている。その物には触らない
        [void](Show-Msg ("うまくいきませんでした（番号: $code）`n`n" + $text) 'OK' 'Error')
        exit 1
    }
    # このアプリの物と分かっている場所だけ、戻しと片付けをする（E-DIR などで止めた場所には触らない）。
    # 試験モード（-DryRun）は「入れる場所には何も書かない」約束なので、途中の印があっても戻さず、作りかけも消さない
    if ($script:Owned -and -not $DryRun) {
        # 入れ替えの途中なら、前の版に戻す
        try {
            if (Undo-Swap) { $text += "`n（前の版に戻してあります）"; Write-Host '  前の版に戻しました' }
        } catch {
            Write-Host "  前の版に戻しきれませんでした: $($_.Exception.Message)" -ForegroundColor Yellow
            $text += "`n（前の版に戻しきれませんでした。もう一度 インストール.bat を開くと、戻してから入れ直します）"
        }
        try { if (-not (Test-Path -LiteralPath $SwapJournal)) { Remove-InsideDir $AppNewDir; Remove-InsideDir $VenvNewDir } } catch { }   # 作りかけの新しい版（次回は作り直す）
    }
    try { Remove-InsideDir $WorkDir } catch { }   # 一時フォルダ（毎回新しい名前で作った物・入れる場所の外。試験モードの通常の終わりでも消す）
    # インストーラーが閉じたアプリは、前の物が残っていれば起動し直してから終わる
    if ($script:Owned -and -not $DryRun -and $script:AppStopped -and -not $NoStart) { try { [void](Start-App) } catch { } }
    [void](Show-Msg ("うまくいきませんでした（番号: $code）`n`n" + $text + "`n`n分からない時は、この番号を配ってくれた人に伝えてください。") 'OK' 'Error')
    exit 1
}

# 外の道具（uv・python）を動かし、出力をそのまま画面に流す。終了コードを返す
# 進み具合の棒はエラー出力に出るので、そちらは画面へ直接出す（つなぎ替えると、終わるまで棒が出ない）
# （PowerShell 5.1 は、道具がエラー出力に書いただけで止まることがあるので、この間だけ止めない）
function Invoke-Tool([string]$exe, [string[]]$toolArgs) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $exe @toolArgs | Out-Host
        return $LASTEXITCODE
    } finally { $ErrorActionPreference = $saved }
}

# 外の道具を動かし、ふつうの出力を文字の配列で返す（エラー出力は画面へ）
function Get-ToolOutput([string]$exe, [string[]]$toolArgs) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = @(& $exe @toolArgs 2>$null)
        return @{ Code = $LASTEXITCODE; Lines = $out }
    } finally { $ErrorActionPreference = $saved }
}

# 決めた場所の下にあるフォルダだけを消す（入れる場所の外は決して消さない）
function Remove-InsideDir([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return }
    $full = [IO.Path]::GetFullPath($path).TrimEnd('\')
    if (-not $full.StartsWith($InstallDir + '\', [StringComparison]::OrdinalIgnoreCase) -and
        -not $full.StartsWith($WorkDir + '\', [StringComparison]::OrdinalIgnoreCase) -and
        $full -ine $WorkDir) {
        throw "決めた場所の外を消そうとしました: $full"
    }
    Remove-Item -LiteralPath $full -Recurse -Force
}

# 二重実行止め（アンインストールと同じ名前。どちらかが動いている間は、もう片方は始めない）
# （PowerShell は .NET の例外を包んで渡すので、中まで見る）
function Test-InnerException($err, [type]$type) {
    $e = $err.Exception
    while ($e) { if ($e -is $type) { return $true }; $e = $e.InnerException }
    return $false
}

# PC 全体で 1 つ（Global）の名前にする: 別の画面（ユーザーの切り替え・リモート）で開いた物とも重ならない。
# 別のユーザーが作った物が動いている時は、開く権利が無い＝使用中とみなす。
# 名前を作れない時（ほかの理由）だけ、この画面の中だけ（Local）の名前で止める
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

# ---------------- プログラムの入れ替え（新しい版を確かめてから入れ替え、失敗したら前の版に戻す）

# 写すプログラムの一覧（app の下の利用者のデータは写さない）
function Get-AppPlan {
    $plan = New-Object System.Collections.ArrayList
    Get-ChildItem -LiteralPath $RepoAppDir -Recurse -File | ForEach-Object {
        $rel = $_.FullName.Substring($RepoAppDir.Length + 1)
        $parts = $rel.Split('\')
        if ($UserDataNames -contains $parts[0] -or $parts -contains '__pycache__' -or
            $_.Name -like '*.tmp' -or $_.Name -like 'config.json.broken-*') { return }
        [void]$plan.Add([pscustomobject]@{ Rel = $rel; Src = $_.FullName })
    }
    foreach ($f in 'uninstall.ps1', 'app-name.json') { [void]$plan.Add([pscustomobject]@{ Rel = $f; Src = (Join-Path $HereDir $f) }) }
    return ,$plan
}

# 新しい版を、入れる場所の外（runtime\app-new）に組み立てる。前の版には触らない
function New-StagedApp($plan) {
    Remove-InsideDir $AppNewDir
    foreach ($item in $plan) {
        $dest = Join-Path $AppNewDir $item.Rel
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
        Copy-Item -LiteralPath $item.Src -Destination $dest -Force
    }
}

# 入れ替え。先に、全部の予定（前の版にあった物＝had・無かった物＝new）を「途中の印」に一度に書いてから動かす。
# 前の版は消さずに runtime\venv-old・runtime\app-old へ移す
function Invoke-Swap($plan, [bool]$swapVenv) {
    Remove-InsideDir $AppOldDir
    if ($swapVenv) { Remove-InsideDir $VenvOldDir }
    $lines = New-Object System.Collections.ArrayList
    [void]$lines.Add('begin')
    if ($swapVenv) { [void]$lines.Add('venv') }
    foreach ($item in $plan) {
        $kind = if (Test-Path -LiteralPath (Join-Path $InstallDir $item.Rel)) { 'had' } else { 'new' }
        [void]$lines.Add("$kind`t$($item.Rel)")
    }
    [void]$lines.Add('planned')   # ここまで書けた印（一度に置くので、半端な印は残らない）
    [IO.File]::WriteAllText($SwapJournalTmp, (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $SwapJournalTmp -Destination $SwapJournal -Force
    # 削除用の一覧も、ファイルを置く前に書く（初めての入れ替えの途中で PC が落ちても、アンインストールが置いた物を消せる）
    Write-FilesList $plan
    if ($swapVenv) {
        if (Test-Path -LiteralPath $VenvDir) { Rename-Item -LiteralPath $VenvDir -NewName (Split-Path -Leaf $VenvOldDir) }
        Rename-Item -LiteralPath $VenvNewDir -NewName (Split-Path -Leaf $VenvDir)
    }
    foreach ($item in $plan) {
        $dest = Join-Path $InstallDir $item.Rel
        if (Test-Path -LiteralPath $dest) {
            $old = Join-Path $AppOldDir $item.Rel
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $old) | Out-Null
            Move-Item -LiteralPath $dest -Destination $old
        }
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
        Move-Item -LiteralPath (Join-Path $AppNewDir $item.Rel) -Destination $dest
    }
}

# 途中の印が残っていれば、前の版に戻す。戻したら $true。
# 何度途中で止まっても、前の版の物は決して消さない（消すのは、印に「前の版に無かった＝new」と書いた物だけ）:
#   had の物 … app-old に控えがあれば元の場所へ戻す。控えが無ければ（まだ外していない・もう戻した）触らない
#   new の物 … 入れる場所にあれば消す（前の版には無かった物）
function Undo-Swap {
    if (-not (Test-Path -LiteralPath $SwapJournal)) {
        if (Test-Path -LiteralPath $SwapJournalTmp) { Remove-Item -LiteralPath $SwapJournalTmp -Force }   # 予定を書き終える前に止まった（まだ何も動かしていない）
        return $false
    }
    $lines = @([IO.File]::ReadAllLines($SwapJournal))
    $planned = $lines -contains 'planned'
    foreach ($line in $lines) {
        $tab = $line.IndexOf("`t")
        if ($tab -lt 0) { continue }
        $kind, $rel = $line.Substring(0, $tab), $line.Substring($tab + 1)
        $dest = Join-Path $InstallDir $rel
        if ($kind -eq 'had') {
            $old = Join-Path $AppOldDir $rel
            if (Test-Path -LiteralPath $old) {
                New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
                Move-Item -LiteralPath $old -Destination $dest -Force
            }
        } elseif ($kind -eq 'new' -and $planned -and (Test-Path -LiteralPath $dest)) {
            Remove-Item -LiteralPath $dest -Force
        }
    }
    if ($lines -contains 'venv' -and (Test-Path -LiteralPath $VenvOldDir)) {
        if (Test-Path -LiteralPath $VenvDir) { Remove-InsideDir $VenvDir }   # 新しい部品（前の部品は venv-old にある）
        Rename-Item -LiteralPath $VenvOldDir -NewName (Split-Path -Leaf $VenvDir)
    }
    # config.json を書き換えていた（印に config の行がある）なら、控えから元に戻す（控えが無い＝もう戻した）
    if ($lines -contains 'config' -and (Test-Path -LiteralPath $ConfigBackup)) {
        Move-Item -LiteralPath $ConfigBackup -Destination $ConfigFile -Force
    }
    Remove-Item -LiteralPath $SwapJournal -Force   # 全部戻した後で消す（途中で止まっても、次回また同じ手順で戻せる）
    return $true
}

# 入れ替えの途中で config.json を書き換える前に、控えを取り、途中の印に config の行を足す（前の版に戻す時に、控えから戻す）。
# 控え → 印の順に置くので、どこで止まっても「印に config がある＝控えがある」
function Save-ConfigBackup {
    if (-not (Test-Path -LiteralPath $SwapJournal)) { throw '入れ替えの途中の印がありません' }
    $lines = @([IO.File]::ReadAllLines($SwapJournal))
    if ($lines -contains 'config') { return }   # もう控えてある（2 回書き換えても、控えは最初の物）
    Copy-Item -LiteralPath $ConfigFile -Destination "$ConfigBackup.tmp" -Force
    Move-Item -LiteralPath "$ConfigBackup.tmp" -Destination $ConfigBackup -Force
    [IO.File]::WriteAllText($SwapJournalTmp, ((@($lines) + 'config') -join "`n") + "`n", (New-Object Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $SwapJournalTmp -Destination $SwapJournal -Force
}

# 入れたプログラムの一覧を書く（前の一覧に足す。アンインストールが使う）
function Write-FilesList($plan) {
    $names = New-Object 'System.Collections.Generic.SortedSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    if (Test-Path -LiteralPath $FilesList) {
        foreach ($l in [IO.File]::ReadAllLines($FilesList, [Text.Encoding]::UTF8)) { if ($l) { [void]$names.Add($l) } }
    }
    foreach ($item in $plan) { [void]$names.Add($item.Rel) }
    [void]$names.Add('assets\icon.ico')
    [IO.File]::WriteAllText($FilesList, ((@($names) -join "`n") + "`n"), (New-Object Text.UTF8Encoding($false)))
}

# 入れ替えを確定する（途中の印を消す）。その後で前の版を片付ける
function Complete-Swap($plan) {
    Write-FilesList $plan
    Remove-Item -LiteralPath $SwapJournal -Force
    try { if (Test-Path -LiteralPath $ConfigBackup) { Remove-Item -LiteralPath $ConfigBackup -Force } } catch { }   # 設定の控え（もう戻さない）
    foreach ($d in $VenvOldDir, $AppOldDir, $AppNewDir) {
        try { Remove-InsideDir $d } catch { Write-Host '  （前の版の片付けは次回に回します）' -ForegroundColor Yellow }
    }
}

# 新しい版（runtime\app-new のプログラムと、新しい部品）で、本体と同じ読み方・通信なしでモデルを読めるか確かめる
function Test-NewVersion([string]$python, [string]$model) {
    Write-Host "  新しい版で、声を文字にする AI（$model）を通信なしで読めるか確かめます（数十秒かかることがあります）..."
    $check = Get-ToolOutput $python @((Join-Path $HereDir 'setup_helper.py'), 'check', $InstallDir, $model, $AppNewDir)
    $deviceLine = [string]($check.Lines | Where-Object { $_ -like 'DEVICE=*' } | Select-Object -Last 1)
    if ($check.Code -ne 0 -or -not $deviceLine) {
        Stop-WithError ('声を文字にする AI を読み込めませんでした。前の版はそのまま残しています。' + ($check.Lines -join ' ')) 'E-CHECK'
    }
    return $deviceLine.Substring(7)
}

# NVIDIA の GPU があるか（nvidia-smi が GPU を 1 つ以上返すか）
function Test-NvidiaGpu {
    $smi = (Get-Command 'nvidia-smi.exe' -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if (-not $smi) {
        $candidate = Join-Path $env:SystemRoot 'System32\nvidia-smi.exe'
        if (Test-Path -LiteralPath $candidate) { $smi = $candidate } else { return $false }
    }
    try {
        $r = Get-ToolOutput $smi @('-L')
        return ($r.Code -eq 0 -and @($r.Lines | Where-Object { $_ -match '^GPU \d' }).Count -gt 0)
    } catch { return $false }
}

# この画面（ログイン中の自分）で、入れた場所の Python で動いているアプリ
function Get-AppProcesses {
    $mySession = (Get-Process -Id $PID).SessionId
    $prefix = $InstallDir + '\'
    return @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -and $_.SessionId -eq $mySession })
}

# 入れ替えの前にアプリを閉じる
function Stop-App {
    if ((Get-AppProcesses).Count -eq 0) { return }
    $ans = if ($script:NoAsk) { 'OK' } else { Show-Msg ("更新のため、動いている「$Title」をいったん閉じます。`n話している途中なら、その分の文字は入りません。`n`n" +
        "更新が終わったら、自動で起動し直します。") 'OKCancel' 'Information' 'OK' }
    if ($ans -ne 'OK') { Write-Host '中止しました。アプリは前のまま使えます。'; exit 0 }
    Get-AppProcesses | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    for ($i = 0; $i -lt 30 -and (Get-AppProcesses).Count -gt 0; $i++) { Start-Sleep -Milliseconds 500 }
    if ((Get-AppProcesses).Count -gt 0) { Stop-WithError "「$Title」を閉じられませんでした。PC を再起動してから、もう一度 インストール.bat を開いてください。" 'E-STOP' }
    $script:AppStopped = $true
}

# 決めた版の uv（Python と部品を入れる道具）を公式の配布ページから落とし、中身の一致を確かめる
function Get-Uv {
    New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
    $zip = Join-Path $WorkDir "uv-$UvVersion.zip"
    $dir = Join-Path $WorkDir "uv-$UvVersion"
    Write-Host "  道具（uv $UvVersion・約 15 MB）をダウンロード中..."
    $tries = 0
    while ($true) {
        try { Invoke-WebRequest -Uri $UvUrl -OutFile $zip -UseBasicParsing -TimeoutSec 180; break }
        catch {
            $tries++
            if ($tries -ge 3) { Stop-WithError '道具をダウンロードできませんでした。インターネットにつながっているか確かめて、もう一度 インストール.bat を開いてください。' 'E-DL' }
            Write-Host "  つながらなかったので、5 秒後にもう一度試します（$tries/3）" -ForegroundColor Yellow
            Start-Sleep -Seconds 5
        }
    }
    $hash = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash
    if ($hash -ne $UvSha256) { Stop-WithError 'ダウンロードした道具が、公式の物と一致しませんでした。安全のため中止します。' 'E-HASH' }
    Remove-InsideDir $dir
    Expand-Archive -LiteralPath $zip -DestinationPath $dir -Force
    $exe = Join-Path $dir 'uv.exe'
    if (-not (Test-Path -LiteralPath $exe)) { Stop-WithError '道具の中身が想定と違いました。' 'E-UVZIP' }
    Write-Host '  中身の一致 OK'
    return $exe
}

# uv が入れる場所の外（PC の共通の設定・レジストリ・PATH）に書かないようにする
function Set-UvEnvironment {
    $env:UV_NO_CONFIG = '1'                    # PC にある uv の設定ファイルを読まない
    $env:UV_PYTHON_INSTALL_DIR = $PythonDir     # Python は入れる場所の中にだけ入れる
    $env:UV_PYTHON_INSTALL_BIN = '0'           # PC 共通の場所に python.exe を置かない
    $env:UV_PYTHON_INSTALL_REGISTRY = '0'      # Windows のレジストリに登録しない
    $env:UV_PYTHON_NO_REGISTRY = '1'
    $env:UV_PYTHON_PREFERENCE = 'only-managed' # PC に入っている別の Python は使わない
    $env:UV_CACHE_DIR = $CacheDir               # 一時置き場も入れる場所の中
    $env:UV_PYTHON_CACHE_DIR = Join-Path $CacheDir 'python-downloads'
    $env:UV_NO_MODIFY_PATH = '1'
    $env:UV_SYSTEM_CERTS = '1'                 # ウイルス対策ソフトなどが通信を確かめる PC でもつながるように
    $env:UV_HTTP_TIMEOUT = '120'
    $env:PYTHONUTF8 = '1'                      # Python の出力を UTF-8 にする（英語版などの Windows で日本語の表示が例外にならない）
    $env:PYTHONIOENCODING = 'utf-8'
    foreach ($name in 'VIRTUAL_ENV', 'PYTHONHOME', 'PYTHONPATH', 'CONDA_PREFIX', 'UV_INDEX_URL', 'UV_EXTRA_INDEX_URL', 'PIP_INDEX_URL') {
        Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
    }
}

function New-Shortcut([string]$path, [string]$target, [string]$arguments, [string]$workDir, [string]$iconPath, [string]$description) {
    $shell = New-Object -ComObject WScript.Shell
    $lnk = $shell.CreateShortcut($path)
    $lnk.TargetPath = $target
    $lnk.Arguments = $arguments
    $lnk.WorkingDirectory = $workDir
    if ($iconPath) { $lnk.IconLocation = "$iconPath,0" }
    if ($description) { $lnk.Description = $description }
    $lnk.Save()
}

# PC の起動時のショートカット。アプリの設定の窓（settings.py の set_startup）と同じ名前・同じ中身にする（二重にならない）
function Set-StartupShortcut {
    New-Item -ItemType Directory -Force -Path $StartupDir | Out-Null
    New-Shortcut (Join-Path $StartupDir $AppLnkName) (Get-VenvPythonw $VenvDir) 'start.pyw' $InstallDir '' ''
}

# 設定に書かれた、使えるモデルの名前（無い・型が違う・読めない時は空）。本体と同じ関数（config_model）で決める
function Get-ConfigModel([string]$python) {
    $r = Get-ToolOutput $python @((Join-Path $HereDir 'setup_helper.py'), 'config-model', $InstallDir)
    $line = [string]($r.Lines | Where-Object { $_ -like 'MODEL=*' } | Select-Object -Last 1)
    if ($r.Code -ne 0 -or -not $line) { Stop-WithError ('設定ファイルのモデルを確かめられませんでした。' + ($r.Lines -join ' ')) 'E-CONFIG' }
    return $line.Substring(6)
}

# config.json の model だけを書き換える（ほかの項目は残す）
function Set-ConfigModel([string]$model) {
    $cfg = [IO.File]::ReadAllText($ConfigFile, [Text.Encoding]::UTF8) | ConvertFrom-Json
    if ($cfg.PSObject.Properties['model']) { $cfg.model = $model } else { $cfg | Add-Member -NotePropertyName model -NotePropertyValue $model }
    $tmp = "$ConfigFile.tmp"
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject $cfg -Depth 10), (New-Object Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $tmp -Destination $ConfigFile -Force
}

function Get-Model([string]$python, [string]$model) {
    $size = if ($model -eq $GpuModel) { '約 1.6 GB' } elseif ($model -eq $CpuModel) { '約 0.5 GB' } else { '' }
    Write-Host "  声を文字にする AI（$model・$size）を取得します。もう取得済みなら確かめるだけです。"
    $code = Invoke-Tool $python @((Join-Path $HereDir 'setup_helper.py'), 'model', $InstallDir, $model)
    if ($code -ne 0) { Stop-WithError ("声を文字にする AI をダウンロードできませんでした。`nインターネットにつながっているか確かめて、もう一度 インストール.bat を開いてください（取れた分は残るので、続きから取ります）。") 'E-MODEL' }
}

# ---------------------------------------------------------------- 本体

try {
    Write-Host "==== $Title のインストール ====" -ForegroundColor Green
    if ($DryRun) { Write-Host '（試験モード: 入れる場所には何も書きません）' -ForegroundColor Yellow }

    # 二重に起動されたら止める（同じ場所を 2 つで書き換えないように。アンインストールが動いている間も止める）
    $script:SetupMutex = Get-SetupLock
    if (-not $script:SetupMutex) {
        Stop-WithError 'インストーラーかアンインストールが、もう 1 つ動いています。先に開いた方を最後まで進めるか、閉じてください。' 'E-TWICE'
    }

    $arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    if ($arch -ne 'AMD64') {
        Stop-WithError "このインストーラーは、ふつうの 64 ビット版 Windows（Intel・AMD の PC）用です。この PC の種類: $arch" 'E-ARCH'
    }
    if ([Environment]::OSVersion.Version.Major -lt 10) { Stop-WithError 'Windows 10 か 11 が必要です。' 'E-OS' }
    if (-not (Test-Path -LiteralPath (Join-Path $RepoAppDir 'start.pyw'))) {
        Stop-WithError 'インストーラーと同じフォルダに app フォルダが見つかりません。ZIP をすべて展開してから開いてください。' 'E-FILES'
    }

    # 入れる場所: 前に入れた印があれば更新。印が無いのに中身があるフォルダには入れない（別の物を壊さないように）
    # （アンインストールで「記録と辞書を残す」と答えた後の場所には、そのまま入れ直せる）
    # 更新＝前に最後まで入れ終えた印（installed の行）がある時だけ。途中で止まった後の入れ直しは、初めての時と同じに扱う
    $ours = Test-Path -LiteralPath $MarkerFile
    $isUpdate = $ours -and ([IO.File]::ReadAllText($MarkerFile) -match '(?m)^installed\s*$')
    $leftovers = @()
    if (Test-Path -LiteralPath $InstallDir) { $leftovers = @(Get-ChildItem -LiteralPath $InstallDir -Force | Where-Object { @('記録', '辞書.txt') -notcontains $_.Name }) }
    if (-not $ours -and $leftovers.Count -gt 0) {
        Stop-WithError ("入れる場所に、このアプリの物ではないファイルがあります（何も変えずに止めました）。`n場所: $InstallDir`n`n" +
            "前にこのアプリを消した後の残りなら、中身を確かめて、要らなければそのフォルダを消してから、もう一度 インストール.bat を開いてください。") 'E-DIR'
    }
    $script:Owned = $ours

    $useGpu = switch ($Device) { 'gpu' { $true } 'cpu' { $false } default { Test-NvidiaGpu } }
    $reqFile = Join-Path $HereDir $(if ($useGpu) { 'requirements-gpu.txt' } else { 'requirements.txt' })

    $needGb = if ($useGpu) { 6 } else { 3 }
    $root = [IO.Path]::GetPathRoot($InstallDir)
    $freeGb = [math]::Floor((New-Object IO.DriveInfo($root)).AvailableFreeSpace / 1GB)
    if ($freeGb -lt $needGb) { Stop-WithError "$root の空きが足りません（空き $freeGb GB・要るのは約 $needGb GB）。" 'E-DISK' }

    $deviceText = if ($useGpu) { 'NVIDIA の GPU があるので、GPU で速く文字にする部品も入れます' } else { 'GPU が無い（または NVIDIA 製でない）PC なので、CPU で動く軽い設定にします' }
    $sizeText = if ($useGpu) { '約 3.5 GB' } else { '約 1 GB' }
    if ($isUpdate) {
        $msg = "「$Title」を新しくします。`n`n・辞書・設定・記録（録音と文字）はそのまま残します`n・動いていたら、いったん閉じて、終わったら起動し直します`n`n始めますか？"
    } else {
        $msg = "声で文字入力する「$Title」を入れます。`n`n" +
            "・$deviceText`n" +
            "・インターネットから、部品と、声を文字にする AI（合わせて $sizeText）をダウンロードします。10〜20 分ほどかかります`n" +
            "・管理者のパスワードは要りません`n・声は PC の外へ出ません（文字にする処理は、この PC の中だけで行います）`n`n始めますか？"
    }
    $script:NoAsk = $Update -and $isUpdate
    $ans = if ($script:NoAsk) { 'OK' } else { Show-Msg $msg 'OKCancel' 'Question' 'OK' }
    if ($ans -ne 'OK') { Write-Host '中止しました。'; exit 0 }
    Write-Host "  入れる場所: $InstallDir"
    Write-Host "  $deviceText"

    # 1. 道具（uv）
    Write-Step '1/6 道具を用意する'
    $uv = Get-Uv
    Set-UvEnvironment
    if ($DryRun) {
        Write-Host ''
        Write-Host "試験モードなので、ここで終わります（部品の一覧: $(Split-Path -Leaf $reqFile)）。" -ForegroundColor Yellow
        Remove-InsideDir $WorkDir
        exit 0
    }

    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    # 「この場所はこのアプリの物」の印だけを先に書く（入れ終えた印は、全部が終わった後に書き足す）
    if (-not $ours) { [IO.File]::WriteAllText($MarkerFile, "$Title`n", (New-Object Text.UTF8Encoding($false))) }
    $script:Owned = $true
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null

    # 前回の入れ替えが途中で止まっていたら（PC が落ちた時など）、先に前の版へ戻す
    if (Test-Path -LiteralPath $SwapJournal) {
        Write-Host '  前回の入れ替えが途中で止まっていたので、前の版に戻します' -ForegroundColor Yellow
        Stop-App
        [void](Undo-Swap)
    }
    foreach ($d in $VenvOldDir, $AppOldDir, $AppNewDir) { try { Remove-InsideDir $d } catch { } }   # 前回の片付け残り
    foreach ($f in $ConfigBackup, "$ConfigBackup.tmp") { try { if (Test-Path -LiteralPath $f) { Remove-Item -LiteralPath $f -Force } } catch { } }

    # 2. Python（入れる場所の中にだけ入れる。uv が中身のハッシュを確かめる）
    Write-Step "2/6 Python $PythonVersion を用意する"
    if ((Invoke-Tool $uv @('python', 'install', $PythonVersion, '--no-bin', '--no-registry')) -ne 0) {
        Stop-WithError 'Python を入れられませんでした。インターネットにつながっているか確かめて、もう一度 インストール.bat を開いてください。' 'E-PYTHON'
    }
    $found = Get-ToolOutput $uv @('python', 'find', $PythonVersion)   # 入れる場所の Python だけを探す（UV_PYTHON_PREFERENCE=only-managed）
    $pythonExe = [string]($found.Lines | Select-Object -Last 1)
    if ($found.Code -ne 0 -or -not $pythonExe -or -not $pythonExe.StartsWith($PythonDir + '\', [StringComparison]::OrdinalIgnoreCase)) {
        Stop-WithError "入れた Python が見つかりませんでした。（$pythonExe）" 'E-PYFIND'
    }
    Write-Host "  OK"

    # 3. 部品（前と同じ版なら作り直さない。違えば別の場所に作ってから入れ替える＝途中で失敗しても前の物が残る）
    Write-Step '3/6 部品を用意する'
    $partsText = "python=$PythonVersion`ngpu=$useGpu`nrequirements=$((Get-FileHash -LiteralPath $reqFile -Algorithm SHA256).Hash)`n"
    $partsNow = Join-Path $VenvDir $PartsFile
    $venvReady = (Test-Path -LiteralPath (Get-VenvPython $VenvDir)) -and (Test-Path -LiteralPath (Get-VenvPythonw $VenvDir)) -and
                 (Test-Path -LiteralPath $partsNow) -and
                 ([IO.File]::ReadAllText($partsNow) -eq $partsText)
    $builtNew = $false
    if ($venvReady) {
        Write-Host '  前と同じ版なので、作り直しません'
        try { Remove-InsideDir $VenvNewDir } catch { }   # 前回の途中で止まった時の作りかけ
        $python = Get-VenvPython $VenvDir
    } else {
        Remove-InsideDir $VenvNewDir
        if ((Invoke-Tool $uv @('venv', $VenvNewDir, '--python', $pythonExe, '--relocatable', '--no-project', '--quiet')) -ne 0) {
            Stop-WithError '部品の置き場を作れませんでした。' 'E-VENV'
        }
        $python = Get-VenvPython $VenvNewDir
        Write-Host "  部品をダウンロードして入れます（$(if ($useGpu) { 'GPU 用を含めて約 1.5 GB' } else { '約 0.3 GB' })）..."
        if ((Invoke-Tool $uv @('pip', 'sync', $reqFile, '--python', $python, '--require-hashes')) -ne 0) {
            Stop-WithError '部品を入れられませんでした。インターネットにつながっているか確かめて、もう一度 インストール.bat を開いてください。' 'E-PARTS'
        }
        $importCheck = 'import faster_whisper, ctranslate2, sounddevice, pystray, keyboard, pyperclip, win32api, PIL, tkinter, numpy, pycaw.pycaw'
        if ((Invoke-Tool $python @('-c', $importCheck)) -ne 0) { Stop-WithError '部品を入れましたが、読み込めませんでした。' 'E-IMPORT' }
        [IO.File]::WriteAllText((Join-Path $VenvNewDir $PartsFile), $partsText)
        $builtNew = $true
        Write-Host '  OK'
    }

    # 4. 声を文字にする AI（アプリが動いていても取れる。取った後は通信なしで動く）
    #    設定に使えるモデルが書いてあればそれ。無い・型が違う時は、この PC 向けの物を取り、入れ替えの後で設定に書く
    #    （本体が「取得済みの物から選ぶ」時と食い違わないように。決め方は本体の config_model の 1 か所）
    Write-Step '4/6 声を文字にする AI を用意する'
    $configModel = Get-ConfigModel $python
    $model = if ($configModel) { $configModel } elseif ($useGpu) { $GpuModel } else { $CpuModel }
    $writeModel = -not $configModel
    Get-Model $python $model

    # 5. 新しい版を確かめてから入れ替える（辞書・設定・記録には触らない）
    #    組み立てる → アプリを閉じる → 新しい版で確かめる → 入れ替える（前の版は確定まで残す）→ 確定してから片付ける
    #    確かめに落ちた・入れ替えの途中で失敗した時は、前の版のまま（または前の版に戻して）起動し直す
    Write-Step '5/6 新しい版を確かめて、入れ替える'
    $plan = Get-AppPlan
    New-StagedApp $plan
    Write-Host "  新しい版のプログラム $($plan.Count) 個を組み立てました"
    Stop-App
    $ranOn = Test-NewVersion $python $model
    Write-Host "  OK（$ranOn で動きます）"
    if ($useGpu -and $ranOn -ne 'GPU' -and $model -eq $GpuModel) {
        [void](Show-Msg ("GPU で動かせなかったので、CPU でも速く動く軽い AI（$CpuModel）に切り替えます。`n（GPU の表示用ソフト〔ドライバー〕を新しくすると、GPU で動くことがあります）") 'OK' 'Warning')
        Get-Model $python $CpuModel
        $model = $CpuModel
        $writeModel = $true
        [void](Test-NewVersion $python $model)
    }

    Invoke-Swap $plan $builtNew
    $python = Get-VenvPython $VenvDir
    Write-Host "  プログラム $($plan.Count) 個を入れ替えました"
    if (-not (Test-Path -LiteralPath $ConfigFile)) {
        $cfgText = "{`n  `"hotkey`": `"right ctrl`",`n  `"model`": `"$model`",`n  `"max_record_sec`": 60`n}`n"
        [IO.File]::WriteAllText($ConfigFile, $cfgText, (New-Object Text.UTF8Encoding($false)))
        Write-Host '  設定（config.json）を作りました: 録音のキー＝右 Ctrl'
    } elseif ($writeModel) {
        # 書き換える前に控えを取る（この後で止まって前の版に戻す時は、設定も元に戻す）
        Save-ConfigBackup
        try {
            Set-ConfigModel $model
            Write-Host "  設定（config.json）のモデルを $model にしました（ほかの項目は前のまま）"
        } catch {
            # PowerShell で読めない形（本体は読める所だけ拾う）。中身は触らず、本体が取得済みのモデルから選ぶ
            Write-Host '  （設定ファイル config.json を書き換えられませんでした。中身はそのまま残します）' -ForegroundColor Yellow
        }
    } else {
        Write-Host '  設定（config.json）は前のまま'
    }
    if (-not (Test-Path -LiteralPath $DictFile)) { [IO.File]::WriteAllText($DictFile, '', (New-Object Text.UTF8Encoding($false))) }
    else { Write-Host '  辞書（辞書.txt）は前のまま' }
    $iconFile = Join-Path $InstallDir 'assets\icon.ico'
    if (-not (Test-Path -LiteralPath $iconFile)) { [void](Invoke-Tool $python @((Join-Path $HereDir 'setup_helper.py'), 'icon', $iconFile)) }
    # 6. ショートカットは、入れ替えを確定する前に作る（失敗したら、前の版に戻して止まる。行き先は前の版と同じ場所なので、戻しても食い違わない）
    #    起動は確定の後。起動できなかった時は「入れ終えた」印を書かずに知らせる（プログラムは新しい版のまま）
    Write-Step '6/6 ショートカットを作って起動する'
    $startupOn = $false
    if ($NoShortcuts) {
        Write-Host '  （試験: ショートカットは作りません）'
    } else {
        $pyw = Get-VenvPythonw $VenvDir
        New-Item -ItemType Directory -Force -Path $ProgramsDir | Out-Null
        New-Shortcut (Join-Path $ProgramsDir $AppLnkName) $pyw 'start.pyw' $InstallDir $iconFile '声で文字を入力する'
        New-Shortcut (Join-Path $ProgramsDir $UninstallLnkName) (Join-Path $PSHOME 'powershell.exe') `
            "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'uninstall.ps1')`"" $env:TEMP '' "$Title を PC から消す"
        Write-Host "  スタートメニューに「$Title」を作りました"
        $startupLnk = Join-Path $StartupDir $AppLnkName
        if (Test-Path -LiteralPath $startupLnk) {
            Set-StartupShortcut      # 前から「PC の起動時に立ち上げる」にしていた人は、そのまま（行き先だけ新しくする）
            $startupOn = $true
        } elseif (-not $isUpdate) {
            $ans = Show-Msg "PC の起動時に「$Title」を自動で立ち上げますか？`n（あとから、アプリの設定の窓でも切り替えられます）" 'YesNo' 'Question' 'No'
            if ($ans -eq 'Yes') { Set-StartupShortcut; $startupOn = $true }
        }
        if ($startupOn) { Write-Host '  PC の起動時に立ち上げる: はい' } else { Write-Host '  PC の起動時に立ち上げる: いいえ' }
    }
    Complete-Swap $plan                       # ここで入れ替えが確定する（この後に止まっても、新しい版のまま）
    try { Remove-InsideDir (Join-Path $InstallDir '__pycache__') } catch { }   # 前の版のプログラムの読み込み済みの控え
    $script:AppStopped = $false               # ここから先は、前の版に戻さない（新しい版のまま）
    if (-not $NoStart -and -not (Start-App -Check)) {
        Write-Host '× [E-START] 起動できませんでした' -ForegroundColor Red
        [IO.File]::WriteAllText($MarkerFile, "$Title`n", (New-Object Text.UTF8Encoding($false)))   # 前の版の「入れ終えた」印も外す（この版は入れ終えていない）
        try { Remove-InsideDir $WorkDir } catch { }
        [void](Show-Msg ("入れ替えは終わりましたが、「$Title」を起動できませんでした（番号: E-START）。`n`n" +
            "スタートメニューの「$Title」から起動してみてください。だめなら、PC を再起動してから、もう一度 インストール.bat を開いてください。`n`n" +
            "分からない時は、この番号を配ってくれた人に伝えてください。") 'OK' 'Error')
        exit 1                                 # 「入れ終えた」印は書かない（次に開くと、もう一度入れ直す）
    }
    [IO.File]::WriteAllText($MarkerFile, "$Title`ninstalled`n", (New-Object Text.UTF8Encoding($false)))   # 全部が終わった後に「入れ終えた」印
    try { Remove-InsideDir $WorkDir } catch { }

    $done = if ($isUpdate) { "新しくしました。辞書・設定・記録はそのままです。`n" } else { "できました。`n`n" +
        "画面右下（タスクトレイ）に丸いアイコンが出ます。灰色の間は準備中、緑になったら使えます。`n`n" +
        "メモ帳などを開いて、右 Ctrl を押しながら「テストです」と話し、離してください。文字が入れば成功です。`n`n" +
        "次からは、スタートメニューの「$Title」で起動できます。" }
    [void](Show-Msg $done 'OK' 'Information')
    Write-Host ''
    Write-Host '完了しました。この画面は閉じてかまいません。' -ForegroundColor Green
}
catch {
    # 予期しない失敗。種類と行番号だけを出す
    $line = if ($_.InvocationInfo) { $_.InvocationInfo.ScriptLineNumber } else { 0 }
    Write-Host "  詳細: $($_.Exception.Message)" -ForegroundColor DarkGray
    Stop-WithError "予期しない問題で止まりました（$($_.Exception.GetType().Name)）。" "E-$line"
}
