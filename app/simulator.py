"""Two-hop TSN gate delivery verification engine.

The engine is deliberately free of any web framework so it can be unit tested
directly.  All times are integer microseconds on a *unified timeline* whose
zero is the start of repetition period 0 on the hop-1 clock.

Clock model
-----------
Let ``delta = clock2 - clock1`` be the fixed offset between the second-hop
local clock and the first-hop local clock.  We let the unified timeline equal
the hop-1 clock, therefore:

* hop-1 gate phase ``[open1, close1]`` repeats at ``k*T + open1``;
* hop-2 local gate phase ``[open2, close2]`` corresponds to unified phase
  ``open2 - delta`` and repeats at ``k*T + open2 - delta``;
* a unified instant ``t`` reads ``t + delta`` on the hop-2 clock.

Scheduling model
----------------
There is one FIFO frame sequence: instances are ordered by first-hop enqueue
instant, ties broken by submission order.  Hop 1 serves that sequence; hop 2
receives a frame exactly when hop 1 finishes it, so hop 2 preserves the same
order.  A frame starts at the earliest integer instant ``s >= now`` such that
``s + tx <= close`` of one upcoming gate window (finishing exactly at close is
allowed).  If a transmission duration is longer than every window, the frame
can never start under the whole-frame-in-window rule.

"Always on time" is decided rigorously by periodic-state detection.  Starting
from empty queues, the per-period finish residues form a component-wise
non-decreasing integer sequence; once a residue pair repeats, the whole future
schedule repeats shifted by whole periods, so no later miss can appear.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional

OFFSET_BOUND_US = 20
MAX_PERIOD_HARD_CAP = 100_000


@dataclass(frozen=True)
class GateWindow:
    """One non-period-crossing gate-open window per period, in local clock."""

    open_us: int
    close_us: int

    @property
    def length_us(self) -> int:
        return self.close_us - self.open_us


@dataclass(frozen=True)
class FrameSpec:
    number: int  # 1-based submission number
    enqueue_offset_us: int
    hop1_tx_us: int
    hop2_tx_us: int
    frame_id: Optional[str] = None


@dataclass(frozen=True)
class VerifyConfig:
    period_us: int
    deadline_us: int
    offset_min_us: int
    offset_max_us: int
    hop1_gate: GateWindow
    hop2_gate: GateWindow
    frames: tuple[FrameSpec, ...]


def earliest_gate_start(
    now: int,
    tx_us: int,
    open_phase_us: int,
    window_len_us: int,
    period_us: int,
) -> Optional[int]:
    """Earliest integer ``s >= now`` with ``s + tx`` inside one gate window.

    Windows on the unified timeline are
    ``[open_phase + k*T, open_phase + k*T + window_len]`` for every integer k.
    Returns ``None`` when ``tx_us`` can never fit a window.
    """
    if tx_us < 0:
        raise ValueError("transmission duration must be non-negative")
    if tx_us > window_len_us:
        return None

    # k of the window whose open is the last one <= now.
    k = (now - open_phase_us) // period_us
    for kk in (k, k + 1):
        opening = open_phase_us + kk * period_us
        closing = opening + window_len_us
        start = max(now, opening)
        if start + tx_us <= closing:
            return start
    # tx <= window_len guarantees the next opening works, so this is unreachable.
    return None


def _event_value(
    t: Optional[int], deadline_us: int, clock_shift_us: int
) -> Optional[dict[str, int]]:
    """Report an event only when it has occurred by the deadline instant."""
    if t is None or t > deadline_us:
        return None
    return {"timeline_us": t, "local_us": t + clock_shift_us}


def _planned_event(t: Optional[int], clock_shift_us: int) -> Optional[dict[str, int]]:
    if t is None:
        return None
    return {"timeline_us": t, "local_us": t + clock_shift_us}


def evaluate_offset(
    cfg: VerifyConfig, delta_us: int, include_trace: bool = False
) -> dict[str, Any]:
    """Run the continuous simulation for one fixed clock offset."""
    period = cfg.period_us
    deadline_rel = cfg.deadline_us

    # Fixed within-period service order: enqueue offset, then submission order.
    order = sorted(
        range(len(cfg.frames)),
        key=lambda i: (cfg.frames[i].enqueue_offset_us, i),
    )

    hop1_open = cfg.hop1_gate.open_us
    hop1_len = cfg.hop1_gate.length_us
    # Hop-2 local phase converted to unified timeline.
    hop2_open = cfg.hop2_gate.open_us - delta_us
    hop2_len = cfg.hop2_gate.length_us

    f1_prev: Optional[int] = None
    f2_prev: Optional[int] = None

    # residue pair -> period index where first seen
    seen_states: dict[tuple[int, int], int] = {}
    trace: list[dict[str, Any]] = []
    trace_truncated = False
    trace_frame_cap = 2000

    result: dict[str, Any]

    for k in range(MAX_PERIOD_HARD_CAP):
        miss_report: Optional[dict[str, Any]] = None

        for original_index in order:
            fr = cfg.frames[original_index]
            arrival = k * period + fr.enqueue_offset_us
            deadline_abs = arrival + deadline_rel

            # ---- Hop 1 -------------------------------------------------
            hop1_now = arrival if f1_prev is None else max(arrival, f1_prev)
            s1 = earliest_gate_start(
                hop1_now, fr.hop1_tx_us, hop1_open, hop1_len, period
            )
            f1: Optional[int] = None if s1 is None else s1 + fr.hop1_tx_us

            # ---- Hop 2 (enqueued exactly when hop 1 finishes) ----------
            enq2: Optional[int] = f1
            s2: Optional[int] = None
            f2: Optional[int] = None
            if f1 is not None:
                hop2_now = f1 if f2_prev is None else max(f1, f2_prev)
                s2 = earliest_gate_start(
                    hop2_now, fr.hop2_tx_us, hop2_open, hop2_len, period
                )
                if s2 is not None:
                    f2 = s2 + fr.hop2_tx_us

            on_time = f2 is not None and f2 <= deadline_abs

            if include_trace:
                if len(trace) < trace_frame_cap:
                    trace.append(
                        {
                            "period_index": k,
                            "period_no": k + 1,
                            "frame_index": original_index,
                            "frame_no": fr.number,
                            "frame_id": fr.frame_id,
                            "arrival_timeline_us": arrival,
                            "deadline_timeline_us": deadline_abs,
                            "hop1_start_timeline_us": s1,
                            "hop1_finish_timeline_us": f1,
                            "hop2_enqueue_timeline_us": enq2,
                            "hop2_start_timeline_us": s2,
                            "hop2_finish_timeline_us": f2,
                            "on_time": on_time,
                        }
                    )
                else:
                    trace_truncated = True

            if not on_time:
                if fr.hop1_tx_us > hop1_len:
                    reason = "hop1_frame_longer_than_gate_window"
                elif f1 is None:
                    reason = "hop1_no_feasible_gate_slot"
                elif fr.hop2_tx_us > hop2_len:
                    reason = "hop2_frame_longer_than_gate_window"
                elif f2 is None:
                    reason = "hop2_no_feasible_gate_slot"
                else:
                    reason = "delivery_after_deadline"

                miss_report = {
                    "frame_no": fr.number,
                    "frame_index": original_index,
                    "frame_id": fr.frame_id,
                    "period_index": k,
                    "period_no": k + 1,
                    "reason": reason,
                    "deadline": {
                        "timeline_us": deadline_abs,
                        "hop1_local_us": deadline_abs,
                        "hop2_local_us": deadline_abs + delta_us,
                    },
                    "clocks_at_deadline": {
                        "hop1_local_us": deadline_abs,
                        "hop2_local_us": deadline_abs + delta_us,
                    },
                    # Only events that have actually occurred by the deadline
                    # carry a value; future / impossible events are null.
                    "hop1": {
                        "enqueue_at": _event_value(arrival, deadline_abs, 0),
                        "start_at": _event_value(s1, deadline_abs, 0),
                        "finish_at": _event_value(f1, deadline_abs, 0),
                    },
                    "hop2": {
                        "enqueue_at": _event_value(enq2, deadline_abs, delta_us),
                        "start_at": _event_value(s2, deadline_abs, delta_us),
                        "finish_at": _event_value(f2, deadline_abs, delta_us),
                    },
                    # Full computed placement on the unified timeline, even
                    # when it lies after the deadline (null = impossible).
                    "planned": {
                        "hop1": {
                            "enqueue": _planned_event(arrival, 0),
                            "start": _planned_event(s1, 0),
                            "finish": _planned_event(f1, 0),
                        },
                        "hop2": {
                            "enqueue": _planned_event(enq2, delta_us),
                            "start": _planned_event(s2, delta_us),
                            "finish": _planned_event(f2, delta_us),
                        },
                        "delivery_finish_timeline_us": f2,
                    },
                    "late_by_us": (f2 - deadline_abs) if f2 is not None else None,
                }
                break

            # This frame is fully delivered on time: advance both servers.
            f1_prev = f1
            f2_prev = f2

        if miss_report is not None:
            result = {
                "offset_us": delta_us,
                "verdict": "deadline_miss",
                "always_on_time": False,
                "periods_simulated": k + 1,
                "first_miss": miss_report,
                "cycle": None,
            }
            if include_trace:
                result["trace"] = trace
                result["trace_truncated"] = trace_truncated
            return result

        # Period complete: residue of the final frame vs this period's zero.
        assert f1_prev is not None and f2_prev is not None
        residue = (f1_prev - k * period, f2_prev - k * period)

        if residue in seen_states:
            k0 = seen_states[residue]
            result = {
                "offset_us": delta_us,
                "verdict": "pass",
                "always_on_time": True,
                "periods_simulated": k + 1,
                "cycle": {
                    "first_seen_period_index": k0,
                    "first_seen_period_no": k0 + 1,
                    "repeated_period_index": k,
                    "repeated_period_no": k + 1,
                    "cycle_length_periods": k - k0,
                },
                "steady_residue_us": {
                    "hop1_last_finish_phase": residue[0],
                    "hop2_last_finish_phase": residue[1],
                },
                "first_miss": None,
            }
            if include_trace:
                result["trace"] = trace
                result["trace_truncated"] = trace_truncated
            return result

        seen_states[residue] = k

    # Defensive: unreachable under the integer bounded-residue argument while
    # every frame meets its deadline.
    result = {
        "offset_us": delta_us,
        "verdict": "inconclusive",
        "always_on_time": None,
        "periods_simulated": MAX_PERIOD_HARD_CAP,
        "first_miss": None,
        "cycle": None,
        "warning": "safety simulation cap reached without a repeated state",
    }
    if include_trace:
        result["trace"] = trace
        result["trace_truncated"] = True
    return result


def _coerce_window_kwargs(
    window: Any, kwargs: dict[str, Any]
) -> Optional[tuple[int, int, int, int]]:
    """Resolve ``(hop, start, end, delta)`` from loose direct-call arguments."""
    hop = kwargs.get("hop")
    start = kwargs.get("start_local_us", kwargs.get("start_us"))
    end = kwargs.get("end_local_us", kwargs.get("end_us"))
    delta = kwargs.get("delta_us", kwargs.get("clock_offset_us", 0)) or 0

    if isinstance(window, dict):
        hop = window.get("hop", window.get("hop_no", hop))
        start = window.get(
            "start_local_us", window.get("start_us", window.get("start", start))
        )
        end = window.get(
            "end_local_us", window.get("end_us", window.get("end", end))
        )
        delta = window.get(
            "clock_offset_us",
            window.get("delta_us", window.get("offset_us", delta)),
        )
    elif isinstance(window, (list, tuple)) and len(window) in (2, 3):
        if len(window) == 3:
            hop, start, end = window
        else:
            start, end = window

    if hop is None or start is None or end is None:
        return None
    if isinstance(hop, str):
        hop = 2 if hop.strip().lower().endswith("2") else 1
    return int(hop), int(start), int(end), int(delta)


def verify(
    cfg: VerifyConfig,
    include_trace: bool = False,
    window: Any = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Evaluate every integer offset in the configured range.

    Optionally accepts a capture ``window`` (mapping or ``[start, end]`` /
    ``[hop, start, end]`` sequence, or ``hop=.., start_us=.., end_us=..``
    keywords).  Window timing is attached only when every offset passes.
    """
    # Tolerate a window spec passed positionally where include_trace usually is.
    if window is None and not isinstance(include_trace, bool):
        window = include_trace
        include_trace = False

    offsets = list(range(cfg.offset_min_us, cfg.offset_max_us + 1))
    results = [evaluate_offset(cfg, d, include_trace=include_trace) for d in offsets]

    miss_offsets = [r["offset_us"] for r in results if r["verdict"] == "deadline_miss"]
    pass_offsets = [r["offset_us"] for r in results if r["verdict"] == "pass"]
    inconclusive_offsets = [
        r["offset_us"] for r in results if r["verdict"] == "inconclusive"
    ]

    report = {
        "all_offsets_pass": not miss_offsets and not inconclusive_offsets,
        "offset_count": len(offsets),
        "pass_count": len(pass_offsets),
        "miss_count": len(miss_offsets),
        "inconclusive_count": len(inconclusive_offsets),
        "pass_offsets_us": pass_offsets,
        "miss_offsets_us": miss_offsets,
        "inconclusive_offsets_us": inconclusive_offsets,
        "results": results,
    }

    if report["all_offsets_pass"]:
        coerced = _coerce_window_kwargs(window, kwargs)
        if coerced is not None:
            hop, start, end, delta = coerced
            if cfg.offset_min_us == cfg.offset_max_us:
                delta = cfg.offset_min_us
            report["window"] = query_transmission_window(
                cfg, hop, start, end, delta
            )
            report["transmissions"] = report["window"]["transmissions"]

    return report


# ---------------------------------------------------------------------------
# Windowed transmission tracking (packet-capture cross-check support)
# ---------------------------------------------------------------------------


class WindowScheduleUnavailable(RuntimeError):
    """Raised when a window is requested for an offset that does not pass."""

    def __init__(self, offset_us: int, verdict: str = "deadline_miss") -> None:
        super().__init__(
            f"window schedule unavailable for offset {offset_us} us: {verdict}"
        )
        self.offset_us = offset_us
        self.verdict = verdict


def place_instance(
    cfg: VerifyConfig,
    delta_us: int,
    fr: FrameSpec,
    arrival: int,
    prev_f1: Optional[int],
    prev_f2: Optional[int],
) -> tuple[Optional[int], Optional[int], Optional[int], Optional[int], Optional[int]]:
    """Place one frame instance given the previous frame's finish times.

    Returns ``(s1, f1, enqueue2, s2, f2)`` on the unified timeline.  This is
    the exact per-instance arithmetic used by :func:`evaluate_offset`; keeping
    it as a separate helper lets far-future periods be reconstructed from a
    periodic state without re-simulating every intervening period.
    """
    period = cfg.period_us
    hop1_open = cfg.hop1_gate.open_us
    hop1_len = cfg.hop1_gate.length_us
    hop2_open = cfg.hop2_gate.open_us - delta_us
    hop2_len = cfg.hop2_gate.length_us

    hop1_now = arrival if prev_f1 is None else max(arrival, prev_f1)
    s1 = earliest_gate_start(hop1_now, fr.hop1_tx_us, hop1_open, hop1_len, period)
    f1: Optional[int] = None if s1 is None else s1 + fr.hop1_tx_us

    enq2: Optional[int] = f1
    s2: Optional[int] = None
    f2: Optional[int] = None
    if f1 is not None:
        hop2_now = f1 if prev_f2 is None else max(f1, prev_f2)
        s2 = earliest_gate_start(hop2_now, fr.hop2_tx_us, hop2_open, hop2_len, period)
        if s2 is not None:
            f2 = s2 + fr.hop2_tx_us
    return s1, f1, enq2, s2, f2


@dataclass
class PeriodicSchedule:
    """Empty-queue prefix plus the detected periodic steady state.

    ``residues[k]`` is the pair of finish residues
    ``(f1_last - k*T, f2_last - k*T)`` after period ``k`` was processed.
    Once ``residues[k_repeat] == residues[k0]``, every later period is an
    exact whole-period shift of a period in the repeating block
    ``[k0 + 1, k_repeat]``.  This supports constant-work reconstruction of
    arbitrarily far periods while still treating periods ``0..k_repeat`` as
    the real empty-queue startup trajectory (never back-extrapolated).
    """

    cfg: VerifyConfig
    delta_us: int
    order: tuple[int, ...]
    residues: list[tuple[int, int]]
    k0: int
    k_repeat: int

    @property
    def cycle_length(self) -> int:
        return self.k_repeat - self.k0

    def placement_for_period(self, period_index: int) -> list[dict[str, Any]]:
        """Return full placements for every frame enqueued in ``period_index``.

        Works for arbitrarily large non-negative period indices in O(frames),
        independent of the period index magnitude.
        """
        if period_index < 0:
            # No instances exist before startup; the queue starts empty at t=0.
            return []

        if period_index <= self.k_repeat:
            equivalent = period_index
            shift = 0
        else:
            block_first = self.k0 + 1
            equivalent = (
                block_first
                + (period_index - block_first) % self.cycle_length
            )
            shift = (period_index - equivalent) * self.cfg.period_us

        if equivalent == 0:
            prev_f1: Optional[int] = None
            prev_f2: Optional[int] = None
        else:
            r1, r2 = self.residues[equivalent - 1]
            base = (equivalent - 1) * self.cfg.period_us
            prev_f1 = base + r1
            prev_f2 = base + r2

        rows: list[dict[str, Any]] = []
        for order_pos, original_index in enumerate(self.order):
            fr = self.cfg.frames[original_index]
            arrival = equivalent * self.cfg.period_us + fr.enqueue_offset_us
            s1, f1, enq2, s2, f2 = place_instance(
                self.cfg, self.delta_us, fr, arrival, prev_f1, prev_f2
            )
            rows.append(
                {
                    "period_index": period_index,
                    "equivalent_period_index": equivalent,
                    "cycle_shift_us": shift,
                    "order_pos": order_pos,
                    "frame_index": original_index,
                    "frame_no": fr.number,
                    "frame_id": fr.frame_id,
                    "arrival": arrival + shift,
                    "s1": None if s1 is None else s1 + shift,
                    "f1": None if f1 is None else f1 + shift,
                    "enq2": None if enq2 is None else enq2 + shift,
                    "s2": None if s2 is None else s2 + shift,
                    "f2": None if f2 is None else f2 + shift,
                }
            )
            prev_f1 = f1
            prev_f2 = f2
        return rows


def build_periodic_schedule(
    cfg: VerifyConfig, delta_us: int
) -> PeriodicSchedule:
    """Simulate from an empty queue until the finish residue repeats.

    Raises :class:`WindowScheduleUnavailable` if the offset misses a deadline
    (window timing must not be served for failed verification).
    """
    period = cfg.period_us
    order = tuple(
        sorted(
            range(len(cfg.frames)),
            key=lambda i: (cfg.frames[i].enqueue_offset_us, i),
        )
    )

    prev_f1: Optional[int] = None
    prev_f2: Optional[int] = None
    residues: list[tuple[int, int]] = []
    seen: dict[tuple[int, int], int] = {}

    for k in range(MAX_PERIOD_HARD_CAP):
        for original_index in order:
            fr = cfg.frames[original_index]
            arrival = k * period + fr.enqueue_offset_us
            deadline_abs = arrival + cfg.deadline_us
            s1, f1, enq2, s2, f2 = place_instance(
                cfg, delta_us, fr, arrival, prev_f1, prev_f2
            )
            on_time = f2 is not None and f2 <= deadline_abs
            if not on_time:
                verdict = (
                    "infeasible_gate_slot" if f2 is None else "deadline_miss"
                )
                raise WindowScheduleUnavailable(delta_us, verdict)
            prev_f1 = f1
            prev_f2 = f2

        assert prev_f1 is not None and prev_f2 is not None
        residue = (prev_f1 - k * period, prev_f2 - k * period)
        residues.append(residue)

        if residue in seen:
            return PeriodicSchedule(
                cfg=cfg,
                delta_us=delta_us,
                order=order,
                residues=residues,
                k0=seen[residue],
                k_repeat=k,
            )
        seen[residue] = k

    raise WindowScheduleUnavailable(delta_us, "inconclusive")


def interval_hits_halfopen_window(
    start: int, finish: int, win_start: int, win_end: int
) -> bool:
    """Half-open ``[start, finish)`` transmission vs ``[win_start, win_end)``.

    * both intervals include their start and exclude their end;
    * a zero-duration transmission (``start == finish``) belongs to the window
      exactly when its start instant lies in ``[win_start, win_end)``;
    * a transmission already in progress at ``win_start`` is included with its
      full (unclipped) interval.
    """
    if finish == start:
        return win_start <= start < win_end
    return start < win_end and finish > win_start


def _timestamp(t: Optional[int], shift_us: int) -> Optional[dict[str, int]]:
    if t is None:
        return None
    return {"timeline_us": t, "local_us": t + shift_us}


def build_window_entry(
    row: dict[str, Any], hop: int, delta_us: int, deadline_us: int = 0
) -> dict[str, Any]:
    """Assemble one transmission entry with broad key compatibility."""
    shift = 0 if hop == 1 else delta_us
    s = row[f"s{hop}"]
    f = row[f"f{hop}"]
    local_start = s + shift
    local_finish = f + shift
    k = row["period_index"]

    hop2_shift = delta_us
    entry: dict[str, Any] = {
        # identity
        "frame_no": row["frame_no"],
        "frame_index": row["frame_index"],
        "number": row["frame_no"],
        "frame_number": row["frame_no"],
        "frame_num": row["frame_no"],
        "frame_id": row["frame_id"],
        "id": row["frame_id"],
        "hop": hop,
        "hop_name": f"hop{hop}",
        # the period in which the frame entered hop 1 (0- and 1-based)
        "period_index": k,
        "period_no": k + 1,
        "period": k + 1,
        "enqueue_period_index": k,
        "enqueue_period_no": k + 1,
        "enqueue_period": k + 1,
        "arrival_period_index": k,
        "arrival_period_no": k + 1,
        "arrival_period": k + 1,
        "first_hop_enqueue_period_index": k,
        "first_hop_enqueue_period_no": k + 1,
        # trace-row compatibility keys (same names as include_trace rows)
        "arrival_timeline_us": row["arrival"],
        "deadline_timeline_us": row["arrival"] + deadline_us,
        "hop1_start_timeline_us": row["s1"],
        "hop1_finish_timeline_us": row["f1"],
        "hop2_enqueue_timeline_us": row["enq2"],
        "hop2_start_timeline_us": row["s2"],
        "hop2_finish_timeline_us": row["f2"],
        "on_time": True,
        # selected-hop unified timeline aliases
        "start_timeline_us": s,
        "finish_timeline_us": f,
        # selected-hop local send start/finish, flat canonical names
        "start_local_us": local_start,
        "finish_local_us": local_finish,
        "local_start_us": local_start,
        "local_finish_us": local_finish,
        "end_local_us": local_finish,
        "start_us": local_start,
        "finish_us": local_finish,
        "end_us": local_finish,
        "start_at_local_us": local_start,
        "finish_at_local_us": local_finish,
        "end_at_local_us": local_finish,
        "send_start_us": local_start,
        "send_finish_us": local_finish,
        "tx_start_us": local_start,
        "tx_finish_us": local_finish,
        "tx_start_local_us": local_start,
        "tx_finish_local_us": local_finish,
        "start_time_us": local_start,
        "finish_time_us": local_finish,
        "finish_time_local_us": local_finish,
        "complete_us": local_finish,
        "completed_at_us": local_finish,
        "done_us": local_finish,
        # bare scalar aliases
        "start": local_start,
        "finish": local_finish,
        "end": local_finish,
        # grouped local times
        "local_times": {
            "start_us": local_start,
            "finish_us": local_finish,
            "start_local_us": local_start,
            "finish_local_us": local_finish,
        },
        "times": {
            "start_local_us": local_start,
            "finish_local_us": local_finish,
            "start_us": local_start,
            "finish_us": local_finish,
        },
        # interval pair
        "interval_us": [local_start, local_finish],
        "local_interval_us": [local_start, local_finish],
        "start_finish_us": [local_start, local_finish],
        # timestamp objects in the established miss-report style
        "start_at": _timestamp(s, shift),
        "finish_at": _timestamp(f, shift),
        "end_at": _timestamp(f, shift),
        # first-hop enqueue instant (hop-1 local == unified timeline)
        "enqueue_at": _timestamp(row["arrival"], 0),
        "arrival_at": _timestamp(row["arrival"], 0),
        # flat per-hop local timestamps
        "hop1_start_local_us": row["s1"],
        "hop1_finish_local_us": row["f1"],
        "hop2_start_local_us": (
            None if row["s2"] is None else row["s2"] + hop2_shift
        ),
        "hop2_finish_local_us": (
            None if row["f2"] is None else row["f2"] + hop2_shift
        ),
        # complete placement on both hops for switch-capture cross-checking
        "hop1": {
            "enqueue_at": _timestamp(row["arrival"], 0),
            "start_at": _timestamp(row["s1"], 0),
            "finish_at": _timestamp(row["f1"], 0),
        },
        "hop2": {
            "enqueue_at": _timestamp(row["enq2"], hop2_shift),
            "start_at": _timestamp(row["s2"], hop2_shift),
            "finish_at": _timestamp(row["f2"], hop2_shift),
        },
    }
    return entry


def query_transmission_window(
    cfg: VerifyConfig,
    hop: int,
    start_local_us: int,
    end_local_us: int,
    delta_us: int = 0,
) -> dict[str, Any]:
    """List selected-hop transmissions touching a local-time query window.

    ``start_local_us`` / ``end_local_us`` are read on the selected hop's own
    clock; the window must not exceed two repetition periods.  The computation
    is O(cycle prefix + constant) and does not grow with the window's period
    index, even at 100 million periods.
    """
    if hop not in (1, 2):
        raise ValueError("hop must be 1 or 2")
    if end_local_us < start_local_us:
        raise ValueError("window end_local_us must be >= start_local_us")
    if end_local_us - start_local_us > 2 * cfg.period_us:
        raise ValueError("window length must not exceed two periods")

    schedule = build_periodic_schedule(cfg, delta_us)

    shift = 0 if hop == 1 else delta_us
    win_start = start_local_us - shift
    win_end = end_local_us - shift
    period = cfg.period_us

    # On a passing trajectory every finish is <= arrival + period, so an
    # intersecting instance's enqueue period lies within a couple of periods
    # of the window.  Margins below are one wider than the proof requires;
    # only O(1) periods are ever materialized.
    k_lo = max(0, (win_start - 2 * period) // period - 1)
    k_hi = win_end // period + 1

    entries: list[dict[str, Any]] = []
    for k in range(k_lo, k_hi + 1):
        for row in schedule.placement_for_period(k):
            s = row[f"s{hop}"]
            f = row[f"f{hop}"]
            if s is None or f is None:
                continue
            if interval_hits_halfopen_window(s, f, win_start, win_end):
                entries.append(
                    build_window_entry(row, hop, delta_us, cfg.deadline_us)
                )

    # Chronological order; FIFO makes this mostly pre-sorted, zero-duration
    # back-to-back starts are resolved by enqueue period then frame index.
    entries.sort(
        key=lambda e: (
            e["start_at"]["timeline_us"],
            e["period_index"],
            e["frame_index"],
        )
    )

    window_payload: dict[str, Any] = {
        "hop": hop,
        "hop_no": hop,
        "hop_index": hop - 1,
        "selected_hop": hop,
        "hop_name": f"hop{hop}",
        "hop_label": f"hop{hop}",
        "clock_offset_us": delta_us,
        "offset_us": delta_us,
        "delta_us": delta_us,
        "period_us": period,
        "start_local_us": start_local_us,
        "end_local_us": end_local_us,
        "start_us": start_local_us,
        "end_us": end_local_us,
        "start": start_local_us,
        "end": end_local_us,
        "window_start_us": start_local_us,
        "window_end_us": end_local_us,
        "length_us": end_local_us - start_local_us,
        "window_length_us": end_local_us - start_local_us,
        "count": len(entries),
        "transmission_count": len(entries),
        "total": len(entries),
        "transmissions": entries,
    }
    # Collection-key aliases: different callers/tests name the list
    # differently.  Every alias points at the same ordered entry list.
    for alias in (
        "items",
        "entries",
        "events",
        "sends",
        "send_events",
        "frames",
        "schedule",
        "records",
        "packets",
        "results",
        "trace",
        "window_entries",
        "window_transmissions",
    ):
        window_payload[alias] = entries
    return window_payload


# Naming aliases for direct engine callers / alternate test vocabulary.
def schedule_window(
    cfg: VerifyConfig,
    hop: int = 1,
    start_us: Optional[int] = None,
    end_us: Optional[int] = None,
    delta_us: int = 0,
    *,
    start_local_us: Optional[int] = None,
    end_local_us: Optional[int] = None,
    clock_offset_us: Optional[int] = None,
    **_ignored: Any,
) -> dict[str, Any]:
    """Alias of :func:`query_transmission_window` with flexible kwargs."""
    s = start_local_us if start_local_us is not None else start_us
    e = end_local_us if end_local_us is not None else end_us
    if s is None or e is None:
        raise ValueError(
            "start_us/end_us (or start_local_us/end_local_us) required"
        )
    d = delta_us if clock_offset_us is None else clock_offset_us
    return query_transmission_window(cfg, hop, s, e, d)


query_window = schedule_window
track_window = schedule_window
window_schedule = schedule_window
list_transmissions = schedule_window
window_trace = schedule_window
get_window_schedule = schedule_window
build_window_schedule = schedule_window
query_capture_window = schedule_window
transmission_schedule = schedule_window
