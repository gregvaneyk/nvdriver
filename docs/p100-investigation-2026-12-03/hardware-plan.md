# Staged P100 hardware validation plan

## Immediate next step: identify the test environment

Before giving an installation or module-load command, establish whether the
P100 is physically installed, whether it is PCIe 16 GB (`10de:15f8`), and which
**disposable Linux guest or dedicated non-production machine** will own it.
Record the distribution, kernel, current driver/userspace versions, and whether
stock CUDA already works there. Information already available from the test
system is sufficient for this first step.

The production Proxmox host is outside this plan. This document does not ask
for host driver installation, reconfiguration, PCI reset, passthrough changes,
or device rebinding. If the GPU is not already assigned to an appropriate test
environment, stop here and choose that environment before proposing commands.

## Acceptance ladder

Advance only after preserving the evidence for the current milestone.

| Stage | Required observation | What it permits next |
| --- | --- | --- |
| 0. Software gates | Reviewed exact source revision, successful relevant offline/static checks, and honest status of guest/REA gates | Prepare a controlled hardware experiment |
| 1. Stock baseline | GPU and userspace identity, successful bounded context creation, verified copy roundtrip and small kernel result | Compare a candidate on the same isolated setup |
| 2. Candidate enumeration | `cuInit` and device selection succeed, with recorded RM/driver logs | Attempt one bounded context creation |
| 3. Candidate context | `cuDevicePrimaryCtxRetain` returns successfully and can be released; repeat in separate processes | Test memory operations |
| 4. Memory correctness | Small then larger H2D/D2H transfers match input data | Test a simple kernel |
| 5. Kernel correctness | A small `sm_60`-appropriate workload matches a CPU reference, then succeeds repeatedly | Test concurrency and recovery on the disposable system |
| 6. Inference correctness | A fixed llama.cpp model/workload produces stable, reference-checked results | Measure performance under controlled conditions |
| 7. Performance | Same model, quantization, context, batch, offload, clocks and software revisions; prompt and generation rates recorded separately | Consider optimizations with correctness retained |

No current result in this investigation reaches stage 3 on physical GP100.
The emulated EDU device cannot validate that stage. Performance/boost work is
not a prerequisite for proving a working context.

## What to preserve for every physical experiment

Use a new evidence directory for each attempt. Retain the exact source SHA,
module SHA-256 and build/toolchain information; kernel and boot parameters;
PCI BDF, device ID, VBIOS and VRAM identity; firmware asset hashes; CUDA library
and driver version; the exact probe invocation; exit status and elapsed time;
and the complete surrounding kernel log. Identify cold-start versus
stock-initialized warm state explicitly.

Keep initial environment and stock evidence separate from candidate evidence.
Use one target GPU and one bounded workload initially. Preserve a timeout as a
failure result rather than repeatedly retrying in an uncertain device state.
User-space timeouts do not guarantee kernel recovery. Recovery/teardown must be
planned for the specific disposable environment before the experiment.

Do not use a successful `nvidia-smi` result, plausible telemetry, accepted
channel allocation, or a zero RM status as a substitute for a completed context
and verified workload.

## Keep the future llama.cpp build compatible with GP100

The P100 is compute capability **6.0**, rather than the 6.1 target used by many
other Pascal cards. NVIDIA's CUDA 13.0 release notes remove offline compilation
and library support for Pascal, while the CUDA 12.x series remains a supported
build route. NVIDIA's guidance recommends CUDA Toolkit 12.9 for these older
architectures. These toolkit limits are separate from the CUDA version string
reported by a driver.

Once the context/copy/kernel milestones pass, prepare a pinned llama.cpp build
using a compatible 12.x toolkit and explicitly select
`-DCMAKE_CUDA_ARCHITECTURES=60` together with `-DGGML_CUDA=ON`. The exact
compiler/library paths and host compiler will be selected for the test guest.
This is a future build configuration, not a build or inference result obtained
in this investigation.

Sources: [NVIDIA GPU capability table](https://developer.nvidia.com/cuda/gpus/legacy),
[CUDA 13.0 architecture support](https://docs.nvidia.com/cuda/archive/13.0.0/cuda-toolkit-release-notes/index.html#deprecated-architectures),
[NVIDIA toolchain guidance](https://developer.nvidia.com/blog/navigating-gpu-architecture-support-a-guide-for-nvidia-cuda-developers/),
and [llama.cpp CUDA CMake configuration at the inspected revision](https://github.com/ggml-org/llama.cpp/blob/d4adfb478e8f217a971686ed37a8cedd7c9cc7dd/ggml/src/ggml-cuda/CMakeLists.txt).

## Diagnostic behavior

`hal/p100-first-fault-diag` adds the module parameter `p100_context_diag`.
It defaults to false and has permissions `0400`: it is selected at module-load
time, not changed through a writable runtime switch. The exact load command
will be prepared only after the test environment and all other required
parameters are known; this document is not an installation recipe.

When explicitly enabled, the hook applies only to an active GP100 engine. It
observes the first readable PBDMA PBENTRY encountered by the existing
acknowledgement helper in that activation. It is not guaranteed to catch the
first event ever raised by the hardware or an event cleared by another path.

The bounded capture performs at most **24 additional MMIO reads** and emits
**30 bringup notes** once per GPU activation. It retains the caller's original
interrupt read and adds channel/interrupt anchors, GP pointers, parser/header
state and PFIFO/MMU status. It makes no new MMIO writes and preserves the
existing acknowledgement sequence. Reads and logging can nevertheless alter
timing; physical testing of the diagnostic remains required.

The capture budget is consumed even if reads fail. Failed/unavailable words
are retained with an unavailable mask, without retrying. Matching initial and
final anchors are a necessary consistency check, not proof of an atomic
snapshot. A service-pass count records passes through the engine service
routine, not distinct faults or GPU-targeted RM calls.

For a controlled comparison, preserve the branch with its diagnostic disabled
first, then make one otherwise identical enabled attempt only when it is safe
to do so on the chosen test system. Keep the stock baseline independently
repeatable. A result that changes when logging is enabled must be treated as
timing-sensitive evidence, not a fix.

## Decode an existing saved log

The following command is safe to run on a development machine: it only reads
an existing text log and creates a new JSON file. It does not contact the GPU.

```sh
python3 tools/decode_p100_context_diag.py p100-dmesg.log -o p100-first-fault.json
```

The output path must not already exist. Use another filename rather than
overwriting earlier evidence.

The decoder requires all 30 notes in their defined order for each PCI BDF. It
keeps interleaved GPUs separate and rejects duplicated, missing, reordered,
unattributable or malformed fields. It retains raw hex values and register
offsets and checks the unavailable mask and anchor flag against those values.
Input is bounded to 32 MiB, 4 KiB per line, 128 captures and 128 errors.

- Exit **0** means at least one complete frame and no framing/input errors.
  The capture may still have unavailable reads or changed anchors.
- Exit **2** means no complete capture, malformed/incomplete framing, an input
  limit, or an input/output error. It is not a CUDA status.
- `anchors_match=true` and `ok=true` do not establish GPU execution, a coherent
  instant, or a working context.

Retain the original log alongside the JSON. Do not reconstruct missing notes
from a different run. The [source audit's interpretation matrix](source-audit.md#8-first-fault-diagnostic-intended-use-and-interpretation)
states what each possible outcome can and cannot establish.

## Evidence needed before a functional GP100 patch

The highest-value comparison is an existing successful stock **580.178.04**
GP100 context capture with equivalent channel inputs and a contemporaneous
candidate first-fault capture. We need to resolve the RAMFC policy, the actual
faulting instruction/parser state, and the firmware/GR readiness prerequisites
as separate questions.

The repository's `AGENTS.md` and `CONTRIBUTING.md` require exact original-driver
verification before changing the relevant hardware algorithms. Those original
artifacts and REA access were not available in this investigation. Published
GP107 vectors, Nouveau code and the GV100 register manual guide the inquiry;
they do not establish GP100's exact correction.

If no suitable physical test system or stock capture is available yet, keep
these branches as reviewable diagnostic work and seek existing upstream
evidence. Do not move the experiment onto a production host to close that gap.
