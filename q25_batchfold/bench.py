
import time

import cases
import core


def main():
    for case in ("mix", "dup", "wide", "gap", "cancel"):
        raw, cnt = cases.stream(case, 11)
        core.reset_stats()
        t0 = time.perf_counter()
        got = core.fold(cases.split(raw, "whole"))
        dt = (time.perf_counter() - t0) * 1e3
        st = core.stats()
        print("case=%s bytes=%d frames=%d dedup=%d skipped=%d staging=%d ms=%.3f sum=%.17g"
              % (case, len(raw), got["frames"], got["dedup"], got["skipped"],
                 st["staging"], dt, got["sum"]))
    raw, cnt = cases.stream("bulk", 12)
    best = 0.0
    for _ in range(3):
        t0 = time.perf_counter()
        core.fold(cases.split(raw, "whole"))
        dt = time.perf_counter() - t0
        rate = len(raw) / dt if dt > 0 else 0.0
        if rate > best:
            best = rate
    print("bulk bytes=%d frames=%d bytes_per_s=%.0f" % (len(raw), cnt, best))
    print("done")


if __name__ == "__main__":
    main()
