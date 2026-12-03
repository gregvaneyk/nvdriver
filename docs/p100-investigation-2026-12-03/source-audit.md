# GP100/P100 CUDA context creation: pinned source audit

**Review snapshot:** 2026-12-03.

**Target:** Tesla P100 PCIe 16 GB, GP100.

**Upstream baseline:** [`97a67dfcc6546e33324b568733b5cafe4b7db4b0`](https://github.com/QuixiAI/nvdriver/tree/97a67dfcc6546e33324b568733b5cafe4b7db4b0).

**Scope:** source analysis, comparison with existing Pascal development, and interpretation of already published observations. This report contains no new physical P100 test and makes no claim that CUDA context creation has been fixed.

**Integration update:** the final branches are rebased onto upstream
`e8998a8d7e769438d670ae163ce8a2989e7d7bed`. The pinned P100 interrupt, FIFO and
firmware paths below are unchanged between these bases. New shared RM mapping,
UVM and test-fixture changes are described in the
[upstream update](README.md#upstream-changes-included-by-the-final-rebase).

See the [development and validation record](validation.md) and the [staged hardware plan](hardware-plan.md) for this investigation's actual changes, test outcomes, and next experiment.

## 1. Principal findings

The source supports two substantial development priorities: establish the correct GP100 channel image, and make GP100 runtime readiness depend on a verified firmware/GR context. The immediate investigative contribution is to retain the first PBENTRY state before existing interrupt acknowledgements erase it.

1. **The apparent `MC_SERVICE_INTERRUPTS` no-op is not a missing dispatch.** The kernel RM adapter invokes the live interrupt service before the core handler returns success. A patch that simply adds another service call to the core branch would start from an incorrect call-flow model. Whether the existing service performs every required recovery action is a separate question. [A; interrupt routing](#3-the-mc_service_interrupts-path-is-already-connected)
2. **Baseline GP100 client channels use a RAMFC builder explicitly documented as GV100.** The current GP107 series supplies a different, stock-capture-derived RAMFC image. Differences include `+0x9c`, `+0xf4`, `+0xac`, and writes beyond the first `0x200` bytes. These are concrete source differences, but the corresponding stock GP100 image has not been established by this investigation. [A; RAMFC comparison](#4-exact-ramfc-comparison)
3. **Legacy activation does not establish a verified golden GR image.** Missing firmware, unsuccessful ACR execution, an unready FECS reply, and an unverified save can still lead to an active engine. The activation routine allocates and zeroes the buffer later treated as a golden template. This is a demonstrable readiness-contract gap, independently of which fault occurs first on a particular run. [A; readiness analysis](#6-gp100-firmware-and-gr-readiness-gaps)
4. **Working GP10x reports do not make GP100 a chip-ID extension.** GP100 uses a different ACR target, firmware bundle, reset policy, and compute/copy classes. The signed runtime in the reviewed GP102 stack deliberately excludes GP100. [A; profile comparison](#5-gp100-and-gp10x-are-not-the-same-firmware-path)
5. **PBENTRY is evidence about pushbuffer decoding, not sufficient evidence of a DMA translation fault.** The raw offending header, decoded header/count, channel identity, and contemporaneous MMU state should be retained together. CPU mappings and advanced fetch pointers alone do not prove command retirement. [A and reported physical evidence; interpretation](#7-what-the-published-first-pbentry-evidence-establishes)

No RAMFC bit correction, FECS recovery sequence, reset, or firmware algorithm is proposed as a tested fix here. Those changes require exact GP100 evidence and the repository's original-driver verification process.

## 2. Evidence and revision boundaries

### Evidence categories

| Category | Meaning in this report | Limit |
| --- | --- | --- |
| **[A]** | Independently inspected open-source control flow, constants, write lists, or published register documentation | Establishes what the reviewed source does, not what a physical P100 actually did |
| **[O, reported]** | Published observations made with NVIDIA 580.178.04 | Attributed to the linked experiment; not rerun in this investigation |
| **[H, reported]** | Published physical execution of nvdriver | Applies only to the reported card, build, workload, and experiment |
| **Software tests** | Unit tests, fixtures, compilation, or static module checks | Validation results for the new contribution are recorded separately; these cannot establish physical CUDA success |
| **Original-driver REA/oracles** | Inspection or execution of the exact original 580.178.04 handlers | No new REA or original-instruction oracle result was obtained in this audit |

Existing comments naming `_nv…rm` symbols are useful provenance pointers. They are not treated as newly verified original-driver behavior. The development requirements in [AGENTS.md][agents] and [CONTRIBUTING.md][contributing] require original-driver verification before changing RM, MMU, FIFO, or firmware/GR algorithms. That evidence is still required for the candidate functional changes below.

### Reviewed upstream work

| Work | Reviewed revision/status | Relevance and boundary |
| --- | --- | --- |
| [PR #382][pr382] | Merged; present in the pinned baseline | P100/P104 USERD mappings, PTOP copy-engine routing, Pascal runlist support, and published diagnostics. Do not reimplement these as new fixes. |
| [PR #332][pr332] | Open, not draft at review; head `908b3b89c44317e0c3d306e31fad388c2ea37e42` | Current GP107 runtime, signed graphics firmware, GP107 RAMFC layout, and revised ownership/teardown. Its author reports physical Quadro P2000 Mobile CUDA execution. |
| [PR #358][pr358] | Draft; head `38e29d9fef9b89203b972c561431a4137b97424e` | Older stack extending GP107 work to GP104/GP106. The author reports working GTX 1070 execution and a P106-100 GR initialization failure. |
| [PR #411][pr411] | Draft; head `da62fb6d792a222bb1c870075319f130e2a8a48f` | Older stack extending #358/#332 to GP102. The author reports GTX 1080 Ti context creation, copies, PTX vector addition, sequential processes, and llama.cpp. This is not a P100 result. |
| [Issue #141][issue141] | Ongoing P100 investigation | Context-retention failures and repeated interrupt-service calls are investigation inputs, not proof that the core success-return branch is the cause. |

The #332 revision is newer than the GP107 code inherited by #358/#411. An older stacked diff must not be described as the latest GP107 implementation. In particular, their page-directory/subcontext treatment differs, as detailed below. PR state and head references should be rechecked before integrating a functional change.

The #411 description explicitly says its new work was not checked against the original handlers in REA. Its physical results are valuable comparative evidence, but do not replace the repository's GP100-specific algorithm verification requirement. [H, reported; PR #411][pr411]

## 3. The `MC_SERVICE_INTERRUPTS` path is already connected

The suspicious core branch is real: `CMD_MC_SERVICE_INTERRUPTS => status::OK` appears in `src/nvidia/src/rmapi/gpu.rs`. It is only the final software-control response. The kernel adapter has already performed live servicing for the owned control request. [A; core handler][mc-core]

| Stage | Pinned source | Observed behavior |
| --- | --- | --- |
| RM control interception | `kernel/rmapi_node.rs:3193–3204` | For escape `0x2a`, a sufficiently large control header, and a client owned by the caller, command `0x20801702` invokes `LIVE_ENGINES.service_all_interrupts()`. |
| Engine dispatch | `kernel/rmapi_engine.rs:5398–5405` | Iterates the engine pool and services active engines. This is not a single GPU-targeted dispatch in the reviewed code. |
| Live interrupt service | `kernel/rmapi_engine.rs:3782–3798` | Requires an active engine and PCI token, reads PFIFO state, acknowledges runlist events, and calls the PBDMA/FIFO clearing helper for other PFIFO pending bits. |
| PBDMA/FIFO/MMU clearing | `kernel/rmapi_engine.rs:1763–1803` | Reads and W1C-acknowledges PBDMA interrupt banks, then PFIFO and selected MMU fault status. |
| Core control response | `src/rmapi/gpu.rs:6125–6127` | Returns `status::OK` from the core control handler. |

Sources: [kernel interception][mc-adapter], [pool dispatch][mc-pool], [live service][mc-service], [acknowledgement helper][clear-intrs], [core handler][mc-core].

The published P100 report independently observed the acknowledgement path. On its instrumented build, the PBDMA interrupt read zero immediately after 25 of 28 acknowledgements; the other three observations showed an advanced graphics-channel GET pointer and PBENTRY on immediate readback. That is consistent with cleared and recurrent events, or state changing while sampled. It does not identify the generating instruction or establish complete recovery. These were another contributor's physical observations on a historical diagnostic build. [H, reported; validation report][published-validation]

Two distinctions follow:

- Acknowledging an interrupt and restoring the faulted channel to a valid execution state are different operations. The current clearing helper demonstrates acknowledgement, not a complete PBENTRY recovery algorithm.
- Repeated successful `MC_SERVICE_INTERRUPTS` calls can accompany stalled GPU work. They do not establish that userspace received success without any hardware service.

The service routine also contains GR software-method handling documented with GV100 `NVC3C0` methods. A Pascal audit should establish the required GP100 behavior before changing it. The existence of that shared code is a review target, not evidence that one of those methods caused the captured PBENTRY. [A; live service][mc-service]

## 4. Exact RAMFC comparison

### Baseline GP100 route

`Table::build_channel` constructs directory words, writes the subcontext table, obtains `RamfcPolicy`, clears the first `0x200` bytes of RAMFC, and invokes the generic `ramfc` wrapper. The wrapper uses `fifo::initialize_ramfc`, whose module describes itself as GV100 RAMFC/FIFO publication. There is no GP100-specific selection at this point in the pinned baseline. [A; channel construction][base-channel], [generic FIFO builder][base-fifo]

The current GP107 series adds `uses_gp107_ramfc`. Its live implementation selects only `EngineArchMode::Pascal(ChipId::Gp107)`, and channel creation selects `channel_image::gp107_ramfc` for that case. The older #411 stack selects the GP107-style helper for GP102/GP104/GP106/GP107 through `is_gp107`; GP100 is absent from that match. [A; current GP107 selection][gp107-select], [current GP107 construction][gp107-channel], [older GP102 selection][gp102-select]

### Reproducible source-derived vector

The following table evaluates the reviewed constructors for the same illustrative input. It is **not a captured stock GP100 image** and is not an assertion that all GP107 values belong on GP100.

```text
gpfifo_va                = 0x00000002_00200000
gpfifo_entries           = 1024
channel_id               = 7
veid                     = 0
device_mask              = 0
default_device           = 0
acquire_timeout_ms       = 0
acquire_timeout_enabled  = false
privileged               = false
flag_3f9                 = false
engine_mode_84c          = Some(2)
method_buffer            = Some(0x00000012_34567000)
```

The caller clears offsets `0x000…0x1ff` before either constructor. “No store” below means that the selected RAMFC helper does not write that field; it is not a claim about bytes left by an earlier owner outside the cleared range. USERD pointer installation occurs after this construction stage.

| Instance/RAMFC byte offset | Baseline GP100 generic path | GP107 #332 helper | GP102 #411 helper |
| --- | --- | --- | --- |
| `+0x000`, GP_PUT | `0x00000000`, explicit store | Zero from caller clear | Zero from caller clear |
| `+0x014`, GP_GET | `0x00000000`, explicit store | Zero from caller clear | Zero from caller clear |
| `+0x010`, signature | `0x0000face` | `0x0000face` | `0x0000face` |
| `+0x030`, acquire | `0x7ffff902` | `0x7ffff902` | `0x7ffff902` |
| `+0x048`, GP_BASE low | `0x00200000` | `0x00200000` | `0x00200000` |
| `+0x04c`, GP_BASE high/size | `0x000a0002` | `0x000a0002` | `0x000a0002` |
| `+0x084`, initial PB_HEADER | `0x20400000` | `0x20400000` | `0x20400000` |
| `+0x094`, SUBDEVICE | `0x30000001` | `0x30000001` | `0x30000001` |
| **`+0x09c`** | **`0x00000000` from clear** | **`0x00000100`** | **`0x00000100`** |
| **`+0x0ac`, TARGET** | **`0x00020000`** | **`0x00000000` from clear** | **`0x00000000` from clear** |
| `+0x0e4`, HCE_CTRL | `0x00000000` | `0x00000000` | `0x00000000` |
| `+0x0e8`, channel ID | `0x00000007` | `0x00000007` | `0x00000007` |
| **`+0x0f4`, CONFIG** | **`0x00001020`** | **`0x00000000`** | **`0x00000000`** |
| `+0x0f8`, timeslice | `0x10003080` | `0x10003080` | `0x10003080` |
| `+0x0fc`, VEID encoding | `0x00000000`, explicit store | Zero from caller clear | Zero from caller clear |
| **`+0x218`** | **Read-modify-write: replace low six bits with VEID** | **No store** | **No store** |
| **`+0x220`** | **`0x34567000`** | **No store** | **No store** |
| **`+0x224`** | **`0x00000012`** | **No store** | **No store** |

Sources: [baseline constructor and arithmetic][base-fifo], [baseline emitted write sequence][base-image], [current GP107 helper][gp107-image], [older GP102 helper][gp102-image].

For an otherwise identical privileged channel, `build_channel` makes `flag_3f9` true. The generic path then produces `HCE_CTRL=0x20` and `CONFIG=0x1120`; the Pascal helper produces `HCE_CTRL=0x20` and `CONFIG=0x100`. This is an input-dependent difference, so a future comparison must retain privilege and policy inputs, not only the resulting bytes.

The existing #332 test `gp107_client_ramfc_matches_nvidia` checks the stock-derived GP107 vector for both administrator settings, including `+0x9c=0x100`, `+0xac=0`, and the absence of writes at `+0x218/+0x220/+0x224`. It is a useful model for a future independently evidenced GP100 fixture. It does not establish the GP100 answer. [A; existing GP107 regression][gp107-test]

Nouveau supplies corroborating architecture evidence: Linux v6.8 routes GP100 through `gm107_chan`, whose RAMFC callback is `gk104_chan_ramfc`; that writer sets `+0x9c=0x100`. However, it also writes values such as `+0xac=0x1f` and `ACQUIRE=0xfffff902`, which differ from the stock-derived GP107 helper above. Copying the Nouveau image wholesale would therefore combine different policies without proving parity. [A; Nouveau GP100][nouveau-gp100], [GM107 callback][nouveau-gm107], [GK104 writer][nouveau-gk104]

### Page-directory and subcontext differences require a separate decision

The latest #332 and the older #411 stack do not agree on the surrounding directory setup:

| Revision/path | Base directory construction | Subcontext writes |
| --- | --- | --- |
| Baseline GP100 | `PdbWords::new(directory, fault_capable)` | Calls `image::subcontext_words` |
| Current GP107 #332, `908b3b89` | Also `PdbWords::new(directory, fault_capable)` | Also calls `image::subcontext_words` |
| GP102/GP104/GP106/GP107 in #411, `da62fb6d` | `PdbWords::gp107`, using the Pascal encoder | Skips the subcontext table for the selected branch |

Sources: [baseline channel][base-channel], [current #332 channel][gp107-channel], [older #411 channel][gp102-channel], [older #411 PDB encoder][gp102-pdb].

Consequently, the latest working GP107 work does **not** establish that removing these subcontext writes is necessary. RAMFC fields and page-directory setup should be investigated independently. Preserve page-table aperture, replay policy, VA range, instance ownership, and the actual written words in any original-driver comparison. A shared MMU generation or a method name containing “Pascal” is insufficient to select a replacement encoding.

## 5. GP100 and GP10x are not the same firmware path

The pinned chip profiles and loader identify the following differences. These are source facts, not new observations from a card. The class rows describe `ChipProfile` values; exhaustive class acceptance is a separate question. [A; chip profiles][profiles], [firmware loader][firmware-loader], [ACR bundle selection][acr-bundles], [ACR plan][acr-plan]

| Property | GP100 | GP102 / GP104 / GP106 / GP107 |
| --- | --- | --- |
| Legacy firmware search path | `nvidia-rs/580.178.04/gp100.fw` | `nvidia-rs/580.178.04/gp10x.fw` |
| ACR host Falcon | PMU, BAR0 base `0x0010a000` | SEC2, BAR0 base `0x00087000` |
| ACR bundle offset | `0x01143290` | `0x01143150` |
| ACR signature-bundle selection | `0x011431b8` | `0x01143150` |
| `pmu_pri_reset` profile flag | `false` | `true` |
| Compute class | `0xc0c0` | `0xc1c0` |
| Copy class | `0xc0b5` | `0xc1b5` |
| Graphics class | `0xc097` | `0xc197` |
| GPFIFO channel class | `0xc06f` | `0xc06f` |
| Runlist entry size | 8 bytes | 8 bytes |
| MMU/VA profile | v2 / 49 bits | v2 / 49 bits |

The ACR plan uses an LSFM Falcon mask of `0x07` for its PMU target and `0x87` for its SEC2 target. The reset helper also explicitly rejects the GP100 PMU PRI-reset operation rather than generating the GP10x `0x10a3c0` sequence. [A; ACR plan and reset helper][acr-plan]

The #411 runtime gate is explicitly GP102/GP104/GP106/GP107. It requests signed FECS and GPCCS assets, prepares protected firmware resources, requests `NonContextInit`, and passes a saved context template to the live engine. It does not select GP100. The branch also keeps the optional signed PMU boost preparation GP107-only because its board, clock, and voltage data are specific to that path. [A; runtime selection][gp102-boot], [signed firmware preparation][gp102-firmware]

Porting the ownership structure and readiness criteria is a sensible development direction. Broadening the chip match and reusing SEC2 firmware, GR topology values, or GP107 voltage data would require separate evidence and is outside the diagnostic change.

## 6. GP100 firmware and GR readiness gaps

### 6.1 Firmware availability is recorded without being required

`boot_maxwell_pascal_pre_gsp_inner` logs zero firmware records when `LoadedPack::request_legacy` fails and continues. Later, nested `if let Ok` checks silently skip pack parsing or ACR execution failures. A successful return from that portion of bring-up therefore does not establish that the GP100 firmware was installed or successfully booted. [A; legacy bring-up][legacy-boot]

This is a source-level prerequisite gap. It does not establish that the firmware file was absent during the published P100 experiments. The actual loader result, asset identity, ACR completion, and FECS/GPCCS state need to be retained in a future run.

### 6.2 Bounded ACR polling does not report exhaustion

`run_legacy_acr_hs_falcon` polls IMEM/DMEM scrub state in a bounded loop and later polls `CPUCTL.HALTED`. Neither exhausted loop returns a timeout. After the HALTED loop, the routine reads and returns mailbox 0 even if it never observed HALTED. The caller logs the returned mailbox value without establishing a successful completion condition. [A; ACR execution][legacy-acr]

The defect here is the missing proof of a prerequisite in the current control flow. This report does not prescribe an arbitrary timeout, mailbox interpretation, or recovery sequence. Those details belong to the exact GP100 ACR protocol and require original-driver verification.

### 6.3 FECS size discovery performs one read, not the documented poll

`fecs_method_push_mmio` contains three writes followed by one `Read32` of mailbox 0. Its comment describes polling for a nonzero reply, but the returned operation list contains no polling operation. `exec_legacy_mmio_ops` executes a `Read32` once and returns the last value. [A; FECS operation list][fecs-ops], [MMIO executor][mmio-executor]

If the immediate size read fails the caller's checks, the caller substitutes `0x180000`. If it appears acceptable, the caller submits a save operation but ignores that operation's result. Consequently, the reported main-context size is not, by itself, proof of a completed FECS handshake or saved image. [A; size/save handling][legacy-fecs]

### 6.4 The published live engine need not own a saved golden image

`LiveEngine::activate_legacy` allocates `main_sz`, zeroes it, assigns it to `gr_ctx_vram`, then sets `active=true`. If the context allocation returns `None`, that final assignment to `active` still occurs. The routine does not populate this allocation from a FECS-saved image or make publication depend on such a save. [A; legacy activation][legacy-activate]

Later, `gr_context_buffer_for_group` treats `gr_ctx_vram` as the source of the per-TSG MAIN context and copies it, falling back to PRAMIN copying when its internal CE is unavailable. Calling the source a “golden” buffer in a comment does not change the fact that the legacy activation path only zeroed it. [A; context cloning][clone-context]

For comparison, the GV100 activation path computes `golden_ok` from `create_golden_diag` and assigns `active=golden_ok`. The GP102 stack supplies `resources.template` from its signed-firmware runtime instead of allocating a fresh zero template. Its context-transfer verification requires method-specific acknowledgements and checks that FECS changed the image before testing reuse. [A; GV100 readiness][gv100-ready], [GP102 template adoption][gp102-activate], [GP102 transfer verification][gp102-context]

The inference is that fixing an early FIFO failure may expose a later GP100 GR readiness failure. It is not valid to conclude that one correct RAMFC word will complete the whole CUDA context path.

### 6.5 Readiness should be an explicit future contract

A future GP100 runtime should identify and verify the prerequisites needed by the exact stock path: required firmware ownership, successful authenticated boot, FECS/GPCCS readiness, method-specific completion, valid context sizes, an actual saved template, and the lifetime of its backing/global buffers. Failures need preserved ownership and defined teardown. The latest #332 ownership work is the coordination point; the older #411 implementation is useful comparison material, not a replacement for it. [A; current development][pr332]

This is a development specification for further investigation, not an implemented replacement algorithm. Changing failure propagation or runtime exposure can affect userspace behavior and therefore also requires exact error-ordering evidence.

## 7. What the published first-PBENTRY evidence establishes

The pinned P100 report describes an nvdriver `0ecd155` run in which the first observed PBENTRY sample had PFIFO interrupt `0x20000000` and pending PBDMA mask `0xf`. Units 0 and 1 had `GP_PUT=GP_GET=GP_FETCH=1`; the observed GPFIFO entries described 684-byte and 32-byte pushbuffers, and PB_FETCH was at the end of their ranges. `cuInit` and device selection succeeded, while primary-context retention remained pending until the watchdog ended the process. These are the report author's physical observations, not results from the new diagnostic branch. [H, reported; first-entry report][first-entry]

The same report describes successful stock 580.178.04 byte-for-byte copies and no sampled PBENTRY on the monitored units. It also states that a later stock CE0 capture contained a 76-byte segment, whereas the nvdriver initialization segment was 32 bytes. These are different execution points and do not support a byte-for-byte equivalence claim. Polling's failure to see an event is not proof that it never occurred. [O, reported; first-entry report][first-entry]

The NVIDIA public GV100 PBDMA manual describes PBENTRY as invalid or unsupported pushbuffer instruction decoding, including an incrementing method count that would wrap the method-address range. It identifies HDR_SHADOW as the raw offending entry and PB_HEADER as the decoded state when raw decoding succeeded. It also distinguishes fault-state repair from clearing the pending interrupt and says preceding generated methods cannot be assumed to have executed. [A; NVIDIA PBDMA manual][pbdma-manual]

That manual is **GV100 documentation**, not a stock GP100 recovery oracle. It supports collecting and distinguishing the relevant observations; it does not authorize importing its recovery writes into GP100. The retrieved file's content blob was `70e423df75bf35107197efcf07be693b1eb8083b` at review.

The sound present interpretation is narrower than “bad DMA” or “all fetching works”: some sampled addresses and counters agree with the process's owned CPU mappings, while instruction interpretation or subsequent execution is still failing. The GPU's fetched bytes, RAMFC policy, resource binding, address-space selection, and eventual command completion remain separate questions.

A separate [P100 test of the DMA/cache PR #388](https://github.com/QuixiAI/nvdriver/pull/388#issuecomment-7375622386)
at revision `d3a6cb7` reported the same 120-second primary-context hang, with
118 interrupt-service polls, using 580.178.04 userspace and AMD IOMMU
passthrough. The report states no IOMMU fault or Xid. This is negative physical
evidence for that revision: its DMA/cache changes alone did not resolve the
reported hang. It does not establish that every coherency or mapping issue is
excluded, and it is not a test of the latest `6a025321` head. [H, reported]

## 8. First-fault diagnostic: intended use and interpretation

The companion diagnostic retains raw state before `clear_pfifo_pbdma_intrs` acknowledges it. Its bounded scope is opt-in GP100 capture, once per engine activation, with no new register writes and the original acknowledgement order preserved. It is observation support, not fault recovery. The offsets follow registers already sampled by the repository's [stock sampler][stock-sampler] and [published runtime diagnostic][historical-diagnostic].

The capture retains initial/final interrupt and channel anchors, interrupt bank 1, GP put/get/base/fetch, pushbuffer get/fetch/header/count, raw header shadow, subdevice/target/status/mask, and PFIFO/MMU status. The first interrupt word is the existing caller observation. Failed reads, all-ones values, and the existing `0xbad…` unavailable encoding must remain distinguishable from valid state. Failed calls are represented by all ones plus the unavailable mask; they are not separately classified from a successful MMIO read that returned all ones. A saturated service-pass count indicates activity, not an exact number of distinct faults or commands.

Reading registers and emitting logs can alter timing even without writing registers. The prior diagnostic use of these offsets is practical evidence for a narrow observation patch, not a proof of zero physical side effects. The snapshot is a sequence of reads; unchanged anchors do not prove atomicity, exclude an ABA transition, or show that every retained word came from the same instant.

### Alternative outcomes

| Captured outcome | What it supports | What it does not establish / next evidence needed |
| --- | --- | --- |
| Readable PBENTRY; matching anchors; no contemporaneous MMU fault bits | Focus inspection on the faulted channel's raw header, decoded count, RAMFC image, and packet boundaries | Does not prove that mappings, GPU-fetched bytes, or earlier translations were correct. Obtain the owned ring/packet and exact GP100 interpretation. |
| HDR_SHADOW has an apparently invalid opcode/header, or the decoded method/count appears to wrap | A packet-decoding/state hypothesis becomes more specific | Validate the GP100 encoding and original handler before changing packet bytes, count fields, or recovery writes. |
| PBENTRY and MMU fault evidence occur in the same sample | Mapping, aperture, address-space selection, or backing lifetime deserves priority | The two pending states need not have the same cause or time. Correlate the fault address/client with the captured channel and its owned allocations. |
| GP_BASE or pointers disagree with the intended channel's software image | Investigate publication, channel selection/reuse, and retained ownership | Raw pointers alone do not identify which resource was programmed incorrectly. Compare the actual instance image and scheduling transcript. |
| GET/FETCH advanced to the segment end while PBENTRY is pending | Fetch/decode progress occurred according to the sampled state | No proof that generated methods or semaphore completion retired. Preserve the offending header and the completion object. |
| A new run shows no early PBENTRY but stalls at FECS/GR initialization | The first blocking stage may have moved to the GR prerequisites identified above | Does not prove the RAMFC is universally correct or the context is usable. Require the method replies and saved image evidence. |
| Anchors changed or were unavailable | The retained words cannot be treated as a coherent channel snapshot | Do not build a bit-level diagnosis from the mixed sample. A further approved isolated capture may be needed. |
| The log has no diagnostic record | Only that this capture trigger did not produce a retained record | The option may be disabled, the engine inactive, PFIFO unreadable, the event different, another path may have cleared it, or the one-shot budget may already be consumed. Absence is not a clean-bill-of-health result. |
| A record is truncated, duplicated, reordered, or cannot be assigned to a BDF | The log is unsuitable for strict reconstruction of that capture | Do not combine records from different GPUs or activations to manufacture a complete event. |
| The same readable PBENTRY reappears after acknowledgement | A fault can recur or remain unrecovered despite acknowledgement | Does not show that servicing was absent. Exact state transitions and stock recovery behavior are required. |

The offline note decoder validates framing and raw-field consistency, groups interleaved records by PCI BDF, and preserves unavailable values and anchor warnings. A complete JSON record means a complete log record. It does not mean a coherent hardware transaction or a working CUDA context.

## 9. Focused development sequence

The next functional work should be selected by evidence, with existing upstream ownership and hardware support work retained.

1. **Retain the first failing channel state.** Use the bounded diagnostic and keep the complete unfiltered surrounding log. Associate it with the exact module commit and the request that was pending. Do not change recovery behavior to make the interrupt disappear before its cause is understood.
2. **Establish stock GP100 RAMFC and allocation inputs.** Compare the same class, privilege, engine/runlist, VA placement, USERD backing, and GPFIFO size. Resolve `+0x9c`, `+0xf4`, `+0xac`, and the words beyond `0x200` through exact 580.178.04 handlers and canonical observations. Capture an expected write sequence rather than only a final hexdump.
3. **Implement a GP100-specific channel correction only when justified.** Reuse shared helpers only for behavior demonstrated to match. Keep GP107/GP102 behavior explicit. Add vectors for privileged/unprivileged inputs, bounds, error ordering, and preservation of MMU-owned bytes; include a regression proving that unrelated architectures keep their established write sequence.
4. **Resolve the GR prerequisite contract as a separate contribution.** Coordinate with #332's current signed-firmware/ownership changes. Derive GP100 PMU ACR, FECS/GPCCS setup, saved-template construction, and cleanup from the correct source evidence. A successful channel allocation or schedule is not sufficient readiness.
5. **Advance hardware milestones one at a time.** Reliable context creation must precede verified allocation/copies and kernel execution; these must precede llama.cpp correctness, stability, and performance claims. An engine object, enumeration, or a zero RM schedule status is an intermediate observation.

Existing software checks relevant to that work include the generic FIFO and channel/oracle tests, #332's GP107 RAMFC regression, legacy profile/ACR-plan tests, the new first-fault register mocks, and the bounded offline parser tests. The final report should separately list which were actually executed at the final contribution SHA, which require original artifacts, and which involve a guest or real device. Passing a software check cannot close an untested hardware prerequisite.

## 10. Conclusions and outstanding questions

The audit establishes an existing interrupt-service call path, a concrete GP100-versus-GP107 RAMFC divergence, and a legacy activation path that publishes readiness without proving firmware/GR prerequisites. These findings justify collecting the first fault and verifying the original GP100 channel image. They do not yet justify a guessed register correction.

The questions that remain decisive are:

- What exact RAMFC/directory write sequence does 580.178.04 select for the failing GP100 channel and its actual inputs?
- What raw PB entry first faults, and is it the same entry visible through the process-owned CPU mapping at that point?
- Does the fault depend on packet format, instance policy, aperture/page-table selection, resource lifetime, or reused channel state?
- Which GP100 ACR/FECS/GPCCS readiness conditions have actually completed before the client channel is exposed?
- Is there a nonzero, successfully saved and reusable GP100 golden context with retained backing and the correct global buffers?

Until those observations are available, the contribution should be described as diagnostic and software-validated development support. Physical P100 CUDA context creation and inference remain unverified by this investigation.

## Source index

All QuixiAI baseline source links below pin `97a67dfcc6546e33324b568733b5cafe4b7db4b0`. Comparative source links pin the exact reviewed PR head, including the contributor repository where that commit is hosted. PR discussions remain mutable; their state above is a dated review snapshot.

[agents]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/AGENTS.md
[contributing]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/CONTRIBUTING.md
[pr382]: https://github.com/QuixiAI/nvdriver/pull/382
[pr332]: https://github.com/QuixiAI/nvdriver/pull/332
[pr358]: https://github.com/QuixiAI/nvdriver/pull/358
[pr411]: https://github.com/QuixiAI/nvdriver/pull/411
[issue141]: https://github.com/QuixiAI/nvdriver/issues/141
[mc-core]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/src/rmapi/gpu.rs#L6125-L6127
[mc-adapter]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/rmapi_node.rs#L3193-L3204
[mc-pool]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/rmapi_engine.rs#L5398-L5405
[mc-service]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/rmapi_engine.rs#L3778-L3861
[clear-intrs]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/rmapi_engine.rs#L1763-L1803
[base-channel]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/src/rmapi/channel.rs#L2049-L2125
[base-fifo]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/src/fifo.rs#L1-L155
[base-image]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/src/rmapi/channel_image.rs#L154-L207
[gp107-select]: https://github.com/mstsirkin/nvdriver/blob/908b3b89c44317e0c3d306e31fad388c2ea37e42/src/nvidia/kernel/rmapi_engine.rs#L4144-L4165
[gp107-channel]: https://github.com/mstsirkin/nvdriver/blob/908b3b89c44317e0c3d306e31fad388c2ea37e42/src/nvidia/src/rmapi/channel.rs#L2091-L2171
[gp107-image]: https://github.com/mstsirkin/nvdriver/blob/908b3b89c44317e0c3d306e31fad388c2ea37e42/src/nvidia/src/rmapi/channel_image.rs#L209-L242
[gp107-test]: https://github.com/mstsirkin/nvdriver/blob/908b3b89c44317e0c3d306e31fad388c2ea37e42/src/nvidia/src/rmapi/channel_tests.rs#L4200-L4253
[gp102-select]: https://github.com/randomchaos7800-hub/nvdriver/blob/da62fb6d792a222bb1c870075319f130e2a8a48f/src/nvidia/kernel/rmapi_engine.rs#L3360-L3368
[gp102-channel]: https://github.com/randomchaos7800-hub/nvdriver/blob/da62fb6d792a222bb1c870075319f130e2a8a48f/src/nvidia/src/rmapi/channel.rs#L1978-L2062
[gp102-pdb]: https://github.com/randomchaos7800-hub/nvdriver/blob/da62fb6d792a222bb1c870075319f130e2a8a48f/src/nvidia/src/rmapi/channel_image.rs#L63-L95
[gp102-image]: https://github.com/randomchaos7800-hub/nvdriver/blob/da62fb6d792a222bb1c870075319f130e2a8a48f/src/nvidia/src/rmapi/channel_image.rs#L122-L154
[profiles]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/src/gpu/legacy_hal_data.rs#L328-L432
[firmware-loader]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/firmware_pack.rs#L9-L89
[acr-bundles]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/src/gpu/legacy_hal.rs#L164-L185
[acr-plan]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/src/gpu/legacy_hal.rs#L1291-L1500
[legacy-boot]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/adapter_start.rs#L2246-L2390
[legacy-acr]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/adapter_start.rs#L1705-L1866
[fecs-ops]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/src/gpu/legacy_hal.rs#L1570-L1591
[mmio-executor]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/adapter_start.rs#L1869-L1895
[legacy-fecs]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/adapter_start.rs#L2409-L2429
[legacy-activate]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/rmapi_engine.rs#L3363-L3436
[clone-context]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/rmapi_engine.rs#L2528-L2603
[gv100-ready]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/src/nvidia/kernel/rmapi_engine.rs#L1873-L1908
[gp102-boot]: https://github.com/randomchaos7800-hub/nvdriver/blob/da62fb6d792a222bb1c870075319f130e2a8a48f/src/nvidia/kernel/adapter_start.rs#L1854-L1907
[gp102-firmware]: https://github.com/randomchaos7800-hub/nvdriver/blob/da62fb6d792a222bb1c870075319f130e2a8a48f/src/nvidia/kernel/gp107_firmware.rs#L198-L225
[gp102-context]: https://github.com/randomchaos7800-hub/nvdriver/blob/da62fb6d792a222bb1c870075319f130e2a8a48f/src/nvidia/kernel/gp107_firmware.rs#L1458-L1501
[gp102-activate]: https://github.com/randomchaos7800-hub/nvdriver/blob/da62fb6d792a222bb1c870075319f130e2a8a48f/src/nvidia/kernel/rmapi_engine.rs#L2873-L2939
[published-validation]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/docs/pascal-validation-2026-12-03/README.md
[first-entry]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/docs/pascal-validation-2026-12-03/p100-pbdma-first-entry.md
[stock-sampler]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/tools/stock_ce0_sample.py
[historical-diagnostic]: https://github.com/QuixiAI/nvdriver/blob/97a67dfcc6546e33324b568733b5cafe4b7db4b0/docs/pascal-validation-2026-12-03/p100-runtime-diagnostic.patch
[pbdma-manual]: https://github.com/NVIDIA/open-gpu-doc/blob/master/manuals/volta/gv100/dev_pbdma.ref.txt#L2408-L2462
[nouveau-gp100]: https://github.com/torvalds/linux/blob/v6.8/drivers/gpu/drm/nouveau/nvkm/engine/fifo/gp100.c#L120-L138
[nouveau-gm107]: https://github.com/torvalds/linux/blob/v6.8/drivers/gpu/drm/nouveau/nvkm/engine/fifo/gm107.c#L33-L43
[nouveau-gk104]: https://github.com/torvalds/linux/blob/v6.8/drivers/gpu/drm/nouveau/nvkm/engine/fifo/gk104.c#L80-L100
