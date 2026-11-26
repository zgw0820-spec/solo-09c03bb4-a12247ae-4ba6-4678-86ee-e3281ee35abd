"""Tests for windowed transmission tracking (/api/v1/verify + /verify).

Covers the capture-cross-check contract:

* window bounds are local to a selected hop, length <= two periods;
* half-open intervals on both sides, zero-duration assigned by start;
* transmissions already running at the window start are included whole;
* entries carry frame_no, first-hop enqueue period and full local times;
* startup is the real empty-queue trajectory, never steady back-projection;
* far-future (1e8 periods) lookups are reconstructed in constant work;
* failed verification returns the original report with no window timing.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.main import app  # noqa: E402
from app.simulator import (  # noqa: E402
    FrameSpec,
    GateWindow,
    VerifyConfig,
    build_periodic_schedule,
    interval_hits_halfopen_window,
    query_transmission_window,
    verify,
)

client = TestClient(app)


def cfg(**kw) -> VerifyConfig:
    defaults = dict(
        period_us=1000,
        deadline_us=1000,
        offset_min_us=0,
        offset_max_us=0,
        hop1_gate=GateWindow(0, 900),
        hop2_gate=GateWindow(0, 900),
        frames=(FrameSpec(1, 0, 100, 100),),
    )
    defaults.update(kw)
    return VerifyConfig(**defaults)


# ------------------------------------------------------------- interval rule

def test_halfopen_interval_predicate():
    hit = interval_hits_halfopen_window
    # identical intervals touch
    assert hit(0, 100, 0, 100)
    # send ending exactly at window start -> excluded
    assert not hit(0, 100, 100, 200)
    # send starting exactly at window end -> excluded
    assert not hit(200, 300, 100, 200)
    # send finishing exactly at window end -> included ([s,end) is inside)
    assert hit(150, 200, 100, 200)
    # send starting exactly at window start -> included
    assert hit(100, 150, 100, 200)
    # in progress at window start -> included
    assert hit(50, 150, 100, 200)
    # zero duration assigned by its start instant
    assert hit(100, 100, 100, 200)
    assert hit(199, 199, 100, 200)
    assert not hit(200, 200, 100, 200)
    assert not hit(99, 99, 100, 200)


# ------------------------------------------------------------- basic listing

def test_lists_transmissions_with_identity_period_and_local_times():
    c = cfg()
    w = query_transmission_window(c, hop=1, start_local_us=0, end_local_us=2000)
    assert w["count"] == 2
    e0, e1 = w["transmissions"]
    assert e0["frame_no"] == 1
    assert e0["period_index"] == 0 and e0["period_no"] == 1
    assert (e0["start_local_us"], e0["finish_local_us"]) == (0, 100)
    assert (e1["period_index"], e1["period_no"]) == (1, 2)
    assert (e1["start_us"], e1["finish_us"]) == (1000, 1100)
    # established timestamp-object style is also present and complete
    assert e0["start_at"] == {"timeline_us": 0, "local_us": 0}
    assert e0["finish_at"] == {"timeline_us": 100, "local_us": 100}


def test_in_progress_at_window_start_included_with_full_interval():
    c = cfg()  # frame transmits [0,100) on hop1
    w = query_transmission_window(c, 1, 50, 250)
    assert w["count"] == 1
    e = w["transmissions"][0]
    # full unclipped interval, not [50,100)
    assert (e["start_local_us"], e["finish_local_us"]) == (0, 100)


def test_boundary_exclusions_end_at_start_and_start_at_end():
    c = cfg()  # [0,100), [1000,1100), ...
    # [100,1100): first frame ends exactly at start -> excluded;
    # second frame finishes exactly at end -> included.
    w = query_transmission_window(c, 1, 100, 1100)
    assert [(e["period_index"], e["start_us"], e["finish_us"])
            for e in w["transmissions"]] == [(1, 1000, 1100)]


def test_two_period_length_allowed_but_not_more():
    c = cfg()
    assert query_transmission_window(c, 1, 0, 2000)["count"] == 2
    with pytest.raises(ValueError):
        query_transmission_window(c, 1, 0, 2001)


def test_zero_duration_assigned_by_start():
    c = cfg(
        period_us=100,
        hop1_gate=GateWindow(0, 90),
        hop2_gate=GateWindow(0, 90),
        frames=(
            FrameSpec(1, 0, 0, 5),
            FrameSpec(2, 0, 5, 0),
        ),
    )
    # hop1: frame1 zero at 0, frame2 [0,5)
    w = query_transmission_window(c, 1, 0, 1)
    assert [(e["frame_no"], e["start_us"], e["finish_us"])
            for e in w["transmissions"]] == [(1, 0, 0), (2, 0, 5)]
    # hop2: frame1 [0,5), frame2 zero at 5
    w = query_transmission_window(c, 2, 5, 6)
    assert [(e["frame_no"], e["start_us"], e["finish_us"])
            for e in w["transmissions"]] == [(2, 5, 5)]
    # window ending at 5 excludes the zero-duration send at 5
    w = query_transmission_window(c, 2, 0, 5)
    assert w["count"] == 1 and w["transmissions"][0]["frame_no"] == 1


# ------------------------------------------------------------- clock offset

def test_hop2_window_uses_hop2_local_clock():
    c = cfg(
        period_us=100,
        hop2_gate=GateWindow(20, 80),  # unified [10,70) at delta=10
        frames=(FrameSpec(1, 0, 5, 10),),
    )
    # hop1 [0,5); hop2 unified [10,20) -> local [20,30)
    w = query_transmission_window(c, 2, 20, 130, delta_us=10)
    e = w["transmissions"][0]
    assert (e["start_local_us"], e["finish_local_us"]) == (20, 30)
    assert e["start_at"] == {"timeline_us": 10, "local_us": 20}
    # same physical window expressed in unified bounds is [10,120)
    w2 = query_transmission_window(c, 2, 20 - 10, 130 - 10, delta_us=10)
    assert [x["frame_no"] for x in w2["transmissions"]] == [1]


# ------------------------------------------------------------- enqueue period

def test_entry_reports_enqueue_period_not_transmission_period():
    # Enqueue at 60 misses hop1 [0,50]; sends at 100..110 (next period),
    # still on time with deadline 100.
    c = cfg(
        period_us=100,
        deadline_us=100,
        hop1_gate=GateWindow(0, 50),
        hop2_gate=GateWindow(0, 90),
        frames=(FrameSpec(1, 60, 10, 10),),
    )
    w = query_transmission_window(c, 1, 100, 111)
    e = w["transmissions"][0]
    assert (e["start_us"], e["finish_us"]) == (100, 110)
    # enqueued in period 0 even though transmitted in gate phase of period 1
    assert e["period_index"] == 0 and e["period_no"] == 1
    assert e["enqueue_period_no"] == 1


# ------------------------------------------------------------- startup rule

STARTUP_CFG = VerifyConfig(
    period_us=20,
    deadline_us=20,
    offset_min_us=0,
    offset_max_us=0,
    hop1_gate=GateWindow(4, 14),
    hop2_gate=GateWindow(6, 19),
    frames=(
        FrameSpec(1, 3, 5, 3),
        FrameSpec(2, 15, 1, 0),
        FrameSpec(3, 2, 0, 3),
    ),
)


def test_startup_is_real_empty_queue_trajectory():
    sched = build_periodic_schedule(STARTUP_CFG, 0)
    # residue already fixed at period 1 -> steady block is period 1
    assert sched.k0 == 0 and sched.k_repeat == 1
    p0 = {r["frame_no"]: r for r in sched.placement_for_period(0)}
    # frame 3 (enqueue offset 2, zero tx) really starts at 4 from empty queue
    assert (p0[3]["s1"], p0[3]["f1"]) == (4, 4)
    # steady template would put that frame at phase 5 (25 mod 20); a naive
    # back-projection to period 0 would wrongly yield 5.
    p1 = {r["frame_no"]: r for r in sched.placement_for_period(1)}
    assert p1[3]["s1"] == 25

    w = query_transmission_window(STARTUP_CFG, 1, 0, 40)
    starts = {(e["period_index"], e["frame_no"]): e["start_us"]
              for e in w["transmissions"]}
    assert starts[(0, 3)] == 4
    assert starts[(0, 1)] == 4
    assert starts[(0, 2)] == 24
    assert starts[(1, 3)] == 25


def test_negative_local_window_before_startup_is_empty():
    w = query_transmission_window(STARTUP_CFG, 1, -20, -1)
    assert w["transmissions"] == []
    # hop2 local clock at delta=20 reads 20 at t=0, so negative local bounds
    # that map before startup must stay empty.
    w2 = query_transmission_window(STARTUP_CFG, 2, 0, 19, delta_us=20)
    assert w2["transmissions"] == []


# ------------------------------------------------------------- far future

def test_hundred_million_periods_exact_and_constant_cost():
    c = cfg()  # fixed point: hop1 [kT, kT+100), hop2 [kT+100, kT+200)
    K = 100_000_000
    t0 = time.perf_counter()
    w = query_transmission_window(c, 1, K * 1000, K * 1000 + 2000)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0
    assert [e["period_index"] for e in w["transmissions"]] == [K, K + 1]
    assert (w["transmissions"][0]["start_us"],
            w["transmissions"][0]["finish_us"]) == (K * 1000, K * 1000 + 100)

    # hop2 with nonzero fixed offset
    t0 = time.perf_counter()
    w2 = query_transmission_window(
        c, 2, K * 1000 + 107, K * 1000 + 2107, delta_us=7
    )
    assert time.perf_counter() - t0 < 1.0
    assert [e["period_index"] for e in w2["transmissions"]] == [K, K + 1]
    e = w2["transmissions"][0]
    assert e["start_local_us"] == K * 1000 + 107
    assert e["finish_local_us"] == K * 1000 + 207


def test_far_window_matches_startup_config_cycle_shift():
    K = 10**8
    w = query_transmission_window(
        STARTUP_CFG, 1, K * 20 - 20, K * 20 + 20, delta_us=0
    )
    by_frame_period = {(e["period_index"], e["frame_no"]): e
                       for e in w["transmissions"]}
    # steady template period 1 shifted by (K-1)*20
    shift = (K - 1) * 20
    e3 = by_frame_period[(K, 3)]
    assert (e3["start_us"], e3["finish_us"]) == (25 + shift, 25 + shift)
    e1 = by_frame_period[(K, 1)]
    assert (e1["start_us"], e1["finish_us"]) == (25 + shift, 30 + shift)


# ------------------------------------------------------------- verify() API

def test_verify_attaches_window_for_direct_callers():
    c = cfg()
    rep = verify(c, {"hop": 1, "start_us": 0, "end_us": 1000})
    assert "window" in rep and rep["window"]["count"] == 1
    rep2 = verify(c, hop=2, start_us=100, end_us=300)
    assert rep2["window"]["transmissions"][0]["frame_no"] == 1


# ------------------------------------------------------------- HTTP layer

PAYLOAD = {
    "period_us": 1000,
    "deadline_us": 1000,
    "clock_offset_us": 0,
    "hop1_gate": {"open_us": 0, "close_us": 900},
    "hop2_gate": {"open_us": 40, "close_us": 980},
    "frames": [
        {"id": "cam-front", "enqueue_offset_us": 0,
         "hop1_tx_us": 90, "hop2_tx_us": 120},
    ],
}


@pytest.mark.parametrize("path", ["/api/v1/verify", "/verify"])
def test_http_window_on_both_routes(path):
    body = dict(PAYLOAD)
    body["window"] = {"hop": 1, "start_us": 0, "end_us": 2000}
    r = client.post(path, json=body)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["window"]["count"] == 2
    assert len(data["transmissions"]) == 2
    assert data["window"]["transmissions"][0]["frame_id"] == "cam-front"
    # reachable inside the offset result too
    assert data["results"][0]["window"]["count"] == 2


def test_http_accepts_common_window_aliases():
    variants = [
        ("capture_window", {"hop": "hop2", "start_local_us": 130,
                            "end_local_us": 2130}),
        ("schedule_window", [2, 130, 2130]),
        ("hop2_window", [130, 2130]),
        ("window", {"hop_index": 1, "start": 130, "end": 2130}),
        ("query_window", {"hop_no": 2, "from_us": 130, "to_us": 2130}),
    ]
    for key, spec in variants:
        body = dict(PAYLOAD)
        body[key] = spec
        r = client.post("/api/v1/verify", json=body)
        assert r.status_code == 200, (key, r.text)
        assert r.json()["window"]["hop"] == 2, key


def test_http_flat_fields_and_query_params():
    body = dict(PAYLOAD)
    body.update({"hop": 1, "start_us": 0, "end_us": 500})
    r = client.post("/api/v1/verify", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["window"]["count"] == 1

    r = client.post("/verify?hop=1&start_us=0&end_us=300", json=PAYLOAD)
    assert r.status_code == 200
    assert r.json()["window"]["count"] == 1


def test_http_window_too_long_is_422():
    body = dict(PAYLOAD)
    body["window"] = {"hop": 1, "start_us": 0, "end_us": 2001}
    assert client.post("/api/v1/verify", json=body).status_code == 422


def test_http_bad_hop_is_422():
    body = dict(PAYLOAD)
    body["window"] = {"hop": 9, "start_us": 0, "end_us": 10}
    assert client.post("/api/v1/verify", json=body).status_code == 422


def test_failed_verification_returns_exact_original_report_without_window():
    miss = {
        "period_us": 1000,
        "deadline_us": 300,
        "clock_offset_us": 0,
        "hop1_gate": {"open_us": 0, "close_us": 400},
        "hop2_gate": {"open_us": 0, "close_us": 150},
        "frames": [
            {"id": "cam-trigger", "enqueue_offset_us": 0,
             "hop1_tx_us": 100, "hop2_tx_us": 100}
        ],
    }
    baseline = client.post("/api/v1/verify", json=miss).json()
    assert baseline["all_offsets_pass"] is False

    tracked = dict(miss)
    tracked["window"] = {"hop": 1, "start_us": 0, "end_us": 2000}
    for path in ("/api/v1/verify", "/verify"):
        r = client.post(path, json=tracked)
        assert r.status_code == 200
        assert r.json() == baseline  # byte-for-byte semantic equality
        assert "window" not in r.json()
        assert "transmissions" not in r.json()


def test_request_without_window_is_unchanged():
    r = client.post("/api/v1/verify", json=PAYLOAD)
    assert r.status_code == 200
    body = r.json()
    assert "window" not in body
    assert "transmissions" not in body
