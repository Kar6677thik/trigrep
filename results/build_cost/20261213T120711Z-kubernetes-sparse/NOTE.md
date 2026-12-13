# Failed memory gate, kept as a negative result

This first Kubernetes sparse build peaked at 5,505,829 kB of tree PSS, above the
2,097,152 kB gate of SPEC 4.4. A diagnostic rerun with the per-process
breakdown put the peak in the parent process during the one intermediate merge
pass (85 runs against a fan-in of 64): `write_run` joined every record of the
merged run in memory before writing it.

Fixed in `db060cd` (`fix(build): stream merged runs to disk`). The rebuild at
`6fcce24`, `results/build_cost/20261213T123135Z-kubernetes-sparse/`, peaked at
675,405 kB and produced an index with the same seal
(`f6358e4bcf5d1418...`), so the fix changed memory use and not the index bytes.

The timings here were taken while other jobs kept the shared host's load average
near 10; they are not used for any reported build cost.
