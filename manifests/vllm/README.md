# vLLM on OKD (CPU)

## CPU logprob patch (AVX2)

Block gating calls vLLM with `max_tokens=1` and `logprobs=20`. On vLLM v0.34.0 CPU (x86 with triton-cpu), sampling uses `vllm.v1.worker.gpu.sample.logprob` and Triton `_ranks_kernel` with `BLOCK_SIZE=8192` on bfloat16 logits. On AVX2-only hosts (for example Intel Broadwell) that path can exceed the engine RPC timeout (300s).

`vllm-cpu-patch-configmap.yaml` ships:

- `sitecustomize.py` replaces `_ranks_kernel` with a small PyTorch implementation before any worker imports vLLM.
- `verify-cpu-logprob-patch.py` is a startup check. The Deployment runs it before `vllm serve` and exits with an error if the patch is missing or not active.

The Deployment mounts the ConfigMap at `/etc/bioparser/vllm-cpu-patch`, sets `PYTHONPATH` in container `env`, runs the verify script before `vllm serve`, and refuses to start without both files. After a ConfigMap-only change, run `okd-apply.sh` on the vLLM phase (the script restarts `vllm-server`) or rollout restart manually.

### Apply vLLM only

```sh
./manifests/okd-apply.sh apply --only vllm --wait
```

Or apply every YAML under this directory (ConfigMap sorts before Deployment):

```sh
oc apply -n biogpt-ohtu-s2026 -f manifests/vllm/
```

Do not apply `vllm-deployment.yaml` alone. The pod needs the `vllm-cpu-patch` ConfigMap volume, and startup verification fails without an active patch.

### Edit the patch

Edit `cpu-logprob-sitecustomize.py`, then copy the body (without the module docstring) into the ConfigMap `sitecustomize.py` key.

Edit `verify-cpu-logprob-patch.py`, then copy the full file into the ConfigMap `verify-cpu-logprob-patch.py` key.

`tests/test_vllm_cpu_patch_manifest.py` checks that the ConfigMap keys match these files.