"""vLLM OKD CPU startup patch files stay aligned and behave as expected."""

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

MANIFESTS = Path(__file__).resolve().parents[1] / "manifests" / "vllm"
SOURCE_PATCH = MANIFESTS / "cpu-logprob-sitecustomize.py"
SOURCE_VERIFY = MANIFESTS / "verify-cpu-logprob-patch.py"
CONFIGMAP = MANIFESTS / "vllm-cpu-patch-configmap.yaml"
DEPLOYMENT = MANIFESTS / "vllm-deployment.yaml"


def _module_source_without_docstring(path: Path) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    assert isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant)
    assert isinstance(tree.body[0].value.value, str)
    lines = path.read_text(encoding="utf-8").splitlines()
    start = tree.body[0].end_lineno or 1
    return "\n".join(lines[start:]).strip() + "\n"


def _configmap_data() -> dict[str, str]:
    data = yaml.safe_load(CONFIGMAP.read_text(encoding="utf-8"))["data"]
    assert isinstance(data, dict)
    return data


def test_configmap_sitecustomize_matches_source_file() -> None:
    embedded = _configmap_data()["sitecustomize.py"]
    assert embedded.strip() == _module_source_without_docstring(SOURCE_PATCH).strip()


def test_configmap_verify_matches_source_file() -> None:
    embedded = _configmap_data()["verify-cpu-logprob-patch.py"]
    assert embedded.strip() == SOURCE_VERIFY.read_text(encoding="utf-8").strip()


def test_vllm_deployment_refuses_to_start_without_patch_files() -> None:
    text = DEPLOYMENT.read_text(encoding="utf-8")
    assert "name: vllm-cpu-patch" in text
    assert "verify-cpu-logprob-patch.py" in text
    assert 'test -f "$patch_dir/sitecustomize.py"' in text
    assert "name: PYTHONPATH" in text or "- name: PYTHONPATH" in text


def test_vllm_deployment_serves_4b_model() -> None:
    text = DEPLOYMENT.read_text(encoding="utf-8")
    assert "bioparser/bioparser-qwen3.5-4b-b4v6" in text


def _write_fake_vllm_env(tmp_path: Path) -> None:
    (tmp_path / "sitecustomize.py").write_text(
        _module_source_without_docstring(SOURCE_PATCH),
        encoding="utf-8",
    )
    utils_pkg = tmp_path / "vllm" / "model_executor" / "layers"
    utils_pkg.mkdir(parents=True)
    for pkg in (tmp_path / "vllm", tmp_path / "vllm" / "model_executor", utils_pkg):
        (pkg / "__init__.py").write_text("", encoding="utf-8")
    (utils_pkg / "utils.py").write_text(
        "import logging\n"
        "import torch\n"
        "logger = logging.getLogger('test_vllm')\n"
        "def dispatch_cpu_unquantized_gemm(layer, remove_weight):\n"
        "    if getattr(layer, '_fake_onednn', False):\n"
        "        layer.cpu_linear = lambda x, w, b: ('onednn', x)\n"
        "        if remove_weight:\n"
        "            layer.weight = torch.nn.Parameter(\n"
        "                torch.empty(0, dtype=layer.weight.dtype, device=layer.weight.device),\n"
        "                requires_grad=False,\n"
        "            )\n"
        "        return\n"
        "    layer.cpu_linear = lambda x, w, b: ('torch_linear', x, w, b)\n",
        encoding="utf-8",
    )
    (tmp_path / "torch.py").write_text(
        "from types import SimpleNamespace\n"
        "import math\n"
        "bfloat16 = 'bf16'\n"
        "float32 = 'fp32'\n"
        "int8 = 'int8'\n"
        "int64 = 'int64'\n"
        "class _Device:\n"
        "    def __init__(self, kind='cpu'):\n"
        "        self.type = kind\n"
        "class FakeTensor:\n"
        "    def __init__(self, data, shape, dtype=bfloat16, device='cpu', is_meta=False, contiguous=True):\n"
        "        self.data = list(data)\n"
        "        self.shape = tuple(shape)\n"
        "        self.dtype = dtype\n"
        "        self.device = device if isinstance(device, _Device) else _Device(device)\n"
        "        self.is_meta = is_meta\n"
        "        self._contiguous = contiguous\n"
        "    @property\n"
        "    def ndim(self):\n"
        "        return len(self.shape)\n"
        "    def numel(self):\n"
        "        return math.prod(self.shape) if self.shape else 1\n"
        "    def size(self, dim):\n"
        "        return self.shape[dim]\n"
        "    def detach(self):\n"
        "        return self\n"
        "    def float(self):\n"
        "        return FakeTensor([float(v) for v in self.data], self.shape, float32, self.device)\n"
        "    def abs(self):\n"
        "        return FakeTensor([abs(v) for v in self.data], self.shape, self.dtype, self.device)\n"
        "    def amax(self, dim):\n"
        "        assert dim == 1 and self.ndim == 2\n"
        "        rows, cols = self.shape\n"
        "        out = [max(self.data[r * cols : (r + 1) * cols]) for r in range(rows)]\n"
        "        return FakeTensor(out, (rows,), self.dtype, self.device)\n"
        "    def clamp(self, min=None, max=None):\n"
        "        vals = []\n"
        "        for v in self.data:\n"
        "            if min is not None and v < min:\n"
        "                v = min\n"
        "            if max is not None and v > max:\n"
        "                v = max\n"
        "            vals.append(v)\n"
        "        return FakeTensor(vals, self.shape, self.dtype, self.device)\n"
        "    def unsqueeze(self, dim):\n"
        "        assert dim == 1 and self.ndim == 1\n"
        "        return FakeTensor(self.data, (self.shape[0], 1), self.dtype, self.device)\n"
        "    def __truediv__(self, other):\n"
        "        if isinstance(other, (int, float)):\n"
        "            return FakeTensor([v / other for v in self.data], self.shape, self.dtype, self.device)\n"
        "        rows, cols = self.shape\n"
        "        out = [self.data[r * cols + c] / other.data[r] for r in range(rows) for c in range(cols)]\n"
        "        return FakeTensor(out, self.shape, self.dtype, self.device)\n"
        "    def __add__(self, other):\n"
        "        rows, cols = self.shape\n"
        "        out = [self.data[r * cols + c] + other.data[c] for r in range(rows) for c in range(cols)]\n"
        "        return FakeTensor(out, self.shape, self.dtype, self.device)\n"
        "    def to(self, dtype):\n"
        "        vals = [int(v) for v in self.data] if dtype == int8 else list(self.data)\n"
        "        return FakeTensor(vals, self.shape, dtype, self.device)\n"
        "    def is_contiguous(self):\n"
        "        return self._contiguous\n"
        "    def contiguous(self):\n"
        "        return FakeTensor(self.data, self.shape, self.dtype, self.device, self.is_meta, True)\n"
        "    def reshape(self, *shape):\n"
        "        if len(shape) == 1 and isinstance(shape[0], tuple):\n"
        "            shape = shape[0]\n"
        "        shape = list(shape)\n"
        "        if -1 in shape:\n"
        "            idx = shape.index(-1)\n"
        "            known = math.prod(s for i, s in enumerate(shape) if i != idx)\n"
        "            shape[idx] = self.numel() // known\n"
        "        return FakeTensor(self.data, tuple(shape), self.dtype, self.device, self.is_meta, self._contiguous)\n"
        "def round(t):\n"
        "    return FakeTensor([float(__builtins__['round'](v)) for v in t.data], t.shape, t.dtype, t.device)\n"
        "def empty(*shape, dtype=bfloat16, device='cpu'):\n"
        "    if len(shape) == 1 and isinstance(shape[0], tuple):\n"
        "        shape = shape[0]\n"
        "    return FakeTensor([0.0] * math.prod(shape), shape, dtype, device)\n"
        "def _parameter(t, requires_grad=False):\n"
        "    t.requires_grad = requires_grad\n"
        "    return t\n"
        "nn = SimpleNamespace(Parameter=_parameter)\n"
        "def _int8pack_mm(x, w_q, scale):\n"
        "    assert x.ndim == 2 and x.dtype == bfloat16 and x.is_contiguous()\n"
        "    assert w_q.dtype == int8 and w_q.is_contiguous()\n"
        "    assert scale.dtype == bfloat16 and scale.is_contiguous()\n"
        "    m, k = x.shape\n"
        "    n, wk = w_q.shape\n"
        "    assert k == wk\n"
        "    out = []\n"
        "    for r in range(m):\n"
        "        for c in range(n):\n"
        "            acc = sum(x.data[r * k + j] * w_q.data[c * k + j] for j in range(k))\n"
        "            out.append(acc * scale.data[c])\n"
        "    return FakeTensor(out, (m, n), bfloat16, x.device)\n"
        "ops = SimpleNamespace(aten=SimpleNamespace(_weight_int8pack_mm=_int8pack_mm))\n",
        encoding="utf-8",
    )


def test_int8_fallback_packs_only_removable_bf16_2d_cpu_fallbacks(tmp_path: Path) -> None:
    _write_fake_vllm_env(tmp_path)
    script = """
import logging
from types import SimpleNamespace
import torch
from vllm.model_executor.layers.utils import dispatch_cpu_unquantized_gemm

records = []
class _Cap(logging.Handler):
    def emit(self, record):
        records.append(record.getMessage())
log = logging.getLogger('test_vllm')
log.setLevel(logging.INFO)
log.addHandler(_Cap())

# 1. Removable 2D bf16 fallback -> packed to int8, weight emptied, handles 2D/3D/non-contig/bias/M=0
# K=16 is aligned. Extra zeros keep the same products as the K=2 case.
row0 = [1.27, -0.635] + [0.0] * 14
row1 = [0.0, 2.54] + [0.0] * 14
w = torch.FakeTensor(row0 + row1, (2, 16), dtype=torch.bfloat16)
bias = torch.FakeTensor([0.5, -0.25], (2,), dtype=torch.bfloat16)
layer = SimpleNamespace(weight=w)
dispatch_cpu_unquantized_gemm(layer, remove_weight=True)
assert layer.weight.numel() == 0
assert layer.weight.dtype == torch.bfloat16

x2 = torch.FakeTensor([1.0, 2.0] + [0.0] * 14, (1, 16), dtype=torch.bfloat16)
out2 = layer.cpu_linear(x2, layer.weight, bias)
assert out2.shape == (1, 2)
assert abs(out2.data[0] - (1.27 - 1.27 + 0.5)) < 0.05
assert abs(out2.data[1] - (5.08 - 0.25)) < 0.05

# Second packed layer should not repeat the one-time INFO log
layer2 = SimpleNamespace(weight=torch.FakeTensor([1.0] * 32, (2, 16), dtype=torch.bfloat16))
dispatch_cpu_unquantized_gemm(layer2, remove_weight=True)
assert len(records) == 1 and 'aten._weight_int8pack_mm' in records[0]

# 3D non-contiguous fp32 input converts to bf16 contiguous and restores shape/dtype
x3 = torch.FakeTensor([1.0, 0.0] + [0.0] * 14 + [0.0, 1.0] + [0.0] * 14, (1, 2, 16), dtype=torch.float32, contiguous=False)
out3 = layer.cpu_linear(x3, layer.weight, None)
assert out3.shape == (1, 2, 2) and out3.dtype == torch.float32

# Empty M=0 input returns empty output with preserved shape/dtype
x0 = torch.FakeTensor([], (0, 2), dtype=torch.bfloat16)
out0 = layer.cpu_linear(x0, layer.weight, bias)
assert out0.shape == (0, 2) and out0.dtype == torch.bfloat16

# 2. Non-removable (embed_tokens / lm_head) stays in bf16
lm_head = SimpleNamespace(weight=w)
dispatch_cpu_unquantized_gemm(lm_head, remove_weight=False)
assert lm_head.weight is w
assert lm_head.cpu_linear(x2, lm_head.weight, None)[0] == 'torch_linear'

# 3. Working oneDNN/sgl-kernel/zentorch (weight already emptied) stays untouched
od = SimpleNamespace(weight=w, _fake_onednn=True)
dispatch_cpu_unquantized_gemm(od, remove_weight=True)
assert od.cpu_linear(x2, od.weight, None)[0] == 'onednn'

# 4. Non-bf16, 3D conv1d, meta, non-CPU, and unaligned K stay untouched.
# K=8, K=33, and K=100 are not multiples of 16.
for bad in (
    torch.FakeTensor([1.0, 2.0, 3.0, 4.0], (2, 2), dtype=torch.float32),
    torch.FakeTensor([1.0] * 8, (2, 1, 4), dtype=torch.bfloat16),
    torch.FakeTensor([1.0] * 4, (2, 2), dtype=torch.bfloat16, is_meta=True),
    torch.FakeTensor([1.0] * 4, (2, 2), dtype=torch.bfloat16, device='cuda'),
    torch.FakeTensor([1.0] * 16, (2, 8), dtype=torch.bfloat16),
    torch.FakeTensor([1.0] * 66, (2, 33), dtype=torch.bfloat16),
    torch.FakeTensor([1.0] * 200, (2, 100), dtype=torch.bfloat16),
):
    l_skip = SimpleNamespace(weight=bad)
    dispatch_cpu_unquantized_gemm(l_skip, remove_weight=True)
    assert l_skip.weight is bad
    assert l_skip.cpu_linear(x2, l_skip.weight, None)[0] == 'torch_linear'
"""
    env = dict(os.environ, PYTHONPATH=str(tmp_path))
    env.pop("VLLM_CPU_INT8_FALLBACK", None)
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_int8_fallback_can_be_disabled_via_env(tmp_path: Path) -> None:
    _write_fake_vllm_env(tmp_path)
    script = """
from types import SimpleNamespace
import torch
from vllm.model_executor.layers.utils import dispatch_cpu_unquantized_gemm

w = torch.FakeTensor([1.0, 2.0, 3.0, 4.0], (2, 2), dtype=torch.bfloat16)
layer = SimpleNamespace(weight=w)
dispatch_cpu_unquantized_gemm(layer, remove_weight=True)
assert layer.weight is w
assert layer.cpu_linear(w, layer.weight, None)[0] == 'torch_linear'
"""
    env = dict(os.environ, PYTHONPATH=str(tmp_path), VLLM_CPU_INT8_FALLBACK="0")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="OKD verify script checks POSIX ':' PYTHONPATH separator",
)
def test_verify_script_checks_int8_hook_unless_disabled(tmp_path: Path) -> None:
    (tmp_path / "sitecustomize.py").write_text(
        _module_source_without_docstring(SOURCE_PATCH),
        encoding="utf-8",
    )
    (tmp_path / "verify-cpu-logprob-patch.py").write_text(
        SOURCE_VERIFY.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    script = f"""
import importlib.util, os, sys
from pathlib import Path

spec = importlib.util.spec_from_file_location('verify_mod', {str(SOURCE_VERIFY)!r})
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.PATCH_DIR = Path({str(tmp_path)!r})
mod.SITECUSTOMIZE = mod.PATCH_DIR / 'sitecustomize.py'
mod.VERIFY_SELF = mod.PATCH_DIR / 'verify-cpu-logprob-patch.py'
if os.environ.get('DROP_INT8_FINDER') == '1':
    sys.meta_path[:] = [
        e for e in sys.meta_path if getattr(e, '__name__', None) != '_PatchCpuInt8Fallback'
    ]
raise SystemExit(mod.main())
"""
    base_env = dict(os.environ, PYTHONPATH=str(tmp_path))
    base_env.pop("VLLM_CPU_INT8_FALLBACK", None)
    ok_both = subprocess.run(
        [sys.executable, "-c", script],
        env=base_env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert ok_both.returncode == 0, ok_both.stderr + ok_both.stdout
    fail = subprocess.run(
        [sys.executable, "-c", script],
        env=dict(base_env, DROP_INT8_FINDER="1"),
        check=False,
        capture_output=True,
        text=True,
    )
    assert fail.returncode == 1 and "_PatchCpuInt8Fallback" in fail.stderr
    ok_off = subprocess.run(
        [sys.executable, "-c", script],
        env=dict(base_env, DROP_INT8_FINDER="1", VLLM_CPU_INT8_FALLBACK="0"),
        check=False,
        capture_output=True,
        text=True,
    )
    assert ok_off.returncode == 0, ok_off.stderr + ok_off.stdout
