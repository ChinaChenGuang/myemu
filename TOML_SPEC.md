# KEMU `database.toml` 配置文件规范（IXCOM 统一流 · WXE 25.08 基线）

本文档定义 `kemu` 的 `database.toml` 配置结构、Section 职责边界、环境变量规则与校验约束（精简 v1 基线版；后续按实际需求再逐步丰富）。所有工具参数、环境变量与脚本语法均对照 `${WXE_DOC_DIR}/` 官方 WXE 25.08 手册（`compileIXCOM.pdf`、`emulator.pdf`、`DebuggingDesigns.pdf`、`xecmdref.pdf`、`xceliumIXCOM.pdf`）。

---

## 1. 设计约定（仅 8 个 Section）

1. **职责单一、能省则省**：全面收敛为 **IXCOM 统一流（兼容 ICE / Target / SpeedBridge 场景）**，删掉独立 ICE 段与非核心预处理/冗余字段，仅保留 8 个顶层 Section：

| Section | 职责定位 | 核心字段 |
|---|---|---|
| `[database]` | Database 身份与唯一顶层 | `name`、`top` |
| `[env]` / `[env.vars]` | 运行环境、变量与全局 LSF 调度 | `emu_root`、`setup_scripts`、`bsub`、`queues`、`bsub_opts`、`[env.vars]` |
| `[emulator]` / `[emulator.machines]` | Palladium 硬件机器池与激活目标 | `active`、`[emulator.machines]`（`host`、可选 `et3confg`） |
| `[analysis]` / `[[analysis.module]]` | RTL/TB 库映射与前端分析 | `max_workers`、`default_libmaprc`、`vlog_opts`、`vhdl_opts`、`define_list`、`module` |
| `[ixcom]` | `ixcom` 编译、裁剪、QEL 与时钟 | `boards`、`vaelab_opts`、`wipe_modules`、`instance_stubs`、`compiler_options`、`tie_nets`、`keep_nets`、`clocks_qel`、`opts` |
| `[xrun]` | HVL/软件侧编译链接（`xrun -elaborate`） | `opts`、`cpp_files` |
| `[sim]` | 运行期仿真（`xeDebug`） | `tcl_file`、`tdf_file`、`runtime_options`、`opts` |
| `[release]` | 交付打包规则 | `dest_dir`、`db_prefix`、`include`、`exclude` |

2. **严格接口与路径规则**：
   - **唯一 CLI 参数**：仅支持 `--db-cfg <db_name>`（无 `-db` 别名；未带 `.toml` 后缀时自动补全），无 `ice`/`ixcom` 二级子命令（统一为 `kemu build` / `kemu sim` / `kemu release`）。
   - **严格环境隔离**：Python 侧绝不读取外部 shell 环境变量；`[env].emu_root` 必须为绝对路径，并在生成的 `.csh` 脚本第 1 行导出 `setenv EMU_ROOT '<emu_root>'`。
   - **路径基准与变量展开**：TOML 配置内部的相对路径（支持 `../`）统一以 `[env].emu_root` 为基准解析；CLI 配置文件参数 `--db-cfg` 按普通文件系统路径相对当前工作目录（`$PWD`）定位（未带 `.toml` 时自动补全，不做 `${VAR}` 展开）；其余 CLI 路径参数（`--comdir` / `--db-path` / `--simdir`）先展开 `${VAR}`，再将相对路径以执行命令时的当前工作目录（`$PWD`）为基准解析（如需指向项目根下路径，可显式写 `${EMU_ROOT}/...` 或绝对路径）；TOML 内部变量引用**只支持 `${VAR}` 写法**（禁止裸 `$VAR`），且仅从 `EMU_ROOT` 与 `[env.vars]` 解析。
   - **全局一套 LSF 配置**：`bsub`、`queues`、`bsub_opts` 仅在 `[env]` 配置，不在各阶段重复覆写。
   - **书写风格**：UTF-8 + LF；字符串默认用单引号 `'...'`（避免正则 `\` 二次转义）；完整命令行 flag 与参数值写在同一字符串元素中（如 `'-timescale 1ns/1ps'`）。

---

## 2. Section 与字段详细规范

### 2.1 `[database]` — Database 元信息与顶层

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `name` | string | **是** | - | Database 名称（仅 `[A-Za-z0-9_-]+`），决定编译目录 `<comdir>/<name>/` 与 `release` 命名；且必须与配置文件名主干完全一致（如 `ixcom_database.toml` ↔ `name = 'ixcom_database'`） |
| `top` | string | **`build` 时是** | `''` | 唯一顶层模块名（design 例化在 testbench 内；渲染为 `ixcom` 的 `+dut+<top>`、`-top <top>` 与 `+targetTop+<top>`，`compileIXCOM.pdf` P19, P282） |

---

### 2.2 `[env]` 与 `[env.vars]` — 运行环境与全局 LSF

`[env]` 字段：

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `emu_root` | string | **是** | - | 项目根目录绝对路径（TOML 内部相对路径与 `${EMU_ROOT}` 的锚点）；脚本开头导出 `setenv EMU_ROOT` |
| `setup_scripts` | list[str] | 否 | `[]` | 在 `setenv` 之后、`cd` 之前按序 `source` 的脚本列表（相对 `emu_root` 或绝对路径） |
| `bsub` | bool | 否 | `false` | 全局 LSF 开关；`false` 本地 `tcsh` 直接执行，`true` 走 `bsub` 提交 |
| `queues` | list[str] | 否 | `[]` | 全局 LSF 队列列表（供 `bsub -q` 及 `tools/emu_gen_computefarm` 使用；每项必须非空且禁止包含空白字符） |
| `bsub_opts` | list[str] | 否 | `[]` | 全局 `bsub` 附加参数（如 `['-Is']`） |

`[env.vars]`（可选，自由键值表；键名须满足 `[A-Za-z_][A-Za-z0-9_]*`）：定义需要在 `.csh` 头部 `setenv` 导出、或在 TOML 中用 `${VAR}` 引用的变量（如版本号、`XE_SA_FAST_DOWNLOAD`、`DBE_HOST`、`TCLLIB` 开关等）；禁止定义与 `[env].emu_root` 冲突的 `EMU_ROOT`，且不可同时设置 `XE_HOST` 与 `XE_HOST_FILE`（`emulator.pdf` P14）。

---

### 2.3 `[emulator]` 与 `[emulator.machines]` — 硬件机器池

| `[emulator]` 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `active` | string | **是** | - | 当前激活的机器别名，必须存在于 `[emulator.machines]` 中 |

`[emulator.machines]` 每项可写成 TOML inline table `alias = { host = '...', et3confg = '...' }`：
- `host`（必填）：硬件主机名（`et3confg` 为空时导出 `setenv XE_HOST`）；
- `et3confg`（可选）：`.et3confg` 路径（非空时模板自动 `unsetenv XE_HOST` 并导出 `setenv XE_HOST_FILE`，`emulator.pdf` P13–P15）。

---

### 2.4 `[analysis]` 与 `[[analysis.module]]` — 模块分析（`vlan` / `vhan`）

对应 `kemu build --act` 包含 `analysis`（如 `analysis`、`analysis,ixcom`、`all`；生成 `libmap.rc` 并并发执行 `vlan` / `vhan`，`compileIXCOM.pdf` P31–P33、`xecmdref.pdf` P950, P969）。

`[analysis]` 字段：

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `max_workers` | int | 否 | `4` | `[[analysis.module]]` 并发编译线程上限 |
| `default_libmaprc` | string | 否 | `''` | 可选，标准库映射文件（如 `STD`/`IEEE`/`AXIS`），非空时在 `libmap.rc` 开头生成 `include <path>`（禁止包含空白字符，`compileIXCOM.pdf` P31–P33） |
| `vlog_opts` | list[str] | 否 | `[]` | 所有 Verilog/SV 模块共享的 `vlan` 额外选项（模板已内置 `-sv`、`-libmaprc libmap.rc` 及底层库配套 `"+incdir+${IXCOM_HOME}/share/etc/ixcom"`、`"+incdir+${MMP_HOME}/utils/cdn_mmp_utils/sv"` 与按需检索 `-v "${IXCOM_HOME}/share/etc/ixcom/IXCclkgen.sv"`、`-v "${MMP_HOME}/utils/cdn_mmp_utils/sv/cdn_mmp_utils.sv"`；其中 `vlan -v` 语法见 `xecmdref.pdf` P975、`+incdir+path` 见 `xecmdref.pdf` P977，`IXCclkgen.sv` 原语需求见 `xecmdref.pdf` P996 / `compileIXCOM.pdf` P141–P142，具体 `${IXCOM_HOME}/share/...` 与 `${MMP_HOME}/utils/...` 目录布局为目标 Rocky 8 真机实测安装约定，运行期需由 `[env.vars]` 或 `setup_scripts` 提供 `IXCOM_HOME` 与 `MMP_HOME`） |
| `vhdl_opts` | list[str] | 否 | `[]` | 所有 VHDL 模块共享的 `vhan` 额外选项（模板已内置 `-libmaprc libmap.rc`） |
| `define_list` | list[str] | 否 | `[]` | 共享宏定义（写纯宏名如 `'PALLADIUM'`，每项必须非空且禁止包含空白字符，模板自动拼 `+define+`，`xecmdref.pdf` P969） |

`[[analysis.module]]` 单项字段（当 `--act` 包含 `analysis` 或为 `all` 时至少配置 1 项）：
- `name`（必填，模块间唯一）、`worklib`（默认同 `name`，写入 `libmap.rc`）、`verilog_filelist` / `vhdl_filelist`（至少填一项；**只能填写 `.f` 后缀的 filelist 路径（`*.f`，且文件名主干非空）**，禁止填写 `.v`/`.sv`/`.vhd`/`.vhdl`/`.list`/`.fl`/`.F` 等其他格式；直接消费 DE 交付的干净可编译 `.f` filelist，`kemu` 不做 filelist 清洗；`vhan -f` 见 `xecmdref.pdf` P956–P957，`vlan -f` 见 `xecmdref.pdf` P971–P972）、模块级 `define_list`（每项禁止包含空白字符）/ `vlog_opts` / `vhdl_opts`（追加在全局之后）。
- **VHDL 单库约束（`xecmdref.pdf` P950–P951, P955–P957）**：单次 `vhan` 调用仅能通过 `-work <library>` 编译到单一逻辑库，因此每个 `[[analysis.module]]` 的 `vhdl_filelist` **最多只能配置 1 项**；若存在多个独立 VHDL 逻辑库（如 `gdc_lib`、`isp_lib`、`linflex3_lib`），必须分别声明为多个 `[[analysis.module]]`，以便全部自动注册到 `libmap.rc` 并按 `max_workers` 并发执行各自独立的 `analysis_<mod>_vhan.csh`。
- **调度与保留名约束**：`analysis` 阶段按 `worklib` 分组执行——同一 `worklib` 内任务严格串行（首错即跳过同库后续任务，避免并行写库冲突），不同 `worklib` 之间按 `max_workers` 并发执行；当 `[ixcom].clocks_qel` 非空时，`[[analysis.module]]` 的 `name` 与 `worklib` 均不得使用保留名 `ixcom_clks`。

---

### 2.5 `[ixcom]` — IXCOM 编译配置（`ixcom` / `ixclkgen`）

对应 `kemu build --db-cfg <db_name> --comdir <path> --act <analysis|ixcom|xrun|all|stage1,stage2,...> [--gen-only]`（支持逗号分隔的无重复多阶段顺序执行，如 `analysis,ixcom`；硬件模式固定启用 `+1xua`）。

| 字段               | 类型            | 必填 | 默认值 | 说明                                                                                                                                                                                                                                                                                                                                                          |
|--------------------|-----------------|------|--------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `boards`           | string          | 否   | `''`   | 硬件板卡/域分配（导出 `setenv XE_BOARDS '<boards>'`，如 `'0-11'`，`emulator.pdf` P13–P15）                                                                                                                                                                                                                                                                    |
| `vaelab_opts`      | list[str]       | 否   | `[]`   | 透传给 `-vaelabargs` 的选项列表（如 `['-parallel 64', '-keepRtlSymbol', '-keepAllFlipFlop']`，`compileIXCOM.pdf` P163）                                                                                                                                                                                                                                       |
| `wipe_modules`     | list[str]       | 否   | `[]`   | 不可综合/模拟模块裁剪名单，在 `ixcom` 中逐项渲染为 `-bbcell <mod>` 删除定义与全部例化（`compileIXCOM.pdf` P45–P46）                                                                                                                                                                                                                                           |
| `instance_stubs`   | list[str]       | 否   | `[]`   | 可选，实例裁剪 RTL 层次路径列表（点分格式如 `'top.mid1.bot'`）；非空时由 `stubConfig.j2` 渲染纯文本 `./stubConfig` 并传给 `ixcom -instanceStubFile ./stubConfig`（`compileIXCOM.pdf` P40–P41）                                                                                                                                                                |
| `compiler_options` | list[str]       | 否   | `[]`   | 可选，写入 `./compilerOptions.qel` 的 QEL/Tcl 配置行（`ixcom` 自动读取，`compileIXCOM.pdf` P47–P48、`xecmdref.pdf` P997）                                                                                                                                                                                                                                    |
| `tie_nets`         | list[list[str]] | 否   | `[]`   | 可选，二元数组 `[['<net>', '<0|1|width\'b...>'], ...]`；非空时由 `tieNet.qel.j2` 生成 `./tieNet.qel`（`tieNet -add {<net> <val>}`，`xecmdref.pdf` P501–P502）并在 `compilerOptions.qel` 中 `source`                                                                                                                                                           |
| `keep_nets`        | list[str]       | 否   | `[]`   | 可选，保留信号列表；非空时由 `keepNet.qel.j2` 生成 `./keepNet.qel`（`keepNet -add {<net>}`，`xecmdref.pdf` P395–P396）并在 `compilerOptions.qel` 中 `source`（注：`ixcom -directiveFile` 方案见 `compileIXCOM.pdf` P202，留待后续验证）                                                                                                                  |
| `clocks_qel`       | string          | 否   | `''`   | 可选，由 `tools/emu_gen_clocks` 生成的 `clocks.qel` 路径；非空时调用 `ixclkgen` 按固定约定生成时钟模块并并入编译（模块名 `ixcom_clks`、timescale `1ps/1ps`、hierarchy `<database.top>.`，`xecmdref.pdf` P993–P997、`compileIXCOM.pdf` P282）                                                                                                                                      |
| `opts`             | list[str]       | 否   | `[]`   | 传给 `ixcom` 的额外命令行参数；模板仅固定最小骨架（`+sv -ua -libmaprc ... +dut+... -top ... +1xua +targetTop+...`），项目级开关（如 `'-64'`、`'-xmcompile'`、`'-rtlchk warn'`、`'+tran_relax'`、`'+tb_import_systf+stop'`、`'+ignoreSimVerCheck'`、`'-xmvlogargs "-delay_trigger"'`）统一在此配置（两步编译时需包含 `'-xmcompile'`，`compileIXCOM.pdf` P85） |

---

### 2.6 `[xrun]` — HVL / 软件侧编译链接（`xrun -elaborate`）

对应两步编译流中 `ixcom -xmcompile` 之后的 HVL/AVIP 软件侧链接阶段（生成固定输出库 `./hw_lib`，`compileIXCOM.pdf` P85–P88, P92, P155）。模板固定骨架为 `xrun -64 -elaborate -f xc_work/xrun.f -xmlibdirname hw_lib`（不含固定 `-dpi` / `-top`，这些项目级参数由 `[xrun].opts` 透传）。

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `opts` | list[str] | 否 | `[]` | 传给 `xrun` 的额外选项或源文件（如 `'-dpi'`、软件 TB/AVIP 顶层 `'-top <sw_top>'`、AVIP `.sv`、`'-timescale 1ps/1ps'`、`'-Wcxx,-std=c++17'`、`'-D_GLIBCXX_USE_CXX11_ABI=1'`，以及 `-L`/`-I`/`-l`/`-defineall`/`-ignr_warnmax` 等 Makefile 项目级参数）；注意这里的 `-top` 指软件 TB/AVIP 顶层，不是 `[database].top`（`compileIXCOM.pdf` P85–P86, P155） |
| `cpp_files` | list[str] | 否 | `[]` | 可选，AVIP/DPI 所需的 C++ 源文件路径列表（相对 `[env].emu_root` 或绝对路径） |

---

### 2.7 `[sim]` — 运行期仿真（硬件加速 `xeDebug` / 软件仿真 `xrun -R`）

对应 `kemu sim --db-cfg <db_name> --db-path <path> --simdir <path> --session <session_dir> [--mode hw|sw] [--gen-only]`：
- **`--mode hw`（默认 · 硬件加速 SA）**：固定以 `xeDebug -xmlibdirname hw_lib ... --input run.tcl` 启动（`xeDebug` 语法与选项见 `xecmdref.pdf` P243–P249；SA 模式运行步骤见 `DebuggingDesigns.pdf` P15, P26–P28, P49–P50）。CLI `--session <session_dir>` 决定外层运行目录 `<simdir>/<session_dir>/`；`--db-path` 用于前置检查 `<db_path>/hw_lib` 是否存在并在运行目录自动创建/更新 `./hw_lib -> <db_path>/hw_lib` 软链，同时作为 `run.tcl` 中 `debug "<db_path>" -session <session_name>` 的 `<dbPath>`；`<session_name>` 由 `sim.py` 通过 `pwd.getpwuid(os.getuid()).pw_name`（不读外部 `os.environ`）自动生成为 `<username>_session_<MMDDHHMMSS>`（如 `chen_session_1216190342`），`debug -session` 会在运行目录内创建 `<session_name>.session/` 并切换为当前目录以归集 `xe.msg`、波形等产物（`xecmdref.pdf` P614–P615）。日志由 `xeDebug` 默认写入 `xeDebug.log`（`xecmdref.pdf` P248）。
- **`--mode sw`（复用 `hw_lib` 纯软件仿真 · 无硬件机台）**：参考官方 `cdn_vuart_avip` `xm_hwRun_pd_dpi_f.csh` 与 WXE 25.08 手册（`DebuggingDesigns.pdf` P15、`xceliumIXCOM.pdf` P22–P23、`compileIXCOM.pdf` P92、`emulator.pdf` P92、`xecmdref.pdf` P216–P217），渲染 `sim_sw.csh` 与 `sw_run.tcl`：显式 `unsetenv XE_HOST` / `unsetenv XE_HOST_FILE`，安全软链必需的 `hw_lib`/`xc_work` 与存在的编译期 DB 目录（`dbFiles`/`QTDB`/`PDB` 等，供 `libxcrt` 读取 `xc_work/pdb.ucdb` 与 `dbFiles/memoryInfo`）并直接调用 `xrun -R -64 -xmlibdirname hw_lib ... -input sw_run.tcl`，**不包含** `debug`、`host`、`xc on`、`run -swap` 或 `sdl` 命令（默认 `sw_run.tcl` 仅输出 `run` 与 `exit`）。该模式不校验 `[emulator].active`。

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `tcl_file` | string | 否 | `''` | `--mode hw` 下在 `run.tcl` 中 `source` 的用户仿真 Tcl 脚本（波形 dump、跑控等统一在其中维护）；`run.tcl` 固定先执行 `debug "<db_path>" -session <session_name>` 与 `host <emu_host>` 建立 SA 调试会话与主机上下文（分别来自 `--db-path`、自动生成的 `<username>_session_<MMDDHHMMSS>` 与 `[emulator.machines][active].host`；`tdf_file`/`tcl_file` 均为基于 `emu_root` 解析的绝对路径，不受 `debug -session` 切换工作目录影响；`xeDebug` 不像 `xrun -R` 那样隐式执行 `debug .` / `host .`，`DebuggingDesigns.pdf` P49/P52、`xecmdref.pdf` P614–P615/P673、`emulator.pdf` P14–P15） |
| `tdf_file` | string | 否 | `''` | 可选，`--mode hw` 下引用手工编写的 SDL `.tdf` 触发文件（渲染 `sdl -setFile` / `sdl -load` / `sdl -enable`） |
| `runtime_options` | list[str] | 否 | `[]` | 可选，`--mode hw` 下写入 `run.tcl` 的固定 Runtime XEL 配置行（逐行原样渲染在 `host <emu_host>` 之后、`tdf_file`/`tcl_file` 之前，支持 `${VAR}` 展开）；用于按模式设置固定步骤，例如 SA 的 `xeset allowExtraForcing warn`、`xeset mtHost {host1 host2}`（或 `xeset mtHost "LSF 10 bsub -q dpaq"`，`xecmdref.pdf` P919 要求带参数；裸 `xeset mtHost` 仅查询不启用）、`xc on -xt0 -zt0 -tbrun`、`run -swap`（`DebuggingDesigns.pdf` P49/P53/P57、`xecmdref.pdf` P798/P801/P892/P919/P1215）或 ICE 的 `download` / `configPM -vd|-stb|-la`（`DebuggingDesigns.pdf` P31） |
| `opts` | list[str] | 否 | `[]` | `--mode hw` 下透传给 `xeDebug` 的运行期选项，如 `-fsdb`（Novas/Verdi 波形，`-shm` 为默认 SimVision，启动后不可切换，`xecmdref.pdf` P244–P246）、`-gui`、`--ncsim`、`-xmfatal NOTEXP`、`+AUTOTERM`、`'-sv_lib <so>'`（SA 模式 AVIP 所需的 `.so`，ICE 模式不需要；路径相对运行目录或绝对路径）。其中 `--ncsim` / `+AUTOTERM` / `-xmlibdirname` 未收录于本地手册的 `xeDebug` 选项集，属工程实测参数 |
| `sw_tcl_file` | string | 否 | `''` | 可选，`--mode sw` 下在 `sw_run.tcl` 中 `source` 的纯软仿 Tcl 脚本（相对 `[env].emu_root` 或绝对路径，严禁包含 `debug`/`host`/`xc on`/`run -swap` 等 `xeDebug` XEL 命令）；留空时默认渲染 `run` + `exit` |
| `sw_opts` | list[str] | 否 | `[]` | 可选，`--mode sw` 下透传给 `xrun -R -64 -xmlibdirname hw_lib` 的运行期选项（如 `'-xmfatal NOTEXP'`、`'-status'`、`'-exit'`、`'+NOTERM'`） |

---

### 2.8 `[release]` — 发布打包配置

对应 `kemu release --db-cfg <db_name> --comdir <path> --type <tar|DB>`（收集 `<comdir>/<database.name>/` 下的文件，缺失任意 `include` 项即报错中止）：
- `dest_dir`（必填）、`db_prefix`（默认 `'database'`）、`include`（必填，相对路径模式，支持 `**` 跨目录递归匹配）、`exclude`（可选，基于 `fnmatchcase` 匹配相对路径及祖先目录前缀的单层通配列表，刻意不支持 `**` 递归语法；`include`/`exclude` 均禁止空串、首尾空白、绝对路径与 `..`）。
- 输出：`--type tar` → `<dest_dir>/<db_prefix>_<name>_<yymmddhhmm>.tar.gz`；`--type DB` → `<dest_dir>/<db_prefix>_<name>_<yymmddhhmm>/`。

---

## 3. 校验规则与完整示例

- **严格字段校验**：除自由键值表 `[env.vars]`（key 满足 `[A-Za-z_][A-Za-z0-9_]*`）与 `[emulator.machines]`（key 满足 `[A-Za-z0-9_-]+`）外，任意 Section 写入未定义字段直接报错并提示合法键列表；所有命名类字段（`database.name`、`analysis.module[].name`/`worklib`、`ixcom.wipe_modules[]`、`release.db_prefix`、`--session`）仅允许 `[A-Za-z0-9_-]+`；所有字符串列表字段禁止包含空串/纯空白元素与控制字符，所有路径字段禁止包含引号或控制字符；`verilog_filelist` / `vhdl_filelist` 仅允许 `*.f` 文件列表路径（禁止其他后缀或目录路径）；配置文件名主干须与 `[database].name` 严格一致，否则加载报错。
- **按需校验**：各子命令仅校验当前执行阶段必需的 Section（如 `build --act analysis` 不校验 `[release]`；`build --act analysis,ixcom` 会同时校验 `analysis` 与 `ixcom` 所需字段；`release` 不校验 `[database].top` 与 `[[analysis.module]]`）。
- 完整示例见：[examples/ixcom_database.toml](./examples/ixcom_database.toml)
- 模板渲染字段契约见：[TEMPLATE_SPEC.md](./TEMPLATE_SPEC.md)
