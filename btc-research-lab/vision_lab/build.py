"""Pine -> C++ -> DLL. One build per template, cached by source hash.

PineForge codegen MUST stay at 0.10.4: the installed runtime headers
(pineforge-engine 0.12.2) expose <pineforge/engine.hpp>, while codegen 1.x
emits <pineforge/source/pine_strategy_host.hpp>, which does not exist there.
"""
from __future__ import annotations

import hashlib
import importlib.metadata as md
import subprocess
from pathlib import Path

from . import config, pine

CODEGEN_PIN = "0.10.4"
DEF_EXPORTS = """LIBRARY {lib}
EXPORTS
    pf_abi_version
    report_free
    run_backtest
    run_backtest_full
    strategy_create
    strategy_free
    strategy_get_last_error
    strategy_set_input
    strategy_set_override
    strategy_set_magnifier_volume_weighted
    strategy_set_chart_timezone
    strategy_set_syminfo_timezone
    strategy_set_syminfo_session
    strategy_set_syminfo_mintick
    strategy_set_syminfo_pointvalue
    strategy_set_syminfo_metadata
    strategy_set_trade_start_time
    strategy_set_trace_enabled
"""


def codegen_version() -> str:
    return md.version("pineforge-codegen")


def ensure_codegen() -> None:
    v = codegen_version()
    if not v.startswith(CODEGEN_PIN):
        raise RuntimeError(
            f"pineforge-codegen {v} installed, {CODEGEN_PIN} required for the "
            f"installed runtime headers. Run: {config.VENV_PY} -m pip install "
            f"pineforge-codegen=={CODEGEN_PIN}")


def build(template: str, force: bool = False, source: str | None = None) -> Path:
    """Transpile + compile a template, or a supplied Pine source, to a DLL.

    `source` lets a *discovered* Pine script be measured by the same engine as the
    two templates. Without it the lab could only ever compile its own templates, so
    every strategy it found in the wild stayed a note in the backlog.
    """
    ensure_codegen()
    if source is None:
        template = template or "plan_premise"
        source = pine.template_source(template)
    digest = hashlib.sha256((source + CODEGEN_PIN).encode()).hexdigest()[:12]
    name = (template or "ingest").replace("/", "_").replace("\\", "_")
    out_dir = config.BUILDS / f"{name}-{digest}"
    dll = out_dir / f"{name}.dll"
    if dll.exists() and not force:
        return out_dir

    import pineforge_codegen as codegen

    out_dir.mkdir(parents=True, exist_ok=True)
    cpp = codegen.transpile(source, filename=f"{name}.pine")
    (out_dir / "generated.cpp").write_text(cpp, encoding="utf-8")
    (out_dir / f"{name}.def").write_text(DEF_EXPORTS.format(lib=f"{name}_strategy"),
                                             encoding="utf-8")
    inc = config.ENGINE / "install" / "include"
    lib = config.ENGINE / "install" / "lib" / "pineforge.lib"
    cmd = f"""@echo off
call "C:\\Program Files (x86)\\Microsoft Visual Studio\\2022\\BuildTools\\VC\\Auxiliary\\Build\\vcvars64.bat" >nul 2>&1
cd /d {out_dir}
cl /nologo /O2 /fp:precise /EHsc /MD /std:c++17 /I {inc} /I {inc}\\pineforge /D PINEFORGE_STATIC_LIB /D _USE_MATH_DEFINES /LD generated.cpp /Fe:{name}.dll /link /WHOLEARCHIVE:{lib} /DEF:{name}.def
"""
    script = out_dir / "build.cmd"
    script.write_text(cmd, encoding="utf-8")
    proc = subprocess.run(["cmd.exe", "/c", str(script)], capture_output=True, text=True)
    (out_dir / "build.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
    if not dll.exists():
        raise RuntimeError(f"build failed for {template}; see {out_dir/'build.log'}")
    return out_dir
