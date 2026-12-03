//! Bounded, read-only evidence for the first GP100 PBDMA PBENTRY seen by the
//! runtime acknowledgement helper. This is a diagnostic, not fault recovery.
//!
//! Offsets come from the existing P100 captures in `tools/stock_ce0_sample.py`
//! and `docs/pascal-validation-2026-12-03/p100-runtime-diagnostic.patch`.
//! No GP107/Volta RAMFC values are used to program GP100 hardware here.
use core::sync::atomic::{AtomicBool, AtomicU32, Ordering};

pub const PBENTRY: u32 = 0x0004_0000;
/// Bound inherited from the existing live acknowledgement loop; this is not a
/// claim that a P100 implements fourteen PBDMAs. Only an asserted unit is read.
pub const MAX_PBDMAS: u32 = 14;
pub const NOTE_BASE: u32 = 0x5031_0000;
pub const WORD_NOTE_BASE: u32 = NOTE_BASE + 0x20;
pub const WORD_COUNT: usize = 25;

/// Relative PBDMA offsets, except indices 19..=22 which are absolute BAR0.
/// The first INTR0 value is the caller's pre-ack read, not a new MMIO read.
pub const OFFSETS: [u32; WORD_COUNT] = [
    0x108, 0x120, 0x148, 0x000, 0x014, 0x048, 0x04c, 0x050, 0x018, 0x01c, 0x054, 0x058, 0x084,
    0x088, 0x118, 0x094, 0x0ac, 0x100, 0x10c, 0x2100, 0x25a0, 0x259c, 0x10_0e60, 0x120, 0x108,
];

fn readable(value: u32) -> bool {
    value != u32::MAX && value >> 20 != 0xbad
}

/// Per-LiveEngine budget, reset only when that engine is activated. An attempted
/// snapshot consumes the budget even if individual reads fail. Repeated controls
/// or faults therefore cannot produce an unbounded stream of logs or MMIO reads.
pub struct FirstFault {
    claimed: AtomicBool,
    service_passes: AtomicU32,
}

impl Default for FirstFault {
    fn default() -> Self {
        Self::new()
    }
}

impl FirstFault {
    pub const fn new() -> Self {
        Self {
            claimed: AtomicBool::new(false),
            service_passes: AtomicU32::new(0),
        }
    }

    pub fn reset(&mut self) {
        *self.claimed.get_mut() = false;
        *self.service_passes.get_mut() = 0;
    }

    /// Counts passes through this engine's service_interrupts, not targeted RM
    /// calls: one MC_SERVICE_INTERRUPTS currently services every active engine.
    pub fn service_pass(&self) {
        let _ = self
            .service_passes
            .try_update(Ordering::Relaxed, Ordering::Relaxed, |value| {
                Some(value.saturating_add(1))
            });
    }

    /// The interface intentionally provides no MMIO writer. Call only from the
    /// opted-in, active GP100 path, before its existing INTR0 acknowledgement.
    pub fn capture(
        &self,
        unit: u32,
        intr0: u32,
        mut read: impl FnMut(u32) -> Result<u32, ()>,
    ) -> Option<Snapshot> {
        if unit >= MAX_PBDMAS || !readable(intr0) || intr0 & PBENTRY == 0 {
            return None;
        }
        if self
            .claimed
            .compare_exchange(false, true, Ordering::Relaxed, Ordering::Relaxed)
            .is_err()
        {
            return None;
        }
        let base = 0x4_0000 + unit * 0x2000;
        let mut unavailable = 0;
        let words = core::array::from_fn(|index| {
            let result = if index == 0 {
                Ok(intr0)
            } else {
                let offset = OFFSETS[index];
                read(if (19..=22).contains(&index) {
                    offset
                } else {
                    base + offset
                })
            };
            let value = match result {
                Ok(value) => value,
                Err(()) => {
                    unavailable |= 1 << index;
                    u32::MAX
                }
            };
            if !readable(value) {
                unavailable |= 1 << index;
            }
            value
        });
        Some(Snapshot {
            unit,
            service_passes: self.service_passes.load(Ordering::Relaxed),
            unavailable,
            words,
        })
    }
}

pub struct Snapshot {
    pub unit: u32,
    pub service_passes: u32,
    /// One bit per word: failed MMIO call, all ones, or a known 0xbad... value.
    /// Raw sentinel values are retained; a failed call is represented by all ones.
    pub unavailable: u32,
    pub words: [u32; WORD_COUNT],
}

impl Snapshot {
    /// Matching channel and interrupt anchors are necessary, not sufficient, for
    /// a coherent snapshot. The other registers can still change between reads.
    pub fn anchors_match(&self) -> bool {
        const ANCHORS: u32 = (1 << 0) | (1 << 1) | (1 << 23) | (1 << 24);
        self.unavailable & ANCHORS == 0
            && self.words[0] == self.words[24]
            && self.words[1] == self.words[23]
    }

    /// Emit only after all reads finish. Exactly 30 existing bringup-note calls
    /// per attempted capture, including unsuccessful/non-atomic captures.
    pub fn notes(&self, gpu_id: u32, mut emit: impl FnMut(u32, u32)) {
        emit(NOTE_BASE, gpu_id);
        emit(NOTE_BASE + 1, self.unit);
        emit(NOTE_BASE + 2, self.service_passes);
        emit(NOTE_BASE + 3, self.unavailable);
        emit(NOTE_BASE + 4, u32::from(self.anchors_match()));
        for (index, value) in self.words.iter().copied().enumerate() {
            emit(WORD_NOTE_BASE + index as u32, value);
        }
    }
}

#[cfg(test)]
mod tests {
    extern crate std;
    use super::*;
    use std::sync::Arc;
    use std::vec::Vec;

    fn fixture(offset: u32) -> Result<u32, ()> {
        Ok(if offset == 0x4_0108 { PBENTRY } else { 0 })
    }

    #[test]
    fn rejected_candidates_do_not_read_or_consume_budget() {
        let budget = FirstFault::new();
        for (unit, intr0) in [
            (0, 0),
            (0, 1),
            (0, u32::MAX),
            (0, 0xbad4_0000),
            (14, PBENTRY),
        ] {
            assert!(budget
                .capture(unit, intr0, |_| panic!("unexpected read"))
                .is_none());
        }
        assert!(budget.capture(0, PBENTRY, fixture).is_some());
    }

    #[test]
    fn snapshot_has_bounded_addressed_reads_then_bounded_notes() {
        let budget = FirstFault::new();
        let unit = 3;
        let base = 0x4_0000 + unit * 0x2000;
        let mut reads = Vec::new();
        let sample = budget
            .capture(unit, PBENTRY, |offset| {
                reads.push(offset);
                Ok(if offset == base + 0x108 {
                    PBENTRY
                } else {
                    offset
                })
            })
            .unwrap();
        let expected: Vec<_> = OFFSETS
            .iter()
            .enumerate()
            .skip(1)
            .map(|(index, offset)| {
                if (19..=22).contains(&index) {
                    *offset
                } else {
                    base + offset
                }
            })
            .collect();
        assert_eq!(reads, expected);
        assert_eq!(reads.len(), 24);
        assert!(sample.anchors_match());
        assert_eq!(sample.unavailable, 0);
        let mut notes = Vec::new();
        sample.notes(17, |code, value| notes.push((code, value)));
        assert_eq!(notes.len(), 30);
        assert_eq!(notes[0], (NOTE_BASE, 17));
        assert_eq!(notes[1], (NOTE_BASE + 1, unit));
        assert_eq!(notes[4], (NOTE_BASE + 4, 1));
        assert_eq!(notes[5], (WORD_NOTE_BASE, PBENTRY));
        assert_eq!(notes[29], (WORD_NOTE_BASE + 24, PBENTRY));
        assert!(budget
            .capture(unit, PBENTRY, |_| panic!("budget exhausted"))
            .is_none());
    }

    #[test]
    fn failed_and_encoded_unavailable_reads_are_preserved_without_retry() {
        let budget = FirstFault::new();
        let sample = budget
            .capture(0, PBENTRY, |offset| match offset {
                0x4_0148 => Err(()),
                0x4_0084 => Ok(0xbadf_1000),
                0x4_0054 => Ok(u32::MAX),
                _ => fixture(offset),
            })
            .unwrap();
        assert_eq!(sample.unavailable, (1 << 2) | (1 << 10) | (1 << 12));
        assert_eq!(sample.words[2], u32::MAX);
        assert_eq!(sample.words[12], 0xbadf_1000);
        assert!(sample.anchors_match());
        assert!(budget.capture(0, PBENTRY, |_| panic!("no retry")).is_none());
    }

    #[test]
    fn changed_channel_or_interrupt_does_not_claim_matching_anchors() {
        for change_channel in [false, true] {
            let budget = FirstFault::new();
            let mut channel_reads = 0;
            let sample = budget
                .capture(0, PBENTRY, |offset| {
                    if offset == 0x4_0120 {
                        channel_reads += 1;
                        Ok(if change_channel { channel_reads } else { 0 })
                    } else if offset == 0x4_0108 {
                        Ok(if change_channel { PBENTRY } else { 0 })
                    } else {
                        Ok(0)
                    }
                })
                .unwrap();
            assert!(!sample.anchors_match());
        }
    }

    #[test]
    fn unavailable_anchors_never_match_even_when_both_sentinels_match() {
        let sample = FirstFault::new()
            .capture(0, PBENTRY, |offset| {
                if offset == 0x4_0120 {
                    Ok(u32::MAX)
                } else {
                    fixture(offset)
                }
            })
            .unwrap();
        assert_eq!(sample.words[1], sample.words[23]);
        assert!(!sample.anchors_match());
    }

    #[test]
    fn engine_budgets_are_independent_and_reset_at_activation() {
        let mut first = FirstFault::new();
        let second = FirstFault::new();
        first.service_pass();
        first.service_pass();
        assert_eq!(
            first.capture(0, PBENTRY, fixture).unwrap().service_passes,
            2
        );
        assert_eq!(
            second.capture(0, PBENTRY, fixture).unwrap().service_passes,
            0
        );
        first.reset();
        assert_eq!(
            first.capture(0, PBENTRY, fixture).unwrap().service_passes,
            0
        );
    }

    #[test]
    fn service_counter_saturates() {
        let budget = FirstFault::new();
        budget.service_passes.store(u32::MAX, Ordering::Relaxed);
        budget.service_pass();
        assert_eq!(
            budget.capture(0, PBENTRY, fixture).unwrap().service_passes,
            u32::MAX
        );
    }

    #[test]
    fn concurrent_attempts_produce_one_snapshot() {
        let budget = Arc::new(FirstFault::new());
        let threads: Vec<_> = (0..8)
            .map(|_| {
                let budget = Arc::clone(&budget);
                std::thread::spawn(move || budget.capture(0, PBENTRY, fixture).is_some())
            })
            .collect();
        let winners = threads
            .into_iter()
            .map(|thread| usize::from(thread.join().unwrap()))
            .sum::<usize>();
        assert_eq!(winners, 1);
    }
}
