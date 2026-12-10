"""vLLM v0.34 CPU startup patches for AVX2-only hosts (e.g. Broadwell).

1. _PatchRanksKernel: replaces triton-cpu's _ranks_kernel on top-logprobs requests
   to avoid exceeding the 300s RPC timeout.
2. _PatchCpuInt8Fallback: when oneDNN/sgl-kernel/zentorch cannot pack a bfloat16
   dense linear weight and dispatch_cpu_unquantized_gemm falls back to slow
   torch.nn.functional.linear, packs the weight on-the-fly to per-channel symmetric
   int8 via PyTorch's built-in aten._weight_int8pack_mm. Leaves remove_weight=False
   layers (embed_tokens, lm_head) in bfloat16 to preserve logit/gate precision and
   avoid duplicating tied weights. Set VLLM_CPU_INT8_FALLBACK=0 to disable.

Installed via PYTHONPATH + sitecustomize (see vllm-cpu-patch-configmap.yaml).
"""

import os
import sys
from importlib.machinery import PathFinder


class _PatchRanksKernel:
    @classmethod
    def find_spec(cls, fullname, path=None, target=None):
        if fullname != "vllm.v1.worker.gpu.sample.logprob":
            return None
        if cls in sys.meta_path:
            sys.meta_path.remove(cls)
        spec = PathFinder.find_spec(fullname, path, target)
        if spec and spec.loader:
            orig_exec = spec.loader.exec_module

            def _exec(module):
                orig_exec(module)
                import torch

                class _TorchRanksKernel:
                    def __getitem__(self, grid):
                        def _call(
                            output_ptr,
                            logits_ptr,
                            logits_stride,
                            token_ids_ptr,
                            vocab_size,
                            **kwargs,
                        ):
                            logits = logits_ptr[:, :vocab_size]
                            selected = logits.gather(
                                -1, token_ids_ptr.to(torch.int64).unsqueeze(-1)
                            )
                            output_ptr.copy_((logits >= selected).sum(-1))

                        return _call

                module._ranks_kernel = _TorchRanksKernel()

            spec.loader.exec_module = _exec
        return spec


class _PatchCpuInt8Fallback:
    @classmethod
    def find_spec(cls, fullname, path=None, target=None):
        if fullname != "vllm.model_executor.layers.utils":
            return None
        if cls in sys.meta_path:
            sys.meta_path.remove(cls)
        if os.environ.get("VLLM_CPU_INT8_FALLBACK", "1") == "0":
            return None
        spec = PathFinder.find_spec(fullname, path, target)
        if spec and spec.loader:
            orig_exec = spec.loader.exec_module

            def _exec(module):
                orig_exec(module)
                import torch

                int8_mm = getattr(torch.ops.aten, "_weight_int8pack_mm", None)
                orig_dispatch = getattr(module, "dispatch_cpu_unquantized_gemm", None)
                if int8_mm is None or orig_dispatch is None:
                    return

                logged = False

                def _dispatch_with_int8_fallback(layer, remove_weight):
                    nonlocal logged
                    orig_dispatch(layer, remove_weight=remove_weight)
                    # Keep non-removable weights (embed_tokens / lm_head) in bf16
                    # to preserve logit/gate fidelity and avoid extra tied memory.
                    if not remove_weight:
                        return
                    w = getattr(layer, "weight", None)
                    # If zentorch/sgl-kernel/oneDNN succeeded, layer.weight is
                    # already emptied (numel() == 0), so leave it untouched.
                    # aten._weight_int8pack_mm crashes when K is not aligned.
                    # AVX-512 needs a multiple of 16. AVX2 needs a multiple of 8.
                    # Require 16 so both are safe.
                    if (
                        w is None
                        or w.is_meta
                        or w.device.type != "cpu"
                        or w.ndim != 2
                        or w.numel() == 0
                        or w.dtype != torch.bfloat16
                        or w.size(1) % 16 != 0
                    ):
                        return
                    w_f32 = w.detach().float()
                    scale = (w_f32.abs().amax(dim=1) / 127.0).clamp(min=1e-12)
                    w_q = (
                        torch.round(w_f32 / scale.unsqueeze(1))
                        .clamp(-127, 127)
                        .to(torch.int8)
                        .contiguous()
                    )
                    scale_bf16 = scale.to(torch.bfloat16).contiguous()
                    out_features = w.size(0)
                    del w_f32, scale

                    def _int8_linear(
                        x,
                        _weight,
                        bias,
                        _wq=w_q,
                        _s=scale_bf16,
                        _n=out_features,
                    ):
                        orig_shape = x.shape
                        if x.numel() == 0:
                            return torch.empty(
                                (*orig_shape[:-1], _n),
                                dtype=x.dtype,
                                device=x.device,
                            )
                        x2d = x.reshape(-1, orig_shape[-1])
                        if x2d.dtype != torch.bfloat16:
                            x2d = x2d.to(torch.bfloat16)
                        if not x2d.is_contiguous():
                            x2d = x2d.contiguous()
                        out = int8_mm(x2d, _wq, _s)
                        if bias is not None:
                            out = out + bias
                        if out.dtype != x.dtype:
                            out = out.to(x.dtype)
                        return out.reshape(*orig_shape[:-1], _n)

                    layer.cpu_linear = _int8_linear
                    layer.weight = torch.nn.Parameter(
                        torch.empty(0, dtype=torch.bfloat16, device=w.device),
                        requires_grad=False,
                    )
                    if not logged:
                        logged = True
                        module.logger.info(
                            "CPU unquantized GEMM dispatch: using "
                            "aten._weight_int8pack_mm (per-channel int8 fallback; "
                            "lm_head/embed_tokens kept in bfloat16)"
                        )

                module.dispatch_cpu_unquantized_gemm = _dispatch_with_int8_fallback

            spec.loader.exec_module = _exec
        return spec


sys.meta_path.insert(0, _PatchRanksKernel)
sys.meta_path.insert(0, _PatchCpuInt8Fallback)
