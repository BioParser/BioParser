# vLLM manifests (OKD CPU)

Apply through [okd-apply.sh](../okd-apply.sh) (`apply --only vllm` or a full `apply`). Do not apply `vllm-deployment.yaml` without the `vllm-cpu-patch` ConfigMap.

## Usage reports

`vllm-deployment.yaml` sets `VLLM_NO_USAGE_STATS=1`. vLLM 0.34 sends usage reports to `stats.vllm.ai` only from its GPU worker, so this CPU image sends none, but an image update can change that. At start, vLLM connects to `huggingface.co` for the model files. That is the model download, not a usage report.

## CPU startup patches (AVX2)

The `vllm-cpu-patch` ConfigMap mounts `sitecustomize.py` and `verify-cpu-logprob-patch.py` at `/etc/bioparser/vllm-cpu-patch` (`PYTHONPATH` points at the mount). Both hooks target internal `vllm` `0.34.0` module paths, so keep the image pinned by digest and re-verify when bumping the image:

1. **Logprob patch (`_PatchRanksKernel`):** On AVX2-only CPU nodes (Broadwell), vLLM 0.34’s Triton `_ranks_kernel` can time out when BioParser requests `logprobs=20`. Replaced with a PyTorch implementation on `vllm.v1.worker.gpu.sample.logprob`.
2. **INT8 linear fallback (`_PatchCpuInt8Fallback`):** On AVX2-only CPUs lacking native BF16 (`AVX-512 BF16` / `AMX`), `oneDNN` fails to build `bfloat16` matmul primitives and `vllm.model_executor.layers.utils.dispatch_cpu_unquantized_gemm` falls back to slow `torch.nn.functional.linear`. This hook intercepts that fallback only (leaving `zentorch`, `sgl-kernel`, and working `oneDNN` untouched on newer CPUs) and packs each removable 2D `bfloat16` dense weight on-the-fly to per-channel symmetric `int8` via PyTorch’s built-in `aten._weight_int8pack_mm`. Non-removable tied weights (`embed_tokens` and `lm_head`, where `remove_weight=False`) remain in `bfloat16` to preserve exact logit/gate probabilities and avoid duplicating memory. Set `VLLM_CPU_INT8_FALLBACK=0` to disable.

Edit `cpu-logprob-sitecustomize.py` and `verify-cpu-logprob-patch.py`, then sync into `vllm-cpu-patch-configmap.yaml` (`tests/test_vllm_cpu_patch_manifest.py`). Verify checks file presence, `PYTHONPATH`, and `sys.meta_path` hook registration without importing vLLM or PyTorch on startup.

Changing only the ConfigMap updates files on disk but does not restart the pod; the running process keeps the old code. `okd-apply.sh` rollout-restarts `vllm-server` when the patch ConfigMap is created or configured in an apply, except when the `vllm-server` pod template changed in the same run (new pods already load the patch). See [manifests/README.md](../README.md).
