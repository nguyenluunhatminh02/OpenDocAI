#!/usr/bin/env python3
"""Load test runner for OpenDoc AI API.

This is a placeholder for load testing infrastructure. A real implementation
would use tools like locust, k6, or wrk to measure throughput and latency
under concurrent load.

Current status: NOT IMPLEMENTED
The field benchmark (run_field_benchmark.py) covers accuracy metrics.
Load testing requires a running server and is typically done in staging.

Usage (when implemented):
    python benchmarks/run_load_test.py --config benchmarks/configs/load.yaml

See docs/operations/metrics-runbook.md §7 for observability gaps.
"""

import sys

print("Load test runner is not yet implemented.", file=sys.stderr)
print("See benchmarks/README.md for benchmark methodology.", file=sys.stderr)
sys.exit(1)
