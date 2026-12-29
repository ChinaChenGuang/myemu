`timescale 1ns/1ps

module sv_post_stage
    import demo_pkg::*;
(
    input  logic        clk,
    input  logic        rst_n,
    input  logic        scan_mode,
    input  logic        in_valid,
    input  logic [15:0] in_data,
    output logic        out_valid,
    output logic [15:0] out_data
);
    stage_state_e state_q;
    logic [15:0]  biased_comb;

    always_comb begin
        if (scan_mode) begin
            biased_comb = 16'hFFFF;
        end else begin
            biased_comb = in_data + BIAS_CONST;
        end
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            state_q   <= ST_IDLE;
            out_valid <= 1'b0;
            out_data  <= 16'h0000;
        end else begin
            out_valid <= in_valid;
            if (in_valid) begin
                state_q  <= ST_BUSY;
                out_data <= biased_comb;
            end else if (state_q == ST_BUSY) begin
                state_q  <= ST_HOLD;
            end
        end
    end
endmodule
