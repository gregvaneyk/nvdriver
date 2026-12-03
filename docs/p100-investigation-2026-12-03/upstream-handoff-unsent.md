# Unsent upstream handoff

This is a review draft. No upstream comment or message was posted.

UNSENT DRAFT — upstream handoff for review
Subject: GP100 context hang: preserve first PBENTRY evidence and request stock comparison

We began the P100 context audit at upstream 97a67dfcc6546e33324b568733b5cafe4b7db4b0 and rebased both development branches onto e8998a8d7e769438d670ae163ce8a2989e7d7bed, building on #382 and the reports in #141. No physical GP100 result is claimed for our changes.

The MC_SERVICE_INTERRUPTS control is already intercepted by rmapi_node.rs and dispatched to live interrupt servicing before gpu.rs returns OK. That downstream OK branch is not by itself a missing interrupt handler. The latest #141 run also hangs with AMD IOMMU passthrough and no IOMMU fault, after stock-compatible CE discovery and successful channel allocations.

We have kept two small contributions separate:
- hal/p100-capture-consistency: make first_pbentry_owned.py recheck the GPFIFO entry after reading its bounded pushbuffer prefix, reject malformed/unreadable input and incomplete reads, and record worker failures. The changed-slot false-positive reproduces on upstream. Seventeen new offline tests and four existing stock CE0 tests pass.
- hal/p100-first-fault-diag: a default-off GP100 diagnostic that preserves a bounded first PBENTRY snapshot before the existing acknowledgement. It observes state; it does not change FIFO recovery, RAMFC fields, firmware, clock policy, or interrupt acknowledgements. Physical validation remains outstanding.

We are tracking the current #332 revision separately from the older #358/#411 stack and its author's plan to port small changes onto master; #425 is closed pending working GP102 contexts. We will not duplicate #388's DMA/cache work. The final base includes #419's existing strict EDU fixture correction, which resolved the exact stale assertion seen in our earlier software-emulation run. The independent GP102 result on #411 is useful comparison evidence, but not GP100 validation.

Could someone share an existing stock NVIDIA 580.178.04 capture from a PCIe P100 that successfully creates its first primary context? The most useful comparison would include the exact GPU/VBIOS, driver/userspace and kernel versions; the context-creation ioctl sequence; and any already recorded matching channel/RAMFC and PBDMA state (GP_BASE, GP_GET/PUT/FETCH, PB_GET/FETCH, target and parser/header state), with the GPFIFO entry and bounded process-owned pushbuffer bytes if available. Please preserve timestamps and distinguish observations made at different execution points.

Existing captures are sufficient for this request. We are seeking evidence for the next comparison, not asking anyone to install our branch or change a working system. In particular, matching CPU mappings and register ranges cannot establish what the GPU fetched or retired.

The P100 report on #388 at d3a6cb7 also retained the 120-second context hang (118 service polls), so that tested revision's DMA/cache changes alone did not resolve it. We distinguish that negative result from the latest rebased #388 head.

The remaining question is which GP100 channel/parser/context setup first differs from stock. We would like to compare that evidence before proposing any register or scheduling correction.
