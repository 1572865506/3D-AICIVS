"""
PolicyValueNet（PyTorch，仅训练端使用，生产路径禁止 import torch）。

用途：
- 与 `backend/solver_v2/rsi/nn_infer.py` 的纯 NumPy 前向**逐层同构**：
  状态编码（高度图 Conv1d + 其余特征 MLP，两路相加）→ 动作打分头 → 价值头；
- 支持 `pv_net_v3`（68 维状态）与 `pv_net_v4`（74 维 = 68 + 6 维 Niche One-Hot），
  状态维度由训练数据自动推断（`state_dim` 参数），结构元数据随检查点一起存档；
- 输入输出与导出键一一对应，训练后由 `export.py` 落成 `.npz` + `.json`（含 SHA-256），
  Mac/生产端只跑 NumPy 推理。

输入/输出：
- 输入：state (B, state_dim) 原始特征、actions (B, K, 16)、mask (B, K)
- 输出：logits (B, K)、value (B,) ∈ [0, 100]

被谁调用：
- training/rsi_torch/train.py、training/rsi_torch/export.py、training/rsi_torch/dataset.py
"""
import torch
import torch.nn as nn

STATE_DIM = 68
ACTION_DIM = 16
GRID_X = 12
GRID_Y = 4
CONV_OUT = 8
CONV_KERNEL = 3
HIDDEN = 32
VALUE_HIDDEN = 16
BASE_DIM = 10
HEIGHT_DIM = GRID_X * GRID_Y
REST_DIM = STATE_DIM - HEIGHT_DIM
CONV_FLAT = CONV_OUT * GRID_X


class PolicyValueNet(nn.Module):
    """状态编码 + 动作打分 + 终局价值预测的三头网络。"""

    def __init__(self, hidden: int = HIDDEN, value_hidden: int = VALUE_HIDDEN,
                 state_dim: int = STATE_DIM) -> None:
        super().__init__()
        self.state_dim = int(state_dim)
        self.rest_dim = self.state_dim - HEIGHT_DIM
        if self.rest_dim <= 0:
            raise ValueError(f"state_dim 至少为 {HEIGHT_DIM + 1}，收到 {state_dim}")
        self.conv = nn.Conv1d(GRID_Y, CONV_OUT, CONV_KERNEL, padding=CONV_KERNEL // 2)
        self.w_h = nn.Linear(CONV_FLAT, hidden)
        self.w_r = nn.Linear(self.rest_dim, hidden)
        self.w_a = nn.Linear(ACTION_DIM, hidden)
        self.w_j = nn.Linear(2 * hidden, hidden)
        self.w_l = nn.Linear(hidden, 1)
        self.w_v = nn.Linear(hidden, value_hidden)
        self.w_out = nn.Linear(value_hidden, 1)
        self.register_buffer("means_s", torch.zeros(self.state_dim))
        self.register_buffer("stds_s", torch.ones(self.state_dim))
        self.register_buffer("means_a", torch.zeros(ACTION_DIM))
        self.register_buffer("stds_a", torch.ones(ACTION_DIM))

    def set_normalization(self, means_s, stds_s, means_a, stds_a) -> None:
        """写入训练集统计量（同时被打包进 npz，供 NumPy 推理复用）。"""
        with torch.no_grad():
            self.means_s.copy_(torch.as_tensor(means_s, dtype=self.means_s.dtype))
            self.stds_s.copy_(torch.as_tensor(stds_s, dtype=self.stds_s.dtype).clamp_min(1e-4))
            self.means_a.copy_(torch.as_tensor(means_a, dtype=self.means_a.dtype))
            self.stds_a.copy_(torch.as_tensor(stds_a, dtype=self.stds_a.dtype).clamp_min(1e-4))

    def encode(self, state: torch.Tensor) -> torch.Tensor:
        """状态编码：高度图卷积分支 + 其余特征 MLP 分支相加后过 ReLU。"""
        norm = (state - self.means_s) / self.stds_s
        height = norm[:, BASE_DIM:BASE_DIM + HEIGHT_DIM].reshape(-1, GRID_X, GRID_Y).transpose(1, 2)
        conv = torch.relu(self.conv(height)).reshape(-1, CONV_FLAT)
        emb_h = torch.relu(self.w_h(conv))
        rest = torch.cat([norm[:, :BASE_DIM], norm[:, BASE_DIM + HEIGHT_DIM:]], dim=-1)
        emb_r = torch.relu(self.w_r(rest))
        return torch.relu(emb_h + emb_r)

    def forward(self, state: torch.Tensor, actions: torch.Tensor,
                mask: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        emb = self.encode(state)
        batch, k, _ = actions.shape
        a_norm = (actions - self.means_a) / self.stds_a
        hidden = torch.relu(self.w_a(a_norm))
        joint_in = torch.cat([emb.unsqueeze(1).expand(-1, k, -1), hidden], dim=-1)
        joint = torch.relu(self.w_j(joint_in))
        logits = self.w_l(joint).squeeze(-1)
        # AMP(fp16) 下 -1e9 无法表示，用该 dtype 的最小有限值屏蔽 padding 槽位
        neg = torch.finfo(logits.dtype).min
        logits = logits.masked_fill(mask <= 0.0, neg)
        value = 100.0 * torch.sigmoid(self.w_out(torch.relu(self.w_v(emb)))).squeeze(-1)
        return logits, value
