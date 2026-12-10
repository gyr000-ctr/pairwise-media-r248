
import time

import cases
import core


def main():
    for case in ("mix", "dup", "wide", "cancel", "window"):
        raw, cnt = cases.stream(case, 11)
        core.reset_stats()
        t0 = time.perf_counter()
        got = core.aggregate(cases.split(raw, "whole"))
        dt = (time.perf_counter() - t0) * 1e3
        st = core.stats()
        print("case=%s bytes=%d frames=%d dup=%d evicted=%d skipped=%d staging=%d ms=%.3f"
              % (case, len(raw), got["frames"], got["dup"], got["evicted"],
                 got["skipped"], st["staging"], dt))
    raw, cnt = cases.stream("bulk", 12)
    best = 0.0
    for _ in range(3):
        t0 = time.perf_counter()
        core.aggregate(cases.split(raw, "whole"))
        dt = time.perf_counter() - t0
        rate = len(raw) / dt if dt > 0 else 0.0
        if rate > best:
            best = rate
    print("bulk bytes=%d frames=%d bytes_per_s=%.0f" % (len(raw), cnt, best))
    print("done")


if __name__ == "__main__":
    main()
