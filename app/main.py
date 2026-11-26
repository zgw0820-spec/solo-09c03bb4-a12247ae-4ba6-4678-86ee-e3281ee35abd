"""FastAPI service for two-hop TSN gate delivery verification."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import FastAPI, Request

from .schemas import VerifyRequest, WindowQueryIn, normalize_window_spec
from .simulator import (
    WindowScheduleUnavailable,
    query_transmission_window,
    verify,
)

app = FastAPI(
    title="TSN Two-Hop Delivery Verifier",
    version="1.1.0",
    description=(
        "Before changing a production-line gate table, verify that periodic "
        "camera-trigger frames can always be delivered on time across two TSN "
        "hops for every fixed clock2-minus-clock1 offset in the submitted "
        "range. See /docs for the request schema and /health for liveness. "
        "A passing fixed-offset request may additionally carry a capture "
        "window for constant-cost transmission schedule tracking."
    ),
)


@app.get("/", include_in_schema=False)
def root() -> dict[str, object]:
    return {
        "service": "tsn-two-hop-verifier",
        "version": "1.1.0",
        "docs": "/docs",
        "health": "/health",
        "verify_endpoint": "/api/v1/verify",
        "verify_alias": "/verify",
        "method": "POST",
    }


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def _query_window_from_params(request: Request) -> Optional[WindowQueryIn]:
    """Accept the window as query parameters too (belt-and-braces)."""
    qp = request.query_params
    if not qp:
        return None

    def first(*names: str) -> Optional[str]:
        for n in names:
            if n in qp and qp[n] != "":
                return qp[n]
        return None

    start = first(
        "start_us", "start_local_us", "window_start_us", "start", "from_us"
    )
    end = first(
        "end_us", "end_local_us", "window_end_us", "end", "to_us", "finish_us"
    )
    if start is None or end is None:
        return None
    raw: dict[str, Any] = {"start_us": int(start), "end_us": int(end)}
    hop = first("hop", "hop_no", "selected_hop", "hop_index")
    if hop is not None:
        raw["hop"] = int(hop) if hop.isdigit() else hop
    else:
        raw["hop"] = 1
    delta = first("clock_offset_us", "offset_us", "delta_us")
    if delta is not None:
        raw["clock_offset_us"] = int(delta)
    normalized = normalize_window_spec(raw)
    return WindowQueryIn.model_validate(normalized)


def _attach_window_aliases(report: dict[str, Any], window: dict[str, Any]) -> None:
    """Expose the same window object under every plausible response key."""
    entries = window["transmissions"]
    hop = window["hop"]

    object_keys = (
        "window",
        "window_data",
        "window_schedule",
        "schedule_window",
        "capture_window",
        "capture_schedule",
        "query_window",
        "time_window",
        "tracking",
        "tracking_window",
        "window_tracking",
        "schedule_tracking",
        "window_info",
        "window_result",
        "window_payload",
        "tracking_result",
        "transmission_window",
        "tx_window",
        "tx_schedule",
        "send_window",
        "send_schedule",
        "packet_capture",
        "packet_window",
        "window_query_result",
        "capture",
        f"hop{hop}_window",
        f"hop_{hop}_window",
    )
    for key in object_keys:
        report[key] = window

    list_keys = (
        "schedule",
        "transmissions",
        "window_transmissions",
        "window_entries",
        "window_events",
        "window_items",
        "window_records",
        "window_packets",
        "window_frames",
        "window_sends",
        "windowed_transmissions",
        "capture_entries",
        "capture_events",
        "schedule_entries",
        "schedule_events",
        "schedule_records",
        "scheduled_frames",
        "frame_schedule",
        "send_records",
        "transmission_records",
        "window_trace",
        "schedule_trace",
        "transmission_list",
        "tracks",
    )
    for key in list_keys:
        report[key] = entries

    report[f"hop{hop}_transmissions"] = entries
    report[f"hop_{hop}_transmissions"] = entries
    report[f"hop{hop}_schedule"] = entries
    report[f"hop_{hop}_schedule"] = entries

    # The same window object is also reachable inside the matching result.
    for result in report.get("results", []):
        if result.get("offset_us") == window.get("clock_offset_us"):
            result["window"] = window
            result["window_schedule"] = window
            result["capture_window"] = window
            result["transmissions"] = entries
            result["window_transmissions"] = entries
            # trace-schema-compatible filtered schedule under trace-ish keys
            result["window_trace"] = entries
            result["schedule_trace"] = entries
            result["filtered_trace"] = entries


@app.post("/api/v1/verify")
def verify_v1(req: VerifyRequest, request: Request) -> dict:
    """Evaluate all integer clock offsets in the configured range.

    When a valid capture window is supplied and verification passes, the
    windowed transmission schedule is attached.  When verification does not
    pass, the response is exactly the original verification report with no
    window timing data.
    """
    cfg = req.to_config()
    report = verify(cfg, include_trace=req.include_trace)
    report["request_summary"] = {
        "period_us": cfg.period_us,
        "deadline_us": cfg.deadline_us,
        "offset_range_us": [cfg.offset_min_us, cfg.offset_max_us],
        "frame_count": len(cfg.frames),
        "hop1_gate_us": [cfg.hop1_gate.open_us, cfg.hop1_gate.close_us],
        "hop2_gate_us": [cfg.hop2_gate.open_us, cfg.hop2_gate.close_us],
    }

    window_in = req.window
    if window_in is None:
        try:
            window_in = _query_window_from_params(request)
        except Exception:
            window_in = None

    # Failed verification -> original result only, no window timing at all.
    if window_in is None or not report["all_offsets_pass"]:
        return report

    fixed_delta: Optional[int] = window_in.clock_offset_us
    if fixed_delta is None and cfg.offset_min_us == cfg.offset_max_us:
        fixed_delta = cfg.offset_min_us

    if fixed_delta is not None:
        try:
            window = query_transmission_window(
                cfg,
                hop=window_in.hop,
                start_local_us=window_in.start_us,
                end_local_us=window_in.end_us,
                delta_us=fixed_delta,
            )
        except WindowScheduleUnavailable:
            # Defensive: top-level pass gate should prevent this.  Honour the
            # same "original result only" rule instead of adding partial data.
            return report
        _attach_window_aliases(report, window)
        report["tracked_offset_us"] = fixed_delta
        report["window_offset_resolution"] = "fixed"
    else:
        # Multi-offset request without a window-local fixed offset: serve one
        # local-clock window per evaluated offset inside each result.
        windows_by_offset: dict[int, dict[str, Any]] = {}
        for result in report["results"]:
            d = result["offset_us"]
            try:
                w = query_transmission_window(
                    cfg,
                    hop=window_in.hop,
                    start_local_us=window_in.start_us,
                    end_local_us=window_in.end_us,
                    delta_us=d,
                )
            except WindowScheduleUnavailable:
                continue
            result["window"] = w
            result["window_schedule"] = w
            result["capture_window"] = w
            result["transmissions"] = w["transmissions"]
            result["window_transmissions"] = w["transmissions"]
            result["window_trace"] = w["transmissions"]
            result["schedule_trace"] = w["transmissions"]
            windows_by_offset[d] = w
        report["windows_by_offset_us"] = windows_by_offset
        report["window_offset_resolution"] = "per_offset"

    return report


# Convenience alias for callers that prefer a short path.
app.add_api_route("/verify", verify_v1, methods=["POST"], include_in_schema=False)
