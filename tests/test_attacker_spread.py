"""Attacker-spread stress test (src/graph/ip_remap.py: spread_<k>, spread_all)."""
import torch
from torch_geometric.data import Data

from src.graph.ip_remap import make_transform, spread_attack_sources
from src.graph.window_builder import node_features


def _window():
    # host 0 attacks hosts 1-4 (label 2); hosts 5 and 6 exchange benign traffic (label 0)
    ei = torch.tensor([[0, 0, 0, 0, 5, 6], [1, 2, 3, 4, 6, 5]])
    g = Data(x=node_features(7, ei, "degree"), edge_index=ei, edge_attr=torch.randn(6, 3),
             y=torch.tensor([2, 2, 2, 2, 0, 0]), num_nodes=7)
    g.window_id = torch.tensor(3)
    return g


def test_only_attack_sources_move_to_k_fresh_hosts():
    g = _window()
    out = spread_attack_sources(g, k=2, seed=0)
    src, dst = out.edge_index
    assert torch.equal(dst, g.edge_index[1])                       # destinations never change
    assert torch.equal(out.edge_index[:, 4:], g.edge_index[:, 4:])  # benign flows untouched
    assert set(src[:4].tolist()) <= {7, 8}                        # attack flows now come from 2 fresh hosts
    assert out.num_nodes == 9 and out.x.shape == (9, g.x.shape[1])
    assert torch.equal(out.edge_attr, g.edge_attr) and torch.equal(out.y, g.y)


def test_spread_all_gives_every_attack_flow_its_own_host():
    out = spread_attack_sources(_window(), k=None, seed=0)
    assert out.edge_index[0, :4].tolist() == [7, 8, 9, 10]


def test_transform_names():
    g = _window()
    assert make_transform("spread_16", seed=1)(g).num_nodes == 7 + 16
    assert make_transform("spread_all", seed=1)(g).num_nodes == 7 + 4
    assert make_transform("none", seed=1) is None
