`timescale 1ns/1ps

module tb_mixed_top;
    logic        clk = 1'b0;
    logic        rst_n = 1'b0;
    logic        in_valid = 1'b0;
    logic [7:0]  a_in = 8'd0;
    logic [7:0]  b_in = 8'd0;
    wire         out_valid;
    wire  [15:0] out_data;

`ifndef PALLADIUM
    // Software simulation only: under Palladium +1xua, `ixcom_clks` drives `clk` via IXCclkgen.
    always #5 clk = ~clk;
`endif

    import "DPI-C" context function void dpi_record_sample(
        input int step_idx,
        input int got_val,
        input int exp_val
    );
    import "DPI-C" context function void dpi_report_summary(
        input int total_checks,
        input int error_count
    );

`ifdef IXCOM_COMPILE
    initial begin
        $ixc_ctrl("tb_import", "dpi_record_sample");
        $ixc_ctrl("tb_import", "dpi_report_summary");
    end
`endif

    verilog_dut_top u_dut (
        .clk       (clk),
        .rst_n     (rst_n),
        .in_valid  (in_valid),
        .a_in      (a_in),
        .b_in      (b_in),
        .out_valid (out_valid),
        .out_data  (out_data)
    );

    int unsigned step_cnt      = 32'd0;
    int unsigned sample_cnt    = 32'd0;
    int unsigned err_cnt       = 32'd0;
    logic        done_reported = 1'b0;

    function automatic logic [15:0] golden_expected(input int unsigned idx);
        case (idx)
            32'd0:   golden_expected = 16'h001C; // (0 + 3*4)    + 0x0010 = 28
            32'd1:   golden_expected = 16'h003A; // (12 + 5*6)   + 0x0010 = 58
            32'd2:   golden_expected = 16'h0072; // (42 + 7*8)   + 0x0010 = 114
            32'd3:   golden_expected = 16'h00EA; // (98 + 10*12) + 0x0010 = 234
            default: golden_expected = 16'hDEAD;
        endcase
    endfunction

    always @(posedge clk) begin
        step_cnt <= step_cnt + 32'd1;

        if (step_cnt < 32'd8) begin
            rst_n    <= 1'b0;
            in_valid <= 1'b0;
            a_in     <= 8'd0;
            b_in     <= 8'd0;
        end else begin
            rst_n <= 1'b1;
            case (step_cnt)
                32'd10: begin in_valid <= 1'b1; a_in <= 8'd3;  b_in <= 8'd4;  end
                32'd11: begin in_valid <= 1'b1; a_in <= 8'd5;  b_in <= 8'd6;  end
                32'd12: begin in_valid <= 1'b1; a_in <= 8'd7;  b_in <= 8'd8;  end
                32'd13: begin in_valid <= 1'b1; a_in <= 8'd10; b_in <= 8'd12; end
                default: begin
                    in_valid <= 1'b0;
                    a_in     <= 8'd0;
                    b_in     <= 8'd0;
                end
            endcase
        end

        if (rst_n && out_valid && !done_reported) begin
            logic [15:0] exp_v;
            exp_v = golden_expected(sample_cnt);
            dpi_record_sample(int'(sample_cnt), {16'd0, out_data}, {16'd0, exp_v});
            if (out_data !== exp_v) begin
                err_cnt <= err_cnt + 32'd1;
            end
            sample_cnt <= sample_cnt + 32'd1;
        end

        if (!done_reported && ((sample_cnt == 32'd4 && !out_valid) || step_cnt == 32'd128)) begin
            int unsigned final_errs;
            final_errs = (sample_cnt == 32'd4) ? err_cnt : (err_cnt + 32'd1);
            done_reported <= 1'b1;
            dpi_report_summary(int'(sample_cnt), int'(final_errs));
        end
    end
endmodule
