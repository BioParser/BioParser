"""vLLM v0.34 CPU startup patch for top-logprobs on AVX2-only hosts.

Installed via PYTHONPATH + sitecustomize (see vllm-cpu-patch-configmap.yaml).
"""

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


sys.meta_path.insert(0, _PatchRanksKernel)
