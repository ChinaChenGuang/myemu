# Mixed-HDL (SystemVerilog TB -> Verilog DUT -> VHDL MAC + SV stage) SA run script.
# Session context (`debug`, `host`) and TBrun hot-swap (`xc on -xt0 -zt0 -tbrun`,
# `run -swap`) are established in KEMU's generated `run.tcl` beforehand.

run
puts "[MIXED_DEMO][XEL] keepNet tb_mixed_top.u_dut.vhdl_mac_val = [value %h tb_mixed_top.u_dut.vhdl_mac_val]"
exit
