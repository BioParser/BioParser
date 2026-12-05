# vLLM manifests (OKD CPU)

Apply through [okd-apply.sh](../okd-apply.sh) (`apply --only vllm` or a full `apply`). Do not apply `vllm-deployment.yaml` without the `vllm-cpu-patch` ConfigMap.

## Logprob patch

On the course CPU nodes (AVX2), vLLM 0.34’s Triton `_ranks_kernel` can time out when BioParser requests `logprobs=20`. The ConfigMap mounts `sitecustomize.py` (import hook → PyTorch ranks) and `verify-cpu-logprob-patch.py` (fail fast before `vllm serve`). `PYTHONPATH` points at the mount.

Edit `cpu-logprob-sitecustomize.py` and `verify-cpu-logprob-patch.py`, then sync into `vllm-cpu-patch-configmap.yaml` (`tests/test_vllm_cpu_patch_manifest.py`). Verify is file and `PYTHONPATH` checks only (no vLLM import on every start).

Changing only the ConfigMap updates files on disk but does not restart the pod; the running process keeps the old code. A Deployment spec change triggers a rollout from `oc apply`. `okd-apply.sh` restarts `vllm-server` only when the patch ConfigMap changed and the Deployment was not updated in the same apply.