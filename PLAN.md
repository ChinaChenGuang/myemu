# KEMU 项目开发计划（IXCOM 统一流）

## 1. 项目定位与开发原则

`kemu` 是基于 Python 的 Palladium **IXCOM 统一流（兼容 ICE / Target / SpeedBridge 场景）** 编译、仿真与发布脚本编排工具，严格遵循 Cadence WXE 25.08 官方手册语法；**不再单独维护独立 ICE（`vavlog`/`vavhdl`/`vaelab`/`xeCompile` 独立链路）流程**。核心链路为：

```text
CLI 参数 + database.toml -> Python 解析与严格校验 -> Jinja2 渲染 xxx.csh / xxx.tcl / libmap.rc -> 执行（支持多线程 / 可选 LSF）
```

*(注：`computeFarm.json` 生成（`tools/emu_gen_computefarm`）、`clocks.qel` 生成（`tools/emu_gen_clocks`，当前提供基于纯标准库 `.xlsx` 的 try-flow 版本，待 DE CRG 正式表格就绪后对齐列映射）、Verdi Lib 库生成（`tools/emu_gen_verdi_lib`，`vhdlcom`/`vericom`）与错误日志快速提取（`tools/emu_scan_log`）拆分为独立专属脚本工具，保持 `kemu` 核心简洁；DE 交付干净可编译的 `*.f` filelist，由 `[[analysis.module]]` 直接消费，不再在 `kemu` 内做 filelist 清洗。)*

**开发原则**：
1. **宁可死板也不留冗余写法**：CLI 与配置规范保持严格单一，不引入兼容别名、兜底分支或双形态写法；核心定位是简单可维护的模板渲染与可执行脚本调度工具，而不是“灵活”的通用框架。
2. **简单易懂、可维护**：生成的 `.csh` / `.tcl` / `libmap.rc` 直观可读，工程师能直接看懂生成产物并快速排查问题。
3. **官方手册强对齐**：所有命令行选项、QEL/XEL/Tcl 语句与 `computeFarm.json` 结构均以 `${WXE_DOC_DIR}/` 官方 WXE 25.08 手册为唯一准绳（`WXE_DOC_DIR` 指向直接存放 PDF 的目录）。

---

## 2. 团队协作规范（GitHub Flow）

`main` 分支永远保持可用，**禁止直接向 `main` 提交或推送**；每次开发都按以下 6 步走独立新分支（绝不复用已合并的旧分支）：

1. **拉取最新代码**：`git switch main && git pull origin main`。
2. **新建清晰分支**：`git switch -c <type>/<topic>`（如 `feat/...`、`fix/...`、`docs/...`、`refactor/...`），单分支只聚焦一件事。
3. **本地开发并提交**：在该分支完成修改与验证后执行 `git commit`。
4. **推送到 GitHub**：`git push -u origin <分支名>`。
5. **发起 PR 并请求协作者 Review**：向 `main` 发起 Pull Request，指定协作者 Review；跑通单元测试并等待对方明确 Approve 同意后再 Merge（有评审意见则在原 PR 分支继续修改推送）。
6. **合并与清理**：Merge 到 `main` 后删除远程分支与本地分支（`git push origin --delete <分支名>`、`git switch main && git pull origin main --prune && git branch -d <分支名>`）；推荐在 GitHub 仓库设置开启 *Automatically delete head branches* 自动删除已合并的远程分支。
7. **运行环境隔离**：实际跑 Palladium 项目的目录固定在稳定 tag / commit（如 `v0.1`），与日常开发分支分离，避免开发改动打断正在运行的环境。
8. **当前阶段说明**：M0–M6 以及 M7 的 `tools/emu_gen_computefarm`、`tools/emu_gen_verdi_lib`、`tools/emu_scan_log`、`tools/emu_gen_clocks`（try-flow Excel 解析版）与离线知识字典 `docs/` 均已开发完成（全量 `unittest` 通过）；待 DE CRG 正式时钟表格格式就绪后按需调整 `tools/emu_gen_clocks` 列映射（Issue #16），当前进入 Rocky 8 真机实测验证阶段。

---

## 3. 技术选型与运行约束

- **Python 版本与依赖**：Python 3.11+（标准库 `tomllib`、`concurrent.futures.ThreadPoolExecutor`、`argparse`），外部依赖仅 `jinja2`。
- **内置工具命令**（版本通过 `[env].setup_scripts` 的 `PATH` 控制，均核对 WXE 25.08 手册）：
  - **分析**：`vlan`（Verilog/SV，`xecmdref.pdf` P969–P970）、`vhan`（VHDL，`xecmdref.pdf` P950–P951）、`libmap.rc`（`compileIXCOM.pdf` P31–P33）；
  - **时钟**：`ixclkgen`（消费 `tools/emu_gen_clocks` 生成的 `clocks.qel`，`xecmdref.pdf` P993–P997，`compileIXCOM.pdf` P282）；
  - **编译**：单次 `ixcom`（兼容 SA 与 ICE/Target 场景，`compileIXCOM.pdf` P19–P48, P162–P187, P282，`xecmdref.pdf` P997；模块裁剪通过 `[ixcom].wipe_modules` 渲染为 `-bbcell <mod>`，实例裁剪通过 `[ixcom].instance_stubs` 渲染 `stubConfig` 传给 `-instanceStubFile ./stubConfig`，并按需生成 `compilerOptions.qel` / `tieNet.qel` / `keepNet.qel`）；
  - **SA 软件编译**：独立阶段（`xrun_comp.csh.j2`），基础骨架为 `xrun -64 -elaborate -f xc_work/xrun.f -xmlibdirname hw_lib`，项目级参数（如 `-dpi`、软件 TB/AVIP 顶层 `-top <sw_top>`、AVIP `.sv` 源文件）经 `[xrun].opts` 透传（`compileIXCOM.pdf` P85–P88, P155），与硬件编译 `ixcom` 解耦；
  - **Verdi Lib 库**：由 `tools/emu_gen_verdi_lib` 独立工具生成（`vhdlcom` 编译 VHDL、`vericom` 编译 Verilog），编译阶段并行调用；
  - **仿真**：`xeDebug -xmlibdirname hw_lib ... --input run.tcl`（`xecmdref.pdf` P243–P249、`DebuggingDesigns.pdf` P15, P26–P28, P49–P50、`compileIXCOM.pdf` P92、`emulator.pdf` P13–P15）。
- **严格环境隔离**：Python 侧绝不读取外部 `os.environ`；TOML 内部路径锚点来自 `[env].emu_root`（TOML 内相对路径自动挂到 `emu_root` 下，支持 `../`；CLI 相对路径参数基于当前工作目录 `$PWD` 解析），TOML 变量引用严格只认 `${VAR}`（拒绝裸 `$VAR`）；生成的脚本采用 `#!/usr/bin/env tcsh` + `setenv` + `source`（显式 `$status` 检查）并通过 `tcsh -f` 执行以跳过个人 `~/.cshrc`。
- **调度方式**：LSF 参数仅在 `[env]` 全局配置一套（`bsub` / `queues` / `bsub_opts`）；提供 `--gen-only` 选项仅渲染脚本而不执行。

---

## 4. 目标目录结构规划

```text
KEMU/
├── kemu                        # 可执行入口脚本（chmod +x，可直接 ./kemu 或加入 PATH）
├── pyproject.toml              # 精简项目配置（Python >= 3.11, 仅依赖 jinja2, console_scripts = kemu）
├── README.md                   # 快速上手、4 个核心子命令与 tools/ 工具速查手册
├── GEMINI.md                   # 工作区强约束规则（WXE 25.08 官方手册核验 + tcsh/隔离/极简接口约定）
├── PLAN.md                     # 项目规划与协作约束
├── TOML_SPEC.md                # database.toml 规范（8-Section IXCOM 统一流）
├── TEMPLATE_SPEC.md            # Jinja2 模板边界原则与 15 个模板渲染字段契约
├── kemu_src/                   # 核心代码（扁平结构，不区分 *_ice.py / *_ixcom.py）
│   ├── __init__.py
│   ├── cli.py                  # 命令行入口：help / build / sim / release
│   ├── db_config.py            # 读取与严格校验 database.toml，基于 [env].emu_root 与 [env.vars] 解析路径
│   ├── render.py               # Jinja2 模板加载与渲染（StrictUndefined）
│   ├── runner.py               # tcsh -f 脚本执行与全局 LSF 调度
│   ├── build.py                # build：analysis / ixcom / xrun / all / 逗号分隔多阶段
│   ├── sim.py                  # sim：run.tcl 与 sim.csh 生成与执行
│   └── release.py              # release：tar 打包与 DB 单层时间戳目录发布
├── templates/                  # Jinja2 模板（共 15 个，严格对齐 WXE 25.08）
│   ├── shared/
│   │   └── _env_header.csh.j2  # 公共 tcsh 环境头部模板（setenv / source / cd）
│   └── ixcom/
│       ├── libmaprc.j2         # IXCOM 库映射文件模板（libmap.rc）
│       ├── gen_clk.csh.j2      # ixclkgen 时钟模块生成模板
│       ├── analysis_vlan.csh.j2
│       ├── analysis_vhan.csh.j2
│       ├── ixcom_build.csh.j2  # 最小骨架编译模板（项目开关统一走 [ixcom].opts）
│       ├── xrun_comp.csh.j2    # SA 软件编译链接模板（xrun -elaborate -> hw_lib）
│       ├── compilerOptions.qel.j2  # IXCOM 自动读取的编译配置，通过 source 加载 tieNet.qel / keepNet.qel
│       ├── tieNet.qel.j2       # tieNet 模板（由 compilerOptions.qel source 加载）
│       ├── keepNet.qel.j2      # keepNet 模板（由 compilerOptions.qel source 加载）
│       ├── stubConfig.j2       # instanceStub 纯文本 RTL 层次路径（每行一个点分路径，供 ixcom -instanceStubFile 使用）
│       ├── sim.csh.j2
│       ├── run.tcl.j2
│       ├── sim_sw.csh.j2       # 纯软件仿真运行模板（xrun -R 复用 hw_lib）
│       └── sw_run.tcl.j2       # 纯软件仿真 Tcl 模板（默认 run + exit）
├── tools/                      # 解耦的独立专属脚本工具（不写模板，保持 kemu_src 精简）
│   ├── emu_gen_computefarm     # LSF 队列实时探测并生成 computeFarm.json
│   ├── emu_gen_clocks          # 解析 Excel (.xlsx) 时钟表生成 clocks.qel（try-flow 版，待正式 CRG 列映射，Issue #16）
│   ├── emu_gen_verdi_lib       # 两阶段并行生成 Verdi Lib 库（vhdlcom -> vericom）
│   └── emu_scan_log            # 流式扫描编译/仿真日志提取高信噪比错误摘要
├── docs/                       # 离线单文件交互式代码与规范字典
│   ├── build_dict.py           # AST 行号/单测同步校验与单文件 HTML 构建器
│   ├── review_entries.json     # 逐函数/逐测试解析条目知识库
│   └── kemu_dictionary.html    # 生成的离线交互字典产物
├── examples/                   # IXCOM 统一流示例配置（文件名主干与 [database].name 对齐）
│   └── ixcom_database.toml    # 示例配置：[database].name = 'ixcom_database'
└── tests/                      # 单元测试（不依赖真实 Palladium 环境即可运行）
```

> **QEL 加载关系**：`compilerOptions.qel` 由 IXCOM 自动读取（`compileIXCOM.pdf` P47–P48、`xecmdref.pdf` P997），并在其中通过 `source` 加载 `tieNet.qel` 与 `keepNet.qel`（`xecmdref.pdf` P501–P502、P395）；`stubConfig` 为纯文本 RTL 层次路径文件（每行一个点分路径，如 `top.mid1.bot`），经 `ixcom -instanceStubFile ./stubConfig` 使用（`compileIXCOM.pdf` P40–P41），不使用 `xeCompile` 的 `instanceStub -add {...}` QEL 语法（`xecmdref.pdf` P389）。
>
> **模板与 `tools/` 边界**：仅骨架固定且随 `database.toml` / `session` 变化的文件放在 `templates/`；整个项目周期或仅当 CRG/环境更新时生成一次的产物（如 `clocks.qel`、`computeFarm.json`、`verdi_lib`）统一由 `tools/` 独立脚本生成。
>
> **`examples/` 命名对齐规则**：每个 `database.toml`（含 `examples/` 下的示例）的文件名主干必须与 `[database].name` 完全一致（如 `examples/ixcom_database.toml` ↔ `[database].name = 'ixcom_database'`），从而 `kemu ... --db-cfg <db_name>`（未带 `.toml` 后缀时自动补全）与配置文件一一对应，避免同名歧义；文件名与 DB 名不一致视为非法配置，由 `db_config.py` 在加载时严格校验并报错，不做自动推断或回退。

---

## 5. 极简命令规划（无二级模式子命令）

### 5.1 `kemu help`
- 输出 `build` / `sim` / `release` 的用法说明与典型使用示例。

### 5.2 `kemu build`
- `kemu build --db-cfg <db_name> --comdir <path> --act <analysis|ixcom|xrun|all|stage1,stage2,...> [--gen-only]`
  - **唯一参数规范**：仅支持 `--db-cfg`（无 `-db` 别名）；`--comdir` 展开 `${VAR}` 后绝对路径直接使用，相对路径以当前工作目录（`$PWD`）为基准解析（如需指向项目根可显式写 `${EMU_ROOT}/...`）。
  - **工作目录**：`<comdir>/<database.name>/`
  - **`--act` 支持的动作**：
    - 单个阶段：`analysis`、`ixcom`、`xrun`
    - 全流程：`all`（等价于顺序执行 `analysis` -> `ixcom` -> `xrun`）
    - 逗号分隔多阶段列表：例如 `analysis,ixcom`、`ixcom,xrun`、`analysis,ixcom,xrun`，按指定顺序依次执行，任一阶段失败即中止后续阶段；严格禁止空格、空分段、重复阶段或将 `all` 与其他阶段混用。
    - `analysis`：生成 `libmap.rc`、按需执行 `ixclkgen`（消费 `clocks.qel` 并独立编译到 `ixcom_clks` 库），并按 `worklib` 分组执行 `vlan` / `vhan`（同一 `worklib` 内串行且首错跳过同库后续任务，不同 `worklib` 之间并发）。
    - `ixcom`：按需生成 `compilerOptions.qel` / `tieNet.qel` / `keepNet.qel` / `stubConfig`，单次执行 `ixcom` 编译（支持 `[ixcom].wipe_modules` -> `-bbcell`、`-vaelabargs`、硬件环境变量 `XE_HOST` / `XE_HOST_FILE` / `XE_BOARDS`）。
    - `xrun`：通过 `xrun_comp.csh.j2` 渲染并执行 SA 软件部分编译链接（基础骨架 `xrun -64 -elaborate -f xc_work/xrun.f -xmlibdirname hw_lib`，项目级参数经 `[xrun].opts` 透传），与硬件编译 `ixcom` 解耦。
    - `all`：顺序执行 `analysis` -> `ixcom` -> `xrun`。

### 5.3 `kemu sim`
- `kemu sim --db-cfg <db_name> --db-path <path> --simdir <path> --session <session_dir> [--mode hw|sw] [--gen-only]`
  - CLI `--session <session_dir>` 决定外层仿真工作目录 `<simdir>/<session_dir>/`（与 LSF 作业名后缀）。
  - **`--mode hw`（默认）**：`sim.py` 通过 `pwd.getpwuid(os.getuid()).pw_name`（不读外部 `os.environ`）自动生成内层调试会话名 `session_name = <username>_session_<MMDDHHMMSS>`。在 `<simdir>/<session_dir>/` 下渲染 `run.tcl`（固定先执行 `debug "<db_path>" -session <session_name>` 与 `host <emu_host>` 建立 SA 调试会话与主机上下文，`debug -session` 会在该运行目录下创建 `<session_name>.session/` 并切换当前目录；在 `host` 之后按需原样渲染 `[sim].runtime_options`，再按需加载绝对路径的 `[sim].tdf_file` 与 `[sim].tcl_file`）与 `sim.csh`（注入 `XE_HOST` / `XE_HOST_FILE` 与可选 `DBE_HOST`，检查 `<db_path>/hw_lib` 存在后在运行目录自动建立/更新 `./hw_lib -> <db_path>/hw_lib` 软链，最后运行 `xeDebug -xmlibdirname hw_lib <[sim].opts> --input run.tcl`）。
  - **`--mode sw`**：不校验 `[emulator].active`，渲染 `sw_run.tcl`（默认仅输出 `run` 与 `exit`，或 `source [sim].sw_tcl_file`，不含 `debug` / `host` / `xc on` / `run -swap` / `sdl`）与 `sim_sw.csh`（显式 `unsetenv XE_HOST` / `XE_HOST_FILE`，安全软链必需的 `hw_lib` / `xc_work`、存在的编译期 DB 目录 `dbFiles`/`QTDB`/`PDB` 等及可选 `.design` 隐藏文件，最后运行 `xrun -R -64 -xmlibdirname hw_lib <[sim].sw_opts> -input sw_run.tcl`）。

### 5.4 `kemu release`
- `kemu release --db-cfg <db_name> --comdir <path> --type <tar|DB>`
  - 从 `<comdir>/<database.name>/` 收集 `[release].include`（缺失即报错中止）：
    - `--type tar`：打包为 `<dest_dir>/<db_prefix>_<name>_<yymmddhhmm>.tar.gz`；
    - `--type DB`：拷贝到单层时间戳目录 `<dest_dir>/<db_prefix>_<name>_<yymmddhhmm>/`。

---

## 6. 分阶段开发与验证里程碑（M0–M7）

| 阶段           | 任务                                                                                                                                               | 验证方式                                                                            |
|----------------|----------------------------------------------------------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------|
| **M0（已完成）** | 对齐团队协作规则、`PLAN.md`、`TOML_SPEC.md`（8-Section 基线）与 `TEMPLATE_SPEC.md`（13 个模板），清理独立 ICE 残留 | PR #1/#2/#4/#5/#7 已合并，`13/13` 模板 AST 与 `StrictUndefined` 校验通过 |
| **M1（已完成）** | 重建精简骨架、`cli.py`（仅 `help` / `build` / `sim` / `release`，无二级模式，仅 `--db-cfg`）与 `db_config.py`（8-Section IXCOM 基线与严格校验） | `kemu help` 与配置校验全覆盖单元测试通过 |
| **M2（已完成）** | 实现 `render.py`（Jinja2 `StrictUndefined`，100% 对齐 `TEMPLATE_SPEC.md` 契约与 AST 校验）与 `runner.py`（`tcsh -f`、全局 `[env]` LSF 调度、`--gen-only`） | AST 契约、LSF 命令拼接、失败日志提示与 `--gen-only` 单元测试通过 |
| **M3（已完成）** | 实现 `build.py`（`libmap.rc`、`ixclkgen` 独立时钟库、`vlan`/`vhan` 按 `worklib` 并发、`compilerOptions`/`tieNet`/`keepNet`/`stubConfig`、`ixcom` 单次编译、`xrun_comp.csh.j2` 及逗号分隔多阶段 `--act`） | 单阶段、`all` 与多阶段顺序编排及错误隔离单元测试通过 |
| **M4（已完成）** | 实现 `sim.py`（`--db-path`/`--simdir`/`--session`、`run.tcl`、`sim.csh` 自动准备 `./hw_lib` 软链、`xeDebug -xmlibdirname hw_lib --input run.tcl` 与 `<username>_session_<MMDDHHMMSS>` 会话归集） | 多编译目录切换仿真、软链建立与 `run.tcl` / `sim.csh` 单元测试通过 |
| **M5（已完成）** | 实现 `release.py`（`tar` 与 `DB` 单层时间戳目录原子输出） | tar 包内容完整性、DB 目录命名、符号链接不越界与缺失文件校验通过 |
| **M6（已完成）** | 完善全套离线单元测试 `tests/`、IXCOM 示例配置、离线知识字典 `docs/` 与精简 `README.md` | `unittest` 全量通过，`docs/build_dict.py` 零偏差生成字典 |
| **M7（进行中）** | 实现 `tools/` 独立专属脚本工具：`emu_gen_computefarm`（已完成）、`emu_gen_verdi_lib`（已完成）、`emu_scan_log`（已完成）、`emu_gen_clocks`（try-flow `.xlsx` 版已完成，待正式 DE CRG 列映射，Issue #16） | 已完成工具均配备独立离线单测，当前进入 Rocky 8 真机实测验证 |

---

## 7. 后续迭代项（暂不纳入首版）

1. **IXCOM 分阶段 `-target`（`swmodel` / `hdlice` / `xecompile`）编译流**：当前版本聚焦已跑通的 `analysis`、`ixcom` 与 `xrun`，待梳理清楚后再按需迭代扩展。
2. **Symmetric Compile（`symmetricConfiguration`）**：暂未在真实环境跑通，待流程稳定后再按实际需求评估加入。
3. **IXCOM 兼容 ICE 场景下的 SpeedBridge / Target 模板补齐**：按实测需求逐步收敛所需 Target 脚本与 QEL 片段。
4. **`ixcom -directiveFile` 的 `keep_net` pragma 方案**：`xecmdref.pdf` P395 与 `compileIXCOM.pdf` P202 推荐的高阶做法，待团队后续实测验证后再评估演进。

*(详细 TOML 与模板字段契约见 [TOML_SPEC.md](./TOML_SPEC.md) 与 [TEMPLATE_SPEC.md](./TEMPLATE_SPEC.md))*
