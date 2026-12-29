# KEMU — Palladium IXCOM 统一流编译、仿真与发布编排工具

`kemu` 是面向 Cadence Palladium Z2/Z3（WXE 25.08 基线）的 **IXCOM 统一流** 脚本渲染与调度工具。所有运行环境、路径基准与硬件机台参数均从单一 `database.toml` 严格解析（Python 层零 `os.environ` 依赖），生成可读的 `tcsh` / `Tcl` / `QEL` / `libmap.rc` 脚本并通过 `tcsh -f`（本地或 LSF `bsub`）执行。

---

## 1. 环境要求与部署加载

- **操作系统 & Shell**：Linux（如 Rocky Linux 8），系统需安装 `tcsh`
- **Python**：Python `>= 3.11`（使用标准库 `tomllib`）
- **第三方 Python 依赖**：仅 `jinja2 >= 3.1`

### 离线部署与 `module load` 加载（无需 `setup` 脚本）
```csh
# 1. 本地打包离线部署包（含纯 Python jinja2/markupsafe 与 modulefile 模板）
./tools/emu_pack_deploy

# 2. 在目标服务器解压并安装（自动生成 <prefix>/modulefiles/kemu/<version> 与 .version）
tar -xzf kemu_deploy_<YYMMDDHHMM>.tar.gz
cd kemu_deploy_<YYMMDDHHMM>
./deploy.csh --prefix /tools/kemu

# 3. 通过 Environment Modules 加载（跨 tcsh / csh / bash 通用，无需 source setup 脚本）
module use /tools/kemu/modulefiles
module load kemu
kemu help
```
> 若集群维护统一 `MODULEPATH`，可直接将 `/tools/kemu/modulefiles/kemu/<version>` 拷贝至公共模块目录，之后全员执行 `module load kemu` 即可直接调用 `kemu`、`emu_gen_clocks`、`emu_gen_computefarm`、`emu_gen_verdi_lib` 与 `emu_scan_log`。

---

## 2. 核心命令速查（`./kemu`）

> 约定：`--db-cfg` 传入配置文件路径（`.toml` 后缀可省略，按普通文件系统路径相对 `$PWD` 解析），配置文件名主干必须与 `[database].name` 完全一致（例如 `examples/ixcom_database.toml` 对应 `name = 'ixcom_database'`）。CLI 相对路径参数 `--comdir` / `--db-path` / `--simdir` 在展开 `${VAR}` 后基于当前工作目录（`$PWD`）解析（如需指向项目根可显式写 `${EMU_ROOT}/...`）；TOML 文件内部相对路径以 `[env].emu_root` 为基准。

### 2.1 查看帮助
```csh
./kemu help
```

### 2.2 编译构建（`kemu build`）
支持单阶段（`analysis` / `ixcom` / `xrun`）、全流程（`all`）或逗号分隔的无重复多阶段顺序执行（如 `analysis,ixcom`、`ixcom,xrun`）；加 `--gen-only` 仅生成脚本不执行：
```csh
# 仅渲染全流程脚本进行检查（不启动 EDA 工具）
./kemu build --db-cfg examples/ixcom_database --comdir com --act all --gen-only

# 顺序执行前端分析与 IXCOM 硬件编译
./kemu build --db-cfg full_chip_a --comdir ./trial --act analysis,ixcom

# 单独重编 SA 软件侧（xrun -elaborate -> hw_lib）
./kemu build --db-cfg full_chip_a --comdir ./trial --act xrun
```
产物输出至 `<comdir>/<database.name>/`。

### 2.3 运行仿真（`kemu sim`）
```csh
# 硬件加速 SA 模式（默认 --mode hw，启动 xeDebug + run.tcl）
./kemu sim \
  --db-cfg full_chip_a \
  --db-path ./trial/full_chip_a \
  --simdir ./sim_runs \
  --session smoke_01

# 纯软件仿真模式（--mode sw，复用同一份 hw_lib 启动 xrun -R，不占硬件机台）
./kemu sim \
  --db-cfg full_chip_a \
  --db-path ./trial/full_chip_a \
  --simdir ./sim_runs \
  --session smoke_sw_01 \
  --mode sw
```
- 外层工作目录为 `<simdir>/<session>/`（`sim.csh` 自动软链 `./hw_lib`，`sim_sw.csh` 自动软链必需的 `hw_lib`/`xc_work` 及存在的编译期 DB 目录 `dbFiles`/`QTDB`/`PDB` 等）；
- `--mode hw`：`run.tcl` 内自动以 `debug "<db_path>" -session <username>_session_<MMDDHHMMSS>` 建立独立会话目录归集 `xe.msg` 与波形，再绑定 `host` 并执行 `[sim].runtime_options` / `tdf_file` / `tcl_file`；
- `--mode sw`：参考 `cdn_vuart_avip` `xm_hwRun_pd_dpi_f.csh` 与 WXE 25.08 `DebuggingDesigns.pdf` P15 / `xceliumIXCOM.pdf` P22–P23，`sim_sw.csh` 显式清理 `XE_HOST` / `XE_HOST_FILE` 并运行 `xrun -R -64 -xmlibdirname hw_lib ... -input sw_run.tcl`（默认仅含 `run` / `exit`，不含 `debug`、`host`、`xc on`、`run -swap` 或 `sdl`）。

### 2.4 发布归档（`kemu release`）
```csh
# 打包为 <dest_dir>/<db_prefix>_<name>_<yymmddhhmm>.tar.gz
./kemu release --db-cfg full_chip_a --comdir ./trial --type tar

# 拷贝为单层时间戳目录 <dest_dir>/<db_prefix>_<name>_<yymmddhhmm>/
./kemu release --db-cfg full_chip_a --comdir ./trial --type DB
```

---

## 3. `tools/` 独立辅助工具

所有一次性集群/调试库产物与日志排错工具均独立放在 `tools/` 下，不耦合 `kemu_src`：

1. **解析 Excel 时钟表生成 `clocks.qel`（`emu_gen_clocks`，try-flow 零第三方依赖）**：
   ```csh
   ./tools/emu_gen_clocks --input examples/mixed_hdl_demo/clocks/mixed_hdl_clocks.xlsx --output examples/mixed_hdl_demo/clocks/clocks.qel
   ```
   - 表格列契约：必填列 `clock_signal`、`frequency`（支持 `Hz` / `kHz` / `MHz` / `GHz`，裸数值默认按 `MHz` 解析）；可选列 `primary`（仅允许至多一个主时钟）、`enabled`、`comment`。
2. **生成 LSF `computeFarm.json`**（当 `[env].bsub = true` 时实时探测队列负载与内存）：
   ```csh
   ./tools/emu_gen_computefarm --db-cfg full_chip_a --comdir ./trial
   ```
3. **并行生成 Synopsys Verdi 库（`verdi_lib`）**（先 `vhdlcom` 后 `vericom -sv`）：
   ```csh
   ./tools/emu_gen_verdi_lib --db-cfg full_chip_a --comdir ./trial
   ```
4. **编译/仿真失败后快速提取报错摘要（`emu_scan_log`）**：
   ```csh
   # 扫描整个编译或仿真目录（自动跳过 WORK / hw_lib / verdi_lib）
   ./tools/emu_scan_log --path ./trial/full_chip_a

   # 扫描单个日志并指定上下文行数与单文件最大摘录数
   ./tools/emu_scan_log --path ./trial/full_chip_a/ixcom_build.log --max 30 --context 3
   ```

---

## 4. 开发验证与规范文档

```csh
# 运行全量离线单元测试
python3 -m unittest discover -s tests -v

# 重新生成离线单文件知识字典 docs/kemu_dictionary.html
python3 docs/build_dict.py
```

- 配置字段完整契约：[TOML_SPEC.md](./TOML_SPEC.md) 与示例 [examples/ixcom_database.toml](./examples/ixcom_database.toml)
- Jinja2 模板变量契约：[TEMPLATE_SPEC.md](./TEMPLATE_SPEC.md)
- 架构路线图与里程碑：[PLAN.md](./PLAN.md)
