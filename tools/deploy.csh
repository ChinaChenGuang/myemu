#!/usr/bin/env -S tcsh -f
# Rootless deployment script for KEMU on Rocky 8 (csh/tcsh).
# Installs runtime sources, templates, tools, vendored dependencies, and wrappers
# into --prefix, emits Environment Modules files (<prefix>/modulefiles/kemu/<version>),
# and optionally runs post-deploy tests.
# `-f` skips /etc/csh.cshrc, ~/.tcshrc, and ~/.cshrc so user startup hooks cannot
# access or shift `$argv` out of range.

set PREFIX = ""
set PY_BIN = ""
set SKIP_TEST = 0

while ( $#argv > 0 )
    set arg = "$1"
    shift
    switch ( "$arg" )
        case "--help":
            echo "Usage: ./deploy.csh --prefix <install_dir> [--python <python3.11+>] [--skip-test]"
            echo ""
            echo "Options:"
            echo "  --prefix <dir>     Target installation directory (created if missing, no root required)"
            echo "  --python <bin>     Explicit Python 3.11+ interpreter path (auto-detected if omitted)"
            echo "  --skip-test        Skip post-deploy unittest and --gen-only smoke verification"
            echo "  --help             Show this help message"
            exit 0
        case "--prefix":
            if ( $#argv == 0 ) then
                echo "ERROR: --prefix requires a directory argument"
                exit 2
            endif
            set PREFIX = "$1"
            shift
            breaksw
        case "--python":
            if ( $#argv == 0 ) then
                echo "ERROR: --python requires a Python interpreter path"
                exit 2
            endif
            set PY_BIN = "$1"
            shift
            breaksw
        case "--skip-test":
            set SKIP_TEST = 1
            breaksw
        default:
            echo "ERROR: Unknown option or unexpected argument: $arg"
            echo "Run './deploy.csh --help' for usage."
            exit 2
    endsw
end

if ( "$PREFIX" == "" ) then
    echo "ERROR: --prefix is required (e.g. ./deploy.csh --prefix /proj/emu/kemu)"
    exit 2
endif

which tcsh >& /dev/null
if ( $status != 0 ) then
    echo "ERROR: 'tcsh' not found in PATH; KEMU generated scripts require tcsh"
    exit 2
endif

set _RAW_DIR = `dirname "$0"`
if ( $status != 0 ) then
    echo "ERROR: Failed to determine script directory from '$0'"
    exit 2
endif
set SCRIPT_DIR = `cd "$_RAW_DIR" && pwd`
if ( $status != 0 ) then
    echo "ERROR: Failed to resolve absolute directory for '$_RAW_DIR'"
    exit 2
endif

if ( ! -f "$SCRIPT_DIR/kemu" || ! -d "$SCRIPT_DIR/kemu_src" || ! -d "$SCRIPT_DIR/templates" || ! -f "$SCRIPT_DIR/tools/kemu.modulefile" ) then
    echo "ERROR: Incomplete KEMU payload in '$SCRIPT_DIR'; run from unpacked deploy directory"
    exit 2
endif

mkdir -p "$PREFIX"
if ( $status != 0 ) then
    echo "ERROR: Failed to create install directory '$PREFIX'"
    exit 2
endif
set ABS_PREFIX = `cd "$PREFIX" && pwd`
if ( $status != 0 ) then
    echo "ERROR: Failed to resolve install directory '$PREFIX'"
    exit 2
endif

if ( "$ABS_PREFIX" == "$SCRIPT_DIR" ) then
    echo "ERROR: --prefix ('$ABS_PREFIX') must differ from unpacked source directory ('$SCRIPT_DIR')"
    exit 2
endif

# Probe a Python >= 3.11 interpreter on Rocky 8 (system default python3 is 3.6)
if ( "$PY_BIN" == "" ) then
    foreach cand ( python3.12 python3.11 python3.13 python3 )
        which "$cand" >& /dev/null
        if ( $status == 0 ) then
            "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >& /dev/null
            if ( $status == 0 ) then
                set PY_BIN = "$cand"
                break
            endif
        endif
    end
    if ( "$PY_BIN" == "" ) then
        echo "ERROR: No Python >= 3.11 interpreter found in PATH (Rocky 8 default python3 is 3.6)."
        echo "       Pass --python /path/to/python3.11 (or load your Python module first)."
        exit 2
    endif
else
    "$PY_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >& /dev/null
    if ( $status != 0 ) then
        echo "ERROR: '$PY_BIN' is missing, not executable, or older than Python 3.11"
        exit 2
    endif
endif

set ABS_PYTHON = `"$PY_BIN" -c 'import os, sys; print(os.path.realpath(sys.executable))'`
if ( $status != 0 || "$ABS_PYTHON" == "" ) then
    echo "ERROR: Failed to resolve real path of Python interpreter '$PY_BIN'"
    exit 2
endif

echo "Installing KEMU into: $ABS_PREFIX"
echo "Using Python (>=3.11): $ABS_PYTHON"

# Remove managed subdirectories first so upgrades never leave stale files behind
foreach managed_dir ( kemu_src templates tools vendor tests examples bin modulefiles )
    if ( -e "$ABS_PREFIX/$managed_dir" ) then
        rm -rf "$ABS_PREFIX/$managed_dir"
        if ( $status != 0 ) then
            echo "ERROR: Failed to clean previous '$ABS_PREFIX/$managed_dir'"
            exit 1
        endif
    endif
end
if ( -e "$ABS_PREFIX/setup_kemu.csh" ) then
    rm -f "$ABS_PREFIX/setup_kemu.csh"
    if ( $status != 0 ) then
        echo "ERROR: Failed to remove obsolete '$ABS_PREFIX/setup_kemu.csh'"
        exit 1
    endif
endif

foreach f ( kemu pyproject.toml TOML_SPEC.md TEMPLATE_SPEC.md )
    cp -f "$SCRIPT_DIR/$f" "$ABS_PREFIX/$f"
    if ( $status != 0 ) then
        echo "ERROR: Failed to copy '$f' to '$ABS_PREFIX'"
        exit 1
    endif
end
foreach opt_doc ( DEPLOY_README.txt README.md )
    if ( -f "$SCRIPT_DIR/$opt_doc" ) then
        cp -f "$SCRIPT_DIR/$opt_doc" "$ABS_PREFIX/$opt_doc"
        if ( $status != 0 ) exit 1
    endif
end

foreach d ( kemu_src templates tools tests examples )
    cp -r "$SCRIPT_DIR/$d" "$ABS_PREFIX/$d"
    if ( $status != 0 ) then
        echo "ERROR: Failed to copy directory '$d' to '$ABS_PREFIX'"
        exit 1
    endif
end

if ( -d "$SCRIPT_DIR/vendor" ) then
    cp -r "$SCRIPT_DIR/vendor" "$ABS_PREFIX/vendor"
    if ( $status != 0 ) then
        echo "ERROR: Failed to copy vendored dependencies to '$ABS_PREFIX'"
        exit 1
    endif
endif

chmod 755 "$ABS_PREFIX/kemu"
if ( $status != 0 ) exit 1
foreach tool_name ( emu_gen_clocks emu_gen_computefarm emu_gen_verdi_lib emu_scan_log )
    if ( ! -f "$ABS_PREFIX/tools/$tool_name" ) then
        echo "ERROR: Missing required tool '$ABS_PREFIX/tools/$tool_name'"
        exit 1
    endif
    chmod 755 "$ABS_PREFIX/tools/$tool_name"
    if ( $status != 0 ) exit 1
end

# Emit bin/ wrappers executing the validated Python path directly (avoids Linux 127-byte shebang limit)
mkdir -p "$ABS_PREFIX/bin"
if ( $status != 0 ) exit 1

cat << EOF > "$ABS_PREFIX/bin/kemu"
#!/usr/bin/env -S tcsh -f
exec "${ABS_PYTHON}" "${ABS_PREFIX}/kemu" \$argv:q
EOF
if ( $status != 0 ) exit 1
chmod 755 "$ABS_PREFIX/bin/kemu"
if ( $status != 0 ) exit 1

foreach tool_name ( emu_gen_clocks emu_gen_computefarm emu_gen_verdi_lib emu_scan_log )
    cat << EOF > "$ABS_PREFIX/bin/$tool_name"
#!/usr/bin/env -S tcsh -f
exec "${ABS_PYTHON}" "${ABS_PREFIX}/tools/${tool_name}" \$argv:q
EOF
    if ( $status != 0 ) exit 1
    chmod 755 "$ABS_PREFIX/bin/$tool_name"
    if ( $status != 0 ) exit 1
end

# Emit Environment Modules files (<prefix>/modulefiles/kemu/<version> and .version)
"$ABS_PYTHON" -P - "$ABS_PREFIX" "$ABS_PYTHON" << 'PYEOF'
import os
import sys
import tomllib
from pathlib import Path

prefix = Path(sys.argv[1])
py_bin = sys.argv[2]
ver = str(tomllib.loads((prefix / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]).strip()
if not ver or "/" in ver or any(ch.isspace() for ch in ver):
    raise SystemExit(f"Invalid project.version in pyproject.toml: {ver!r}")

def tcl_escape(val: str) -> str:
    return (
        val.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )

tpl = (prefix / "tools" / "kemu.modulefile").read_text(encoding="utf-8")
rendered = (
    tpl.replace("@KEMU_VERSION@", tcl_escape(ver))
    .replace("@KEMU_HOME@", tcl_escape(str(prefix)))
    .replace("@KEMU_PYTHON@", tcl_escape(py_bin))
)
mod_dir = prefix / "modulefiles" / "kemu"
mod_dir.mkdir(parents=True, exist_ok=True)
mod_file = mod_dir / ver
ver_file = mod_dir / ".version"
mod_file.write_text(rendered, encoding="utf-8")
ver_file.write_text(f'#%Module1.0\nset ModulesVersion "{tcl_escape(ver)}"\n', encoding="utf-8")
os.chmod(mod_file, 0o644)
os.chmod(ver_file, 0o644)

prefix_str = str(prefix)
if not any(ord(ch) < 32 or ch in ("'", '"') for ch in prefix_str):
    mixed_toml = prefix / "examples" / "mixed_hdl_demo" / "mixed_hdl_demo.toml"
    if mixed_toml.is_file():
        mixed_txt = mixed_toml.read_text(encoding="utf-8")
        mixed_txt = mixed_txt.replace(
            "emu_root = '/proj/emu/mixed_demo'",
            f"emu_root = '{prefix_str}/examples/mixed_hdl_demo'",
        ).replace(
            "KEMU_HOME = '/proj/emu/kemu'",
            f"KEMU_HOME = '{prefix_str}'",
        )
        mixed_toml.write_text(mixed_txt, encoding="utf-8")
    vuart_toml = prefix / "examples" / "cdn_vuart_avip" / "cdn_vuart_avip.toml"
    if vuart_toml.is_file():
        vuart_txt = vuart_toml.read_text(encoding="utf-8").replace(
            "KEMU_HOME = '/proj/emu/kemu'",
            f"KEMU_HOME = '{prefix_str}'",
        )
        vuart_toml.write_text(vuart_txt, encoding="utf-8")
'PYEOF'
if ( $status != 0 ) then
    echo "ERROR: Failed to generate Environment Modulefile under '$ABS_PREFIX/modulefiles/kemu'"
    exit 1
endif

if ( $SKIP_TEST == 0 ) then
    echo "Running post-deploy verification..."
    setenv KEMU_HOME "$ABS_PREFIX"
    setenv KEMU_PYTHON "$ABS_PYTHON"
    if ( $?PATH ) then
        setenv PATH "${ABS_PREFIX}/bin:${PATH}"
    else
        setenv PATH "${ABS_PREFIX}/bin"
    endif
    rehash

    which tclsh >& /dev/null
    if ( $status == 0 ) then
        tclsh << 'TCLEOF'
set prefix $env(KEMU_HOME)
set pybin  $env(KEMU_PYTHON)
source "$prefix/modulefiles/kemu/.version"
if { ![info exists ModulesVersion] || $ModulesVersion eq "" } {
    puts stderr "ERROR: ModulesVersion missing in .version"
    exit 1
}
set modpath "$prefix/modulefiles/kemu/$ModulesVersion"
array set set_vars {}
set path_entries {}
set conflicts {}
set whatis_msg ""
proc module-whatis {msg} { global whatis_msg; set whatis_msg $msg }
proc conflict {name} { global conflicts; lappend conflicts $name }
proc module-info {sub {arg ""}} {
    if { $sub eq "mode" && $arg eq "load" } { return 1 }
    return 0
}
proc setenv {k v} { global set_vars; set set_vars($k) $v }
proc prepend-path {k v} {
    global path_entries
    if { $k eq "PATH" } { lappend path_entries $v }
}
set rc [catch { source $modpath } err]
if { $rc != 0 } {
    puts stderr "ERROR: Modulefile evaluation failed (rc=$rc): $err"
    exit 1
}
if { ![info exists set_vars(KEMU_HOME)] || $set_vars(KEMU_HOME) ne $prefix } {
    puts stderr "ERROR: KEMU_HOME mismatch in modulefile"
    exit 1
}
if { ![info exists set_vars(KEMU_PYTHON)] || $set_vars(KEMU_PYTHON) ne $pybin } {
    puts stderr "ERROR: KEMU_PYTHON mismatch in modulefile"
    exit 1
}
if { [lsearch -exact $path_entries "$prefix/bin"] < 0 } {
    puts stderr "ERROR: PATH missing $prefix/bin in modulefile"
    exit 1
}
if { [lsearch -exact $conflicts "kemu"] < 0 || $whatis_msg eq "" } {
    puts stderr "ERROR: Modulefile missing conflict or module-whatis metadata"
    exit 1
}
'TCLEOF'
        if ( $status != 0 ) then
            echo "ERROR: Deployed modulefile Tcl verification failed"
            exit 1
        endif
    endif

    kemu help >& /dev/null
    if ( $status != 0 ) then
        echo "ERROR: Deployed 'kemu help' failed"
        exit 1
    endif

    foreach tool_name ( emu_gen_clocks emu_gen_computefarm emu_gen_verdi_lib emu_scan_log )
        "$tool_name" --help >& /dev/null
        if ( $status != 0 ) then
            echo "ERROR: Deployed '$tool_name --help' failed"
            exit 1
        endif
    end

    # Switch to $ABS_PREFIX and enable Python -P (safe_path) in a subshell so caller CWD cannot shadow kemu_src
    if ( -d "$ABS_PREFIX/vendor" ) then
        ( cd "$ABS_PREFIX" && setenv PYTHONPATH "${ABS_PREFIX}:${ABS_PREFIX}/vendor" && "$ABS_PYTHON" -P -m unittest discover -s "$ABS_PREFIX/tests" -v )
    else
        ( cd "$ABS_PREFIX" && setenv PYTHONPATH "${ABS_PREFIX}" && "$ABS_PYTHON" -P -m unittest discover -s "$ABS_PREFIX/tests" -v )
    endif
    if ( $status != 0 ) then
        echo "ERROR: Deployed unit tests failed"
        exit 1
    endif

    set SMOKE_DIR = `mktemp -d /tmp/kemu_deploy_smoke.XXXXXX`
    if ( $status != 0 ) then
        echo "ERROR: Failed to create temporary smoke directory"
        exit 1
    endif
    kemu build --db-cfg "$ABS_PREFIX/examples/ixcom_database" --comdir "$SMOKE_DIR" --act all --gen-only
    set smoke_rc = $status
    if ( $smoke_rc != 0 || ! -f "$SMOKE_DIR/ixcom_database/libmap.rc" || ! -f "$SMOKE_DIR/ixcom_database/ixcom_build.csh" ) then
        rm -rf "$SMOKE_DIR"
        echo "ERROR: Deployed '--gen-only' build smoke test failed (exit=$smoke_rc)"
        exit 1
    endif
    rm -rf "$SMOKE_DIR"
    if ( $status != 0 ) exit 1
endif

echo ""
echo "KEMU deployment succeeded!"
echo "Next steps with Environment Modules (csh/tcsh/bash):"
echo "  module use $ABS_PREFIX/modulefiles"
echo "  module load kemu"
echo "  kemu help"
echo "  kemu build --db-cfg <your_db.toml> --comdir <comdir> --act all --gen-only"
