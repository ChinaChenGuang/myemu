`timescale 1ns/1ps

module sw_sim_mon;
    import "DPI-C" context function void dpi_register_sw_mon();
    export "DPI-C" function sv_notify_sim_done;

    initial begin
        dpi_register_sw_mon();
        $display("[MIXED_DEMO] Software HVL monitor ready.");
    end

    function void sv_notify_sim_done(input int total_checks, input int err_cnt);
        if (total_checks == 4 && err_cnt == 0) begin
            $display("[MIXED_DEMO] PASS: all %0d mixed-HDL (SV -> Verilog -> VHDL) checks matched.", total_checks);
        end else begin
            $display("[MIXED_DEMO] FAIL: total_checks=%0d err_cnt=%0d.", total_checks, err_cnt);
        end
        $stop;
    endfunction
endmodule
