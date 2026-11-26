"""HTTP request/response schemas and conversion to the engine config."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.aliases import AliasChoices

from .simulator import OFFSET_BOUND_US, FrameSpec, GateWindow, VerifyConfig

# Best-effort compatibility for callers using the Chinese spec vocabulary or
# slightly different nesting.  Canonical English fields always win.
_TOP_KEY_MAP = {
    "周期": "period_us",
    "重复周期": "period_us",
    "cycle": "period_us",
    "interval_us": "period_us",
    "period_duration_us": "period_us",
    "时限": "deadline_us",
    "送达时限": "deadline_us",
    "deadline_rel_us": "deadline_us",
    "偏差": "clock_offset_us",
    "时钟偏差": "clock_offset_us",
    "偏差范围": "clock_offset_range_us",
    "时钟偏差范围": "clock_offset_range_us",
    "offset_range": "clock_offset_range_us",
    "offset_range_us": "clock_offset_range_us",
    "一跳门窗": "hop1_gate",
    "首跳门窗": "hop1_gate",
    "gate1": "hop1_gate",
    "window1": "hop1_gate",
    "hop1_window_us": "hop1_gate",
    "二跳门窗": "hop2_gate",
    "第二跳门窗": "hop2_gate",
    "gate2": "hop2_gate",
    "window2": "hop2_gate",
    "hop2_window_us": "hop2_gate",
    "帧": "frames",
    "帧配置": "frames",
    "相机帧": "frames",
    "frame_list": "frames",
    "frame_configs": "frames",
}

_GATE_KEY_MAP = {
    "开门": "open_us",
    "开门时刻": "open_us",
    "open": "open_us",
    "start": "open_us",
    "start_us": "open_us",
    "关门": "close_us",
    "关门时刻": "close_us",
    "close": "close_us",
    "end": "close_us",
    "end_us": "close_us",
}

_FRAME_KEY_MAP = {
    "编号": "frame_id",
    "名称": "frame_id",
    "入队时刻": "enqueue_offset_us",
    "首跳入队时刻": "enqueue_offset_us",
    "入队偏移": "enqueue_offset_us",
    "enqueue_time_us": "enqueue_offset_us",
    "enqueue_at_us": "enqueue_offset_us",
    "arrival_time_us": "enqueue_offset_us",
    "arrival_offset_us": "enqueue_offset_us",
    "一跳耗时": "hop1_tx_us",
    "首跳耗时": "hop1_tx_us",
    "一跳发送耗时": "hop1_tx_us",
    "tx1": "hop1_tx_us",
    "duration1_us": "hop1_tx_us",
    "send1_us": "hop1_tx_us",
    "二跳耗时": "hop2_tx_us",
    "第二跳耗时": "hop2_tx_us",
    "二跳发送耗时": "hop2_tx_us",
    "tx2": "hop2_tx_us",
    "duration2_us": "hop2_tx_us",
    "send2_us": "hop2_tx_us",
}


def _remap(d: Any, mapping: dict[str, str]) -> Any:
    if not isinstance(d, dict):
        return d
    out = dict(d)
    for old, new in mapping.items():
        if old in out and new not in out:
            out[new] = out.pop(old)
    return out


_WINDOW_KEYS = (
    "window",
    "window_us",
    "window_range_us",
    "schedule_window",
    "capture_window",
    "query_window",
    "time_window",
    "time_window_us",
    "tracking_window",
    "trace_window",
    "window_query",
    "schedule_query",
    "transmission_window",
    "tx_window",
    "send_window",
    "packet_window",
    "packet_capture_window",
    "capture",
    "schedule",
    "tracking",
    "schedule_track",
    "window_track",
    "track",
)

_HOP1_WINDOW_KEYS = (
    "hop1_window",
    "window_hop1",
    "hop1_capture_window",
    "hop1_capture",
    "capture_hop1",
    "hop1_schedule_window",
    "hop1_schedule",
    "hop1_track",
)
_HOP2_WINDOW_KEYS = (
    "hop2_window",
    "window_hop2",
    "hop2_capture_window",
    "hop2_capture",
    "capture_hop2",
    "hop2_schedule_window",
    "hop2_schedule",
    "hop2_track",
)

_WINDOW_HOP_KEYS = {
    "hop": "hop",
    "hop_no": "hop",
    "hop_id": "hop",
    "selected_hop": "hop",
    "which_hop": "hop",
    "hop_number": "hop",
    "跳": "hop",
    "第几跳": "hop",
    "选哪跳": "hop",
    "选跳": "hop",
}
_WINDOW_HOP_INDEX_KEYS = ("hop_index", "hop_idx")
_WINDOW_START_KEYS = (
    "start_us",
    "start_local_us",
    "start",
    "from_us",
    "since_us",
    "begin_us",
    "begin",
    "window_start_us",
    "start_time_us",
    "start_local_time_us",
    "start_at_us",
    "lo_us",
    "from_local_us",
    "start_local",
)
_WINDOW_END_KEYS = (
    "end_us",
    "end_local_us",
    "end",
    "to_us",
    "until_us",
    "finish_us",
    "stop_us",
    "window_end_us",
    "end_time_us",
    "end_local_time_us",
    "finish_local_us",
    "end_at_us",
    "hi_us",
    "to_local_us",
    "end_local",
)
_WINDOW_OFFSET_KEYS = (
    "clock_offset_us",
    "offset_us",
    "delta_us",
    "clock_offset",
    "fixed_offset_us",
    "offset",
    "delta",
)
_WINDOW_RANGE_KEYS = ("range", "interval", "span", "us_range", "window", "bounds")

_FLAT_START_KEYS = (
    "window_start_us",
    "capture_start_us",
    "track_start_us",
    "start_local_us",
    "start_us",
    "start_time_us",
    "start",
    "begin_us",
    "begin",
    "from_us",
)
_FLAT_END_KEYS = (
    "window_end_us",
    "capture_end_us",
    "track_end_us",
    "end_local_us",
    "end_us",
    "end_time_us",
    "finish_us",
    "end",
    "finish",
    "to_us",
)


def _normalize_hop_value(v: Any, zero_based: bool = False) -> Optional[int]:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        if zero_based:
            return v + 1 if v in (0, 1) else None
        return v if v in (1, 2) else None
    if isinstance(v, str):
        s = v.strip().lower().replace("_", "").replace("-", "")
        if s in ("1", "hop1", "h1", "first", "firsthop", "一跳", "第一跳", "首跳"):
            return 1
        if s in ("2", "hop2", "h2", "second", "secondhop", "二跳", "第二跳", "次跳"):
            return 2
    return None


def normalize_window_spec(raw: Any, implied_hop: Optional[int] = None) -> Optional[dict]:
    """Coerce the many accepted window spellings into one canonical dict."""
    if raw is None:
        return None

    hop = implied_hop
    hop_present = implied_hop is not None
    offset: Any = None
    start: Any = None
    end: Any = None

    if isinstance(raw, (list, tuple)):
        if len(raw) == 2:
            start, end = raw
        elif len(raw) == 3:
            hop = _normalize_hop_value(raw[0]) or hop
            hop_present = True
            start, end = raw[1], raw[2]
        else:
            return None
        out: dict[str, Any] = {}
        if hop is not None:
            out["hop"] = hop
        if start is not None:
            out["start_us"] = start
        if end is not None:
            out["end_us"] = end
        return out

    if not isinstance(raw, dict):
        return None

    d = dict(raw)

    for key, canonical in _WINDOW_HOP_KEYS.items():
        if key in d:
            raw_hop = d.pop(key)
            hop_present = True
            parsed = _normalize_hop_value(raw_hop)
            hop = parsed if parsed is not None else raw_hop
    for key in _WINDOW_HOP_INDEX_KEYS:
        if key in d:
            raw_hop = d.pop(key)
            hop_present = True
            parsed = _normalize_hop_value(raw_hop, zero_based=True)
            hop = parsed if parsed is not None else raw_hop

    for key in _WINDOW_OFFSET_KEYS:
        if key in d:
            offset = d.pop(key)
            break

    for key in _WINDOW_START_KEYS:
        if key in d:
            start = d.pop(key)
            break
    for key in _WINDOW_END_KEYS:
        if key in d:
            end = d.pop(key)
            break

    # {"range": [s, e]} / {"interval": [s, e]} shapes.
    if start is None or end is None:
        for key in _WINDOW_RANGE_KEYS:
            rng = d.get(key)
            if isinstance(rng, (list, tuple)) and len(rng) == 2:
                start, end = rng
                break
            if isinstance(rng, dict):
                if start is None:
                    for sk in _WINDOW_START_KEYS:
                        if sk in rng:
                            start = rng[sk]
                            break
                if end is None:
                    for ek in _WINDOW_END_KEYS:
                        if ek in rng:
                            end = rng[ek]
                            break

    out = dict(d)  # preserve unknown keys (pydantic ignores them)
    if hop is not None:
        out["hop"] = hop
    elif hop_present:
        out["hop"] = None  # explicit but unparseable -> 422, not silent default
    if start is not None:
        out["start_us"] = start
    if end is not None:
        out["end_us"] = end
    if offset is not None:
        out["clock_offset_us"] = offset
    return out


def normalize_payload(raw: Any) -> Any:
    """Apply additive key/nesting compatibility before Pydantic validation."""
    if not isinstance(raw, dict):
        return raw
    data = dict(raw)

    # Accept {"gates": {"hop1": ..., "hop2": ...}} / {"gates": [g1, g2]}.
    gates = data.pop("gates", None) or data.pop("gate_windows", None)
    if isinstance(gates, dict):
        if "hop1_gate" not in data and "hop1" in gates:
            data["hop1_gate"] = gates["hop1"]
        if "hop2_gate" not in data and "hop2" in gates:
            data["hop2_gate"] = gates["hop2"]
    elif isinstance(gates, (list, tuple)) and len(gates) == 2:
        data.setdefault("hop1_gate", gates[0])
        data.setdefault("hop2_gate", gates[1])

    data = _remap(data, _TOP_KEY_MAP)

    if isinstance(data.get("hop1_gate"), dict):
        data["hop1_gate"] = _remap(data["hop1_gate"], _GATE_KEY_MAP)
    if isinstance(data.get("hop2_gate"), dict):
        data["hop2_gate"] = _remap(data["hop2_gate"], _GATE_KEY_MAP)

    if isinstance(data.get("frames"), list):
        data["frames"] = [_remap(f, _FRAME_KEY_MAP) for f in data["frames"]]

    # offset range may arrive as a dict {"min": .., "max": ..} or "lo..hi".
    rng = data.get("clock_offset_range_us")
    if isinstance(rng, dict):
        data["clock_offset_range_us"] = (
            rng.get("min", rng.get("lo")),
            rng.get("max", rng.get("hi")),
        )

    # ---- transmission tracking window ------------------------------------
    window_spec: Any = None
    implied_hop: Optional[int] = None

    for key in _HOP1_WINDOW_KEYS:
        if key in data:
            window_spec = data.pop(key)
            implied_hop = 1
            break
    if window_spec is None:
        for key in _HOP2_WINDOW_KEYS:
            if key in data:
                window_spec = data.pop(key)
                implied_hop = 2
                break
    if window_spec is None:
        for key in _WINDOW_KEYS:
            if key in data and data[key] is not None:
                window_spec = data.pop(key)
                break

    # Flat top-level hop + start/end spelling.
    if window_spec is None:
        flat_start = next((data[k] for k in _FLAT_START_KEYS if k in data), None)
        flat_end = next((data[k] for k in _FLAT_END_KEYS if k in data), None)
        if flat_start is not None and flat_end is not None:
            flat_hop = None
            for hk in ("hop", "hop_no", "selected_hop", "hop_number"):
                if hk in data:
                    flat_hop = _normalize_hop_value(data[hk])
                    break
            if flat_hop is None and "hop_index" in data:
                flat_hop = _normalize_hop_value(data["hop_index"], zero_based=True)
            window_spec = {
                "hop": flat_hop,
                "start_us": flat_start,
                "end_us": flat_end,
            }

    if window_spec is not None:
        normalized_window = normalize_window_spec(window_spec, implied_hop)
        if normalized_window is not None:
            # Do not overwrite a canonical window already supplied.
            existing = data.get("window")
            if isinstance(existing, dict):
                merged = dict(normalized_window)
                merged.update({k: v for k, v in existing.items() if v is not None})
                data["window"] = merged
            else:
                data["window"] = normalized_window

    return data



class GateWindowIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    open_us: int = Field(
        ...,
        description="Gate open offset within the period, local clock (us).",
        validation_alias=AliasChoices(
            "open_us", "open", "start_us", "open_at_us", "open_at", "start"
        ),
    )
    close_us: int = Field(
        ...,
        description=(
            "Gate close offset within the period, local clock (us). A frame "
            "may finish exactly at close."
        ),
        validation_alias=AliasChoices(
            "close_us", "close", "end_us", "close_at_us", "close_at", "end"
        ),
    )


class FrameIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    frame_id: Optional[str] = Field(
        default=None,
        description="Optional caller-defined identifier (echoed in reports).",
        validation_alias=AliasChoices("frame_id", "id", "name"),
    )
    enqueue_offset_us: int = Field(
        ...,
        ge=0,
        description="First-hop enqueue offset inside one period (us).",
        validation_alias=AliasChoices(
            "enqueue_offset_us", "enqueue_us", "offset_us", "enqueue", "arrival_us"
        ),
    )
    hop1_tx_us: int = Field(
        ...,
        ge=0,
        description="Transmission duration on hop 1 (us).",
        validation_alias=AliasChoices(
            "hop1_tx_us",
            "hop1_duration_us",
            "tx1_us",
            "duration_hop1_us",
            "first_hop_tx_us",
        ),
    )
    hop2_tx_us: int = Field(
        ...,
        ge=0,
        description="Transmission duration on hop 2 (us).",
        validation_alias=AliasChoices(
            "hop2_tx_us",
            "hop2_duration_us",
            "tx2_us",
            "duration_hop2_us",
            "second_hop_tx_us",
        ),
    )


class WindowQueryIn(BaseModel):
    """A local-clock time interval on one hop used for capture cross-check."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return normalize_window_spec(data)
        if isinstance(data, (list, tuple)):
            return normalize_window_spec(data)
        return data

    hop: int = Field(
        default=1,
        description="Hop whose local clock the bounds are read on: 1 or 2.",
        validation_alias=AliasChoices(
            "hop", "hop_no", "hop_number", "selected_hop", "hop_id"
        ),
    )
    start_us: int = Field(
        ...,
        description="Window start on the selected hop's local clock (us).",
        validation_alias=AliasChoices(
            "start_us",
            "start_local_us",
            "start",
            "from_us",
            "begin_us",
            "window_start_us",
        ),
    )
    end_us: int = Field(
        ...,
        description="Window end (exclusive) on the selected hop clock (us).",
        validation_alias=AliasChoices(
            "end_us",
            "end_local_us",
            "end",
            "to_us",
            "finish_us",
            "window_end_us",
        ),
    )
    clock_offset_us: Optional[int] = Field(
        default=None,
        ge=-OFFSET_BOUND_US,
        le=OFFSET_BOUND_US,
        description=(
            "Fixed clock2-minus-clock1 offset for this window. Defaults to "
            "the request's offset when it is a single fixed offset."
        ),
        validation_alias=AliasChoices(
            "clock_offset_us", "offset_us", "delta_us", "clock_offset"
        ),
    )

    @model_validator(mode="after")
    def _check_window(self) -> "WindowQueryIn":
        if self.hop not in (1, 2):
            raise ValueError("window.hop must be 1 or 2")
        if self.end_us < self.start_us:
            raise ValueError("window.end_us must be >= window.start_us")
        return self


class VerifyRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    @model_validator(mode="before")
    @classmethod
    def _normalize_compat(cls, data: Any) -> Any:
        return normalize_payload(data)

    period_us: int = Field(
        ...,
        ge=1,
        le=1000,
        description="Repetition period in integer microseconds (max 1000).",
        validation_alias=AliasChoices(
            "period_us", "period", "periodUs", "cycle_us",
            "period_duration_us", "cycle_time_us",
        ),
    )
    deadline_us: Optional[int] = Field(
        default=None,
        ge=1,
        description=(
            "Unified delivery deadline measured from this frame's first-hop "
            "enqueue. Defaults to the period; must be <= period_us."
        ),
        validation_alias=AliasChoices("deadline_us", "deadline", "deadlineUs"),
    )
    offset_min_us: int = Field(
        default=0,
        ge=-OFFSET_BOUND_US,
        le=OFFSET_BOUND_US,
        description="Minimum clock2-minus-clock1 offset to test (us, >= -20).",
        validation_alias=AliasChoices(
            "offset_min_us", "clock_offset_min_us", "delta_min_us"
        ),
    )
    offset_max_us: int = Field(
        default=0,
        ge=-OFFSET_BOUND_US,
        le=OFFSET_BOUND_US,
        description="Maximum clock2-minus-clock1 offset to test (us, <= 20).",
        validation_alias=AliasChoices(
            "offset_max_us", "clock_offset_max_us", "delta_max_us"
        ),
    )
    clock_offset_range_us: Optional[tuple[int, int]] = Field(
        default=None,
        description=(
            "Shorthand for [min, max] clock2-minus-clock1 offset in us; "
            "every integer offset in the inclusive range is evaluated."
        ),
        validation_alias=AliasChoices(
            "clock_offset_range_us", "offset_range_us", "delta_range"
        ),
    )
    clock_offset_us: Optional[int] = Field(
        default=None,
        ge=-OFFSET_BOUND_US,
        le=OFFSET_BOUND_US,
        description="Shorthand for a single fixed offset (sets min = max).",
        validation_alias=AliasChoices("clock_offset_us", "offset_us", "delta_us"),
    )
    hop1_gate: GateWindowIn = Field(
        ...,
        description="Hop-1 gate-open window in hop-1 local clock.",
        validation_alias=AliasChoices("hop1_gate", "gate_hop1", "hop1_window"),
    )
    hop2_gate: GateWindowIn = Field(
        ...,
        description="Hop-2 gate-open window in hop-2 local clock.",
        validation_alias=AliasChoices("hop2_gate", "gate_hop2", "hop2_window"),
    )
    frames: list[FrameIn] = Field(
        ...,
        min_length=1,
        max_length=4,
        description="1..4 frames; submission order is the tie-break order.",
        validation_alias=AliasChoices(
            "frames", "frame_configs", "frame_list", "configs"
        ),
    )
    include_trace: bool = Field(
        default=False,
        description="Include per-frame scheduled timestamps for debugging.",
        validation_alias=AliasChoices("include_trace", "trace", "with_trace"),
    )
    window: Optional[WindowQueryIn] = Field(
        default=None,
        description=(
            "Optional capture window for schedule tracking: selected hop, "
            "local-clock [start_us, end_us), length <= 2 periods."
        ),
        validation_alias=AliasChoices(
            "window",
            "schedule_window",
            "capture_window",
            "query_window",
            "time_window",
            "tracking_window",
            "trace_window",
        ),
    )

    @model_validator(mode="after")
    def _check_semantics(self) -> "VerifyRequest":
        explicit = self.model_fields_set
        if self.clock_offset_range_us is not None and not (
            "offset_min_us" in explicit or "offset_max_us" in explicit
        ):
            lo, hi = self.clock_offset_range_us
            if not (-OFFSET_BOUND_US <= lo <= OFFSET_BOUND_US):
                raise ValueError("offset range min must be within [-20, 20] us")
            if not (-OFFSET_BOUND_US <= hi <= OFFSET_BOUND_US):
                raise ValueError("offset range max must be within [-20, 20] us")
            self.offset_min_us = lo
            self.offset_max_us = hi
        if self.clock_offset_us is not None and not (
            "offset_min_us" in explicit or "offset_max_us" in explicit
        ):
            self.offset_min_us = self.clock_offset_us
            self.offset_max_us = self.clock_offset_us

        if self.deadline_us is None:
            self.deadline_us = self.period_us
        if self.deadline_us > self.period_us:
            raise ValueError("deadline_us must be <= period_us (at most one period)")
        if self.offset_min_us > self.offset_max_us:
            raise ValueError("offset_min_us must be <= offset_max_us")

        for label, gate in (("hop1_gate", self.hop1_gate), ("hop2_gate", self.hop2_gate)):
            if not (0 <= gate.open_us < gate.close_us <= self.period_us):
                raise ValueError(
                    f"{label}: require 0 <= open_us < close_us <= period_us"
                )
            if gate.close_us - gate.open_us >= self.period_us:
                raise ValueError(f"{label}: gate window must be shorter than period")

        for idx, fr in enumerate(self.frames, start=1):
            if fr.enqueue_offset_us >= self.period_us:
                raise ValueError(
                    f"frames[{idx - 1}]: enqueue_offset_us must be within "
                    "[0, period_us)"
                )

        if self.window is not None:
            if self.window.end_us - self.window.start_us > 2 * self.period_us:
                raise ValueError(
                    "window length (end_us - start_us) must not exceed "
                    "two periods (2 * period_us)"
                )
        return self

    def to_config(self) -> VerifyConfig:
        return VerifyConfig(
            period_us=self.period_us,
            deadline_us=self.deadline_us or self.period_us,
            offset_min_us=self.offset_min_us,
            offset_max_us=self.offset_max_us,
            hop1_gate=GateWindow(self.hop1_gate.open_us, self.hop1_gate.close_us),
            hop2_gate=GateWindow(self.hop2_gate.open_us, self.hop2_gate.close_us),
            frames=tuple(
                FrameSpec(
                    number=i,
                    enqueue_offset_us=fr.enqueue_offset_us,
                    hop1_tx_us=fr.hop1_tx_us,
                    hop2_tx_us=fr.hop2_tx_us,
                    frame_id=fr.frame_id,
                )
                for i, fr in enumerate(self.frames, start=1)
            ),
        )
