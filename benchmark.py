"""Opt-in event throughput benchmark for opal-bus.

Provisions an ISOLATED throwaway service (ephemeral 127.0.0.1 ports, temp SQLite DB), exercises
publication over REST and raw ZeroMQ at sustained rates, measures each pipeline stage separately,
and prints a human-readable summary (--json for machine-readable output).

    .venv/bin/python benchmark.py                        # defaults
    .venv/bin/python benchmark.py --duration 15 --json bench.json
    .venv/bin/python benchmark.py --rates 100,1000 --rule-counts 1,25

What is measured, per scenario:
  publish_rate   events/min actually accepted by the publisher path (send loop wall time)
  publish_lat    mean per-request acceptance latency, ms (REST only; ZMQ send is fire-and-forget)
  drain_s        seconds for the final (marker) event to become retrievable via
                 GET /api/v1/event/{id} after the last send (observer lag)
  exec_s         seconds for the marker event's execution record to reach a terminal state
                 (requires >=1 enabled rule; skipped when rule_count == 0)

Interpretation notes:
  - Kernel 0.6.0 retires /api/v1/health/* and the details.stats counters, so drain and execution
    progress are proven by a marker event: the LAST accepted send carries a known id, and because
    the observer consumes sequentially, its landing implies the backlog before it was processed.
    Per-event observed/matched counts, queue depth and drop counters are no longer REST-observable.
  - publish_rate vs drain_s separates publisher acceptance from observer processing; a growing
    drain_s means the observer is the bottleneck, not ingress.
  - Rule-count scenarios isolate rule-evaluation cost; a no-match rule (condition false) still
    forces evaluation.
  - This is a single-machine smoke benchmark, not a load test: results depend on host speed.
  - NOT run in CI; run it manually when you need numbers.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx
import yaml
import zmq

ROOT = Path(__file__).resolve().parent
READY_TIMEOUT_S = 30
DRAIN_TIMEOUT_S = 60


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_config(tmp: Path) -> Path:
    cfg = {
        "version": 1,
        "server": {"host": "127.0.0.1", "port": free_port()},
        "zeromq": {
            "publishers": f"tcp://127.0.0.1:{free_port()}",
            "subscribers": f"tcp://127.0.0.1:{free_port()}",
            "max_event_bytes": 1048576,
            "curve": {"enabled": False},
        },
        "security": {
            "rest_auth": {"enabled": False, "token_env": "OPAL_EVENT_API_TOKEN"},
            "http_action_allowlist": [{"host": "127.0.0.1", "ports": [9000], "schemes": ["http"]}],
        },
        "execution": {
            "max_workers": 4,
            "queue_size": 10000,
            "default_timeout_seconds": 10,
            "overflow": "drop_and_log",
            "retry_enabled": False,
            "max_output_bytes": 4096,
        },
        "persistence": {
            "database": str(tmp / "bench.db"),
            "event_mode": "all",
            "retention_days": 365,
            "execution_history_enabled": True,
        },
        "actions": [
            {
                "id": "bench_noop",
                "type": "python",
                "enabled": True,
                "module": "opal_event.plugins.example",
                "function": "handle_event",
                "timeout_seconds": 10,
            }
        ],
        "rules": [],
    }
    path = tmp / "opal_event.yaml"
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return path


def wait_ready(base_url: str) -> None:
    deadline = time.monotonic() + READY_TIMEOUT_S
    # kernel 0.6.0 retires /api/v1/health/* — topic discovery is the cheap readiness signal.
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base_url}/api/v1/topic/", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise TimeoutError("service did not become ready")


def _event_visible(client: httpx.Client, base_url: str, event_id: str) -> bool:
    try:
        return client.get(f"{base_url}/api/v1/event/{event_id}", timeout=10).status_code == 200
    except httpx.HTTPError:
        return False


_TERMINAL_EXECUTION = frozenset({"completed", "failed", "dropped"})


def _marker_execution(client: httpx.Client, base_url: str, event_id: str) -> dict | None:
    try:
        r = client.get(f"{base_url}/api/v1/execution/", params={"event_id": event_id, "limit": 1}, timeout=10)
    except httpx.HTTPError:
        return None
    items = r.json() if r.status_code == 200 else []
    return items[0] if items else None


def _delete_rule(client: httpx.Client, base_url: str, rule_id: str) -> None:
    r = client.get(f"{base_url}/api/v1/rule/{rule_id}", timeout=10)
    assert r.status_code == 200, f"GET /rules/{rule_id} -> {r.status_code}"
    d = client.delete(f"{base_url}/api/v1/rule/{rule_id}", headers={"If-Match": r.headers.get("etag", "")}, timeout=10)
    assert d.status_code in (204, 404), f"DELETE /rules/{rule_id} -> {d.status_code}"


def configure_rules(client: httpx.Client, base_url: str, rule_count: int, scenario_tag: str) -> None:
    """Replace any prior benchmark rules with exactly ``rule_count`` fresh rules:
    K-1 that always evaluate but never match + 1 that matches -> bench_noop.
    Fails fast if cleanup or creation didn't leave the catalog exactly as intended."""
    for rid in [r["id"] for r in client.get(f"{base_url}/api/v1/rule/", timeout=10).json()]:
        if rid.startswith("bench_rule_"):
            _delete_rule(client, base_url, rid)
    for i in range(rule_count):
        matching = i == rule_count - 1
        body = {
            "id": f"bench_rule_{scenario_tag}_{i}",
            "enabled": True,
            "topic": "bench.*",
            "conditions": [
                # matching rule: seq>=0 (always true); others: eq -1 (evaluates but never matches)
                {"path": "data.seq", "operator": "gte" if matching else "eq", "value": 0 if matching else -1}
            ],
            "actions": ["bench_noop"] if matching else [],
        }
        etag = client.get(f"{base_url}/api/v1/rule/", timeout=10).headers["etag"]
        r = client.post(f"{base_url}/api/v1/rule/", json=body, headers={"If-Match": etag}, timeout=10)
        assert r.status_code == 201, f"rule create -> {r.status_code}: {r.text[:200]}"

    # Fail fast if the catalog doesn't contain EXACTLY the intended benchmark rules — a leftover
    # from a failed delete or a create that didn't land would silently skew the measurement.
    catalog = {r["id"] for r in client.get(f"{base_url}/api/v1/rule/", timeout=10).json()}
    bench = {rid for rid in catalog if rid.startswith("bench_rule_")}
    expected = {f"bench_rule_{scenario_tag}_{i}" for i in range(rule_count)}
    assert bench == expected, f"catalog has unexpected benchmark rules: {sorted(bench ^ expected)}"


def run_scenario(client, pub, base_url, name, *, mode, rate_per_min, duration_s, rule_count) -> dict:
    tag = re.sub(r"[^a-z0-9]", "", name.lower().replace("bench-", ""))
    configure_rules(client, base_url, rule_count, tag)
    target = int(rate_per_min / 60 * duration_s)
    interval = 60 / rate_per_min
    lat_ms: list[float] = []
    marker_id = str(uuid.uuid4())
    marker_sent = False

    t_send0 = time.monotonic()
    sent = failed = 0
    for i in range(target):
        deadline = t_send0 + (i + 1) * interval
        last = i == target - 1
        envelope = {"topic": "bench.throughput", "source": f"bench-{mode}", "data": {"seq": i}}
        if last:
            envelope["id"] = marker_id
        if mode == "rest":
            t0 = time.monotonic()
            r = client.post(f"{base_url}/api/v1/event/", json=envelope, timeout=30)
            lat_ms.append((time.monotonic() - t0) * 1000)
            if r.status_code == 202:
                sent += 1
                if last:
                    marker_id = r.json().get("id", marker_id)
                    marker_sent = True
            else:
                failed += 1
        else:
            try:
                pub.send_multipart([b"bench.throughput", json.dumps(envelope).encode()])
                sent += 1
                if last:
                    marker_sent = True
            except zmq.ZMQError:
                failed += 1
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)
    send_s = time.monotonic() - t_send0

    # Observer drain: the marker is the last accepted send; sequential observer consumption means
    # its landing implies the preceding backlog was processed. No marker -> nothing to wait for.
    drain_s = None
    if marker_sent:
        t_drain0 = time.monotonic()
        while time.monotonic() - t_drain0 < DRAIN_TIMEOUT_S:
            if _event_visible(client, base_url, marker_id):
                drain_s = time.monotonic() - t_drain0
                break
            time.sleep(0.25)

    # Marker execution: with >=1 rule the marker matches bench.* -> exactly one execution; wait
    # (bounded) for it to reach a terminal state so the next scenario isn't polluted by leftovers.
    exec_s = None
    exec_terminal = rule_count == 0
    if rule_count >= 1 and marker_sent:
        t_exec0 = time.monotonic()
        while time.monotonic() - t_exec0 < DRAIN_TIMEOUT_S:
            ex = _marker_execution(client, base_url, marker_id)
            if ex and ex.get("status") in _TERMINAL_EXECUTION:
                exec_s = time.monotonic() - t_exec0
                exec_terminal = True
                break
            time.sleep(0.25)

    row = {
        "scenario": name,
        "mode": mode,
        "rate_target": rate_per_min,
        "rules": rule_count,
        "sent": sent,
        "failed": failed,
        "status": "ok" if (drain_s is not None and exec_terminal and failed == 0) else "incomplete",
        "publish_rate": round(sent / (send_s / 60 or 1)),
        "publish_lat_ms": round(sum(lat_ms) / len(lat_ms), 2) if lat_ms else None,
        "drain_s": round(drain_s, 2) if drain_s is not None else f">{DRAIN_TIMEOUT_S}",
        "exec_s": round(exec_s, 2) if exec_s is not None else (None if rule_count == 0 else f">{DRAIN_TIMEOUT_S}"),
    }
    return row


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--duration", type=float, default=10.0, help="seconds per scenario (default 10)")
    ap.add_argument("--rates", default="100,1000,10000", help="comma-separated events/min targets")
    ap.add_argument("--rule-counts", default="1", help="comma-separated rule counts for scaling scenarios")
    ap.add_argument("--json", dest="json_path", help="also write results to this JSON file")
    args = ap.parse_args()
    rates = [int(x) for x in args.rates.split(",")]
    rule_counts = [int(x) for x in args.rule_counts.split(",")]

    tmp = Path(tempfile.mkdtemp(prefix="opal_bench_"))
    cfg_path = make_config(tmp)
    cfg = yaml.safe_load(cfg_path.read_text())
    base_url = f"http://127.0.0.1:{cfg['server']['port']}"
    pub_ep = cfg["zeromq"]["publishers"]

    svc = subprocess.Popen([sys.executable, "-m", "opal_event", "--config", str(cfg_path), "--log-level", "error"], cwd=ROOT)
    try:
        wait_ready(base_url)
        ctx = zmq.Context()
        pub = ctx.socket(zmq.PUB)
        pub.connect(pub_ep)
        time.sleep(0.5)  # PUB/SUB slow-joiner — the spec-documented bound, not a hidden race fix
        client = httpx.Client(timeout=30)
        rows = []
        try:
            rows.append(
                run_scenario(
                    client,
                    pub,
                    base_url,
                    f"rest-{rates[0]}/min",
                    mode="rest",
                    rate_per_min=rates[0],
                    duration_s=args.duration,
                    rule_count=1,
                )
            )
            for rc in rule_counts:
                for rate in rates:
                    rows.append(
                        run_scenario(
                            client,
                            pub,
                            base_url,
                            f"zmq-{rate}/min rules={rc}",
                            mode="zmq",
                            rate_per_min=rate,
                            duration_s=args.duration,
                            rule_count=rc,
                        )
                    )
        finally:
            client.close()
            pub.close(linger=0)
            ctx.term()

        cols = (
            "scenario",
            "sent",
            "fail",
            "pub/min",
            "lat_ms",
            "drain_s",
            "exec_s",
            "status",
        )
        vals = (
            "scenario",
            "sent",
            "failed",
            "publish_rate",
            "publish_lat_ms",
            "drain_s",
            "exec_s",
            "status",
        )
        widths = (22, 6, 5, 9, 8, 9, 9, 11)
        hdr = "".join(f"{c:<{w}}" for c, w in zip(cols, widths, strict=True))
        print("\n" + hdr + "\n" + "-" * len(hdr))
        for r in rows:
            print("".join(f"{str(r[k]):<{w}}" for k, w in zip(vals, widths, strict=True)))
        if args.json_path:
            Path(args.json_path).write_text(json.dumps(rows, indent=2))
            print(f"\nJSON written to {args.json_path}")
        return 0
    finally:
        svc.terminate()
        try:
            svc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            svc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
