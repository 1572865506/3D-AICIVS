<#
.SYNOPSIS
  一键启动 / 修复 / 体检「3D-AICIVS 离线练功房」（WSL2 + sshd + portproxy + RSI daemon）。

.DESCRIPTION
  解决 WSL2 重启后必然出现的三个问题（本脚本全部幂等，可反复执行）：
    1) Windows portproxy 仍指向 WSL 旧 IP，Mac 上 ssh 报 "Connection timed out during banner exchange"；
    2) WSL 内的 sshd 没起来；
    3) 7×24 的 aicivs-rsi systemd 守护没在跑。

.PARAMETER Distro
  WSL 发行版名（默认自动挑选 Ubuntu*）。

.PARAMETER ListenPort
  Windows 侧监听端口（默认 2222，Mac 用 ssh -p 2222 连接）。

.PARAMETER SshPort
  WSL 内 sshd 端口（默认 22）。

.PARAMETER NoDaemon
  只修网络/SSH，不启停 aicivs-rsi 守护。

.PARAMETER Status
  只体检不修改（允许非管理员运行）。

.PARAMETER Stop
  停止守护 + 删除 portproxy（sshd 保留）。

.PARAMETER InstallTask
  注册「开机登录自动执行本脚本」的计划任务（需管理员，运行一次即可）。

.PARAMETER UninstallTask
  删除上面的计划任务。

.PARAMETER WaitSeconds
  启动时先等待 N 秒（计划任务里用，给 WSL/网络留出就绪时间）。

.PARAMETER NoElevate
  不做 UAC 自提权（计划任务以最高权限运行时用，避免重复弹窗）。

.PARAMETER Pause
  结束后等待回车再关窗（双击 .cmd 启动时自动带上，方便看清结果）。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\start_lab.ps1

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\start_lab.ps1 -Status

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\start_lab.ps1 -InstallTask
#>
[CmdletBinding()]
param(
  [string]$Distro = "",
  [int]$ListenPort = 2222,
  [int]$SshPort = 22,
  [switch]$NoDaemon,
  [switch]$Status,
  [switch]$Stop,
  [switch]$InstallTask,
  [switch]$UninstallTask,
  [int]$WaitSeconds = 0,
  [switch]$NoElevate,
  [switch]$Pause
)

$ErrorActionPreference = "Continue"
$TaskName = "AICIVS-Lab-Start"

function Write-Step([string]$Text) { Write-Host ""; Write-Host "== $Text ==" -ForegroundColor Cyan }
function Write-Ok([string]$Text)   { Write-Host "   [OK]   $Text" -ForegroundColor Green }
function Write-Warn2([string]$Text){ Write-Host "   [WARN] $Text" -ForegroundColor Yellow }
function Write-Err2([string]$Text) { Write-Host "   [FAIL] $Text" -ForegroundColor Red }

function Wait-IfPaused {
  if ($Pause) {
    Write-Host ""
    Write-Host "按回车关闭窗口 ..." -ForegroundColor DarkGray
    [void](Read-Host)
  }
}

function Test-Admin {
  $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
  $principal = New-Object Security.Principal.WindowsPrincipal($identity)
  return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-DistroName([string]$Preferred) {
  if ($Preferred) { return $Preferred }
  $raw = & wsl -l -q 2>$null
  $names = @($raw | ForEach-Object { ($_ -replace "`0", "").Trim() } | Where-Object { $_ })
  if (-not $names -or $names.Count -eq 0) {
    throw "未检测到任何 WSL 发行版，请先执行：wsl --install -d Ubuntu-22.04"
  }
  # 关键：机器上可能同时装了 Ubuntu-24.04 与 Ubuntu-22.04，练功房在后者。
  # 优先选/home 下真的存在 aicivs 的那个发行版，避免把所有命令打到空壳发行版上。
  foreach ($name in $names) {
    $probe = & wsl -d $name bash -lc 'test -d ~/aicivs && echo AICIVS_YES' 2>$null
    if (("$probe" -match "AICIVS_YES")) { return $name }
  }
  $exact = $names | Where-Object { $_ -eq "Ubuntu-22.04" } | Select-Object -First 1
  if ($exact) { return $exact }
  $ubuntu = $names | Where-Object { $_ -like "Ubuntu*" } | Select-Object -First 1
  if ($ubuntu) { return $ubuntu }
  return $names[0]
}

function Invoke-Wsl {
  param(
    [Parameter(Mandatory = $true)][string]$DistroName,
    [Parameter(Mandatory = $true)][string]$Command,
    [switch]$AsRoot
  )
  $wslArgs = @("-d", $DistroName)
  if ($AsRoot) { $wslArgs += @("-u", "root") }
  $wslArgs += @("bash", "-lc", $Command)
  $out = & wsl @wslArgs 2>&1
  return (($out | Out-String).Trim())
}

function Get-WslIp([string]$DistroName) {
  $raw = Invoke-Wsl -DistroName $DistroName -Command "hostname -I"
  $candidates = @($raw -split "\s+" | Where-Object { $_ -match "^\d+\.\d+\.\d+\.\d+$" })
  if (-not $candidates -or $candidates.Count -eq 0) { throw "无法读取 WSL 的 IPv4 地址（hostname -I 输出：$raw）" }
  return $candidates[0]
}

function Get-LanIp {
  try {
    $cfg = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -ne $null } | Select-Object -First 1
    if ($cfg -and $cfg.IPv4Address) { return @($cfg.IPv4Address)[0].IPAddress }
  } catch { }
  try {
    $addr = Get-NetIPAddress -AddressFamily IPv4 |
      Where-Object { $_.IPAddress -notmatch "^(127\.|169\.254\.)" } |
      Sort-Object PrefixLength -Descending | Select-Object -First 1
    if ($addr) { return $addr.IPAddress }
  } catch { }
  return "<本机局域网IP>"
}

function Test-TcpPort([string]$HostName, [int]$Port, [int]$TimeoutMs = 3000) {
  try {
    $client = New-Object System.Net.Sockets.TcpClient
    $task = $client.ConnectAsync($HostName, $Port)
    $ok = $task.Wait($TimeoutMs)
    $client.Close()
    return [bool]$ok
  } catch {
    return $false
  }
}

function Show-PortProxy {
  $lines = & netsh interface portproxy show v4tov4 2>$null
  return (($lines | Out-String).Trim())
}

function Ensure-FirewallRule([int]$Port) {
  $name = "WSL-SSH-$Port"
  $existing = $null
  try { $existing = Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue } catch { }
  if ($existing) {
    Write-Ok "防火墙规则 $name 已存在"
    return
  }
  try {
    New-NetFirewallRule -DisplayName $name -Direction Inbound -LocalPort $Port -Protocol TCP -Action Allow | Out-Null
    Write-Ok "已创建防火墙规则 ${name}（放行 TCP $Port）"
  } catch {
    Write-Warn2 "防火墙规则创建失败（不影响本机 127.0.0.1 访问）：$($_.Exception.Message)"
  }
}

function Set-PortProxy([string]$TargetIp, [int]$Port, [int]$DstPort) {
  & netsh interface portproxy delete v4tov4 "listenport=$Port" "listenaddress=0.0.0.0" 2>$null | Out-Null
  & netsh interface portproxy add v4tov4 "listenport=$Port" "listenaddress=0.0.0.0" "connectport=$DstPort" "connectaddress=$TargetIp" | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "netsh portproxy add 失败（退出码 $LASTEXITCODE），请用管理员身份运行" }
  Write-Ok "portproxy 已指向 $TargetIp`:${DstPort}（Windows 监听 0.0.0.0`:$Port）"
}

function Get-DaemonInfo([string]$DistroName) {
  $cmd = 'systemctl is-enabled aicivs-rsi 2>/dev/null; systemctl is-active aicivs-rsi 2>/dev/null; ' +
         'grep -o ''"cycle": [0-9]*'' ~/aicivs/data/rsi/daemon/state.json 2>/dev/null | head -1'
  return (Invoke-Wsl -DistroName $DistroName -AsRoot -Command $cmd)
}

function Show-Status([string]$DistroName) {
  Write-Step "练功房体检"
  $wslInfo = (& wsl -l -v 2>&1 | Out-String).Trim()
  Write-Host $wslInfo

  $ip = ""
  try { $ip = Get-WslIp $DistroName } catch { Write-Err2 $_.Exception.Message }
  if ($ip) { Write-Ok "WSL($DistroName) IP = $ip" }

  $proxy = Show-PortProxy
  Write-Host ""
  Write-Host $proxy

  $sshState = Invoke-Wsl -DistroName $DistroName -AsRoot -Command 'systemctl is-active ssh 2>/dev/null; service ssh status 2>/dev/null | head -1'
  Write-Ok "sshd 状态：$($sshState -replace "`r", " " -replace "`n", " / ")"

  $daemon = Get-DaemonInfo $DistroName
  Write-Ok "daemon（enabled/active/cycle）：$($daemon -replace "`r", " " -replace "`n", " | ")"

  if (Test-TcpPort "127.0.0.1" $ListenPort) {
    Write-Ok "本机 127.0.0.1:$ListenPort 可连接（portproxy 生效）"
  } else {
    Write-Err2 "本机 127.0.0.1:$ListenPort 连不上（portproxy 失效或 sshd 未起）"
  }

  $wslUser = Invoke-Wsl -DistroName $DistroName -Command "whoami"
  $lanIp = Get-LanIp
  Write-Host ""
  Write-Host "Mac 上连接：" -ForegroundColor Cyan
  Write-Host ("   ssh -p {0} {1}@{2}" -f $ListenPort, $wslUser, $lanIp) -ForegroundColor White
}

# ---------------------------------------------------------------- 计划任务
function Install-StartTask([string]$DistroName, [int]$Port, [int]$DstPort) {
  $scriptPath = $PSCommandPath
  $argText = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Distro "{1}" -ListenPort {2} -SshPort {3} -WaitSeconds 20 -NoElevate' -f $scriptPath, $DistroName, $Port, $DstPort
  $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argText
  $trigger = New-ScheduledTaskTrigger -AtLogOn
  $principal = New-ScheduledTaskPrincipal -UserId ("{0}\{1}" -f $env:USERDOMAIN, $env:USERNAME) -LogonType Interactive -RunLevel Highest
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero)
  Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description "3D-AICIVS 练功房：登录时自动修复 WSL portproxy/sshd 并启动 RSI 守护" -Force | Out-Null
  Write-Ok "已注册计划任务 ${TaskName}（登录时自动执行，延迟 20 秒）"
}

function Uninstall-StartTask {
  $existing = $null
  try { $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch { }
  if (-not $existing) { Write-Warn2 "计划任务 $TaskName 不存在"; return }
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false | Out-Null
  Write-Ok "已删除计划任务 $TaskName"
}

# ---------------------------------------------------------------- 主流程
if ($WaitSeconds -gt 0) {
  Write-Host "等待 $WaitSeconds 秒以便 WSL/网络就绪 ..."
  Start-Sleep -Seconds $WaitSeconds
}

$admin = Test-Admin

if ($UninstallTask) {
  if (-not $admin -and -not $NoElevate) {
    $argList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ('"{0}"' -f $PSCommandPath), "-UninstallTask", "-NoElevate")
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList $argList -Wait | Out-Null
    exit 0
  }
  Uninstall-StartTask
  Wait-IfPaused
  exit 0
}

$distroName = Get-DistroName $Distro
Write-Host "目标发行版：$distroName" -ForegroundColor White

if ($Status) {
  Show-Status $distroName
  Wait-IfPaused
  exit 0
}

if (-not $admin -and -not $NoElevate) {
  Write-Host "需要管理员权限（netsh/防火墙/计划任务），正在请求 UAC 提权 ..." -ForegroundColor Yellow
  $argList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ('"{0}"' -f $PSCommandPath),
               "-Distro", ('"{0}"' -f $distroName), "-ListenPort", $ListenPort, "-SshPort", $SshPort,
               "-WaitSeconds", $WaitSeconds, "-NoElevate")
  if ($NoDaemon) { $argList += "-NoDaemon" }
  if ($Stop) { $argList += "-Stop" }
  if ($InstallTask) { $argList += "-InstallTask" }
  if ($Pause) { $argList += "-Pause" }
  try {
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList $argList -Wait | Out-Null
  } catch {
    Write-Err2 "提权失败：$($_.Exception.Message)"
    Write-Warn2 "请右键 PowerShell -> 以管理员身份运行后重试本脚本"
    exit 1
  }
  exit 0
}

try {
  Write-Step "1/6 唤醒 WSL 发行版"
  $probe = Invoke-Wsl -DistroName $distroName -Command "echo WSL_ALIVE; uname -r"
  Write-Ok ($probe -replace "`r", "")

  Write-Step "2/6 确保 sshd 运行"
  $sshStart = Invoke-Wsl -DistroName $distroName -AsRoot -Command 'systemctl enable --now ssh >/dev/null 2>&1 || service ssh start >/dev/null 2>&1; sleep 1; systemctl is-active ssh 2>/dev/null || service ssh status 2>/dev/null | head -1'
  if ($sshStart -match "active|running") { Write-Ok "sshd：$($sshStart -replace "`r", " " -replace "`n", " / ")" }
  else { Write-Warn2 "sshd 状态可疑：${sshStart}（尝试：wsl -d $distroName -u root service ssh start）" }

  Write-Step "3/6 重建 portproxy"
  $wslIp = Get-WslIp $distroName
  Set-PortProxy -TargetIp $wslIp -Port $ListenPort -DstPort $SshPort

  Write-Step "4/6 放行防火墙端口"
  Ensure-FirewallRule $ListenPort

  if ($Stop) {
    Write-Step "5/6 停止 RSI 守护"
    $stopOut = Invoke-Wsl -DistroName $distroName -AsRoot -Command 'systemctl stop aicivs-rsi 2>/dev/null; systemctl is-active aicivs-rsi 2>/dev/null'
    Write-Ok "aicivs-rsi：$($stopOut -replace "`r", "")"
    Write-Step "6/6 删除 portproxy"
    & netsh interface portproxy delete v4tov4 "listenport=$ListenPort" "listenaddress=0.0.0.0" 2>$null | Out-Null
    Write-Ok "已删除 0.0.0.0:$ListenPort 的转发"
    Wait-IfPaused
    exit 0
  }

  if ($NoDaemon) {
    Write-Step "5/6 守护（已跳过 -NoDaemon）"
  } else {
    Write-Step "5/6 确保 RSI 7×24 守护在跑"
    $unitExists = Invoke-Wsl -DistroName $distroName -AsRoot -Command 'systemctl list-unit-files aicivs-rsi.service 2>/dev/null | grep -c "^aicivs-rsi"'
    if ($unitExists.Trim() -eq "0") {
      Write-Warn2 "未安装 systemd 单元 aicivs-rsi.service。在 WSL 里执行一次："
      Write-Host '   cd ~/aicivs && sudo sed "s|__USER__|$USER|g; s|__HOME__|$HOME|g" scripts/aicivs-rsi.service > /etc/systemd/system/aicivs-rsi.service && sudo systemctl daemon-reload && sudo systemctl enable aicivs-rsi'
    } else {
      $daemon = Invoke-Wsl -DistroName $distroName -AsRoot -Command 'systemctl start aicivs-rsi 2>/dev/null; sleep 2; systemctl is-active aicivs-rsi 2>/dev/null; grep -o ''"cycle": [0-9]*'' ~/aicivs/data/rsi/daemon/state.json 2>/dev/null | head -1'
      Write-Ok "aicivs-rsi：$($daemon -replace "`r", " " -replace "`n", " | ")"
    }
  }

  Write-Step "6/6 验证连通性"
  if (Test-TcpPort "127.0.0.1" $ListenPort) { Write-Ok "127.0.0.1:$ListenPort 可连接" }
  else { Write-Err2 "127.0.0.1:$ListenPort 连不上，请检查 WSL 内 sshd：wsl -d $distroName -u root service ssh status" }

  $wslUser = Invoke-Wsl -DistroName $distroName -Command "whoami"
  $lanIp = Get-LanIp
  Write-Host ""
  Write-Host "Mac 上连接：" -ForegroundColor Cyan
  Write-Host ("   ssh -p {0} {1}@{2}" -f $ListenPort, $wslUser, $lanIp) -ForegroundColor White
  Write-Host ("   验证： ssh -p {0} {1}@{2} 'hostname; hostname -I'" -f $ListenPort, $wslUser, $lanIp)
  Write-Host ""

  if ($InstallTask) {
    Install-StartTask -DistroName $distroName -Port $ListenPort -DstPort $SshPort
  }
  Write-Ok "完成。以后 WSL/Windows 重启后，直接重跑本脚本即可（或安装计划任务自动执行）。"
  Wait-IfPaused
} catch {
  Write-Err2 $_.Exception.Message
  Write-Host ""
  Write-Host "排查建议：" -ForegroundColor Yellow
  Write-Host "  1) wsl -l -v                     # 发行版是否 Running"
  Write-Host "  2) wsl -d $distroName -u root service ssh status"
  Write-Host "  3) netsh interface portproxy show v4tov4"
  Write-Host "  4) wsl -d $distroName -u root journalctl -u ssh -n 30 --no-pager"
  Wait-IfPaused
  exit 1
}
