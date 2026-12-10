
import time

import cases
import core


def main():
    for case in ("mix", "pairs", "skew", "conflict", "evict"):
        raw, cnt = cases.stream(case, 11)
        core.reset_stats()
        t0 = time.perf_counter()
        got = core.join(cases.split(raw, "whole"))
        dt = (time.perf_counter() - t0) * 1e3
        st = core.stats()
        print("case=%s bytes=%d frames=%d pairs=%d evicted=%d peak=%d skipped=%d ms=%.3f"
              % (case, len(raw), got["frames"], got["pairs"], got["evicted"],
                 got["peak"], got["skipped"], dt))
    raw, cnt = cases.stream("bulk", 12)
    best = 0.0
    for _ in range(3):
        t0 = time.perf_counter()
        core.join(cases.split(raw, "whole"))
        dt = time.perf_counter() - t0
        rate = len(raw) / dt if dt > 0 else 0.0
        if rate > best:
            best = rate
    print("bulk bytes=%d frames=%d bytes_per_s=%.0f" % (len(raw), cnt, best))
    print("done")


if __name__ == "__main__":
    main()
