# Not usable: timing quantized by the runner's wait

Measured at `f718f23`, whose runner timed each launch around
`Popen.wait(timeout=...)`. On Python 3.12 that call polls `waitpid` with
sleeps that double up to 50 ms, so every sample was rounded up to the next
poll point (63.5, 113.5, 163.5 ms, ...). The fix is `5f75119`; trigrep's own
waits on ripgrep had the same loop and were fixed in `5d0b533`. These samples
are kept as recorded and are not used by the report, which selects runs by
measuring commit. The gate and build-cost runs from the same pass are
unaffected (they time seconds-long steps), but are superseded by the pass at
the later commit.
