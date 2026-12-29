"""Milestone 2 Checkpoint: Functional dispatch semantics + exact spatial grid parity & pruning."""

import importlib.util
from pathlib import Path

_TESTS_PATH = Path(__file__).resolve().parents[2] / "tests" / "test_outputs.py"
_SPEC = importlib.util.spec_from_file_location("harbor_17036_test_outputs", _TESTS_PATH)
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)


def test_checkpoint_m2_functional(tmp_path: Path):
    _MOD.test_functional_dispatch_semantics_and_dedup(tmp_path)


def test_checkpoint_m2_spatial_index(tmp_path: Path):
    _MOD.test_m2_spatial_index_oracle_parity_and_pruning(tmp_path)
