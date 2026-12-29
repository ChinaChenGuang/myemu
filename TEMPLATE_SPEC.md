# KEMU Jinja2 模板渲染字段契约规范（WXE 25.08 基线）

本文档定义 `templates/` 下所有 `.j2` 模板的边界原则、渲染环境约定与**逐模板输入字段契约**。Python 渲染层（M2 `render.py`）与各命令模块（M3–M4）必须严格按本文档构造上下文字典；配置入口规则见 [TOML_SPEC.md](./TOML_SPEC.md)。

---

## 1. 模板与 `tools/` 的边界原则

1. **何时写 Jinja2 模板（`templates/`）**：仅用于**主体骨架固定、少量参数随 `database.toml` / 构建目标 / `session` 变化**的文件（如各阶段 `.csh` 执行脚本、`libmap.rc`、`compilerOptions.qel`、`tieNet.qel`、`keepNet.qel`、`stubConfig`、`run.tcl`）。
2. **何时放独立脚本（`tools/`）**：如果某个文件在**整个项目周期或仅当 CRG / 环境表更新时生成一次**，或属于**独立排错辅助工具**（如解析 DE CRG 时钟表格生成 `clocks.qel`、生成集群级 `computeFarm.json`、构建 `verdi_lib`、扫描编译/仿真报错日志 `emu_scan_log`），**不要做成 Jinja2 模板**，直接在 `tools/` 下提供独立脚本。

---

## 2. 全局渲染约定

- **Jinja2 环境配置**：`StrictUndefined` + `trim_blocks=True` + `lstrip_blocks=True`（任何未传入的变量都会立刻报错，杜绝静默空值）。
- **命名规则**：全部模板变量统一使用小写 `snake_case`；跨模板复用字段保持同名同义（`db_name`、`stage_name`、`emu_root`、`env_vars`、`setup_scripts`、`workdir`、`emu_host`、`et3confg`、`libmaprc`、`opts`）。
- **空串默认值 safety**：模板内带默认值的可选变量统一写成 `{{ var | default('...', true) }}`，保证 Python 传入 `""` 时也能回退到默认值。
- **路径与变量展开责任**：`${VAR}` 展开与相对 `[env].emu_root` 的路径解析**全部在 Python 层完成**；模板只接收最终字符串，不做路径拼接、不读外部环境变量。

---

## 3. 全量模板渲染字段契约（共 15 个模板）

### 3.1 公共环境头模板（`templates/shared/`，1 个）

#### `shared/_env_header.csh.j2`（被全部 `.csh.j2` 通过 `{% include 'shared/_env_header.csh.j2' %}` 引用）

| 变量名 | 类型 | 必填 | 默认/空值行为 | 来源 / Python 推导规则 |
|---|---|---|---|---|
| `stage_name` | `str` | 是 | 无 | 阶段标识（如 `'analysis_vlan'`、`'ixcom_build'`、`'xrun_comp'`、`'sim'`） |
| `db_name` | `str` | 是 | 无 | `[database].name` |
| `emu_root` | `str` | 是 | `''` 时跳过 `setenv EMU_ROOT` | `[env].emu_root`（绝对路径） |
| `env_vars` | `dict[str, str]` | 是 | `{}`（循环为空） | `[env.vars]`（排除 `EMU_ROOT`） |
| `setup_scripts` | `list[str]` | 是 | `[]`（循环为空） | `[env].setup_scripts`（已展开并按 `emu_root` 解析路径） |
| `workdir` | `str` | 是 | `''` 时跳过 `cd` | 执行目录（build 为 `<comdir>/<name>`；sim 为 `<simdir>/<session>`） |

> 注：所有 `{% include 'shared/_env_header.csh.j2' %}` 的 `.csh.j2` 模板，渲染时除下表列出的一级自有变量外，都必须一并传入上述 6 个公共头部变量。

---

### 3.2 IXCOM 统一流模板（`templates/ixcom/`，14 个）

| 模板 | 产物文件名 | 触发条件 | 自身模板变量（除 `_env_header` 外） | WXE 25.08 依据 |
|---|---|---|---|---|
| `ixcom/libmaprc.j2` | `libmap.rc` | `build --act` 包含 `analysis`（或 `all`） | `default_libmaprc`, `worklibs` | `compileIXCOM.pdf` P31–33 |
| `ixcom/gen_clk.csh.j2` | `gen_clk.csh` | `[ixcom].clocks_qel` 非空 | `clocks_qel`, `clk_module`, `clk_timescale`, `clk_hierarchy` | `xecmdref.pdf` P993–997, `compileIXCOM.pdf` P282 |
| `ixcom/analysis_vlan.csh.j2` | `analysis_<mod>_vlan.csh` | module 配有 `verilog_filelist` 或 `[ixcom].clocks_qel` 非空 | `module_name`, `worklib`, `libmaprc`, `define_list`, `opts`, `filelists`, `extra_sources` | `xecmdref.pdf` P969–P972, P975 (`-v`), P977 (`+incdir+path`), `compileIXCOM.pdf` P287, `xecmdref.pdf` P996 & `compileIXCOM.pdf` P141–P142 (`IXCclkgen.sv`)；`${IXCOM_HOME}`/`${MMP_HOME}` 路径为真机安装目录约定 |
| `ixcom/analysis_vhan.csh.j2` | `analysis_<mod>_vhan.csh` | module 配有 `vhdl_filelist` | `module_name`, `worklib`, `libmaprc`, `opts`, `filelists` | `xecmdref.pdf` P950–P951, P955–P957, P962–P963, P967–P968 |
| `ixcom/compilerOptions.qel.j2` | `compilerOptions.qel` | `compiler_options` / `tie_nets` / `keep_nets` 任一非空 | `compiler_options`, `tie_nets`, `keep_nets` | `compileIXCOM.pdf` P47–48, `xecmdref.pdf` P997 |
| `ixcom/tieNet.qel.j2` | `tieNet.qel` | `[ixcom].tie_nets` 非空 | `tie_nets` | `xecmdref.pdf` P501–502 |
| `ixcom/keepNet.qel.j2` | `keepNet.qel` | `[ixcom].keep_nets` 非空 | `keep_nets` | `xecmdref.pdf` P395–396 |
| `ixcom/stubConfig.j2` | `stubConfig` | `[ixcom].instance_stubs` 非空 | `instance_stubs` | `compileIXCOM.pdf` P40–41 |
| `ixcom/ixcom_build.csh.j2` | `ixcom_build.csh` | `build --act` 包含 `ixcom`（或 `all`） | `emu_host`, `et3confg`, `boards`, `libmaprc`, `top`, `clk_module`, `clk_timescale`, `vaelab_opts`, `wipe_modules`, `instance_stubs`, `opts` | `compileIXCOM.pdf` P19/P40–41/P45–46/P163, `emulator.pdf` P13–15 |
| `ixcom/xrun_comp.csh.j2` | `xrun_comp.csh` | `build --act` 包含 `xrun`（或 `all`） | `opts`, `cpp_files` | `compileIXCOM.pdf` P85–88, P92, P155 |
| `ixcom/sim.csh.j2` | `sim.csh` | `kemu sim` | `emu_host`, `et3confg`, `db_path`, `opts`, `run_tcl` | `xecmdref.pdf` P243–249, `DebuggingDesigns.pdf` P15/P26–28/P49–50, `compileIXCOM.pdf` P92, `emulator.pdf` P13–15 |
| `ixcom/run.tcl.j2` | `run.tcl` | `kemu sim --mode hw` | `db_name`, `db_path`, `emu_host`, `session_name`, `runtime_options`, `tdf_file`, `tcl_file` | `DebuggingDesigns.pdf` P49/P52/P31, `xecmdref.pdf` P246/P614–P615/P673/P798/P801/P821/P830/P836/P892/P919/P1215, `emulator.pdf` P14–15 |
| `ixcom/sim_sw.csh.j2` | `sim_sw.csh` | `kemu sim --mode sw` | `db_path`, `sw_opts`, `sw_run_tcl` | `DebuggingDesigns.pdf` P15, `xceliumIXCOM.pdf` P22–P23, `compileIXCOM.pdf` P92, `emulator.pdf` P92, `xecmdref.pdf` P216–P217 |
| `ixcom/sw_run.tcl.j2` | `sw_run.tcl` | `kemu sim --mode sw` | `db_name`, `sw_tcl_file` | `DebuggingDesigns.pdf` P15, `xceliumIXCOM.pdf` P22 |

#### 逐模板字段类型与来源说明

1. **`ixcom/libmaprc.j2`**
   - `default_libmaprc` (`str`): 来自 `[analysis].default_libmaprc`（为空则不输出 `include` 行）。
   - `worklibs` (`list[dict[str, str]]`): 由 `[[analysis.module]]` 去重推导 `[{'name': worklib, 'path': './WORK/' + worklib}, ...]`；当 `[ixcom].clocks_qel` 非空时自动追加 `{'name': 'ixcom_clks', 'path': './WORK/ixcom_clks'}`。
2. **`ixcom/gen_clk.csh.j2`**
   - `clocks_qel` (`str`): 来自 `[ixcom].clocks_qel`（已按 `emu_root` 解析）。
   - `clk_module` (`str`): 固定约定 `'ixcom_clks'`（模板空串兜底 `'ixcom_clks'`）。
   - `clk_timescale` (`str`): 固定约定 `'1ps/1ps'`（模板空串兜底 `'1ps/1ps'`）。
   - `clk_hierarchy` (`str`): 由 `[database].top` 自动推导 `'<top>.'`。
3. **`ixcom/analysis_vlan.csh.j2`**
   - 固定底层库按需检索骨架：内置 `"+incdir+${IXCOM_HOME}/share/etc/ixcom"`、`"+incdir+${MMP_HOME}/utils/cdn_mmp_utils/sv"` 与 `-v "${IXCOM_HOME}/share/etc/ixcom/IXCclkgen.sv"`、`-v "${MMP_HOME}/utils/cdn_mmp_utils/sv/cdn_mmp_utils.sv"`。其中 `vlan -v <library_file>` 按需解析未定义模块的语法依据 `xecmdref.pdf` P975，`+incdir+path` 搜索 `` `include `` 头文件的语法依据 `xecmdref.pdf` P977 与 `compileIXCOM.pdf` P287（确保 `cdn_mmp_utils.sv` 内部 `` `include `` 同目录头文件不触发 `[INCLUDE_OPEN]`），`etc/ixcom/IXCclkgen.sv` 时钟原语库需求对应 `xecmdref.pdf` P996 与 `compileIXCOM.pdf` P141–P142（`<AXIS_HOME>/etc/ixcom/IXCclkgen.sv`）；而 `${IXCOM_HOME}/share/...`（对应真机 `AXIS_HOME = ${IXCOM_HOME}/share`）与 `${MMP_HOME}/utils/cdn_mmp_utils/sv/cdn_mmp_utils.sv` 为目标 Rocky 8 真机环境的实测安装路径约定，运行期由 `database.toml` 的 `[env.vars]`（或 `[env].setup_scripts`）提供 `IXCOM_HOME` 与 `MMP_HOME`。
   - `module_name` (`str`): `module.name`（或独立时钟库 `'ixcom_clks'`）。
   - `worklib` (`str`): `module.worklib or module.name`。
   - `libmaprc` (`str`): 固定传 `'libmap.rc'`。
   - `define_list` (`list[str]`): `[analysis].define_list + module.define_list`（纯宏名）。
   - `opts` (`list[str]`): `[analysis].vlog_opts + module.vlog_opts`。
   - `filelists` (`list[str]`): `module.verilog_filelist`（每项必须为 `*.f` filelist 路径，禁止其他后缀；传给 `vlan -f`，见 `xecmdref.pdf` P971–P972）。
   - `extra_sources` (`list[str]`): 业务模块传 `[]`；当 `[ixcom].clocks_qel` 非空时由独立时钟库脚本 `analysis_ixcom_clks_vlan.csh`（`worklib='ixcom_clks'`, `filelists=[]`）传入 `['./ixcom_clks.sv']`。
4. **`ixcom/analysis_vhan.csh.j2`**
   - `module_name` (`str`), `worklib` (`str`), `libmaprc` (`str`): 同 `analysis_vlan.csh.j2`。
   - `opts` (`list[str]`): `[analysis].vhdl_opts + module.vhdl_opts`。
   - `filelists` (`list[str]`): `module.vhdl_filelist`（配置与编排约束最多 1 项且必须为 `*.f` filelist 路径；模板对每项独立生成一条带 `-work <worklib>` 与 `$status` 检查的 `vhan` 调用，续接调用附加 `-append_log`，绝不在单条命令里拼接多个 `-f`，见 `xecmdref.pdf` P955–P957, P962–P963, P967–P968）。
5. **`ixcom/compilerOptions.qel.j2`、`tieNet.qel.j2`、`keepNet.qel.j2`、`stubConfig.j2`**
   - `compiler_options` (`list[str]`): `[ixcom].compiler_options`。
   - `tie_nets` (`list[list[str]]`): `[ixcom].tie_nets`（每项 `['<net>', '<0|1|width\'b...>']`）。
   - `keep_nets` (`list[str]`): `[ixcom].keep_nets`。
   - `instance_stubs` (`list[str]`): `[ixcom].instance_stubs`（纯点分路径，禁止注释或 QEL 命令）。
6. **`ixcom/ixcom_build.csh.j2`**
   - `emu_host` (`str`), `et3confg` (`str`): 来自 `[emulator.machines][active]`（`et3confg` 非空优先 `unsetenv XE_HOST` + `setenv XE_HOST_FILE`）。
   - `boards` (`str`): `[ixcom].boards`。
   - `libmaprc` (`str`): `'libmap.rc'`。
   - `top` (`str`): `[database].top`。
   - `clk_module` (`str`), `clk_timescale` (`str`): `[ixcom].clocks_qel` 非空时分别传 `'ixcom_clks'` 和 `'1ps/1ps'`，否则传 `''`。
   - `vaelab_opts` (`list[str]`): `[ixcom].vaelab_opts`。
   - `wipe_modules` (`list[str]`): `[ixcom].wipe_modules`（渲染为 `-bbcell <mod>`）。
   - `instance_stubs` (`list[str]`): `[ixcom].instance_stubs`（非空时模板输出 `-instanceStubFile ./stubConfig`）。
   - `opts` (`list[str]`): `[ixcom].opts`（如 `-64`、`-xmcompile`、`-rtlchk warn|error`、`+tran_relax`、`+tb_import_systf+stop`、`+ignoreSimVerCheck` 等）。
7. **`ixcom/xrun_comp.csh.j2`**
   - `opts` (`list[str]`): `[xrun].opts`（模板固定最小骨架 `-64 -elaborate -f xc_work/xrun.f -xmlibdirname hw_lib`；项目级参数如 `-dpi`、软件 TB/AVIP 顶层 `-top <sw_top>`、AVIP `.sv` 源文件、`-timescale 1ps/1ps`、`-Wcxx,...`、`-L`/`-I`/`-l`、`-D...`、`-ignr_warnmax` 统一通过 `opts` 传入；注意 `-top` 指软件 TB/AVIP 顶层，不是 `[database].top`；官方两步流见 `compileIXCOM.pdf` P85–P86, P155）。
   - `cpp_files` (`list[str]`): `[xrun].cpp_files`（已按 `emu_root` 解析路径）。
8. **`ixcom/sim.csh.j2`**
   - `emu_host` (`str`), `et3confg` (`str`): 来自 `[emulator.machines][active]`。
   - `db_path` (`str`): CLI `--db-path` 解析后的绝对路径（模板前置检查 `<db_path>/hw_lib` 存在后，若当前运行目录不存在真实目录 `./hw_lib` 则自动创建/更新软链 `ln -snf "<db_path>/hw_lib" ./hw_lib`，使 `xeDebug -xmlibdirname hw_lib` 开箱可跑）。
   - `opts` (`list[str]`): `[sim].opts`（运行期 `xeDebug` 选项，如 `-fsdb`、`-gui`、`--ncsim`、`-xmfatal NOTEXP`、`+AUTOTERM`、`'-sv_lib <so>'`（SA 模式 AVIP 才需要））。
   - `run_tcl` (`str`): 固定传 `'run.tcl'`，模板以 `--input` 传入。
9. **`ixcom/run.tcl.j2`**
   - 固定前缀 `debug "{{ db_path }}" -session {{ session_name }}` / `host {{ emu_host }}`（`xeDebug` 不会隐式建立 SA 调试会话与主机上下文，见 `DebuggingDesigns.pdf` P49/P52、`xecmdref.pdf` P614–P615/P673、`emulator.pdf` P14–15）。
   - `db_name` (`str`): `[database].name`。
   - `db_path` (`str`): CLI `--db-path` 解析后的绝对路径，传给 `debug` 作为 `<dbPath>`。
   - `emu_host` (`str`): 来自 `[emulator.machines][active].host`，传给 `host` 作为目标机台 `<hostname>`。
   - `session_name` (`str`): 由 `sim.py` 通过 `pwd.getpwuid(os.getuid()).pw_name`（不读外部 `os.environ`）自动生成的 `<username>_session_<MMDDHHMMSS>`（如 `chen_session_1216190342`；注意 CLI `--session` 仅用于命名外层工作目录 `<simdir>/<session>/`）。`debug -session` 会在运行目录内创建 `<session_name>.session/` 并切换为当前目录以归集 `xe.msg`、波形等产物；`tdf_file` 与 `tcl_file` 为基于 `emu_root` 解析后的绝对路径，因此 `sdl` 与 `source` 不受目录切换影响（`xecmdref.pdf` P615）。
   - `runtime_options` (`list[str]`): `[sim].runtime_options`（固定 Runtime XEL 配置行，已展开 `${VAR}`；非空时逐行原样渲染在 `host {{ emu_host }}` 之后、`tdf_file`/`tcl_file` 之前，用于 ICE/SA 模式固定步骤，如 SA 的 `xeset allowExtraForcing warn` / `xeset mtHost {host1 host2}`（参数化写法，`xecmdref.pdf` P919） / `xc on -xt0 -zt0 -tbrun` / `run -swap`（`DebuggingDesigns.pdf` P49/P53/P57、`xecmdref.pdf` P798/P801/P892/P919/P1215）或 ICE 的 `download` / `configPM -vd|-stb|-la`（`DebuggingDesigns.pdf` P31））。
   - `tdf_file` (`str`): `[sim].tdf_file`（已解析路径；空串则不渲染 `sdl` 段）。
   - `tcl_file` (`str`): `[sim].tcl_file`（已解析路径；空串则不渲染 `source` 段）。
10. **`ixcom/sim_sw.csh.j2`**
   - 继承 `shared/_env_header.csh.j2`，显式执行 `unsetenv XE_HOST` / `unsetenv XE_HOST_FILE` 防止硬件主机环境变量泄露；以 `xrun -R -64 -xmlibdirname hw_lib ... -input <sw_run_tcl>` 复用同一份 `hw_lib` 运行纯软件仿真（`DebuggingDesigns.pdf` P15、`xceliumIXCOM.pdf` P22–P23、`compileIXCOM.pdf` P92）。
   - `db_path` (`str`): CLI `--db-path` 解析后的绝对路径（安全软链必需的 `hw_lib`/`xc_work`、存在的编译期 DB 目录 `dbFiles`/`QTDB`/`PDB`/`WORK`/`AxisWork`/`PARTITIONS`/`fullDesign.vwdb`/`rmxs.sig.vwdb`/`cellList` 以及可选 `.design` 隐藏文件，供 `libxcrt` 读取与避免 `legacy-50795`，`emulator.pdf` P92、`xecmdref.pdf` P216–P217）。
   - `sw_opts` (`list[str]`): `[sim].sw_opts`（透传给 `xrun -R`，如 `'-xmfatal NOTEXP'`、`'-status'`、`'-exit'`）。
   - `sw_run_tcl` (`str`): 固定传 `'sw_run.tcl'`，模板以 `-input` 传入。
11. **`ixcom/sw_run.tcl.j2`**
   - 纯软件仿真 Tcl 入口，严禁包含 `debug` / `host` / `xc on` / `run -swap` / `sdl` 等硬件或 `xeDebug` XEL 命令（`DebuggingDesigns.pdf` P15、`xceliumIXCOM.pdf` P22）。
   - `db_name` (`str`): `[database].name`。
   - `sw_tcl_file` (`str`): `[sim].sw_tcl_file`（已解析绝对路径；非空时检查存在并 `source`，留空时默认输出 `run` 与 `exit`）。

---

## 4. 静态契约校验

任何模板新增或修改变量时，必须同步更新本文档并运行静态 AST + `StrictUndefined` 校验：

```bash
python3 -c '
import pathlib
from jinja2 import Environment, FileSystemLoader, meta
env = Environment(loader=FileSystemLoader("templates"))
for p in sorted(pathlib.Path("templates").rglob("*.j2")):
    rel = str(p.relative_to("templates"))
    print(f"{rel:32s} -> {sorted(meta.find_undeclared_variables(env.parse(p.read_text())))}")
'
```
