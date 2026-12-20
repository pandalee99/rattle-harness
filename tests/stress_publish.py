"""Measure streaming a full 64 MiB log budget at default and maximum per-stream limits.

The reports and input strings are constructed before tracing. The use of
NUL bytes maximizes escaping, and a non-BMP label exposes accidental copying
of an entire XML document into a wide Unicode string. This is a serializer
benchmark, not a measurement of test or OS memory.
"""

import time
import tracemalloc

from test_publish import case, cli, processes, reports


class CountedSink:
    def __init__(self):
        self.size = 0

    def write(self, chunk):
        self.size += len(chunk)
        return len(chunk)

    def flush(self):
        pass


def measure(stream_size):
    report = reports.new(cli.parse(["run", "-q", "--output-limit", str(stream_size)]))
    budget = reports.LogBudget()
    count = budget.remaining // stream_size
    data = b"\0" * stream_size
    result = processes.Observation("exit", 50, 1, 1024, len(data), 0, data, b"")
    for i in range(count):
        record = case(i, "ledger🌍")
        record["attempts"][0]["processes"] = [budget.capture(result, "plain", "passed")]
        report["tests"].append(record)
    report.update(exit_code=0)
    report["summary"].update(discovered=count, matched=count, selected=count, attempts=count, passed=count)
    if budget.remaining or budget.omitted:
        raise AssertionError("the report should retain exactly its log budget")
    print(f"{count} synthetic cases with {len(data)} NUL bytes each", flush=True)
    reports.junit(reports.new(cli.parse(["run"])))  # load XML support
    for name, render in (("JUnit", reports._write_junit), ("JSON", reports._json)):
        sink = CountedSink()
        tracemalloc.start()
        started = time.monotonic()
        render(sink, report)
        elapsed = time.monotonic() - started
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        print(
            f"{name} {sink.size} bytes in {elapsed:.3f}s, incremental Python heap peak {peak} bytes",
            flush=True,
        )
        if peak >= 8 << 20 or sink.size < 6 * len(data) * count:
            raise AssertionError("report was truncated or retained too much encoded data")


def main():
    measure(65536)
    measure(16 << 20)  # Each stream alone expands to a 96 MiB JSON string.


if __name__ == "__main__":
    main()
