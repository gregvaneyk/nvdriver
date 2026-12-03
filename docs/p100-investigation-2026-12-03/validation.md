# Development and validation record

## What changed

### Capture consistency — independent Python branch

[`hal/p100-capture-consistency`](https://github.com/gregvaneyk/nvdriver/tree/hal/p100-capture-consistency)
fixes `tools/first_pbentry_owned.py`. The initial GPFIFO entry is reread after
the bounded pushbuffer read; a changed entry causes `push_words` to be omitted
and the result to record unavailable evidence. Invalid register words, malformed
records, short reads, overflowing ranges and background-worker failures are
also handled explicitly. Existing process-owned VMA restrictions are retained.

Seventeen new regression methods cover capture failure modes and preserve
existing bounds. The suite fails on the original implementation (13 methods
report failures or errors) and passes with the fix. The four existing stock
CE0 capture tests also pass. See the
[branch's detailed validation note](https://github.com/gregvaneyk/nvdriver/blob/hal/p100-capture-consistency/docs/p100-capture-consistency.md).

### First-fault evidence — default-off kernel diagnostic

[`hal/p100-first-fault-diag`](https://github.com/gregvaneyk/nvdriver/tree/hal/p100-first-fault-diag)
adds a small C module-parameter getter, a per-engine Rust capture budget, a pure
Rust snapshot implementation, and a call before the existing PBDMA interrupt
acknowledgement. Eight Rust tests verify read/log bounds, unit validation,
unavailable reads, anchor mismatches, per-engine budgets, reset, saturation and
concurrent capture ownership.

The capture records at most 24 additional MMIO reads and 30 notes once per GPU
activation. It is limited to active GP100 engines with `p100_context_diag`
explicitly enabled. It adds no MMIO write and does not change RAMFC values,
firmware algorithms, clock policy or interrupt acknowledgement order. Reading
and logging can still affect timing; the hook is not physically validated.

`tools/decode_p100_context_diag.py` reads saved logs only. Its 25 Python tests
cover complete records, interleaved GPUs, missing/duplicated/reordered fields,
truncation, inconsistent masks/anchors, sentinel values, input limits and CLI
output protection. A complete decoded record is not a CUDA success signal.

The three touched Rust source files were formatted using the repository's
pinned toolchain. Some existing whitespace in `rmapi_engine.rs` changed as a
result; those formatting changes are not functional Pascal modifications.

## Recorded CI attempts

All workflow executions below use disposable GitHub runners. No GPU module is
installed or loaded into the runner kernel. KVM/TCG guest execution, when
available, is distinguished from compile/static checks and physical GPU work.

| Revision / run | Recorded result |
| --- | --- |
| Diagnostic `4d158701947b2536fc1c1b9db04980133684eed3`; [run 47118813783](https://github.com/gregvaneyk/nvdriver/actions/runs/47118813783) | Module/static build and Rust tests passed; formatting and Clippy failed. Fixed in the next code revision; this run is not an all-green gate. |
| Capture `acef43cde5be1904f56daef16e557f8d09906ca7`; [run 47119072054](https://github.com/gregvaneyk/nvdriver/actions/runs/47119072054) | Host checks and kernel build/static audit passed. |
| Capture `c2bf0b1066d5012955d2a0e77bda7fe9c56ffc62`; [run 47120784501](https://github.com/gregvaneyk/nvdriver/actions/runs/47120784501) | Documentation/comment-only follow-up; both jobs passed again. No executable change from the preceding capture revision. |
| Diagnostic `23be90cd09b1388e744c4ab656100f271194535e`; [run 47120398917](https://github.com/gregvaneyk/nvdriver/actions/runs/47120398917) | Host tests and module/static builds passed in auto and forced-IBT modes. EDU module/static build and initramfs succeeded; KVM access failed and both guest executions were skipped. The overall run failed because that guest gate was blocked. |
| Diagnostic `1dcbd05a18a8626b96a292dd88a52fc5b5bed295`; [run 47121851981](https://github.com/gregvaneyk/nvdriver/actions/runs/47121851981) | Explicit TCG booted both guests and passed adapter checks, but both strict guest gates failed at the existing stale unsupported-class assertion. The overall run failed; a successful boot was not counted as a complete pass. |
| Capture `fbaeb4271e68973595722688337c652e8a234d4f`; [run 47123902876](https://github.com/gregvaneyk/nvdriver/actions/runs/47123902876) | Rebased onto upstream `e8998a8d`; both host and kernel jobs passed. Workspace: 1,307 passed, zero failed, 150 ignored. All 17 capture regressions passed. |
| Diagnostic `b2151933fd5bb6006ade9c7c6a00a9cecd00206b`; [run 47123804773](https://github.com/gregvaneyk/nvdriver/actions/runs/47123804773) | Rebased onto upstream `e8998a8d`; all four jobs passed: host, auto-IBT build/static gate, forced-IBT build/static gate, and both TCG EDU guests. Workspace: 1,315 passed, zero failed, 150 ignored. |

The first failed Clippy check identified a deprecated atomic API on Rust
1.100.0; the implementation now uses the pinned toolchain's `try_update` API.
No warning suppression was added to pass that check.

The initial KVM blocker is explicit: `/dev/kvm` existed, but the runner user
could not read/write it and the script's existing sudo/group path required a
password. Device permissions, group membership and host modules were not
changed. A successful EDU build does not count as a successful guest run.

The explicit TCG option avoids requiring KVM for the emulated EDU experiment.
It does not silently fall back from KVM: the default remains KVM, and TCG must
be selected with `--accel tcg`. TCG uses a separately named evidence report,
the same strict guest-result validator, and no privileged host command.
Eight new tests cover accelerator selection, unchanged KVM behavior, evidence
separation, and rejection of timeout/nonzero exit even when pass markers exist.

The first actual TCG attempt exposed an upstream test-fixture mismatch:
`0x9096` was no longer an unsupported class. Upstream
[#419](https://github.com/QuixiAI/nvdriver/pull/419), authored by ChrisMythos,
already supplied the correction: probe `0xa0e0` and continue requiring status
`0x56`. We incorporated it by rebasing onto upstream `e8998a8d`, rather than
duplicating that work or weakening the validator. The 457-check RM API gate
is unchanged.

## Final software results

The final diagnostic run completed successfully on **3 December 2026 at
16:16 SAST / 14:16 UTC**. The independent capture run completed at
16:14 SAST / 14:14 UTC. These results apply to the exact code revisions in the
last two rows above. The final report commits add documentation only; the
workflow deliberately excludes `docs/**`-only pushes from redundant CI runs.

| Check | Diagnostic `b2151933` | Capture `fbaeb427` |
| --- | --- | --- |
| Full workspace formatting and Clippy, warnings denied | Pass | Pass |
| Full Rust workspace | 1,315 pass; 0 fail; 150 ignored | 1,307 pass; 0 fail; 150 ignored |
| New diagnostic Rust tests | 8 pass, included in workspace total and rerun separately | Not present; correctly skipped |
| New saved-log decoder tests | 25 pass | Not present |
| New capture consistency tests | Not present; correctly skipped | 17 pass |
| Kernel-gate/archive/symbol Python fixtures | 31 pass | 31 pass |
| Existing host adapter/ownership fixture scripts | All 16 pass | Not selected on this Python-only branch |
| New accelerator-selection tests | 8 pass | Not present |
| Pascal C probe: strict compile, GCC analyzer, offline self-test | Pass | Pass |
| Production module build and static gate | Auto and forced-IBT pass | Auto pass |
| Native code-generation audit | Pass | Pass |
| Architecture code-generation fixture | Pass | Not selected |
| Fresh emulated EDU guests | Plain and IOMMU pass under explicit TCG | Not selected |

The selected Pascal probe/runlist suites also passed their available cases;
each retained one optional external-reference skip. First-open runner fixtures
ran seven tests; result-gate tests ran two. The diagnostic branch additionally
ran three guest-report tests. None of those skips is counted as a pass.

### Actual guest execution

The [QEMU job](https://github.com/gregvaneyk/nvdriver/actions/runs/47123804773/job/144314574172)
built a fresh EDU module and initramfs and booted Linux 6.8.0-151 under explicit
TCG software CPU emulation. Both result reports record `passed=true`, an empty
`validation_errors` list, exit status zero and no timeout. The plain report
records an absent IOMMU DMA domain; the IOMMU report records a present domain.

Each guest ran both IRQ modes 2 and 4, and each mode completed the 144 adapter
checks, 35 Rust backing checks, 947 ROM/firmware fixture checks, a 64-byte DMA
roundtrip, all 457 RM API checks, and a clean unload. These are repeated runs of
the same suites, not four sets of new unique regression tests. No failure
markers were present in the serial evidence. Guest power-down occurred at
approximately 8.88 and 8.93 seconds; each host execution step took about 10.1
seconds, within the 90-second timeout.

This is real guest execution against QEMU's EDU test device. The reports
explicitly record `gpu_parity=false`. It does not execute an NVIDIA GPU,
Pascal firmware, GP100 channel scheduling or CUDA; it also does not validate
production UVM kernel glue omitted from the EDU module. KVM acceleration and
physical GPU behavior remain unvalidated.

## Production static-check scope

The module jobs compile against installed Linux **6.8.0-151-generic** headers
using Rust **1.100.0**. They run the repository's module checker, native
code-generation audit and architecture code-generation fixture. The two IBT
variants start from fresh checkouts to avoid reusing objects compiled under a
different flag selection.

At `b2151933fd5bb6006ade9c7c6a00a9cecd00206b`, the
[forced-IBT job](https://github.com/gregvaneyk/nvdriver/actions/runs/47123804773/job/144314574040)
records:

- `passed=true`, `ibt_gate_enforced=true`, and a real module check.
- 304 data relocations into code, zero targets without ENDBR64, zero unresolved
  code targets and zero ambiguous truncated names.
- Largest conservatively measured function stack: **1,016 bytes**, below the
  checker's 1,024-byte per-function limit. This is not a total call-chain bound.
- The enforced checks for unsupported GOT relocations, SIMD/x87 use, Rust
  unwind sections and required exports passed.

This tests IBT code generation and static properties of the Rust production
object/module. It does not validate runtime execution on an IBT-enabled kernel
or claim every direct-only function requires ENDBR64. The auto build selected
IBT off from its kernel configuration, so its green result alone would not have
validated the IBT target rule.

Kernel/audit compilation retains existing warnings, including LLVM target
feature warnings and a Make jobserver warning. Workspace Clippy is a separate
warnings-denied check. The report does not describe the entire kernel build as
warning-free.

## Reproducible focused checks

The following checks do not require a physical GPU. Use the pinned toolchain
and appropriate kernel headers; the workflow records the complete environment.

```sh
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets -- -D warnings
cargo test --locked --workspace
cargo test --locked --workspace --lib gpu::p100_context_diag
python3 tests/offline/test_decode_p100_context_diag.py
NV_RS_KERNEL_IBT=1 python3 -m unittest discover -s tests/kernel-module-gate -p 'test_*.py' -v
make -j2 modules
make -j2 -C src/nvidia audit-codegen
python3 tools/check_native_codegen.py
```

The workflow additionally checks the three touched Rust files explicitly,
compiles/analyzes the Pascal C probe with `-Wall -Wextra -Werror -fanalyzer`,
runs its device-free self-test, runs the committed adapter/ownership fixtures,
and verifies selected Pascal and result-gate fixtures. Inspect the independent
step outcomes, not just a step's displayed conclusion: `continue-on-error`
allows the workflow to finish collecting evidence, while its final summaries
use the actual `outcome` and fail the job when a required check failed.

## What is not validated

- No physical GP100 module load, context creation, memory transfer, kernel
  execution, llama.cpp inference or performance improvement was demonstrated.
- No original NVIDIA 580.178.04 REA session or new original-instruction oracle
  was available. The workspace suite's 150 ignored tests remain ignored; they
  are not counted as passes.
- Public-header-dependent optional native-compute and R620 checks were not run
  without their external reference inputs. Synthetic/golden fixtures do not
  substitute for original-driver parity.
- No production Proxmox host was accessed or modified, no experimental driver
  was installed there, and neither development branch was merged.

The full default `tools/validate_all.sh` includes a live host module step. It
was not invoked in its default mode. The selected CI jobs run the inspected
offline components and report unavailable gates separately.
