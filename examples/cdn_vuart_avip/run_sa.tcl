# Cadence UART AVIP (test_c_interface/SendData) SA execution script.
# Session context (`debug`, `host`) and TBrun hot-swap (`xc on -xt0 -zt0 -tbrun`,
# `run -swap`) are established in KEMU's generated `run.tcl` beforehand.
# `test.cpp` sends a '#' terminator on UART1 and invokes `c_stop_sim()` on receipt.

run
exit
