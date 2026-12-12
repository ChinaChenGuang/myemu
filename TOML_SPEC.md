# KEMU `database.toml` 配置文件规范（IXCOM 统一流 · WXE 24.05 基线）

本文档定义 `kemu` 的 `database.toml` 配置结构、Section 职责边界、环境变量规则与校验约束（v1 基线版；进入 M1 编码前可根据协作评审意见微调字段命名）。所有工具参数、环境变量与脚本语法均对照 `/home/chen/proj/Cadence/wxe_doc/` 官方 WXE 24.05 手册（`compileIXCOM.pdf`、`emulator.pdf`、`DebuggingDesigns.pdf`、`xecmdref.pdf`）。

---

## 1. 设计约定（仅 8 个 Section）

1. **职责单一、无冗余语法**：全面收敛为 **IXCOM 统一流（兼容 ICE / Target / SpeedBridge 场景）**，删掉独立 ICE 段，仅保留 8 个顶层 Section：

| Section | 职责定位 | 核心字段 |
|---|---|---|
| `[database]` | Database 身份与唯一顶层 | `name`、`top` |
| `[env]` / `[env.vars]` / `[env.farm]` | 运行环境、变量与全局 LSF 调度 | `emu_root`、`setup_scripts`、`bsub`、`queues`、`bsub_opts`、`[env.vars]`、`[env.farm]` |
| `[emulator]` / `[emulator.machines]` | Palladium 硬件机器池与激活目标 | `active`、`target_system`、`[emulator.machines]`（`host`、`et3confg`、可选 `target_system`） |
| `[filelist]` | 源码清洗规则（供 `tools/emu_filelist_process` 使用） | `delete`、`replace` |
| `[analysis]` / `[[analysis.module]]` | RTL/TB 分析与不可综合模块裁剪 | `max_workers`、`vlog_opts`、`vhdl_opts`、`define_list`、`wipe_modules`、`module` |
| `[ixcom]` | `ixcom` 编译、板卡分配、Stub 与时钟 | `boards`、`hw_mode`、`parallel_hdlice`、`vaelab_opts`、`instance_stubs`、`compiler_options`、`tie_nets`、`keep_nets`、`clocks_qel`、`opts` |
| `[sim]` / `[sim.wave]` / `[sim.tdf]` | 运行期仿真、波形与手工触发定义 | `tcl_file`、`opts`、`target_run_scripts`、`run_cmd`、`auto_exit`、`extra_lines`、`wave`、`tdf` |
| `[release]` | 交付打包规则 | `dest_dir`、`db_prefix`、`include`、`exclude` |

2. **严格接口与路径规则**：
   - **唯一 CLI 参数**：仅支持 `--db <db_name>`（无 `-db` 别名；未带 `.toml` 后缀时自动补全），无 `ice`/`ixcom` 二级子命令（统一为 `kemu build` / `kemu sim` / `kemu release`）。
   - **严格环境隔离**：Python 侧绝不读取外部 shell 环境变量；`[env].emu_root` 必须为绝对路径，并在生成的 `.csh` 脚本第 1 行导出 `setenv EMU_ROOT '<emu_root>'`。
   - **路径基准与变量展开**：配置与 CLI（`--comdir` / `--db-path` / `--simdir`）中的相对路径（支持 `../`）统一以 `[env].emu_root` 为基准解析；TOML 内部变量引用**只支持 `${VAR}` 写法**（禁止裸 `$VAR`），且仅从 `EMU_ROOT` 与 `[env.vars]` 解析。
   - **全局一套 LSF 配置**：`bsub`、`queues`、`bsub_opts` 与 `[env.farm]` 仅在 `[env]` 配置，不在各阶段重复覆写。
   - **书写风格**：UTF-8 + LF；字符串默认用单引号 `'...'`（避免正则 `\` 二次转义）；完整命令行 flag 与参数值写在同一字符串元素中（如 `'-timescale 1ns/1ps'`）。

---

## 2. Section 与字段详细规范

### 2.1 `[database]` — Database 元信息与顶层

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `name` | string | **是** | - | Database 名称（仅 `[A-Za-z0-9_-]+`），决定编译目录 `<comdir>/database/<name>/` 与 `release` 命名 |
| `top` | string | **`build` 时是** | `''` | 唯一顶层模块名（design 例化在 testbench 内；渲染为 `ixcom` 的 `+dut+<top>`、`-top <top>` 与 `+targetTop+<top>`，`compileIXCOM.pdf` P19, P311） |

---

### 2.2 `[env]`、`[env.vars]` 与 `[env.farm]` — 运行环境与全局 LSF

`[env]` 字段：

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `emu_root` | string | **是** | - | 项目根目录绝对路径（相对路径与 `${EMU_ROOT}` 的唯一锚点）；脚本开头导出 `setenv EMU_ROOT` |
| `setup_scripts` | list[str] | 否 | `[]` | 在 `setenv` 之后、`cd` 之前按序 `source` 的脚本列表（相对 `emu_root` 或绝对路径） |
| `bsub` | bool | 否 | `false` | 全局 LSF 开关；`false` 本地 `tcsh` 直接执行，`true` 走 `bsub` 提交 |
| `queues` | list[str] | 否 | `[]` | 全局 LSF 队列列表（供 `bsub -q` 及 `tools/emu_gen_computefarm` 使用） |
| `bsub_opts` | list[str] | 否 | `[]` | 全局 `bsub` 附加参数（如 `['-Is']`） |

`[env.vars]`（可选，自由键值表）：定义需要在 `.csh` 头部 `setenv` 导出、或在 TOML 中用 `${VAR}` 引用的变量（如版本号、`XE_SA_FAST_DOWNLOAD`、`DBE_HOST`、`TCLLIB` 开关等）；禁止定义与 `[env].emu_root` 冲突的 `EMU_ROOT`，且不可同时设置 `XE_HOST` 与 `XE_HOST_FILE`（`emulator.pdf` P16）。

`[env.farm]`（可选，供 `tools/emu_gen_computefarm` 生成官方 `computeFarm.json`，`emulator.pdf` P117–P119）：`farm_name`（`'LSF'` / `'NC'` / `'custom'`）、`full_design`、`partitions`、`buckets`、`import`、`dbg_prepare`。

---

### 2.3 `[emulator]` 与 `[emulator.machines]` — 硬件机器池

| `[emulator]` 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `active` | string | **硬件编译/仿真时是** | `''` | 当前激活的机器别名，对应 `[emulator.machines]` 中的 key |
| `target_system` | string | 否 | `'Z2'` | 默认目标机型（`'Z2'` / `'Z3'` / `'Z3_Lsystem'`） |

`[emulator.machines]` 每项可写成 TOML inline table `alias = { host = '...', et3confg = '...' }`：
- `host`（必填）：硬件主机名（`et3confg` 为空时导出 `setenv XE_HOST`）；
- `et3confg`（可选）：`.et3confg` 路径（非空时模板自动 `unsetenv XE_HOST` 并导出 `setenv XE_HOST_FILE`，`emulator.pdf` P15–P17）；
- `target_system`（可选）：单机覆写机型。

---

### 2.4 `[filelist]` — 源码清洗规则（供独立工具使用）

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `delete` | list[str] | 否 | `[]` | 正则列表；命中任意一条的行被删除（先执行） |
| `replace` | list[list[str]] | 否 | `[]` | 有序二元数组 `[['old_regex', 'new_str'], ...]`（后执行） |

---

### 2.5 `[analysis]` 与 `[[analysis.module]]` — 模块分析与裁剪（`vlan` / `vhan`）

对应 `kemu build --act analysis`（生成 `libmap.rc` 并并发执行 `vlan` / `vhan`，`compileIXCOM.pdf` P32–P34、`xecmdref.pdf` P972, P1007）。

`[analysis]` 字段：

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `max_workers` | int | 否 | `4` | `[[analysis.module]]` 并发编译线程上限 |
| `vlog_opts` | list[str] | 否 | `[]` | 所有 Verilog/SV 模块共享的 `vlan` 额外选项（模板已内置 `-sv` 与 `-libmaprc libmap.rc`） |
| `vhdl_opts` | list[str] | 否 | `[]` | 所有 VHDL 模块共享的 `vhan` 额外选项（模板已内置 `-libmaprc libmap.rc`） |
| `define_list` | list[str] | 否 | `[]` | 共享宏定义（写纯宏名如 `'PALLADIUM'`，模板自动拼 `+define+`，`xecmdref.pdf` P1007） |
| `wipe_modules` | list[str] | 否 | `[]` | 不可综合/模拟模块裁剪名单，在 `ixcom` 中逐项渲染为 `-bbcell <mod>` 删除定义与全部例化（`compileIXCOM.pdf` P46–P48） |

`[[analysis.module]]` 单项字段（`build --act analysis|all` 时至少配置 1 项）：
- `name`（必填）、`worklib`（默认同 `name`，写入 `libmap.rc`）、`verilog_filelist` / `vhdl_filelist`（至少填一项）、模块级 `define_list` / `vlog_opts` / `vhdl_opts`（追加在全局之后）。

---

### 2.6 `[ixcom]` — IXCOM 编译配置（`ixcom` / `ixclkgen`）

对应 `kemu build --db <db_name> --comdir <path> --act <analysis|comp|all> [--gen-only]`。

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `boards` | string | 否 | `''` | 硬件板卡/域分配（导出 `setenv XE_BOARDS '<boards>'`，如 `'0-11'`，`emulator.pdf` P15–P16） |
| `hw_mode` | bool | 否 | `true` | `true` 启用硬件加速（`+1xua`）；`false` 仅软件仿真 |
| `parallel_hdlice` | int | 否 | `4` | 传给 `-vaelabargs "... -parallel <N>"`（`compileIXCOM.pdf` P190） |
| `vaelab_opts` | list[str] | 否 | `[]` | 透传给 `-vaelabargs` 的额外选项（如 `['-keepRtlSymbol']`，模板自动追加 `-keepAllFlipFlop`） |
| `instance_stubs` | `list[str]` | 否 | `[]` | 可选，实例裁剪 RTL 层次路径列表（点分格式如 `'top.mid1.bot'`）；非空时由 `stubConfig.j2` 渲染纯文本 `./stubConfig` 并传给 `ixcom -instanceStubFile ./stubConfig`（`compileIXCOM.pdf` P42–P43） |
| `compiler_options` | `list[str]` | 否 | `[]` | 可选，写入 `./compilerOptions.qel` 的 QEL/Tcl 配置行（`ixcom` 自动读取，`compileIXCOM.pdf` P49–P50、`xecmdref.pdf` P1058） |
| `tie_nets` | `list[list[str]]` | 否 | `[]` | 可选，二元数组 `[['<net>', '<0|1|width\'b...>'], ...]`；非空时由 `tieNet.qel.j2` 生成 `./tieNet.qel`（`tieNet -add {<net> <val>}`，`xecmdref.pdf` P492–P493）并在 `compilerOptions.qel` 中 `source` |
| `keep_nets` | `list[str]` | 否 | `[]` | 可选，保留信号列表；非空时由 `keepNet.qel.j2` 生成 `./keepNet.qel`（`keepNet -add {<net>}`，`xecmdref.pdf` P374–P375）并在 `compilerOptions.qel` 中 `source`（注：`ixcom -directiveFile` 方案见 `compileIXCOM.pdf` P235–P239，留待后续验证） |
| `clocks_qel` | string | 否 | `''` | 可选，由 `tools/emu_gen_clocks` 生成的 `clocks.qel` 路径；非空时调用 `ixclkgen` 生成时钟模块并并入编译（`compileIXCOM.pdf` P286, P311） |
| `opts` | list[str] | 否 | `[]` | 传给 `ixcom` 的额外命令行参数（如 `['-xmvlogargs "-delay_trigger"', '-enableCrossLibPkgReference']`） |

---

### 2.7 `[sim]`、`[sim.wave]` 与 `[sim.tdf]` — 运行期仿真（`xrun -R`）

对应 `kemu sim --db <db_name> --db-path <path> --simdir <path> --session <name> [--gen-only]`（`DebuggingDesigns.pdf` P14、`xecmdref.pdf` P606, P812–P813, P833–P859）。

- `[sim]`：`tcl_file`（在 `run.tcl` 中 `source`）、`opts`（传给 `xrun -R`）、`target_run_scripts`（Target 初始化 Tcl 脚本列表）、`run_cmd`（留空则不自动输出 `run`）、`auto_exit`（默认 `false`）、`extra_lines`（`sim.csh` 尾部追加命令）。
- `[sim.wave]`（可选）：`enable`（默认 `false`）、`name`（默认 `'wave'`，渲染 `database -open <name> -into <name>.shm -default`）、`probe_scripts`、`probes`。
- `[sim.tdf]`（可选，仅支持引用手工编写的 `.tdf` 文件）：`tdf_file`、`halt_on_trigger`（`sdl -haltOnTrigger 1`）、`auto_probe`（`sdl -auto on`）。

---

### 2.8 `[release]` — 发布打包配置

对应 `kemu release --db <db_name> --comdir <path> --type <tar|DB>`（收集 `<comdir>/database/<database.name>/` 下的文件，缺失任意 `include` 项即报错中止）：
- `dest_dir`（必填）、`db_prefix`（默认 `'database'`）、`include`（必填）、`exclude`（通配符排除列表）。
- 输出：`--type tar` → `<dest_dir>/<db_prefix>_<name>_<yymmddhhmm>.tar.gz`；`--type DB` → `<dest_dir>/<db_prefix>_<name>_<yymmddhhmm>/`。

---

## 3. 校验规则与完整示例

- **严格字段校验**：除自由键值表 `[env.vars]` 与 `[emulator.machines]`（key 满足 `[A-Za-z0-9_-]+`）外，任意 Section 写入未定义字段直接报错并提示合法键列表；所有命名类字段（`database.name`、`analysis.module[].name`/`worklib`、`wipe_modules[]`、`release.db_prefix`、`--session`）仅允许 `[A-Za-z0-9_-]+`。
- **按需校验**：各子命令仅校验当前执行阶段必需的 Section（如 `build --act analysis` 不校验 `[release]`；`release` 不校验 `[emulator]` 与 `[[analysis.module]]`）。
- 完整示例见：[examples/ixcom_database.toml](./examples/ixcom_database.toml)
