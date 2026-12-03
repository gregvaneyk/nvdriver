# P100 PBENTRY capture consistency

This branch fixes the quality of captured evidence. It does not fix CUDA
context creation or establish what the GPU fetched or executed.

## Reproduced defect

At upstream `97a67dfcc6546e33324b568733b5cafe4b7db4b0`,
`tools/first_pbentry_owned.py` reads a GPFIFO entry and then a bounded prefix of
the referenced pushbuffer without checking the entry again. A producer can
reuse that entry between the two reads. The tool can then publish a pushbuffer
prefix with no evidence that its reference stayed stable during the capture.
`tools/stock_ce0_owned.py` already has the entry recheck.

The fix applies the same consistency requirement to the first-PBENTRY tool:
read the entry, read at most 32 pushbuffer bytes, and reread the entry. If the
entry changed, retain the initial entry words as raw observations, record
`unavailable`, and omit `push_words`. A matching reread is only a consistency
check: it does not rule out an ABA change, a concurrent pushbuffer mutation,
an MMIO sampling race, or a GPU cache/coherency failure.

## Other evidence-quality corrections

- Reject non-u32, all-ones and known `0xbad...` MMIO values before masking
  address bits. Ambiguous address-like values are unavailable evidence.
- Reuse the existing stock capture tool's bounded ring-size contract.
- Reject empty or overflowing 40-bit pushbuffer ranges, out-of-range sampled
  pointers, and incomplete GPFIFO or pushbuffer reads.
- Turn malformed JSON shapes, invalid unit labels, truncated input, and worker
  read failures into an explicit JSON result instead of a silent thread failure.
- Preserve the existing process-owned VMA checks and maximum of two sampled
  units. This change neither opens a GPU device nor changes its mappings.

## Software validation

The 17 new test methods in `tests/offline/test_first_pbentry_owned.py` pass.
The same test methods against the original tool produce 53 failed assertions
and 38 errors across subtests. These counts are not 91 independent test cases.
The four existing stock CE0 capture tests also pass.

The branch's substantive code was validated at
[`acef43cde5be1904f56daef16e557f8d09906ca7`](https://github.com/gregvaneyk/nvdriver/commit/acef43cde5be1904f56daef16e557f8d09906ca7)
in [Actions run 47119072054](https://github.com/gregvaneyk/nvdriver/actions/runs/47119072054):

- Workspace Clippy with warnings denied: pass.
- Rust workspace: 1,303 passed, zero failed, 150 ignored.
- New capture regressions: 17 passed.
- Offline kernel-gate, archive and symbol fixtures: 31 passed.
- Pascal probe compilation with `-Werror -fanalyzer`, and its device-free
  self-test: pass.
- Linux 6.8.0-151-generic module compilation, production static gate, and
  native code-generation audit: pass. IBT enforcement was disabled by the
  selected kernel configuration; that run does not validate the IBT rule.

The later documentation/comment-only commit does not change executable code.
No physical GPU, CUDA context, DMA visibility or production installation was
tested. The capture regression tests use injected readers, streams and fixtures.

## Reproduce the focused software checks

From this branch, with Python 3 available:

```sh
python3 tests/offline/test_first_pbentry_owned.py
python3 tests/offline/test_stock_ce0_owned.py
```

The full fork-only workflow is `.github/workflows/p100-offline.yml`. It uses
disposable GitHub runners and does not install or load the built GPU module.

The next hardware investigation should pair these consistency checks with the
separate default-off first-fault diagnostic branch. Review and test any combined
tree explicitly; the two development branches remain independent.
