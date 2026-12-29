#include <cstdio>
#include "svdpi.h"

extern "C" void sv_notify_sim_done(int total_checks, int err_cnt);

static svScope g_sw_mon_scope = nullptr;

extern "C" void dpi_register_sw_mon() {
    g_sw_mon_scope = svGetScope();
}

extern "C" void dpi_record_sample(int step_idx, int got_val, int exp_val) {
    std::printf(
        "[MIXED_DEMO][DPI] sample #%d: got=0x%04x expected=0x%04x (%s)\n",
        step_idx,
        got_val & 0xFFFF,
        exp_val & 0xFFFF,
        (got_val == exp_val) ? "OK" : "MISMATCH"
    );
    std::fflush(stdout);
}

extern "C" void dpi_report_summary(int total_checks, int error_count) {
    std::printf(
        "[MIXED_DEMO][DPI] summary: total_checks=%d error_count=%d\n",
        total_checks,
        error_count
    );
    std::fflush(stdout);

    svScope prev_scope = svGetScope();
    svScope mon_scope = g_sw_mon_scope ? g_sw_mon_scope : svGetScopeFromName("sw_sim_mon");
    if (mon_scope != nullptr) {
        svSetScope(mon_scope);
        sv_notify_sim_done(total_checks, error_count);
        svSetScope(prev_scope);
    }
}
