"""Numerical-feature encodings for tabular NNs (Gorishniy et al. 2022,
"On Embeddings for Numerical Features in Tabular Deep Learning").

同一個 MLP 骨幹, 只換「數值特徵怎麼餵進去」:
  raw       x 直接進 MLP (z-score / rank 都屬此類: 只改刻度)
  ple       piecewise-linear encoding: 依訓練集分位數切 bin, 每個 bin 一個 [0,1] 進度條
  periodic  cos/sin(2π·c·x), 頻率 c 可訓練 → 每特徵再過一層 Linear+ReLU (論文的 PLR)

需要 torch; 專案 .venv 沒裝, 以 `uv run --no-project --with torch ...` 隔離執行。
"""
from __future__ import annotations

import math

import numpy as np
import torch
from torch import nn


class PeriodicEmbedding(nn.Module):
    """(B, F) → (B, F, 2k): [cos(2π c x), sin(2π c x)], c ~ N(0, sigma) 且可訓練。"""

    def __init__(self, n_features: int, k: int = 16, sigma: float = 1.0):
        super().__init__()
        self.freq = nn.Parameter(torch.randn(n_features, k) * sigma)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        v = 2 * math.pi * self.freq[None] * x[..., None]
        return torch.cat([torch.cos(v), torch.sin(v)], dim=-1)


class PiecewiseLinearEncoding(nn.Module):
    """(B, F) → (B, F, n_bins): 落在 bin 左側 = 1, 右側 = 0, bin 內線性內插。"""

    def __init__(self, edges: torch.Tensor):
        super().__init__()
        self.register_buffer("lo", edges[:, :-1])
        self.register_buffer("width", (edges[:, 1:] - edges[:, :-1]).clamp_min(1e-6))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return ((x[..., None] - self.lo[None]) / self.width[None]).clamp(0.0, 1.0)

    @classmethod
    def from_quantiles(cls, x_train: torch.Tensor, n_bins: int) -> "PiecewiseLinearEncoding":
        q = torch.linspace(0, 1, n_bins + 1)
        return cls(torch.quantile(x_train, q, dim=0).T.contiguous())


class _PerFeatureLinear(nn.Module):
    """每個特徵各自一組 Linear(d_in → d_out), 不跨特徵共享。"""

    def __init__(self, n_features: int, d_in: int, d_out: int):
        super().__init__()
        self.w = nn.Parameter(torch.randn(n_features, d_in, d_out) / math.sqrt(d_in))
        self.b = nn.Parameter(torch.zeros(n_features, d_out))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return torch.einsum("bfi,fio->bfo", x, self.w) + self.b


class FactorNet(nn.Module):
    def __init__(self, n_features: int, encoding: str, x_train: torch.Tensor,
                 k: int = 16, sigma: float = 1.0, n_bins: int = 16, d_emb: int = 8,
                 hidden: int = 64, dropout: float = 0.1):
        super().__init__()
        if encoding == "raw":
            self.encode, d = nn.Identity(), n_features
        elif encoding == "ple":
            self.encode = nn.Sequential(
                PiecewiseLinearEncoding.from_quantiles(x_train, n_bins), nn.Flatten())
            d = n_features * n_bins
        elif encoding == "periodic":
            self.encode = nn.Sequential(
                PeriodicEmbedding(n_features, k, sigma),
                _PerFeatureLinear(n_features, 2 * k, d_emb), nn.ReLU(), nn.Flatten())
            d = n_features * d_emb
        else:
            raise ValueError(encoding)
        self.mlp = nn.Sequential(
            nn.Linear(d, hidden), nn.ReLU(), nn.Dropout(dropout),
            nn.Linear(hidden, hidden), nn.ReLU(), nn.Linear(hidden, 1))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.mlp(self.encode(x)).squeeze(-1)


def fit(x_tr: np.ndarray, y_tr: np.ndarray, encoding: str, epochs: int = 60, seed: int = 0,
        lr: float = 2e-3, weight_decay: float = 1e-4, batch: int = 256, **net_kw) -> FactorNet:
    torch.manual_seed(seed)
    x, y = torch.as_tensor(x_tr, dtype=torch.float32), torch.as_tensor(y_tr, dtype=torch.float32)
    net = FactorNet(x.shape[1], encoding, x, **net_kw)
    opt = torch.optim.AdamW(net.parameters(), lr=lr, weight_decay=weight_decay)
    gen = torch.Generator().manual_seed(seed)
    for _ in range(epochs):
        net.train()
        perm = torch.randperm(len(x), generator=gen)
        for i in range(0, len(x), batch):
            idx = perm[i: i + batch]
            opt.zero_grad()
            nn.functional.mse_loss(net(x[idx]), y[idx]).backward()
            opt.step()
    return net.eval()


def predict(net: FactorNet, x: np.ndarray) -> np.ndarray:
    with torch.no_grad():
        return net(torch.as_tensor(x, dtype=torch.float32)).numpy()


def fit_predict(x_tr, y_tr, x_te, encoding: str, **kw) -> np.ndarray:
    return predict(fit(x_tr, y_tr, encoding, **kw), x_te)
