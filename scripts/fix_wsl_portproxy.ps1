# 修复 WSL2 重启后 SSH 连不上的问题（Windows PowerShell，需管理员）
#
# 症状：Mac 上 `ssh -p 2222 ...` 报 "Connection timed out during banner exchange"，
#       因为 Windows 的 portproxy 还指向 WSL 重启前的旧 IP。
#
# 用法（Windows PowerShell 管理员）：
#   powershell -ExecutionPolicy Bypass -File fix_wsl_portproxy.ps1
# 可选参数：-Distro Ubuntu-22.04 -ListenPort 2222 -WslPort 22
#
# 想开机自动修：见文件末尾「任务计划程序」说明。

param(
  [string]$Distro = "Ubuntu-22.04",
  [int]$ListenPort = 2222,
  [int]$WslPort = 22
)

$ErrorActionPreference = "Stop"

Write-Host "[1/4] 读取 WSL 当前 IP ..." -ForegroundColor Cyan
$wslIp = (wsl -d $Distro hostname -I).Trim().Split()[0]
if (-not $wslIp) { throw "无法读取 $Distro 的 IP，请确认发行版名称（wsl -l -v）" }
Write-Host "      WSL IP = $wslIp"

Write-Host "[2/4] 确保 WSL 内 sshd 已启动 ..." -ForegroundColor Cyan
wsl -d $Distro -u root service ssh start | Out-Null
$sshState = (wsl -d $Distro -u root service ssh status 2>&1) -join " "
Write-Host "      sshd: $sshState"

Write-Host "[3/4] 重建 portproxy（$ListenPort -> $wslIp`:$WslPort）..." -ForegroundColor Cyan
netsh interface portproxy delete v4tov4 listenport=$ListenPort listenaddress=0.0.0.0 2>$null | Out-Null
netsh interface portproxy add v4tov4 listenport=$ListenPort listenaddress=0.0.0.0 connectport=$WslPort connectaddress=$wslIp
netsh interface portproxy show v4tov4

Write-Host "[4/4] 放行防火墙端口（幂等）..." -ForegroundColor Cyan
if (-not (Get-NetFirewallRule -DisplayName "WSL-SSH-$ListenPort" -ErrorAction SilentlyContinue)) {
  New-NetFirewallRule -DisplayName "WSL-SSH-$ListenPort" -Direction Inbound -LocalPort $ListenPort -Protocol TCP -Action Allow | Out-Null
  Write-Host "      已创建防火墙规则 WSL-SSH-$ListenPort"
} else {
  Write-Host "      防火墙规则已存在"
}

Write-Host ""
Write-Host "完成。Mac 上验证：" -ForegroundColor Green
Write-Host "  ssh -p $ListenPort <wsl用户>@<本机局域网IP> 'hostname; hostname -I'"

# ---------------- 开机自动执行（任务计划程序） ----------------
# 以管理员身份执行一次：
#   $act = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-ExecutionPolicy Bypass -File C:\path\fix_wsl_portproxy.ps1"
#   $trg = New-ScheduledTaskTrigger -AtLogOn
#   $prn = New-ScheduledTaskPrincipal -UserId $env:USERNAME -RunLevel Highest
#   Register-ScheduledTask -TaskName "WSL-PortProxy-SSH" -Action $act -Trigger $trg -Principal $prn
#
# 或者改用 WSL2 mirrored 网络（Win11 22H2+，%USERPROFILE%\.wslconfig）：
#   [wsl2]
#   networkingMode=mirrored
#   然后 wsl --shutdown，WSL 会直接共享主机 IP，不再需要 portproxy。
