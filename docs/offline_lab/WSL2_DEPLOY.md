# WSL2 离线 RSI 练功房部署手册（Windows 主机 + Ubuntu + Rust + 局域网 SSH/rsync）

> 适用：i7-8700K（6C/12T）+ RTX 3070 Ti 8GB + 64GB RAM。
> 结论先行：**练功房跑在 WSL2 Ubuntu 里，代码放 WSL2 原生文件系统（`~/aicivs`），不要放 `/mnt/c`**；
> Rust 加速核用 `maturin` 在 WSL2 内编译；产物经 **签名 Bundle + rsync over SSH** 被 Mac 拉取，
> Mac 本地重跑三道门禁后才激活。

---

## 0. 前置检查（Windows 侧，5 分钟）

在 **Windows PowerShell（管理员）** 中执行：

```powershell
# 1) 虚拟化是否开启（任务管理器 -> 性能 -> 虚拟化：已启用）
systeminfo | Select-String "虚拟化|Virtualization"

# 2) Windows 版本 >= 19044 或 20000
winver

# 3) NVIDIA 驱动 >= 5xx（WSL CUDA 由 Windows 驱动转发，不要在 WSL 内装 Linux 显卡驱动）
nvidia-smi
```

> ⚠️ 若 `nvidia-smi` 版本过旧，请先升级到最新 **Game Ready / Studio Driver**（建议 545+）。
> WSL2 内 **绝对不要** 执行 `apt install nvidia-driver-*`，否则会破坏 `/dev/dxg` 直通。

---

## 1. 安装 WSL2 + Ubuntu 22.04（10 分钟）

```powershell
# 一条命令装完 WSL2 内核 + 默认发行版（如已装过会提示升级）
wsl --install -d Ubuntu-22.04

# 装完重启 Windows，然后确认版本必须是 2
wsl -l -v
```

若 `wsl -l -v` 显示 VERSION=1，执行：

```powershell
wsl --set-version Ubuntu-22.04 2
wsl --set-default-version 2
```

进入 Ubuntu（首次会让你设置 Linux 用户名/密码）：

```powershell
wsl -d Ubuntu-22.04
```

### 1.1 开启 systemd（daemon 7×24 挂机必需）

在 Ubuntu 内：

```bash
sudo tee /etc/wsl.conf >/dev/null <<'EOF'
[boot]
systemd=true

[interop]
appendWindowsPath=false

[automount]
enabled=true
options="metadata,umask=22,fmask=11"
EOF

# 回到 Windows PowerShell：
# wsl --shutdown
# 再进入 wsl -d Ubuntu-22.04，验证：
ps -p 1 -o comm=
# 期望输出： systemd
```

### 1.2 验证 GPU 直通

```bash
nvidia-smi                      # 应看到 RTX 3070 Ti 8192MiB
ls -l /dev/dxg                  # 应存在
```

---

## 2. 系统依赖 + Python 环境（10 分钟）

```bash
sudo apt update && sudo apt install -y \
  build-essential pkg-config git curl rsync openssh-server python3.11 python3.11-venv python3.11-dev

# 内存/磁盘水位观测工具（daemon 资源保护建议）
sudo apt install -y procps htop
```

### 2.1 放置代码（必须用 WSL2 原生盘）

在 WSL2 内先建好目录：

```bash
mkdir -p ~/aicivs
```

**方式 A（推荐）：Mac 用 rsync over SSH 增量推送**——见 [§6.2](#62-mac-侧生成密钥并打通在-mac-终端执行) 配置好免密后，
在 Mac 仓库根目录执行：

```bash
# 首次 + 日常增量（同一套排除规则：不传 .venv / __pycache__ / data/rsi / 密钥 / 构建产物）
bash scripts/push_code_to_wsl.sh --remote aicivs-pc --dest ~/aicivs

# 只看会传什么，不写入
bash scripts/push_code_to_wsl.sh --dry-run

# 不传 38MB 的 frontend/assets（练功房不做前端联调时用）
bash scripts/push_code_to_wsl.sh --lite

# 传完顺便在远端跑 RSI 自检
bash scripts/push_code_to_wsl.sh --verify
```

等价的手工命令（不带排除规则容易把 Mac 的运行态数据覆盖过去，不推荐）：

```bash
rsync -az --partial \
  --exclude '.venv/' --exclude '__pycache__/' --exclude '.pytest_cache/' \
  --exclude 'data/rsi/' --exclude 'data/*.db*' --exclude '.secrets/' \
  --exclude 'native/target/' --exclude 'tests/fixtures/real_manifests/' \
  ~/Desktop/3D-AICIVS/3D-AICIVS/ aicivs-pc:~/aicivs/
```

**方式 B：从 Git 远端 clone**（Mac 上尚未配置 SSH 时最简单）

```bash
# WSL2 内
cd ~/aicivs && git clone <your-repo> .
```

**方式 C（无 SSH 时的兜底）**：Windows 资源管理器打开 `\\wsl.localhost\Ubuntu-22.04\home\<user>\aicivs`，
在 Windows 侧用 SMB 共享该目录后从 Finder `smb://<windows-ip>/...` 粘贴——能用但慢，仅应急。

> ⚠️ 三条红线：① 代码放 `~/aicivs` 而不是 `/mnt/c/...`（IO 慢 5–10 倍、权限位丢失、spawn 多进程易出错）；
> ② **不要**把 Mac 的 `data/rsi/` 同步过去（快照/算子/模型/账本归练功房自己所有，否则会绕过门禁）；
> ③ 不要传 `.venv`（macOS 二进制在 Linux 上不可用），WSL2 内按 §2.2 重建。

### 2.2 Python 虚拟环境（**国内网络必配镜像**）

```bash
# 先配 pip 镜像，否则 PyPI 大文件经常超时（实测阿里云 10MB/s，直连会卡死）
mkdir -p ~/.config/pip && cat > ~/.config/pip/pip.conf <<'EOF'
[global]
index-url = https://mirrors.aliyun.com/pypi/simple/
trusted-host = mirrors.aliyun.com
EOF

cd ~/aicivs
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip wheel
python -m pip install numpy pytest
# CUDA 训练依赖（P2 才需要；生产 Mac 端不装 torch）
# 国内建议先配镜像（torch 约 2.5GB）：pip install torch -i https://mirrors.aliyun.com/pypi/simple/
python -m pip install --index-url https://download.pytorch.org/whl/cu121 torch
python -m pip show torch | grep -E "Version|Location"
python -c "import torch;print('cuda',torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

> 显存 8GB 下建议 `training/rsi_torch/train.py` 用 `--batch 512`（脚本会自动按显存收缩）。

---

## 3. 安装 Rust 工具链 + 编译加速核（15 分钟）

```bash
# 国内镜像（rsproxy），直连 static.rust-lang.org 通常几十 KB/s
export RUSTUP_DIST_SERVER=https://rsproxy.cn
export RUSTUP_UPDATE_ROOT=https://rsproxy.cn/rustup
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain stable
source "$HOME/.cargo/env"
rustc --version && cargo --version

# cargo 也走 rsproxy，否则 pyo3 依赖树拉取极慢
mkdir -p ~/.cargo && cat > ~/.cargo/config.toml <<'EOF'
[source.crates-io]
replace-with = "rsproxy-sparse"
[source.rsproxy-sparse]
registry = "sparse+https://rsproxy.cn/index/"
[net]
git-fetch-with-cli = true
EOF

python -m pip install maturin
cd ~/aicivs/native/aicivs_core          # Rust crate（PyO3）
maturin develop --release               # 编进当前 venv，产物名 aicivs_core
# 或一键：bash native/build.sh（自动检查 cargo/maturin 并自检加速是否生效）
cd ~/aicivs
python -c "import aicivs_core; print('accel ok', aicivs_core.__version__ if hasattr(aicivs_core,'__version__') else 'ok')"
```

> 首次编译约 3–6 分钟（i7-8700K）。之后改 Rust 只需重跑 `maturin develop --release`。
> 若 `import aicivs_core` 失败，引擎会自动回退纯 Python（`AICIVS_ACCEL=off` 可强制关闭加速），
> 不会影响任何正确性——`tests/test_accel_parity.py` 会校验加速开/关方案哈希完全一致。

---

## 4. 首次自检（必须全绿才算部署成功）

```bash
cd ~/aicivs && source .venv/bin/activate
export PYTHONPATH=.

# 4.1 宪法指纹 + 沙盒 + 进化闭环回归
python -m pytest -q tests/test_rsi_constitution_and_sandbox.py tests/test_rsi_evolution_loop.py

# 4.2 离线确定性并行评测（1 进程 vs 多进程逐字段一致）
python -m pytest -q tests/test_rsi_parallel_determinism.py

# 4.3 CMA-ES / GP / daemon
python -m pytest -q tests/test_rsi_cmaes_gp.py tests/test_rsi_daemon.py

# 4.4 加速核一致性（未编译 Rust 时会 skip）
python -m pytest -q tests/test_accel_parity.py

# 4.5 6 大特种兵战力 + 宪法完整性
python scripts/rsi_cli.py status
python scripts/rsi_cli.py flagship-audit
```

期望：`pure_rsi_ready_to_retire_legacy: true`、各场景 `hard_viols=0`。

---

## 5. 启动 7×24 挂机（两种方式，任选）

### 5.1 前台试跑（先跑 3 个周期验证）

```bash
cd ~/aicivs && source .venv/bin/activate
export PYTHONPATH=. RSI_OFFLINE_WORKERS=10 RSI_OFFLINE_DETERMINISTIC=1
python scripts/rsi_cli.py offline daemon start --cycles 3 --sleep 10
python scripts/rsi_cli.py offline daemon status
```

### 5.2 systemd 常驻（推荐）

```bash
sudo tee /etc/systemd/system/aicivs-rsi.service >/dev/null <<EOF
[Unit]
Description=3D-AICIVS Offline RSI Daemon
After=network.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$HOME/aicivs
Environment=PYTHONPATH=$HOME/aicivs
Environment=RSI_OFFLINE_WORKERS=10
Environment=RSI_OFFLINE_DETERMINISTIC=1
Environment=RSI_OFFLINE_MAX_RSS_GB=52
Environment=RSI_SYNC_KEY_FILE=$HOME/aicivs/.secrets/rsi_sync_key
ExecStart=$HOME/aicivs/.venv/bin/python $HOME/aicivs/scripts/rsi_daemon.sh
Restart=always
RestartSec=15
LimitNOFILE=65535
Nice=5
KillSignal=SIGTERM
TimeoutStopSec=120

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now aicivs-rsi
systemctl status aicivs-rsi --no-pager
journalctl -u aicivs-rsi -f
```

常用运维：

```bash
sudo systemctl stop aicivs-rsi          # 优雅停止（SIGTERM -> 心跳落盘）
sudo systemctl restart aicivs-rsi       # 断点续跑（读 data/rsi/daemon/state.json）
python scripts/rsi_cli.py offline daemon status
tail -f data/rsi/daemon/daemon.log
```

---

## 6. 局域网 SSH + rsync 签名 Bundle（Mac 拉取）

### 6.0 一键启动脚本（推荐先看这个）

Windows 侧脚本 [`scripts/start_lab.ps1`](../../scripts/start_lab.ps1) 把「唤醒 WSL → 起 sshd → 重建 portproxy → 放行防火墙 → 拉起 7×24 daemon → 连通性自检」串成一条命令，**幂等**，WSL/Windows 每次重启后重跑即可：

```powershell
# 常规启动/修复（自动 UAC 提权）
powershell -ExecutionPolicy Bypass -File scripts\start_lab.ps1

# 只体检，不改任何东西（非管理员也能跑）
powershell -ExecutionPolicy Bypass -File scripts\start_lab.ps1 -Status

# 注册「登录时自动执行」的计划任务（跑一次即可，之后无需再管）
powershell -ExecutionPolicy Bypass -File scripts\start_lab.ps1 -InstallTask

# 停止 daemon 并删除端口转发
powershell -ExecutionPolicy Bypass -File scripts\start_lab.ps1 -Stop

# 卸载计划任务
powershell -ExecutionPolicy Bypass -File scripts\start_lab.ps1 -UninstallTask
```

> 脚本输出末尾会直接打印 Mac 上该执行的 `ssh -p 2222 <user>@<局域网IP>`。

### 6.1 WSL2 侧：固定 IP + 端口转发 + SSH 服务

WSL2 是 NAT 网络，Windows 重启后 IP 会变，必须做两件事：

**(a) 给 WSL2 固定一个局域网端口**（Windows PowerShell 管理员，每次启动后执行一次）：

```powershell
wsl -d Ubuntu-22.04 -u root bash -c "service ssh start"
$wslIp = (wsl -d Ubuntu-22.04 hostname -I).Trim().Split()[0]
netsh interface portproxy delete v4tov4 listenport=2222 listenaddress=0.0.0.0 2>$null
netsh interface portproxy add v4tov4 listenport=2222 listenaddress=0.0.0.0 connectport=22 connectaddress=$wslIp
New-NetFirewallRule -DisplayName "WSL-SSH-2222" -Direction Inbound -LocalPort 2222 -Protocol TCP -Action Allow -ErrorAction SilentlyContinue
Write-Host "WSL IP=$wslIp  端口转发已建立：Mac 上 ssh -p 2222 <user>@<Windows局域网IP>"
```

> 想让以上自动执行：把这段存为 `fix-wsl-ssh.ps1`，用「任务计划程序」在登录时触发。
> 或改用 WSL2 的 mirrored 网络模式（Win11 22H2+）：在 `%USERPROFILE%\.wslconfig` 中写
> `[wsl2]` + `networkingMode=mirrored`，重启 WSL 后 WSL 直接共享主机 IP，无需 portproxy。

**(b) 在 Ubuntu 内启用 SSH + 公钥登录**：

```bash
sudo sed -i 's/^#\?Port .*/Port 22/' /etc/ssh/sshd_config
sudo sed -i 's/^#\?PasswordAuthentication .*/PasswordAuthentication no/' /etc/ssh/sshd_config
sudo sed -i 's/^#\?PubkeyAuthentication .*/PubkeyAuthentication yes/' /etc/ssh/sshd_config
sudo service ssh restart
mkdir -p ~/.ssh && chmod 700 ~/.ssh
```

### 6.2 Mac 侧：生成密钥并打通（在 Mac 终端执行）

```bash
# 1) 若无密钥则生成（一路回车，建议设 passphrase）
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -C "mac@aicivs"

# 2) 把公钥装到 WSL2（一次）
ssh-copy-id -p 2222 <wsl_user>@<Windows局域网IP>

# 3) 写入 ~/.ssh/config，之后可简写为 ssh aicivs-pc
cat >> ~/.ssh/config <<'EOF'
Host aicivs-pc
    HostName <Windows局域网IP>
    Port 2222
    User <wsl_user>
    IdentityFile ~/.ssh/id_ed25519
    ServerAliveInterval 30
    ServerAliveCountMax 3
EOF
chmod 600 ~/.ssh/config

# 4) 验证免密登录
ssh aicivs-pc 'hostname; nvidia-smi -L'
```

### 6.3 共享 HMAC 密钥（两端必须一致，禁止入库）

**Mac（或 PC）任意一端生成一次**：

```bash
mkdir -p ~/.secrets && umask 077
python3 -c "import secrets;print(secrets.token_hex(32))" > ~/.secrets/rsi_sync_key
chmod 600 ~/.secrets/rsi_sync_key
```

把同一份内容拷到 WSL2：

```bash
# Mac 上执行
ssh aicivs-pc 'mkdir -p ~/aicivs/.secrets && chmod 700 ~/aicivs/.secrets'
scp ~/.secrets/rsi_sync_key aicivs-pc:~/aicivs/.secrets/rsi_sync_key
ssh aicivs-pc 'chmod 600 ~/aicivs/.secrets/rsi_sync_key'
```

两端运行时都导出：

```bash
export RSI_SYNC_KEY_FILE=$HOME/.secrets/rsi_sync_key     # 或 RSI_SYNC_KEY=<64位hex>
```

### 6.4 Mac 侧拉取与导入（一条命令）

```bash
cd ~/Desktop/3D-AICIVS/3D-AICIVS && source .venv/bin/activate   # 或系统 python3
export PYTHONPATH=. RSI_SYNC_KEY_FILE=$HOME/.secrets/rsi_sync_key

# PC 先导出签名 Bundle（也可以让 daemon 每个周期结束自动导出）
ssh aicivs-pc 'cd ~/aicivs && . .venv/bin/activate && PYTHONPATH=. \
  python scripts/rsi_sync.py export --out data/rsi/bundles'

# Mac 拉取 + 验签 + 本地重跑三道门禁 + 激活
python scripts/rsi_sync.py pull \
  --remote aicivs-pc:~/aicivs/data/rsi/bundles/ \
  --local  data/rsi/bundles/ \
  --activate
```

`pull` 的内部行为（安全关键）：

1. `rsync -avz --partial --chmod=Du=rwx,Dgo=rx,Fu=rw,Fgo=r` 拉取最新 bundle 目录；
2. 校验 `manifest.json` 中逐文件 SHA-256、HMAC 签名、宪法三件套指纹；
3. **引擎代码指纹**（`engine/*.py`）不一致 → 只入库到 `data/rsi/bundles/incoming/`，**不激活**；
4. 算子源码重跑 `verify_operator_ast`；
5. **Mac 本地重跑 dev/val/frozen_v2 三道门禁**（跨平台浮点差异兜底）；
6. 通过才原子写入 `snapshots/` + `active_champion.json`（快照 ID 冲突则合并不覆盖）。

---

## 7. 校验清单（部署完成标准）

| 检查项 | 命令 | 期望 |
|:---|:---|:---|
| WSL2 版本 | `wsl -l -v`（PowerShell） | VERSION = 2 |
| systemd | `ps -p 1 -o comm=` | `systemd` |
| GPU | `nvidia-smi` | 3070 Ti / 8192MiB |
| Rust 加速 | `python -c "import aicivs_core"` | 成功 |
| 宪法 | `python scripts/rsi_cli.py status` | `宪法完整性: OK` |
| 并行确定性 | `pytest tests/test_rsi_parallel_determinism.py` | 全绿 |
| 旗舰审计 | `python scripts/rsi_cli.py flagship-audit` | `pure_rsi_ready_to_retire_legacy: true` |
| daemon | `systemctl is-active aicivs-rsi` | `active` |
| 心跳 | `python scripts/rsi_cli.py offline daemon status` | `running: true`，cycle 递增 |
| 同步 | `python scripts/rsi_sync.py verify <bundle_dir>` | `signature_ok: true` |

---

## 8. 常见坑

1. **不要用 `/mnt/c/...` 放仓库**：跨文件系统 IO 慢 5–10 倍，且 spawn 多进程可能拿不到权限位。
2. **不要在 WSL 内装 NVIDIA 驱动**：只用 Windows 驱动直通；`nvidia-smi` 异常先 `wsl --shutdown` 再进。
3. **`spawn` 多进程需要入口文件**：`python - <<EOF` 这类 stdin 脚本无法 spawn（会 `FileNotFoundError: <stdin>`），
   练功房一律用 `scripts/*.py` 或 pytest 运行。
4. **端口转发会随 Windows 重启失效**：见 §6.1(a) 的任务计划程序方案，或改用 mirrored 网络。
5. **64GB 内存也要限并发**：`RSI_OFFLINE_MAX_RSS_GB=52`，daemon 超水位会自动跳过重活周期而不是 OOM。
6. **`data/rsi` 不要跨机 rsync 覆盖**：只传 `bundles/`，让 Mac 走 import 流程，否则会绕过门禁。

---

## 9. 本次实机部署实录（2026-12-08，i7-8700K / RTX 3070 Ti / 31GB RAM）

| 项目 | 实测值 |
|:---|:---|
| WSL 发行版 | Ubuntu 22.04.5 LTS，`systemd` 为 PID 1 |
| WSL 用户名 | **`anthony_wlsuser`**（注意是 `wls` 不是 `wsl`，拼错会导致公钥永远认证失败） |
| 默认 Python | 3.10.12（无需装 3.11，本仓库代码兼容 ≥3.9） |
| GPU | `/usr/lib/wsl/lib/nvidia-smi` → RTX 3070 Ti；**该路径需自行加进 PATH** |
| 内存 | **31GB**（不是 64GB）→ `RSI_OFFLINE_MAX_RSS_GB=24` 更合适 |
| CPU | 12 vCPU（6C/12T） |
| 加速核 | `maturin develop --release` 18s 编译完成，`aicivs_core 0.1.0` 生效 |
| 加速核一致性 | `tests/test_accel_parity.py` **3 passed**（Rust ↔ Python 逐位一致） |
| 并行确定性 | 1 / 8 / 10 进程 `FitnessScore` **完全一致** |
| 并行吞吐（16 任务） | 50.5s → 10.8s = **4.7×**（4.7× 是 6 物理核的实际上限，10 进程不会再有提升） |
| 代码同步 | rsync 全量 78MB / **3 秒**；增量更快 |

> 结论：plan 里「10 进程 ≥6×」在 6 物理核机器上不成立，**实测 4.7×** 且 8 进程已饱和；
> 若必须达到 6×，需要 8 物理核以上的 CPU（或把单任务做轻，减少每任务固定开销）。

### 9.1 两个必须在你机器上修的点

1. **`~/.ssh/config` 的 User 写错了**（写成了 `anthony_wsluser`）。在你 Mac 上执行：
   ```bash
   sed -i '' 's/User anthony_wsluser/User anthony_wlsuser/' ~/.ssh/config
   ssh aicivs-pc 'whoami'      # 期望输出 anthony_wlsuser
   ```
   （当前 `push_code_to_wsl.sh` 已默认直写 `anthony_wlsuser@192.168.5.13:2222`，不修也能用。）
2. **`nvidia-smi` 不在 PATH**，加进 `~/.bashrc`：
   ```bash
   echo 'export PATH=/usr/lib/wsl/lib:$PATH' >> ~/.bashrc && source ~/.bashrc
   nvidia-smi -L
   ```
