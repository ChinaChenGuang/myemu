`timescale 1ns/1ps

package demo_pkg;
    localparam logic [15:0] BIAS_CONST = 16'h0010;

    typedef enum logic [1:0] {
        ST_IDLE = 2'b00,
        ST_BUSY = 2'b01,
        ST_HOLD = 2'b10
    } stage_state_e;
endpackage
