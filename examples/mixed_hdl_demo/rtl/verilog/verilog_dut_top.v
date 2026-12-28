`timescale 1ns/1ps

module verilog_dut_top (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        in_valid,
    input  wire [7:0]  a_in,
    input  wire [7:0]  b_in,
    output wire        out_valid,
    output wire [15:0] out_data
);
    // Preserved via `[ixcom].keep_nets` (`tb_mixed_top.u_dut.vhdl_mac_val`)
    wire [15:0] vhdl_mac_val;
    wire        vhdl_mac_valid;

    // Driven by `u_ana_sensor` in RTL; after `instance_stubs` empties `u_ana_sensor`,
    // `[ixcom].tie_nets` ties `tb_mixed_top.u_dut.scan_mode` to 0.
    wire        scan_mode;

    ana_sensor_stub u_ana_sensor (
        .clk          (clk),
        .sensor_alert (scan_mode)
    );

    // Direct instantiation of VHDL entity `vhdl_mac_core` (resolved via `ixcom -L vhdl_lib`)
    vhdl_mac_core u_vhdl_mac (
        .clk       (clk),
        .rst_n     (rst_n),
        .en        (in_valid),
        .a_in      (a_in),
        .b_in      (b_in),
        .mac_out   (vhdl_mac_val),
        .valid_out (vhdl_mac_valid)
    );

    // Instantiation of SystemVerilog pipeline post-processing stage
    sv_post_stage u_sv_post (
        .clk       (clk),
        .rst_n     (rst_n),
        .scan_mode (scan_mode),
        .in_valid  (vhdl_mac_valid),
        .in_data   (vhdl_mac_val),
        .out_valid (out_valid),
        .out_data  (out_data)
    );
endmodule
