# Tesla P100 CUDA context investigation — 3 December 2026

The investigation found concrete channel-image differences and incomplete
firmware/graphics readiness checks, and produced two independent development
branches. It has **not demonstrated a working P100 CUDA context**.

- [Source audit](source-audit.md): pinned call paths, GP100/GP107/GP102 comparison,
  readiness gaps, evidence categories, and first-fault interpretation.
- [Development and validation](validation.md): branch scope, reproducible
  software checks, exact CI revisions, and outstanding gates.
- [Hardware plan](hardware-plan.md): staged testing on a disposable test system,
  the diagnostic option, log decoder, and acceptance criteria.
- [Unsent upstream handoff](upstream-handoff-unsent.md): a concrete draft
  requesting existing stock GP100 evidence and coordinating with current work.

## Contributions

| Branch | Purpose | Current evidence boundary |
| --- | --- | --- |
| [`hal/p100-capture-consistency`](https://github.com/gregvaneyk/nvdriver/tree/hal/p100-capture-consistency) | Fix a reproducible race and malformed-input handling in the first-PBENTRY evidence tool | Offline regression-tested; does not change the kernel driver |
| [`hal/p100-first-fault-diag`](https://github.com/gregvaneyk/nvdriver/tree/hal/p100-first-fault-diag) | Add an opt-in bounded GP100 snapshot before acknowledgement, plus a strict offline decoder | Host tests, production static gates and both emulated EDU guests pass; physical P100 behavior outstanding |

Both final development branches start from upstream
`e8998a8d7e769438d670ae163ce8a2989e7d7bed`. The initial source audit and earlier
CI attempts used `97a67dfcc6546e33324b568733b5cafe4b7db4b0`.
Neither has been merged into the fork's default branch or upstream.

Final CI is successful for both tested code revisions:
[`b2151933`, diagnostic](https://github.com/gregvaneyk/nvdriver/actions/runs/47123804773)
and [`fbaeb427`, capture](https://github.com/gregvaneyk/nvdriver/actions/runs/47123902876).
The [validation record](validation.md#final-software-results) distinguishes
executed checks, retained skips, the earlier failures and the physical GPU gap.

## Upstream coordination snapshot

Read-only refresh: **3 December 2026, 16:08 SAST / 14:08 UTC**, with a later
**16:16 SAST / 14:16 UTC** check of #388. Upstream master advanced by 13 commits
to the final integration base. The #332, #358 and #411 heads remained unchanged;
#425 closed without merging, and #388 subsequently rebased onto the same base.

| Work | Head / state | Development decision |
| --- | --- | --- |
| [#332 — GP107 runtime](https://github.com/QuixiAI/nvdriver/pull/332) | `908b3b89c44317e0c3d306e31fad388c2ea37e42`, open | Coordinate signed-runtime and ownership work here; current base for comparison |
| [#358 — GP104/GP106](https://github.com/QuixiAI/nvdriver/pull/358) | `38e29d9fef9b89203b972c561431a4137b97424e`, draft | Older stack; keep its revision distinct |
| [#411 — GP102](https://github.com/QuixiAI/nvdriver/pull/411) | `da62fb6d792a222bb1c870075319f130e2a8a48f`, draft | Useful execution comparison; GP100 is excluded |
| [#425 — GP102 boost](https://github.com/QuixiAI/nvdriver/pull/425) | `229cce872ed77c9bbeb2f5415cab19d83166946f`, closed/unmerged | Author plans to resubmit after GP102 contexts work on master |
| [#388 — DMA/cache attributes](https://github.com/QuixiAI/nvdriver/pull/388) | `6a0253216b309e70966a154ab8be35ab4df67ea1`, open | Avoid duplicating this work; an earlier P100 run at `d3a6cb7` still hung, not a result for the latest head |
| [#382 — Pascal mapping/CE work](https://github.com/QuixiAI/nvdriver/pull/382) | Merged as `23db150755ebfcadb52f4cab0256f51d3b937aff` | Already included; no duplicate implementation |

No duplicate of the capture consistency fix or bounded GP100 first-fault hook
was found in the inspected active PRs. The diagnostic touches `LiveEngine` and
kernel glue also changed by #332 and its older stacks; future integration will
require deliberate reconciliation and a new test run.

### Upstream changes included by the final rebase

- [#419](https://github.com/QuixiAI/nvdriver/pull/419), by ChrisMythos, corrects
  the exact stale EDU assertion encountered during our TCG run. Class `0x9096`
  now constructs, so the unsupported-class probe uses `0xa0e0` and still
  requires status `0x56`. All 457 RM API assertions and the strict gate remain.
  The original fix is `ec1b15e`, merged as `3d89891`; this is upstream's work.
- [#427](https://github.com/QuixiAI/nvdriver/pull/427) allows GP102 internal
  USERD offset zero, honors FIFO mapping flags and preserves channel flags.
  The GP100/GP104 BAR1-pool ownership guard remains. Some flag handling is
  shared, which is one reason the rebased branches are tested again.
- [#387](https://github.com/QuixiAI/nvdriver/pull/387) adds per-directory UVM
  child indexes and three core tests without changing GPU-visible PTE/PDE
  encodings. Its kernel UVM glue is compiled in the production module but is
  not included in the EDU guest, so an EDU pass cannot validate that glue's
  runtime behavior.
- [#404](https://github.com/QuixiAI/nvdriver/pull/404) preserves existing memory
  control descriptors during regeneration; [#426](https://github.com/QuixiAI/nvdriver/pull/426)
  handles a missing stock version file in the first-open tool; #410 updates
  handoff documentation. No first-open hardware tool was run here.

The audited P100 interrupt/FIFO/firmware implementation files are unchanged
between the two upstream bases. The shared mapping and UVM changes above are
recorded separately from those source findings.

The [#411 author's current plan](https://github.com/QuixiAI/nvdriver/pull/411#issuecomment-7380913059)
is to move GP102 support onto master through small PRs, with #427 first and copy
class exposure next. The old stack remains a working comparison reference.
The reported #427 hardware run passes mapping and next refuses `0xc0b5`
allocation; it does not establish full context creation on master.

The latest [P100 follow-up in #141](https://github.com/QuixiAI/nvdriver/issues/141)
still reports a 120-second context-retention timeout after #382, with 119
interrupt-service calls, AMD IOMMU passthrough, and no reported IOMMU fault or
oops. Stock completed the same probe in about 0.2 seconds. This weakens a claim
that disabling translated IOMMU mappings alone resolves the remaining hang;
it does not eliminate GPU address-space, cache or resource-lifetime faults.

A [P100 test of #388 at `d3a6cb7`](https://github.com/QuixiAI/nvdriver/pull/388#issuecomment-7375622386)
also reported the same 120-second context timeout, with 118 interrupt-service
polls and no IOMMU fault or Xid, using the same host and 580.178.04 userspace.
This earlier report was found during the final coordination check. It is
negative physical evidence for that tested revision and weakens the idea that
its DMA/cache changes alone resolve the hang. It does not test the latest
rebased head or eliminate every coherency/lifetime hypothesis.

A new [independent #411 run](https://github.com/QuixiAI/nvdriver/pull/411#issuecomment-7380114905)
reported matching stock hashes for a 64 MiB transfer and a 1,048,576-element PTX
vector addition on a second GTX 1080 Ti. Its userspace was **580.196.07**, and
stock had already initialized the GPU in the same boot. The author did not test
cold-start replacement initialization, concurrent workloads, llama.cpp, or long
runs. Context creation was approximately 8.5 seconds versus 0.17 seconds under
stock. These are attributed GP102 observations, not new GP100 results.

No Proxmox or production host was accessed or modified. All new execution in
this investigation took place in the workspace or disposable GitHub CI runners.
