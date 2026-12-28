`timescale 1ns/1ps

// Non-synthesizable behavioral analog sensor model.
// Stubbed out during IXCOM compilation via `[ixcom].instance_stubs` (`./stubConfig`),
// and its undriven output wire `scan_mode` in `verilog_dut_top` is tied to 0 via `[ixcom].tie_nets`.
module ana_sensor_stub (
    input  wire clk,
    output reg  sensor_alert
);
    initial begin
        sensor_alert = 1'b1;
        #17 sensor_alert = 1'b1;
    end
endmodule
