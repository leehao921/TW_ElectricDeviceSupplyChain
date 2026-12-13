"""Model tests for the periodic-embedding study. Needs torch (run via `uv run --with torch`)."""
import numpy as np
import pytest

torch = pytest.importorskip("torch")

from scripts.research.periodic_embed_model import (  # noqa: E402
    FactorNet,
    PeriodicEmbedding,
    PiecewiseLinearEncoding,
    fit_predict,
)


def test_periodic_embedding_is_cos_then_sin_of_learned_frequencies():
    emb = PeriodicEmbedding(n_features=2, k=3, sigma=1.0)
    out = emb(torch.zeros(5, 2))
    assert out.shape == (5, 2, 6)
    assert torch.allclose(out[..., :3], torch.ones(5, 2, 3))      # cos(0) = 1
    assert torch.allclose(out[..., 3:], torch.zeros(5, 2, 3))     # sin(0) = 0


def test_periodic_frequencies_are_trainable_and_per_feature():
    emb = PeriodicEmbedding(n_features=2, k=3, sigma=1.0)
    assert emb.freq.shape == (2, 3) and emb.freq.requires_grad
    emb(torch.randn(4, 2)).sum().backward()
    assert emb.freq.grad.abs().sum() > 0


def test_piecewise_linear_encoding_fills_bins_left_to_right():
    ple = PiecewiseLinearEncoding(edges=torch.tensor([[0.0, 1.0, 2.0, 3.0]]))
    out = ple(torch.tensor([[1.5], [-1.0], [9.0]]))
    assert out.shape == (3, 1, 3)
    assert torch.allclose(out[0, 0], torch.tensor([1.0, 0.5, 0.0]))
    assert torch.allclose(out[1, 0], torch.zeros(3))              # 低於下界: 全 0
    assert torch.allclose(out[2, 0], torch.ones(3))               # 高於上界: 全 1


@pytest.mark.parametrize("encoding", ["raw", "ple", "periodic"])
def test_factor_net_outputs_one_prediction_per_row(encoding):
    x = torch.randn(64, 3)
    net = FactorNet(n_features=3, encoding=encoding, x_train=x)
    assert net(x).shape == (64,)


def test_periodic_cuts_error_of_raw_mlp_on_high_frequency_target():
    """同樣的 MLP 只換輸入編碼: 無雜訊下 raw 也學得到 (R²≈0.87), 但 periodic 殘差小數倍。"""
    rng = np.random.default_rng(0)
    x = rng.normal(size=(3000, 1)).astype(np.float32)
    y = np.sin(6.0 * x[:, 0]).astype(np.float32)
    tr, te = slice(0, 2400), slice(2400, 3000)

    def r2(encoding):
        pred = fit_predict(x[tr], y[tr], x[te], encoding=encoding, epochs=60, seed=0)
        return 1 - np.mean((pred - y[te]) ** 2) / np.var(y[te])

    r2_raw, r2_per = r2("raw"), r2("periodic")
    assert r2_per > 0.99
    assert (1 - r2_per) < (1 - r2_raw) / 5
