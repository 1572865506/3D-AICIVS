# 部署收尾状态（2026-12-08 夜）· 明天从这里开始

> 机器：i7-8700K（6C/12T）+ RTX 3070 Ti + 31GB RAM，WSL2 Ubuntu 22.04.5，`systemd` 已启用。
> WSL 用户：**`anthony_wlsuser`**（`wls`，不是 `wsl`）；SSH：`ssh -p 2222 anthony_wlsuser@192.168.5.13`。

## 1. 今晚已完成并验证

| 项目 | 状态 | 证据 |
|:---|:---|:---|
| SSH 免密 | ✅ | 公钥已装入 `~/.ssh/authorized_keys`，`ssh aicivs-pc` 可直连 |
| 代码同步 | ✅ | `~/aicivs` 78MB，`scripts/push_code_to_wsl.sh` 增量 3 秒 |
| Python 环境 | ✅ | `.venv`：Python 3.10.12 / numpy 2.2.6 / pytest 9.2.0 / maturin 1.16.0 |
| Rust 工具链 | ✅ | rustc 1.100.1（走 rsproxy 镜像） |
| Rust 加速核 | ✅ | `aicivs_core 0.1.0` 编译 18s，`accel_info() = rust(aicivs_core 0.1.0)` |
| 加速核一致性 | ✅ | `tests/test_accel_parity.py` **3 passed**（Rust ↔ Python 逐位一致，非 skip） |
| 并行确定性 | ✅ | 1 / 8 / 10 进程 `FitnessScore` 完全一致 |
| 并行吞吐 | ✅ 实测 | 16 任务 50.5s→10.8s（**4.7×**）；40 任务 132.7s→26.5s（**5.0×**）—— 6 物理核的实际上限，plan 里「≥6×」在此硬件不成立 |
| 新增测试套件 | ✅ | 远端 **36 passed**（并行确定性 / CMA-ES / GP / daemon / 自博弈+PV / Bundle / 加速核 / 生产路径守卫） |
| 旗舰审计 | ✅ | `pure_rsi_ready: True`，5 大旗舰 **0 违规**，RSI 利用率全面 ≥ 冻结老单体（14-SKU: 80.54% vs 31.29%） |
| daemon | ⏸ 未启动 | 按你要求今晚不动，明天由你决定何时开 |

## 2. 明天第一条命令

```bash
cd ~/Desktop/3D-AICIVS/3D-AICIVS
ssh -p 2222 anthony_wlsuser@192.168.5.13 'cd ~/aicivs && source .venv/bin/activate && export PYTHONPATH=$PWD && python scripts/rsi_cli.py status'
```

看到 `宪法完整性: OK` + 6 大场景 `Gen-0` 即为正常（练功房是全新档案，Mac 的 Gen-7 不会同步过去，只通过签名 Bundle 回流）。

## 3. 明天的三条可选路线

**A. 先跑一轮小规模进化验证（约 5–10 分钟，推荐第一步）**
```bash
ssh -p 2222 anthony_wlsuser@192.168.5.13 'cd ~/aicivs && source .venv/bin/activate && export PYTHONPATH=$PWD \
  && python scripts/rsi_cli.py offline cmaes --niche general_standard --generations 3 --population 8'
```

**B. GP 策略积木进化（产出算子走 AST+沙盒+三门禁）**
```bash
python scripts/rsi_cli.py offline gp-evolve --niche dense_thin_panel --kind scorer --generations 2 --population 4
```

**C. 开启 7×24 挂机（确认 A/B 正常后再开）**
```bash
# 前台试跑 2 个周期
python scripts/rsi_cli.py offline daemon start --cycles 2 --sleep 10
# 常驻（systemd 单元模板见 WSL2_DEPLOY.md §5.2，注意把 RSI_OFFLINE_MAX_RSS_GB 改为 24）
```

**D. 想用 GPU 训练 pv_net（P2 闭环，torch 约 2.5GB 需先装）**
```bash
pip install -i https://mirrors.aliyun.com/pypi/simple/ torch
python -c "import torch;print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
# 之后 daemon 带 RSI_OFFLINE_GPU=1 即会自动训练→导出→三门禁→晋升
```

## 4. 两个需要你在 Mac 上手动修的小点（我无权限写家目录）

```bash
# ① ~/.ssh/config 里 User 拼错了（wsluser → wlsuser）
sed -i '' 's/User anthony_wsluser/User anthony_wlsuser/' ~/.ssh/config
ssh aicivs-pc 'whoami'     # 期望 anthony_wlsuser

# ② WSL 里 nvidia-smi 不在 PATH（GPU 本身是好的）
ssh -p 2222 anthony_wlsuser@192.168.5.13 "echo 'export PATH=/usr/lib/wsl/lib:\$PATH' >> ~/.bashrc"
```

## 5. 昨晚遇到过的坑（省得明天重踩）

1. **用户名拼写**：`anthony_wlsuser` —— 一个字母之差导致公钥"永远拒绝"。
2. **国内网络**：PyPI / rust-lang 直连基本下不动，已配好阿里云 pip 镜像 + rsproxy（rustup & cargo），配置已写进 `WSL2_DEPLOY.md §2.2/§3`。
3. **`spawn` 不能跑 stdin 脚本**：`python - <<EOF` 会报 `FileNotFoundError: <stdin>`；练功房一律用 `scripts/*.py` 或 pytest。
4. **密码登录已改回关闭并验证**（`sshd -T`：`passwordauthentication no` / `pubkeyauthentication yes`），公钥复测通过。
   今晚为排障临时开过密码登录，现已恢复安全基线；建议明天顺手 `passwd` 换一个密码（`zheng5566.` 已在聊天里出现过）。

---

## 6. 首轮测试记录（2026-12-09 下午，WSL2 实机）

| # | 测试 | 结果 | 关键数据 |
|:---|:---|:---|:---|
| 1 | 健康检查 | ✅ | 宪法 OK、`accel=rust(aicivs_core 0.1.0)`、GPU 正常 |
| 2 | CMA-ES 3 代 × 8 个体（general_standard） | ✅ **晋升 1 次** | dev 利用率 87.22%，gap 12.78%，快照 `snap_gen1_genera_*`；耗时 6m34s |
| 3 | GP 3 代 × 6 个体（dense_thin_panel / scorer） | ⚠️ 进化成功但**门禁正确拒绝** | 种群已分化（median 逐代变化），冠军 dev 96.13% > 基线 95.72%（+0.41pt），但刚性履行 50.76%→49.47%（−1.28pt > 0.5 容差）→ `NO_DEV_IMPROVEMENT`；耗时 7m51s |
| 4 | daemon 2 周期（6000 步） | ✅ | 周期1 dense_thin_panel 138s（CMA-ES 晋升 1）→ 周期2 fragile_top_cap 97s；心跳 `state.json` 正确落盘，`status=finished` |

### 6.1 本轮抓出并修复的 3 个真实缺陷

| 缺陷 | 症状 | 修复 |
|:---|:---|:---|
| `tune_niche_cmaes` 解包错误 | `ValueError: too many values to unpack`，CMA-ES 完全跑不起来 | `fits = [fit for _, fit in evaluator.evaluate_many(...)]`；并补 `test_tune_niche_cmaes_runs_real_pipeline` 回归测试 |
| GP 表达式树**恒零坍缩** | 全种群评分完全相同（`best == median`），进化盲跑 | 根节点强制「锚点终端（fill/remain_frac/ems_gap）+ 随机子树」；`alpha` 3→200（实测 200 已饱和）；报告新增 `degenerate_population` 标记 |
| GP 基线口径不对 | 用「随机 DSL 个体」当基线，噪声大且无意义 | scorer 基线改为**零信号算子**（= 引擎原生评分），保证对比的是"未进化的父代" |

> 结论：P0/P1（确定性并行、CMA-ES、daemon）在目标机器上**全部跑通**；
> GP 链路本身工作正常（能产出更优个体），但当前 3 代 × 6 个体的搜索预算下冠军
> 会牺牲刚性履行换取体积，被三道门禁拦下——**这是安全守卫的预期行为，不是故障**。
> 想让它真正晋升，应扩大搜索预算（代数/个体数）或允许更多代演化，而不是放宽 rigid 容差。

### 6.2 下一步建议（按性价比排序）

1. **双机 Bundle 联调**（约 10 分钟）：PC 导出签名 Bundle → Mac `pull` → 本地重跑门禁 → 激活；
   这是 P3b 唯一还没在真机上验证的环节。
2. **装 torch 跑 GPU 训练闭环**（约 30 分钟，含 2.5GB 下载）：`pip install torch` → `RSI_OFFLINE_GPU=1` 开 daemon → 观察 `pv_net_v3` 是否通过三门禁。
3. **GP 扩预算**：`--generations 8 --population 10`（约 25 分钟）看能否产出通过门禁的算子。
4. **开 7×24 常驻**：确认上面 1–3 后再挂。
