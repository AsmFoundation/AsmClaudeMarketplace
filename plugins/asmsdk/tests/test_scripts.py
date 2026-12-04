"""Tests for the asmsdk skill's scripts (check_asmproj.py, new_asmproj.py, inspect_output.py).

Why these tests: the scripts encode facts measured against AsmFoundation.Sdk 0.4.0 (and, for
a project that pins it, 0.3.0, whose rules the root fixture tree keeps), NASM 3.02 and LLVM
23.1.5 (llvm-mc, lld, llvm-readobj). Each linter check gets a fixture that must
trigger it (so a regression in a check is caught) and a clean project that must not (so false
errors are caught); the 0.3.0 checks also get fixtures for each platform rule (what macOS's
and Windows' NASM output rejects, the RID rules, the source selection). The fixtures are
generated into a temporary folder from the dictionaries below, which keeps them readable next
to the assertions. No .NET SDK, NASM or LLVM is needed: inspect_output.py is tested on canned
llvm-readobj output (JSON for ELF, text for PE and Mach-O) and on two small WebAssembly files
built with a main build of AsmSdk (a WASI command and a library's archive, embedded below),
and the per-OS C library lists on a fake SDK package folder. The WebAssembly fixtures live
under wasm/, and the fixtures of 0.4.0's own rules (ImplicitUsings, the renamed items, the
build machine's RID as the default) under v040/; both have a global.json that pins 0.4.0.

Run: python -m unittest discover -s plugins/asmsdk/tests   (Python 3.8+, standard library only)
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from typing import Dict, List, Optional, Set

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills", "asmsdk", "scripts")


def load(name: str):
    """Import one script as a module by path (the scripts folder is not a package).

    Args:
        name: Script file name without .py.

    Returns:
        The loaded module.
    """
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve their module through sys.modules while the class is created, so the
    # module must be registered before it executes.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check_asmproj = load("check_asmproj")
new_asmproj = load("new_asmproj")
inspect_output = load("inspect_output")

#: Linux-only sources (the RID the fixtures default to): ELF's own directives are right there.
NOTE = "section .note.GNU-stack noalloc noexec nowrite progbits\n"
GOOD_FN = "default rel\nsection .text\nglobal {n}:function ({n}.end - {n})\n{n}:\n    xor eax, eax\n    ret\n.end:\n" + NOTE

#: A WebAssembly function for the wasm fixtures, through asmsdk-wasm.inc (LLVM's wasm syntax).
WASM_FN = "FUNCTION {n}, () -> (i32)\n    i32.const 7\nENDFUNCTION {n}\n"

#: A wasm source that uses every construct the linter must accept: PROTO, a call to a function
#: further down declared with EXTERN_FUNCTION, a LOCAL_FUNCTION, sized and aligned data, and
#: float operands llvm-mc 23.1.5 reads exactly (each form measured: a short exact decimal, a
#: hex float, an exponent, infinity, nan, f32x4 lanes, the longest exact decimal it proves).
GOOD_WASM = ("PROTO int32_t g_add(int32_t a, int32_t b)\nFUNCTION g_add, (i32, i32) -> (i32)\n"
             "    local.get 0\n    local.get 1\n    i32.add\nENDFUNCTION g_add\n\n"
             "EXTERN_FUNCTION g_later, () -> (i32)\nFUNCTION g_twice, () -> (i32)\n"
             "    CALL g_later\n    CALL g_later\n    i32.add\nENDFUNCTION g_twice\n\n"
             "LOCAL_FUNCTION g_later, () -> (i32)\n    i32.const 21\nENDFUNCTION g_later\n\n"
             "FUNCTION g_floats, (f32) -> (f32)\n    local.get 0\n    f32.const 0x1.ae147ap-2   // 0.42 as an f32\n"
             "    f32.mul\n    f32.const 1.0\n    f32.add\n    f32.const 1.25e-1\n    f32.add\n"
             "    f32.const -infinity\n    f32.max\n    f32.const nan\n    f32.min\nENDFUNCTION g_floats\n\n"
             "FUNCTION g_lanes, () -> (v128)\n    v128.const 0.5, 1.0, 1.5, 2.0\n    v128.const 1, 2, 3, 4\n"
             "    f32x4.add\nENDFUNCTION g_lanes\n\n"
             "FUNCTION g_tiny, () -> (f64)\n    f64.const 0.000000007450580596923828125   // 2^-27: 63 bits of digits\n"
             "ENDFUNCTION g_tiny\n\n"
             "    RODATA\n    .p2align 2\ng_table:\n    .int 1, 2, 3\nENDDATA g_table\n")

#: Float operands llvm-mc 23.1.5 refuses (ASMWASM015) or rounds unannounced (ASMWASM016), one
#: per line, each with its measured outcome: (line, code or None, the rewritten instruction the
#: fix must start with). The fixture puts each in a function of its own, after a macro whose
#: body holds f32.const \value (a parameter: never judged).
FLOAT_LINES = [
    ("f32.const 1", "ASMWASM015", "f32.const 1.0"),                        # an integer: invalid operand
    ("f32.const 0.42", "ASMWASM015", "f32.const 0x1.ae147ap-2"),           # no double: Cannot parse real
    ("f32.const 0.4199999868869781494140625", "ASMWASM015", "f32.const 0x1.ae147ap-2"),  # exact, 82 bits of digits
    ("f64.const 0.1", "ASMWASM015", "f64.const 0x1.999999999999ap-4"),
    ("f64.const 0.0000000037252902984619140625", "ASMWASM015", "f64.const 0x1p-28"),     # 2^-28: 65 bits
    ("f32.const -inf", "ASMWASM015", "f32.const -infinity"),
    ("f32.const 06.5", "ASMWASM015", "f32.const 6.5"),                     # 06 lexes as octal
    ("f32.const 0x3f800000", "ASMWASM015", "f32.const 0x1.fcp29"),         # the value; the message names the bits' way
    ("v128.const 0.1, 1.0, 1.5, 2.0", "ASMWASM015", "v128.const 0x1.99999ap-4, 1.0, 1.5, 2.0"),
    ("v128.const 1, 2.0, 3, 4", "ASMWASM015", "v128.const 1.0, 2.0, 3.0, 4.0"),
    ("f32.const 16777217.0", "ASMWASM016", "f32.const 16777216.0"),        # stored 0x4b800000
    ("f32.const 0x1.ae147ae147ae1p-2", "ASMWASM016", "f32.const 0x1.ae147ap-2"),
    ("f32.const 0x1p200", "ASMWASM016", "f32.const infinity"),             # stored 0x7f800000
    ("f32.const -0x1p-150", "ASMWASM016", "f32.const -0.0"),               # a tie: to even, zero
    ("f32.const 0.5", None, ""),
    ("f64.const 16777217.0", None, ""),                                    # an f64 holds it
    ("v128.const 0, 1, 2, 3", None, ""),                                   # integer lanes
]

#: Literals llvm-mc 23.1.5 assembled as f32.const and f64.const operands (measured one by one).
#: They pin what tells rules apart: 2^-27 written out in full has 63 bits of digits (5^27), and
#: 3 * 2^-26 62 with a trailing decimal zero (dropped); 2^53 - 1, 2^54 and 2^62 are exact; a 0
#: followed by a point lexes as a decimal; hex floats may pad.
MEASURED_ACCEPTED = ["1.0", "-1.0", "0.5", "256.0", "3.75", "1e3", "1.0E3", "1.25e-1", ".5", "5.", "0.0", "0.0e1",
                     "0.000000007450580596923828125", "0.000000044703483581542968750", "9007199254740991.0",
                     "18014398509481984.0", "4611686018427387904.0", "16777217.0", "0x1.ae147ap-2", "0X1P-2",
                     "-0x1p-2", "0x01p0", "0x001.8p1", "0x1.ae147ae147ae1p-2", "0x1p-1074"]

#: Literals llvm-mc 23.1.5 refused (measured): no double (0.1, 0.42, 1.5e-1, 2^53 + 1, 0x1p1024,
#: 0x1p-1075, 65 bits of hex); exact doubles whose digits need more than 63 bits (7 * 2^-26 in
#: full, 64 bits: the limit's edge; the f32 values nearest 0.42, the double 0.1, 2^-28 and
#: 3 * 2^-27 in full); a 0 no point follows.
MEASURED_REFUSED = ["0.42", "0.1", "1.5e-1", "9007199254740993.0", "1234567890123456789.0", "0x1p1024", "0x1p-1075",
                    "0x1.ae147ae147ae147ap-2", "0.00000010430812835693359375", "0.4199999868869781494140625",
                    "0.420000016689300537109375", "0.1000000000000000055511151231257827021181583404541015625",
                    "0.0000000037252902984619140625", "0.000000022351741790771484375",
                    "00.5", "06.", "-01.0", "0e0", "01e3", "08.0"]

#: The f32 bits llvm-mc 23.1.5 stored for f32.const operands (read back from the objects): IEEE
#: rounding of the double it read, ties to even, overflowing to infinity, underflowing to zero.
MEASURED_F32_BITS = {"0.5": "3f000000", "16777217.0": "4b800000", "16777219.0": "4b800002",
                     "0x1.ae147ae147ae1p-2": "3ed70a3d", "0x1.ae147ap-2": "3ed70a3d", "0x1p200": "7f800000",
                     "0x1p-149": "00000001", "0x1p-150": "00000000", "0x1.8p-150": "00000001"}

#: A source for every OS: asmsdk.inc's FUNCTION, the note only on Linux.
PORTABLE_FN = ('default rel\n%include "asmsdk.inc"\nsection .text\nFUNCTION {n}\n    xor eax, eax\n    RETURN\nENDFUNCTION\n'
               "%ifdef LINUX\n" + NOTE + "%endif\n")


def netproj(tfm: str, props: str = "", items: str = "", ref: str = "../Calc/Calc.asmproj") -> str:
    """A .NET project (C#, F# or VB alike: the SDK is the same) that references an asm project.

    Args:
        tfm: Its TargetFramework (net48, netstandard2.0, net8.0, ...).
        props: XML placed inside the PropertyGroup after the TargetFramework.
        items: XML placed in the ItemGroup after the ProjectReference.
        ref: The asm project it references, relative to its folder; "" for none.

    Returns:
        The project file's text.
    """
    reference = f'<ProjectReference Include="{ref}" />' if ref else ""
    return (f'<Project Sdk="Microsoft.NET.Sdk">\n  <PropertyGroup><TargetFramework>{tfm}</TargetFramework>{props}</PropertyGroup>\n'
            f"  <ItemGroup>{reference}{items}</ItemGroup>\n</Project>\n")


def proj(props: str = "", items: str = "", rids: Optional[str] = "linux-x64") -> str:
    """An .asmproj with the given PropertyGroup and ItemGroup bodies.

    Args:
        props: XML placed inside the PropertyGroup.
        items: XML placed inside the ItemGroup.
        rids: RuntimeIdentifiers to declare (0.3.0 requires them; 0.4.0 builds the build
            machine's RID without them); None for a project that names none.

    Returns:
        The project file's text.
    """
    rid_xml = f"<RuntimeIdentifiers>{rids}</RuntimeIdentifiers>" if rids else ""
    return f'<Project Sdk="AsmFoundation.Sdk">\n  <PropertyGroup>{rid_xml}{props}</PropertyGroup>\n  <ItemGroup>{items}</ItemGroup>\n</Project>\n'


#: Fixture tree: relative path -> content. One folder per scenario; the expected findings are
#: in EXPECTED below. The tree has its own global.json so ASMSLN001 never fires by accident.
FIXTURES: Dict[str, str] = {
    "global.json": '{ "msbuild-sdks": { "AsmFoundation.Sdk": "0.3.0" } }\n',
    # A correct shared library: must produce no error or warning.
    "good/Good.asmproj": proj("<AssemblyName>good</AssemblyName>", '<LinkerArg Include="-z defs" />'),
    "good/include/good.inc": "%ifndef GOOD_INC\n%define GOOD_INC\nextern good_fn\n%endif\n",
    "good/good.asm": '%include "good.inc"\n' + GOOD_FN.format(n="good_fn"),
    # DefineConstants: the SDK appends DEBUG/RELEASE and FREESTANDING/LIBC after the project
    # body, so setting it drops nothing.
    "defines/Defines.asmproj": proj("<DefineConstants>FOO;LEVEL=3</DefineConstants>"),
    "defines/a.asm": GOOD_FN.format(n="d"),
    # 0.1.0's own names: 0.2.0 and later fail the build with ASM0100-ASM0108.
    "oldnames/OldNames.asmproj": proj("<AsmLibraryName>old</AsmLibraryName><AsmRuntime>Libc</AsmRuntime>"
                                      "<AsmDefineConstants>FOO</AsmDefineConstants><AsmLinkFlags>-z defs</AsmLinkFlags>",
                                      '<AsmDefine Include="BAR" />'),
    "oldnames/a.asm": GOOD_FN.format(n="o"),
    # 0.2.0's platform settings: 0.3.0 ignores them, so the project names no RID.
    "removed030/Removed030.asmproj": proj("<AsmTargetRid>linux-x64</AsmTargetRid><AsmFormat>elf64</AsmFormat>"),
    "removed030/a.asm": GOOD_FN.format(n="r030"),
    # Two projects of one restore graph named alike: PackageId defaults to AssemblyName.
    "ambig/core/Core.asmproj": proj("<OutputType>StaticLibrary</OutputType><AssemblyName>engine</AssemblyName>"),
    "ambig/core/core.asm": GOOD_FN.format(n="core_fn"),
    "ambig/native/Native.asmproj": proj("<AssemblyName>engine</AssemblyName>", '<ProjectReference Include="../core/Core.asmproj" />'),
    "ambig/native/native.asm": GOOD_FN.format(n="native_fn"),
    # The same with a PackageId each: must not error.
    "ambig_ok/core/Core.asmproj": proj("<OutputType>StaticLibrary</OutputType><AssemblyName>engine2</AssemblyName><PackageId>Acme.Engine</PackageId>"),
    "ambig_ok/core/core.asm": GOOD_FN.format(n="core2_fn"),
    "ambig_ok/native/Native.asmproj": proj("<AssemblyName>engine2</AssemblyName><PackageId>Acme.Engine.Native</PackageId>",
                                           '<ProjectReference Include="../core/Core.asmproj" />'),
    "ambig_ok/native/native.asm": GOOD_FN.format(n="native2_fn"),
    # A freestanding project referencing a libc-only one (NU1201 at restore).
    "fsref/lib/LibcOnly.asmproj": proj("<OutputType>StaticLibrary</OutputType><TargetFramework>libc</TargetFramework>"),
    "fsref/lib/lib.asm": GOOD_FN.format(n="libc_only_fn"),
    "fsref/app/App.asmproj": proj("<OutputType>StaticLibrary</OutputType>", '<ProjectReference Include="../lib/LibcOnly.asmproj" />'),
    "fsref/app/app.asm": GOOD_FN.format(n="fs_app_fn"),
    # An include folder outside the project, not tracked.
    "shared/shared.inc": "%define SHARED 1\n",
    "extinc/ExtInc.asmproj": proj(items='<AsmIncludeDirectory Include="../shared/" />'),
    "extinc/a.asm": '%include "shared.inc"\n' + GOOD_FN.format(n="e"),
    # The same, fixed with AsmInclude: must not warn.
    "extinc_ok/ExtIncOk.asmproj": proj(items='<AsmIncludeDirectory Include="../shared/" /><AsmInclude Include="../shared/**/*.inc" />'),
    "extinc_ok/a.asm": '%include "shared.inc"\n' + GOOD_FN.format(n="e2"),
    # An .asm included by another source.
    "dup/Dup.asmproj": proj(),
    "dup/helpers.asm": "default rel\nsection .text\nglobal helper:function\nhelper:\n    ret\n" + NOTE,
    "dup/main.asm": '%include "helpers.asm"\n' + GOOD_FN.format(n="m"),
    # An explicit AsmSource item for a file the default glob already includes (ASM0024).
    "dupsrc/DupSrc.asmproj": proj(items='<AsmSource Include="a.asm" />'),
    "dupsrc/a.asm": GOOD_FN.format(n="dupsrc_fn"),
    # A packable library whose include file is not in include/.
    "pack/Pack.asmproj": proj("<OutputType>StaticLibrary</OutputType><PackageId>Acme.Pack</PackageId>"),
    "pack/pack.inc": "extern pk\n",
    "pack/a.asm": GOOD_FN.format(n="pk"),
    # A freestanding Linux executable referencing a shared-only library.
    "sharedlib/SharedLib.asmproj": proj(),
    "sharedlib/lib.asm": GOOD_FN.format(n="lib_value"),
    "exeshared/App.asmproj": proj("<OutputType>Exe</OutputType>", '<ProjectReference Include="../sharedlib/SharedLib.asmproj" />'),
    "exeshared/main.asm": "default rel\nextern lib_value\nsection .text\nglobal _start:function\n_start:\n    call lib_value\n    mov eax, 231\n    syscall\n" + NOTE,
    # A reference to an Objects project: broken in 0.1.0 and 0.2.0, fixed in 0.3.0.
    "objs/Objs.asmproj": proj("<OutputType>Objects</OutputType>"),
    "objs/o.asm": GOOD_FN.format(n="objs_value"),
    "objref/App.asmproj": proj("<OutputType>Exe</OutputType>", '<ProjectReference Include="../objs/Objs.asmproj" />'),
    "objref/main.asm": "default rel\nextern objs_value\nsection .text\nglobal _start:function\n_start:\n    call objs_value\n    mov eax, 231\n    syscall\n" + NOTE,
    # Unquoted $ORIGIN without an OS condition.
    "rpath/Rpath.asmproj": proj(items='<LinkerArg Include="-rpath $ORIGIN" />'),
    "rpath/a.asm": GOOD_FN.format(n="r"),
    # Every PIC mistake in one Linux shared library, with another library's function and data.
    "pic/Pic.asmproj": proj(),
    "pic/pic.asm": ("extern memcpy, stdout\nsection .rodata\nmsg: db 'x', 0\ntable: dq t1\n"
                    "section .data.rel.ro\nptrs: dq t1\n"
                    "section .text\nglobal f:function\nf:\n    lea rax, [msg]\n    call memcpy\n"
                    "    mov rax, [rel stdout]\n    mov rax, msg\nt1:\n    ret\n" + NOTE),
    # Calls and data within one library need no PLT or GOT: 0.3.0 links -Bsymbolic.
    "bsym/Bsym.asmproj": proj(),
    "bsym/helper.asm": "default rel\nsection .text\nglobal helper2:function\nhelper2:\n    ret\nsection .data\nglobal counter:data 4\ncounter: dd 0\n" + NOTE,
    "bsym/main.asm": "default rel\nextern helper2, counter\nsection .text\nglobal f2:function\nf2:\n    call helper2\n    mov eax, [rel counter]\n    ret\n" + NOTE,
    # A visibility written after the size (NASM ignores it), so the helper stays exported.
    "latehidden/LateHidden.asmproj": proj(),
    "latehidden/helper.asm": "default rel\nsection .text\nglobal h3:function (h3.end - h3) hidden\nh3:\n    ret\n.end:\n" + NOTE,
    "latehidden/a.asm": "default rel\nextern h3\nsection .text\nglobal f3:function\nf3:\n    call h3\n    ret\n" + NOTE,
    # The correct order: visibility before the size.
    "earlyhidden/EarlyHidden.asmproj": proj(),
    "earlyhidden/helper.asm": "default rel\nsection .text\nglobal h4:function hidden (h4.end - h4)\nh4:\n    ret\n.end:\n" + NOTE,
    "earlyhidden/a.asm": "default rel\nextern h4\nsection .text\nglobal f4:function\nf4:\n    call h4\n    ret\n" + NOTE,
    # A keyword used as a symbol name.
    "kw/Kw.asmproj": proj(),
    "kw/a.asm": "default rel\nsection .text\nglobal wait:function\nwait:\n    ret\n" + NOTE,
    # %include of a file that is only next to the including source.
    "subinc/SubInc.asmproj": proj(),
    "subinc/src/sub/a.asm": '%include "b.inc"\n' + GOOD_FN.format(n="s"),
    "subinc/src/sub/b.inc": "%define B 1\n",
    # A Linux libc executable calling a C library function the stub does not list.
    "libcexe/LibcExe.asmproj": proj("<OutputType>Exe</OutputType><TargetFramework>libc</TargetFramework>"),
    "libcexe/main.asm": "default rel\nextern strsignal, printf\nsection .text\nglobal main:function\nmain:\n    push rbx\n    call strsignal wrt ..plt\n    call printf wrt ..plt\n    pop rbx\n    ret\n" + NOTE,
    # The same with AsmLibcSymbol: must not error.
    "libcexe_ok/LibcExeOk.asmproj": proj("<OutputType>Exe</OutputType><TargetFramework>libc</TargetFramework>", '<AsmLibcSymbol Include="strsignal" />'),
    "libcexe_ok/main.asm": "default rel\nextern strsignal\nsection .text\nglobal main:function\nmain:\n    push rbx\n    call strsignal wrt ..plt\n    pop rbx\n    ret\n" + NOTE,
    # An executable without its entry symbol.
    "noentry/NoEntry.asmproj": proj("<OutputType>Exe</OutputType>"),
    "noentry/a.asm": GOOD_FN.format(n="not_start"),
    # ELF's directives in a source that also builds Windows and macOS: each format's NASM
    # output stops on what it does not know, and a plain global is no DLL export.
    "multios/MultiOs.asmproj": proj(rids="win-x64;linux-x64;osx-x64"),
    "multios/m.asm": "default rel\nextern memcpy\nsection .text\nglobal m_copy:function\nm_copy:\n    call memcpy wrt ..plt\n    ret\n" + NOTE,
    # The same written with asmsdk.inc: clean on every OS.
    "multios_ok/MultiOsOk.asmproj": proj("<TargetFramework>libc</TargetFramework>", rids="win-x64;linux-x64;osx-x64"),
    "multios_ok/m.asm": ('default rel\n%include "asmsdk.inc"\nextern memcpy\nsection .text\nFUNCTION m2_copy, 3\n'
                         "    sub rsp, SHADOW_SPACE + 8\n    call memcpy PLT\n    add rsp, SHADOW_SPACE + 8\n    RETURN\nENDFUNCTION\n"
                         "%ifdef LINUX\n" + NOTE + "%endif\n"),
    # Windows-only imports under %ifdef WINDOWS are not judged for the Linux build.
    "guardext/GuardExt.asmproj": proj("<OutputType>Exe</OutputType>", rids="win-x64;linux-x64"),
    "guardext/main.asm": ('default rel\n%include "asmsdk.inc"\nsection .text\n%ifdef WINDOWS\nextern ExitProcess\nFUNCTION _start\n'
                          "    sub rsp, 40\n    xor ecx, ecx\n    call ExitProcess\nENDFUNCTION\n%else\nFUNCTION _start\n"
                          "    mov eax, 231\n    xor edi, edi\n    syscall\nENDFUNCTION\n%endif\n%ifdef LINUX\n" + NOTE + "%endif\n"),
    # A project that names no RID: built alone it stops with ASM0010, and every RID is
    # assumed, so ELF-only directives are warnings ("if built for macOS").
    "norids/NoRids.asmproj": proj(rids=None),
    "norids/a.asm": GOOD_FN.format(n="norids_fn"),
    # A RID-less static library takes the RIDs of the project that references it.
    "inherit/lib/Lib.asmproj": proj("<OutputType>StaticLibrary</OutputType>", rids=None),
    "inherit/lib/lib.asm": GOOD_FN.format(n="inherit_fn"),
    "inherit/app/App.asmproj": proj(items='<ProjectReference Include="../lib/Lib.asmproj" />'),
    "inherit/app/app.asm": GOOD_FN.format(n="inherit_app_fn"),
    # A RID AsmSdk does not build (ASM0011).
    "badrid/BadRid.asmproj": proj(rids="linux-x86"),
    "badrid/a.asm": PORTABLE_FN.format(n="badrid_fn"),
    # A freestanding program for macOS (ASM0015).
    "macexe/MacExe.asmproj": proj("<OutputType>Exe</OutputType>", rids="osx-arm64"),
    "macexe/main.s": "// a GNU-syntax source, so the RID has one\n",
    # A .NET target framework instead of AsmSdk's (ASM0003).
    "badfw/BadFw.asmproj": proj("<TargetFramework>netstandard2.0</TargetFramework>"),
    "badfw/a.asm": GOOD_FN.format(n="badfw_fn"),
    # A NASM file qualified for ARM64 only (ASM0021), and so no source for linux-x64 (ASM0023).
    "armnasm/ArmNasm.asmproj": proj(),
    "armnasm/k.arm64.asm": "default rel\nsection .text\n    ret\n",
    # Two files equally specific for linux-x64 (ASM0020).
    "tie/Tie.asmproj": proj(),
    "tie/a.linux.asm": GOOD_FN.format(n="tie_fn"),
    "tie/a.linux.s": "// GNU syntax, qualified for every Linux RID too\n",
    # NASM only, but an ARM64 RID listed (ASM0023).
    "armmissing/ArmMissing.asmproj": proj(rids="linux-x64;linux-arm64"),
    "armmissing/a.asm": GOOD_FN.format(n="armmissing_fn"),
    # Internals written once per OS: hidden on Linux, private_extern on macOS, a plain global
    # on Windows (where a DLL exports only what it is told to). Nothing to report.
    "visinternal/VisInternal.asmproj": proj(rids="win-x64;linux-x64;osx-x64"),
    "visinternal/v.asm": ('%include "asmsdk.inc"\ndefault rel\nsection .data\n%ifdef LINUX\nglobal vi_seed:data hidden 8\n'
                          "%elifdef MACOS\nglobal vi_seed:private_extern\n%else\nglobal vi_seed\n%endif\nvi_seed: dq 1\n"
                          "section .text\nHIDDEN_FUNCTION vi_mix, 1\n    mov rax, [rel vi_seed]\n    RETURN\nENDFUNCTION\n"
                          "FUNCTION vi_api, 1\n    sub rsp, SHADOW_SPACE + 8\n    call vi_mix\n    add rsp, SHADOW_SPACE + 8\n"
                          "    RETURN\nENDFUNCTION\n%ifdef LINUX\n" + NOTE + "%endif\n"),
    # The same ported halfway: hidden on Linux only, so libVisMixed.dylib exports both
    # internals (ASMSRC022); on Windows they are internal already, so no ASMSRC021.
    "vismixed/VisMixed.asmproj": proj(rids="win-x64;linux-x64;osx-x64"),
    "vismixed/v.asm": ("default rel\nsection .data\n%ifdef LINUX\nglobal vm_seed:data hidden 8\n%else\nglobal vm_seed\n%endif\n"
                       "vm_seed: dq 1\nsection .text\n%ifdef LINUX\nglobal vm_mix:function hidden\n%else\nglobal vm_mix\n%endif\n"
                       "vm_mix:\n    mov rax, rdi\n    ret\n%ifdef LINUX\n" + NOTE + "%endif\n"),
    # 'data 8 hidden' under a Linux guard: the declaration is not the last one of the name, and
    # is still checked (ASMSRC013); the attempt to hide it keeps ASMSRC021 quiet on Windows.
    "guardedlate/GuardedLate.asmproj": proj(rids="win-x64;linux-x64"),
    "guardedlate/g.asm": ("default rel\nsection .data\n%ifdef LINUX\nglobal gl_seed:data 8 hidden\n%else\nglobal gl_seed\n%endif\n"
                          "gl_seed: dq 1\n%ifdef LINUX\n" + NOTE + "%endif\n"),
    # Exported data that the DLL does not export: the fix is an ExportsFile, not FUNCTION.
    "dataexport/DataExport.asmproj": proj(rids="win-x64;linux-x64"),
    "dataexport/d.asm": ("default rel\nsection .data\n%ifdef LINUX\nglobal de_table:data 8\n%else\nglobal de_table\n%endif\n"
                         "de_table: dq 1\n%ifdef LINUX\n" + NOTE + "%endif\n"),
    # A solution entry without the type GUID.
    "Bad.slnx": '<Solution>\n  <Project Path="good/Good.asmproj" />\n</Solution>\n',
    # WebAssembly with the 0.3.0 the root global.json pins: 0.3.0 stops it (ASM0011).
    "wasm030/Wasm030.asmproj": proj(rids="browser-wasm"),
    "wasm030/a.wasm.s": WASM_FN.format(n="w030"),
    # --- 0.4.0's own rules: their own global.json pins 0.4.0. ---
    "v040/global.json": '{ "msbuild-sdks": { "AsmFoundation.Sdk": "0.4.0" } }\n',
    # ImplicitUsings (on by default): no %include, default rel or note in the source, a memory
    # operand without `rel`, every OS, a shared library: clean, the SDK writes those lines.
    "v040/implicit/Implicit.asmproj": proj('<AssemblyName>implicit</AssemblyName>', rids="win-x64;linux-x64;osx-x64"),
    "v040/implicit/implicit.asm": ("section .rodata\ntable: dd 1, 2, 3\n\nsection .text\n"
                                   "FUNCTION impl_get, 1\n    lea     rax, [table]\n    mov     eax, [rax]\n    RETURN\nENDFUNCTION\n"),
    # An explicit `default abs` wins over ImplicitUsings' default rel: absolute addressing again.
    "v040/abs/Abs.asmproj": proj(rids="linux-x64"),
    "v040/abs/abs.asm": ("default abs\nsection .rodata\ntable: dd 1\n\nsection .text\n"
                         "FUNCTION abs_get\n    mov     eax, [table]\n    RETURN\nENDFUNCTION\n"),
    # ImplicitUsings disabled: raw NASM, so the missing default rel is the build's failure.
    "v040/raw/Raw.asmproj": proj("<ImplicitUsings>disable</ImplicitUsings>", rids="linux-x64"),
    "v040/raw/raw.asm": ('%include "asmsdk.inc"\nsection .rodata\ntable: dd 1\n\nsection .text\n'
                         "FUNCTION raw_get\n    mov     eax, [table]\n    RETURN\nENDFUNCTION\n"),
    # 0.3.0's names on 0.4.0: one ASMPRJ024 each (the build stops with ASM0109-ASM0112).
    # One item per line: the linter reports one finding per code, file and line.
    "v040/renamed/Renamed.asmproj": proj("<EnableDefaultAsmItems>true</EnableDefaultAsmItems>",
                                         '\n    <AsmInclude Include="extra/*.inc" />\n    <AsmLinkLibrary Include="libz.a" />\n  '),
    "v040/renamed/renamed.asm": "section .text\nFUNCTION renamed_fn\n    RETURN\nENDFUNCTION\n",
    # No RuntimeIdentifiers, packable: 0.4.0 builds the build machine's RID, and the pack warns
    # ASM0013 that it ships that one alone (a warning here; info for a project not packed).
    "v040/norid/NoRid.asmproj": proj("<PackageId>Acme.NoRid</PackageId>", rids=None),
    "v040/norid/norid.asm": "section .text\nFUNCTION norid_fn\n    RETURN\nENDFUNCTION\n",
    # The eighth native RID, served by the ARM64 source like the other ARM64 RIDs.
    "v040/musl/Musl.asmproj": proj(rids="linux-musl-x64;linux-musl-arm64"),
    "v040/musl/musl.asm": "section .text\nFUNCTION musl_fn\n    RETURN\nENDFUNCTION\n",
    "v040/musl/musl.s": "FUNCTION musl_fn\n    ret\nENDFUNCTION musl_fn\n",
    # Compile Remove takes an %include'd .asm out of the sources (0.3.0: AsmSource Remove).
    "v040/removed/Removed.asmproj": proj(items='<Compile Remove="helpers.asm" />'),
    "v040/removed/main.asm": '%include "helpers.asm"\nsection .text\nFUNCTION removed_fn\n    call    helper\n    RETURN\nENDFUNCTION\n',
    "v040/removed/helpers.asm": "helper:\n    ret\n",
    # llvm-mc's codes on 0.4.0: they came with 0.5.0, so the entry does nothing (info only).
    "v040/codes/Codes.asmproj": proj("<NoWarn>mc-user</NoWarn>", rids="linux-arm64"),
    "v040/codes/codes.s": "FUNCTION codes40_fn\n    ret\nENDFUNCTION codes40_fn\n",
    # A late AssemblyName on 0.4.0 split the outputs (the binary kept the earlier name).
    "v040/late/Directory.Build.targets": "<Project>\n  <PropertyGroup>\n    <AssemblyName>late</AssemblyName>\n  </PropertyGroup>\n</Project>\n",
    "v040/late/Late/Late.asmproj": proj(rids="linux-x64"),
    "v040/late/Late/late.asm": "section .text\nFUNCTION late40_fn\n    RETURN\nENDFUNCTION\n",
    # An AnyCPU .NET Framework app of a 0.4.0 library: no loader before 0.5.0 (a warning).
    "v040/net/Calc/Calc.asmproj": proj(rids="win-x64;win-arm64"),
    "v040/net/Calc/calc.asm": "section .text\nFUNCTION calc40_fn\n    RETURN\nENDFUNCTION\n",
    "v040/net/AnyCpuApp/AnyCpuApp.csproj": netproj("net48", "<OutputType>Exe</OutputType><PlatformTarget>AnyCPU</PlatformTarget>"
                                                   "<LangVersion>latest</LangVersion>"),
    # --- 0.5.0's own rules: their own global.json pins 0.5.0. ---
    "v050/global.json": '{ "msbuild-sdks": { "AsmFoundation.Sdk": "0.5.0" } }\n',
    # Warning properties naming llvm-mc's codes: two that exist and one that matches nothing.
    "v050/codes/Codes.asmproj": proj("<NoWarn>$(NoWarn);label-orphan;mc-user;llvm-mc</NoWarn>"
                                     "\n    <WarningsNotAsErrors>mc-fill-truncated</WarningsNotAsErrors>", rids="linux-arm64"),
    "v050/codes/codes.s": "FUNCTION codes_fn\n    ret\nENDFUNCTION codes_fn\n",
    # A target of the project's own calls GetAsmRuntimeIdentifiers, which 0.5.0 removed.
    "v050/getrids/GetRids.asmproj": ('<Project Sdk="AsmFoundation.Sdk">\n'
                                     "  <PropertyGroup><RuntimeIdentifiers>linux-x64</RuntimeIdentifiers></PropertyGroup>\n"
                                     '  <Target Name="ListRids" AfterTargets="Build">\n'
                                     '    <MSBuild Projects="$(MSBuildProjectFullPath)" Targets="GetAsmRuntimeIdentifiers" />\n'
                                     "  </Target>\n</Project>\n"),
    "v050/getrids/getrids.asm": "section .text\nFUNCTION getrids_fn\n    RETURN\nENDFUNCTION\n",
    # AssemblyName in Directory.Build.targets renames no output since 0.5.0.
    "v050/late/Directory.Build.targets": "<Project>\n  <PropertyGroup>\n    <AssemblyName>late</AssemblyName>\n  </PropertyGroup>\n</Project>\n",
    "v050/late/Late/Late.asmproj": proj(rids="linux-x64"),
    "v050/late/Late/late.asm": "section .text\nFUNCTION late_fn\n    RETURN\nENDFUNCTION\n",
    # The asm library the .NET consumers below reference: Windows' two RIDs, with a PROTO line.
    "v050/net/Calc/Calc.asmproj": proj(rids="win-x64;win-arm64"),
    "v050/net/Calc/calc.asm": "PROTO int32_t calc_add(int32_t a, int32_t b)\nsection .text\nFUNCTION calc_add, 2\n    xor eax, eax\n    RETURN\nENDFUNCTION\n",
    "v050/net/Calc/calc.s": "PROTO int32_t calc_add(int32_t a, int32_t b)\nFUNCTION calc_add\n    mov w0, #0\n    ret\nENDFUNCTION calc_add\n",
    # .NET Framework, the AnyCPU way below C# 9: ASM0058 (a program, and a library whatever its
    # PlatformTarget); with LangVersion latest, or one RID, it builds.
    "v050/net/AnyCpuApp/AnyCpuApp.csproj": netproj("net48", "<OutputType>Exe</OutputType><PlatformTarget>AnyCPU</PlatformTarget>"),
    "v050/net/AnyCpuLatest/AnyCpuLatest.csproj": netproj("net48", "<OutputType>Exe</OutputType><PlatformTarget>AnyCPU</PlatformTarget>"
                                                         "<LangVersion>latest</LangVersion>"),
    "v050/net/NetFxLib/NetFxLib.csproj": netproj("net472", "<PlatformTarget>x64</PlatformTarget><LangVersion>8.0</LangVersion>"),
    "v050/net/X64App/X64App.csproj": netproj("net48", "<OutputType>Exe</OutputType><PlatformTarget>x64</PlatformTarget>"),
    "v050/net/RidApp/RidApp.csproj": netproj("net48", "<OutputType>Exe</OutputType><RuntimeIdentifier>win-x64</RuntimeIdentifier>"),
    # .NET Framework programs that build x86: explicitly (an error), or by the Windows default.
    "v050/net/X86App/X86App.csproj": netproj("net48", "<OutputType>Exe</OutputType><PlatformTarget>x86</PlatformTarget>"),
    "v050/net/DefaultApp/DefaultApp.csproj": netproj("net48", "<OutputType>Exe</OutputType>"),
    # Modern .NET: nothing to say. Below .NET 7: no bindings (info, asserted in its own test).
    "v050/net/Modern/Modern.csproj": netproj("net8.0", "<OutputType>Exe</OutputType>"),
    "v050/net/Std/Std.csproj": netproj("netstandard2.0"),
    # F#: two AsmBindings settings F# cannot follow (one finding, ASM0150), and F# below .NET 7.
    # ProtectedInternal needs ClassKind Instance, or the build stops first with ASM0146.
    "v050/net/FsApp/FsApp.fsproj": netproj("net8.0", "<OutputType>Exe</OutputType>",
                                           '<AsmBindings Include="calc" ClassKind="Instance" Visibility="ProtectedInternal" SpanOverloads="true" />'),
    # Shapes no C# class allows (ASM0146): ProtectedInternal on the default Static, and the
    # properties' Virtual with Sealed.
    "v050/net/BadShape/BadShape.csproj": netproj("net8.0", "<AsmBindingsVirtual>true</AsmBindingsVirtual><AsmBindingsSealed>true</AsmBindingsSealed>"
                                                 "<AsmBindingsClassKind>Instance</AsmBindingsClassKind>",
                                                 '<AsmBindings Include="calc" ClassKind="Static" Visibility="ProtectedInternal" />'),
    "v050/net/BadShapeProps/BadShapeProps.csproj": netproj("net8.0", "<AsmBindingsVirtual>true</AsmBindingsVirtual>"
                                                           "<AsmBindingsSealed>true</AsmBindingsSealed><AsmBindingsClassKind>Instance</AsmBindingsClassKind>"),
    "v050/net/FsOld/FsOld.fsproj": netproj("netstandard2.0"),
    "v050/net/VbApp/VbApp.vbproj": netproj("net8.0", "<OutputType>Exe</OutputType>"),
    # A .NET project with no asm reference is not judged: alone in a folder it is no input.
    "v050/unrelated/Plain/Plain.csproj": netproj("net8.0", ref=""),
    # --- WebAssembly, the release after 0.3.0: its own global.json pins a later version. ---
    "wasm/global.json": '{ "msbuild-sdks": { "AsmFoundation.Sdk": "0.4.0" } }\n',
    "wasm/good/Good.asmproj": proj(rids="browser-wasm;wasi-wasm"),
    "wasm/good/good.wasm.s": GOOD_WASM,
    # One project for Linux x64 and the browser: each RID takes its own source.
    "wasm/mixed/Mixed.asmproj": proj('<LinkerArg Include="-z defs" />', rids="linux-x64;browser-wasm"),
    "wasm/mixed/mixed.asm": GOOD_FN.format(n="m_fn"),
    "wasm/mixed/mixed.wasm.s": WASM_FN.format(n="m_fn"),
    # Every trap of llvm-mc's wasm parser and writer, one fixture each.
    "wasm/const/Const.asmproj": proj(rids="browser-wasm"),
    "wasm/const/c.wasm.s": ".set LIMIT, 4096\nFUNCTION c_limit, () -> (i32)\n    i32.const LIMIT\nENDFUNCTION c_limit\n",
    "wasm/nosize/NoSize.asmproj": proj(rids="browser-wasm"),
    "wasm/nosize/n.wasm.s": WASM_FN.format(n="n_fn") + "    DATA\n    .p2align 2\nn_counter:\n    .int 0\n",
    "wasm/text/Text.asmproj": proj(rids="browser-wasm"),
    "wasm/text/t.wasm.s": "    RODATA\nt_byte:\n    .byte 1\nENDDATA t_byte\n    .text\n" + WASM_FN.format(n="t_fn"),
    "wasm/ints/Ints.asmproj": proj(rids="browser-wasm"),
    "wasm/ints/i.wasm.s": WASM_FN.format(n="i_fn") + "    RODATA\ni_pair:\n    .int32 1, 2\nENDDATA i_pair\n",
    "wasm/bss/Bss.asmproj": proj(rids="browser-wasm"),
    "wasm/bss/b.wasm.s": WASM_FN.format(n="b_fn") + ".bss\nb_buffer:\n    .skip 64\nENDDATA b_buffer\n",
    "wasm/inside/Inside.asmproj": proj(rids="browser-wasm"),
    "wasm/inside/i.wasm.s": "FUNCTION in_fn, () -> (i32)\nPROTO int32_t in_fn(void)\n    i32.const 1\nENDFUNCTION in_fn\n",
    "wasm/noend/NoEnd.asmproj": proj(rids="browser-wasm"),
    "wasm/noend/e.wasm.s": "FUNCTION ne_fn, () -> (i32)\n    i32.const 1\n",
    "wasm/select/Select.asmproj": proj(rids="browser-wasm"),
    "wasm/select/s.wasm.s": "FUNCTION s_pick, (i32, i32, i32) -> (i32)\n    local.get 0\n    local.get 1\n    local.get 2\n    select\nENDFUNCTION s_pick\n",
    "wasm/retcall/RetCall.asmproj": proj(rids="browser-wasm"),
    "wasm/retcall/r.wasm.s": WASM_FN.format(n="r_base") + "FUNCTION r_tail, () -> (i32)\n    return_call r_base\nENDFUNCTION r_tail\n",
    "wasm/struct/Struct.asmproj": proj(rids="browser-wasm"),
    "wasm/struct/s.wasm.s": "STRUCT point { int32_t x; int32_t y; }\n" + WASM_FN.format(n="st_fn"),
    "wasm/unseen/Unseen.asmproj": proj(rids="browser-wasm"),
    "wasm/unseen/u.wasm.s": "FUNCTION u_first, () -> (i32)\n    CALL u_second\nENDFUNCTION u_first\n" + WASM_FN.format(n="u_second"),
    "wasm/wasi/Wasi.asmproj": proj("<OutputType>Exe</OutputType>", rids="wasi-wasm"),
    "wasm/wasi/main.wasi.s": ("IMPORT_FUNCTION wasi_snapshot_preview1, proc_exit, (i32) -> ()\n"
                              "FUNCTION _start, () -> ()\n    ADDRESS w_status\n    i32.load 0\n    CALL proc_exit\nENDFUNCTION _start\n"
                              "    DATA\nw_status:\n    .int 0\nENDDATA w_status\n"),
    "wasm/proto/Proto.asmproj": proj(rids="browser-wasm"),
    "wasm/proto/p.wasm.s": "PROTO int64_t p_wide(int64_t x)\nFUNCTION p_wide, (i32) -> (i32)\n    local.get 0\nENDFUNCTION p_wide\n",
    "wasm/local/Local.asmproj": proj(rids="browser-wasm"),
    "wasm/local/l.wasm.s": "PROTO int32_t l_inner(void)\nLOCAL_FUNCTION l_inner, () -> (i32)\n    i32.const 1\nENDFUNCTION l_inner\n",
    "wasm/floats/Floats.asmproj": proj(rids="browser-wasm"),
    "wasm/floats/f.wasm.s": "FUNCTION f_scale, (f32) -> (f32)\n    local.get 0\n    f32.const 0.42\n    f32.mul\nENDFUNCTION f_scale\n",
    "wasm/rounded/Rounded.asmproj": proj(rids="browser-wasm"),
    "wasm/rounded/r.wasm.s": "FUNCTION r_big, () -> (f32)\n    f32.const 16777217.0\nENDFUNCTION r_big\n",
    "wasm/floatlines/FloatLines.asmproj": proj(rids="browser-wasm"),
    "wasm/floatlines/f.wasm.s": ".macro SPLAT value\n    f32.const \\value\n    f32x4.splat\n.endm\n"
                                + "".join(f"FUNCTION fl_{i}, () -> ()\n    {line}\n    drop\nENDFUNCTION fl_{i}\n"
                                          for i, (line, _, _) in enumerate(FLOAT_LINES)),
    "wasm/browserexe/BrowserExe.asmproj": proj("<OutputType>Exe</OutputType>", rids="browser-wasm"),
    "wasm/browserexe/main.wasm.s": "FUNCTION _start, () -> ()\nENDFUNCTION _start\n",
    "wasm/libcmod/LibcMod.asmproj": proj("<TargetFramework>libc</TargetFramework>", rids="wasi-wasm"),
    "wasm/libcmod/a.wasm.s": WASM_FN.format(n="lm_fn"),
    "wasm/defval/DefVal.asmproj": proj("<DefineConstants>FAST;LEVEL=3</DefineConstants>", rids="browser-wasm"),
    "wasm/defval/a.wasm.s": WASM_FN.format(n="dv_fn"),
    "wasm/exports/Exports.asmproj": proj("<ExportsFile>exports.map</ExportsFile>", rids="browser-wasm"),
    "wasm/exports/exports.map": "/* local: * is fine, e_* is not */\nE_1.0 {\n  global:\n    e_*;\n  local:\n    *;\n};\n",
    "wasm/exports/a.wasm.s": WASM_FN.format(n="e_fn"),
    "wasm/exports_ok/ExportsOk.asmproj": proj("<ExportsFile>exports.map</ExportsFile>", rids="browser-wasm"),
    "wasm/exports_ok/exports.map": "/* every name listed: e_* in a comment is not a pattern */\nE_1.0 {\n  global:\n    eo_fn;\n  local:\n    *;\n};\n",
    "wasm/exports_ok/a.wasm.s": WASM_FN.format(n="eo_fn"),
    "wasm/nasm/Nasm.asmproj": proj(rids="browser-wasm"),
    "wasm/nasm/kernel.wasm.asm": GOOD_FN.format(n="k_fn"),
    "wasm/nosource/NoSource.asmproj": proj(rids="browser-wasm"),
    "wasm/nosource/a.s": ".globl ns_fn\nns_fn:\n    ret\n",
}

#: Expected error- and warning-level codes per fixture path (info findings are not asserted:
#: they are recommendations whose presence depends on the project's settings).
EXPECTED: Dict[str, Set[str]] = {
    "good/Good.asmproj": set(),
    "defines/Defines.asmproj": set(),
    "oldnames/OldNames.asmproj": {"ASMPRJ013"},
    "removed030/Removed030.asmproj": {"ASMPRJ013"},
    "ambig/native/Native.asmproj": {"ASMPRJ014"},
    "ambig_ok/native/Native.asmproj": set(),
    "fsref/app/App.asmproj": {"ASMREF003"},
    "extinc/ExtInc.asmproj": {"ASMPRJ002"},
    "extinc_ok/ExtIncOk.asmproj": set(),
    "dup/Dup.asmproj": {"ASMSRC010"},
    "dupsrc/DupSrc.asmproj": {"ASMSRC017"},
    "pack/Pack.asmproj": {"ASMPRJ003"},
    "exeshared/App.asmproj": {"ASMREF001"},
    "objref/App.asmproj": set(),
    "rpath/Rpath.asmproj": {"ASMPRJ006"},
    "pic/Pic.asmproj": {"ASMPIC001", "ASMPIC002", "ASMPIC003", "ASMPIC004", "ASMPIC005", "ASMSRC005"},
    "bsym/Bsym.asmproj": set(),
    "latehidden/LateHidden.asmproj": {"ASMSRC013"},
    "earlyhidden/EarlyHidden.asmproj": set(),
    "kw/Kw.asmproj": {"ASMSRC008"},
    "subinc/SubInc.asmproj": {"ASMSRC009"},
    "libcexe/LibcExe.asmproj": {"ASMSRC012"},
    "libcexe_ok/LibcExeOk.asmproj": set(),
    "noentry/NoEntry.asmproj": {"ASMSRC011"},
    "multios/MultiOs.asmproj": {"ASMSRC018", "ASMSRC019", "ASMSRC020", "ASMSRC021"},
    "multios_ok/MultiOsOk.asmproj": set(),
    "guardext/GuardExt.asmproj": set(),
    "norids/NoRids.asmproj": {"ASMPRJ015", "ASMSRC018", "ASMSRC019", "ASMSRC021"},
    "inherit": set(),
    "badrid/BadRid.asmproj": {"ASMPRJ016"},
    "macexe/MacExe.asmproj": {"ASMPRJ017"},
    "badfw/BadFw.asmproj": {"ASMPRJ018"},
    "armnasm/ArmNasm.asmproj": {"ASMSRC014", "ASMSRC016"},
    "tie/Tie.asmproj": {"ASMSRC015"},
    "armmissing/ArmMissing.asmproj": {"ASMSRC016"},
    "visinternal/VisInternal.asmproj": set(),
    "vismixed/VisMixed.asmproj": {"ASMSRC022"},
    "guardedlate/GuardedLate.asmproj": {"ASMSRC013"},
    "dataexport/DataExport.asmproj": {"ASMSRC021"},
    "Bad.slnx": {"ASMSLN002"},
    # 0.3.0 has no WebAssembly: an error (also asserted with its severity in its own test).
    "wasm030/Wasm030.asmproj": {"ASMPRJ019"},
    "v040/implicit/Implicit.asmproj": set(),
    "v040/abs/Abs.asmproj": {"ASMPIC001"},
    "v040/raw/Raw.asmproj": {"ASMPIC001"},
    "v040/renamed/Renamed.asmproj": {"ASMPRJ024"},
    "v040/norid/NoRid.asmproj": {"ASMPRJ015"},
    "v040/musl/Musl.asmproj": set(),
    "v040/removed/Removed.asmproj": set(),
    "v040/codes/Codes.asmproj": set(),
    "v040/late/Late/Late.asmproj": {"ASMPRJ026"},
    "v040/net/AnyCpuApp": {"ASMNET001"},
    "v050/codes/Codes.asmproj": {"ASMPRJ027"},
    "v050/getrids/GetRids.asmproj": {"ASMPRJ025"},
    "v050/late/Late/Late.asmproj": {"ASMPRJ026"},
    "v050/net/Calc/Calc.asmproj": set(),
    "v050/net/AnyCpuApp": {"ASMNET001"},
    "v050/net/AnyCpuLatest": set(),
    "v050/net/NetFxLib": {"ASMNET001"},
    "v050/net/X64App": set(),
    "v050/net/RidApp": set(),
    "v050/net/X86App": {"ASMNET002"},
    "v050/net/DefaultApp": {"ASMNET002"},
    "v050/net/Modern": set(),
    "v050/net/Std": set(),
    "v050/net/FsApp": {"ASMNET003"},
    "v050/net/BadShape": {"ASMNET005"},
    "v050/net/BadShapeProps": {"ASMNET005"},
    "v050/net/FsOld": set(),
    "v050/net/VbApp": set(),
    "wasm/good/Good.asmproj": set(),
    "wasm/mixed/Mixed.asmproj": set(),
    "wasm/const/Const.asmproj": {"ASMWASM001"},
    "wasm/nosize/NoSize.asmproj": {"ASMWASM002"},
    "wasm/text/Text.asmproj": {"ASMWASM003"},
    "wasm/ints/Ints.asmproj": {"ASMWASM004"},
    "wasm/bss/Bss.asmproj": {"ASMWASM005"},
    "wasm/inside/Inside.asmproj": {"ASMWASM006"},
    "wasm/noend/NoEnd.asmproj": {"ASMWASM007"},
    "wasm/select/Select.asmproj": {"ASMWASM008"},
    "wasm/retcall/RetCall.asmproj": {"ASMWASM009"},
    "wasm/struct/Struct.asmproj": {"ASMWASM010"},
    "wasm/unseen/Unseen.asmproj": {"ASMWASM011"},
    "wasm/wasi/Wasi.asmproj": {"ASMWASM012"},
    "wasm/proto/Proto.asmproj": {"ASMWASM013"},
    "wasm/local/Local.asmproj": {"ASMWASM014"},
    "wasm/floats/Floats.asmproj": {"ASMWASM015"},
    "wasm/rounded/Rounded.asmproj": {"ASMWASM016"},
    "wasm/floatlines/FloatLines.asmproj": {"ASMWASM015", "ASMWASM016"},
    "wasm/browserexe/BrowserExe.asmproj": {"ASMPRJ020"},
    "wasm/libcmod/LibcMod.asmproj": {"ASMPRJ021"},
    "wasm/defval/DefVal.asmproj": {"ASMPRJ022"},
    "wasm/exports/Exports.asmproj": {"ASMPRJ023"},
    "wasm/exports_ok/ExportsOk.asmproj": set(),
    "wasm/nasm/Nasm.asmproj": {"ASMSRC014", "ASMSRC016"},
    "wasm/nosource/NoSource.asmproj": {"ASMSRC016"},
}


def write_tree(root: str, files: Dict[str, str]) -> None:
    """Write a fixture tree (LF line endings, as the scripts' outputs use).

    Args:
        root: Destination folder.
        files: Relative path -> content.
    """
    for rel, text in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", newline="\n", encoding="utf-8") as f:
            f.write(text)


def run_json(module, argv: List[str]):
    """Run a script's main() with --json and return (exit code, parsed stdout).

    Args:
        module: A loaded script module.
        argv: Arguments, without --json.

    Returns:
        (exit code, the JSON document the script printed).
    """
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = module.main(argv + ["--json"])
    return code, json.loads(out.getvalue())


@contextlib.contextmanager
def nuget_packages(folder: Optional[str]):
    """Point NUGET_PACKAGES at a folder for the duration of a test (None hides the real cache).

    The linter reads the SDK's macOS and Windows C library lists from the NuGet cache, so the
    fixture tests must not depend on what this machine has restored.

    Args:
        folder: The folder to use, or None for an empty one.

    Yields:
        Nothing; the previous value is restored afterwards.
    """
    previous = os.environ.get("NUGET_PACKAGES")
    with tempfile.TemporaryDirectory() as empty:
        os.environ["NUGET_PACKAGES"] = folder or empty
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop("NUGET_PACKAGES", None)
            else:
                os.environ["NUGET_PACKAGES"] = previous


class CheckAsmprojTests(unittest.TestCase):
    """Each fixture triggers exactly its expected error/warning codes, and no others."""

    @classmethod
    def setUpClass(cls) -> None:
        """Write the fixture tree once; every test reads it, none modifies it."""
        cls.tmp = tempfile.TemporaryDirectory()
        write_tree(cls.tmp.name, FIXTURES)

    @classmethod
    def tearDownClass(cls) -> None:
        """Delete the fixture tree."""
        cls.tmp.cleanup()

    def test_each_fixture(self) -> None:
        """Every fixture yields exactly its expected codes, and the exit code matches."""
        with nuget_packages(None):
            for rel, expected in EXPECTED.items():
                with self.subTest(fixture=rel):
                    code, findings = run_json(check_asmproj, [os.path.join(self.tmp.name, rel)])
                    own = [f for f in findings if f["severity"] in ("error", "warning")]
                    self.assertEqual(expected, {f["code"] for f in own}, json.dumps(own, indent=1))
                    has_error = any(f["severity"] == "error" for f in own)
                    self.assertEqual(1 if has_error else 0, code)

    def test_wasm_with_sdk_030_is_an_error(self) -> None:
        """A wasm RID with 0.3.0 pinned is an error: WebAssembly came with 0.4.0, and 0.3.0 stops
        the build with ASM0011 (before 0.4.0 shipped, a build of AsmSdk's main also said 0.3.0,
        so this was info)."""
        with nuget_packages(None):
            code, findings = run_json(check_asmproj, [os.path.join(self.tmp.name, "wasm030/Wasm030.asmproj")])
        self.assertEqual(1, code)
        self.assertEqual([("error", "ASMPRJ019")], [(f["severity"], f["code"]) for f in findings if f["code"] == "ASMPRJ019"])

    def test_renamed_items_name_their_replacement(self) -> None:
        """Each 0.3.0 name on 0.4.0 is its own error, naming the build's error code and the new
        line: AsmInclude (ASM0111), AsmLinkLibrary (ASM0109), EnableDefaultAsmItems (ASM0112)."""
        with nuget_packages(None):
            _, findings = run_json(check_asmproj, [os.path.join(self.tmp.name, "v040/renamed/Renamed.asmproj")])
        renamed = sorted((f["message"].split(" ")[0], f["fix"]) for f in findings if f["code"] == "ASMPRJ024")
        self.assertEqual(["AsmInclude", "AsmLinkLibrary", "EnableDefaultAsmItems"], [name for name, _ in renamed])
        self.assertIn("None items", renamed[0][1])
        self.assertIn("NativeLibrary", renamed[1][1])
        self.assertIn("EnableDefaultCompileItems", renamed[2][1])

    def test_default_rid_warns_a_pack_of_one_rid(self) -> None:
        """A packable 0.4.0 project without RuntimeIdentifiers builds the build machine's RID: the
        finding says so and names ASM0013, not 0.3.0's ASM0010."""
        with nuget_packages(None):
            _, findings = run_json(check_asmproj, [os.path.join(self.tmp.name, "v040/norid/NoRid.asmproj")])
        found = [f for f in findings if f["code"] == "ASMPRJ015"]
        self.assertEqual(1, len(found))
        self.assertEqual("warning", found[0]["severity"])
        self.assertIn("ASM0013", found[0]["message"])
        self.assertNotIn("ASM0010", found[0]["message"])

    def test_implicit_usings_takes_the_note_and_default_rel(self) -> None:
        """With ImplicitUsings on, a Linux source without .note.GNU-stack gets no ASMSRC006 (the SDK
        declares it) and a memory operand without rel no ASMPIC001; with it off, both come back."""
        with nuget_packages(None):
            _, implicit = run_json(check_asmproj, [os.path.join(self.tmp.name, "v040/implicit/Implicit.asmproj")])
            _, raw = run_json(check_asmproj, [os.path.join(self.tmp.name, "v040/raw/Raw.asmproj")])
        self.assertEqual([], [f for f in implicit if f["code"] in ("ASMSRC006", "ASMPIC001")])
        self.assertEqual({"ASMSRC006", "ASMPIC001"}, {f["code"] for f in raw if f["code"] in ("ASMSRC006", "ASMPIC001")})

    def test_wasm_float_operands(self) -> None:
        """Each float operand llvm-mc refuses or rounds is reported on its own line, with the
        instruction rewritten in literals llvm-mc reads exactly; the forms it reads are not.

        A finding that names the wrong line, or a fix that would itself be refused, would send
        the user after the wrong number, so both are asserted per line (FLOAT_LINES), as is the
        silence on the macro body's f32.const \\value.
        """
        with nuget_packages(None):
            _, findings = run_json(check_asmproj, [os.path.join(self.tmp.name, "wasm", "floatlines", "FloatLines.asmproj")])
        source = FIXTURES["wasm/floatlines/f.wasm.s"].splitlines()
        by_line = {f["line"]: f for f in findings if f["code"] in ("ASMWASM015", "ASMWASM016")}
        for line, code, fix in FLOAT_LINES:
            with self.subTest(line=line):
                found = by_line.get(source.index(f"    {line}") + 1)
                if code is None:
                    self.assertIsNone(found)
                    continue
                self.assertIsNotNone(found)
                self.assertEqual(code, found["code"])
                self.assertEqual("error" if code == "ASMWASM015" else "warning", found["severity"])
                # The rewritten instruction, alone or followed by a note (" (a hex float ...)",
                # ", which says what is stored ...").
                self.assertTrue(found["fix"] == fix or found["fix"].startswith((fix + " ", fix + ",")), found["fix"])
        self.assertEqual(sum(1 for _, code, _ in FLOAT_LINES if code), len(by_line), "a finding on a line FLOAT_LINES does not expect")
        bits = next(f for f in findings if f["message"].startswith("f32.const 0x3f800000"))
        self.assertIn("if 0x3f800000 is meant as bits, i32.const then f32.reinterpret_i32", bits["message"])

    def test_float_rule_matches_llvm_mc(self) -> None:
        """llvm_mc_reads_float and nearest_float give llvm-mc 23.1.5's measured answers.

        The literals and bits are llvm-mc's own (each assembled and the object read back); when
        the rule was written it was also run against llvm-mc on 9,000 random literals with no
        difference. Every suggestion wasm_float_literal makes must itself be read exactly.
        """
        for text in MEASURED_ACCEPTED:
            self.assertTrue(check_asmproj.llvm_mc_reads_float(text), text)
        for text in MEASURED_REFUSED:
            self.assertFalse(check_asmproj.llvm_mc_reads_float(text), text)
        for text, bits in MEASURED_F32_BITS.items():
            value = check_asmproj.float_literal_value(text)
            stored = check_asmproj.nearest_float(value, "f32")
            self.assertEqual(bits, "7f800000" if stored is None else struct.pack(">f", float(stored)).hex(), text)
            suggestion = check_asmproj.wasm_float_literal(stored, False)
            if stored is not None:
                self.assertTrue(check_asmproj.llvm_mc_reads_float(suggestion), suggestion)
                self.assertEqual(stored, check_asmproj.float_literal_value(suggestion), suggestion)

    def test_platform_findings_name_the_platform(self) -> None:
        """A directive one format rejects is reported for that format, as an error when the RIDs are declared."""
        with nuget_packages(None):
            _, findings = run_json(check_asmproj, [os.path.join(self.tmp.name, "multios", "MultiOs.asmproj")])
        by_code = {f["code"]: f for f in findings}
        self.assertEqual("error", by_code["ASMSRC019"]["severity"])
        self.assertIn("macOS (macho64)", by_code["ASMSRC019"]["message"])
        self.assertIn("Windows (win64) and macOS (macho64)", by_code["ASMSRC020"]["message"])
        self.assertIn("ExportsFile", by_code["ASMSRC021"]["message"])

    def test_visibility_across_oses(self) -> None:
        """A symbol hidden on Linux but not on macOS is reported for macOS, with each kind's own fix.

        The fixes matter as much as the finding: FUNCTION would export an internal symbol on
        every OS, and no macro covers data, so neither may be suggested where it is wrong.
        """
        with nuget_packages(None):
            _, mixed = run_json(check_asmproj, [os.path.join(self.tmp.name, "vismixed", "VisMixed.asmproj")])
            _, data = run_json(check_asmproj, [os.path.join(self.tmp.name, "dataexport", "DataExport.asmproj")])
        found = {f["message"].split("'")[1]: f for f in mixed if f["code"] == "ASMSRC022"}
        self.assertEqual({"vm_seed", "vm_mix"}, set(found))
        self.assertIn("internal on Linux (elf64) but exported on macOS (macho64)", found["vm_mix"]["message"])
        self.assertIn("global vm_seed:private_extern", found["vm_seed"]["fix"])
        self.assertNotIn("HIDDEN_FUNCTION", found["vm_seed"]["fix"])
        self.assertIn("HIDDEN_FUNCTION vm_mix", found["vm_mix"]["fix"])
        export = next(f for f in data if f["code"] == "ASMSRC021")
        self.assertIn("ExportsFile", export["fix"])
        self.assertNotIn("FUNCTION de_table", export["fix"])

    def test_assumed_rids_downgrade_platform_findings(self) -> None:
        """Without RIDs (none declared, nothing references the project) platform findings are warnings."""
        with nuget_packages(None):
            _, findings = run_json(check_asmproj, [os.path.join(self.tmp.name, "norids", "NoRids.asmproj")])
        platform = [f for f in findings if f["code"] in ("ASMSRC018", "ASMSRC019")]
        self.assertTrue(platform)
        self.assertTrue(all(f["severity"] == "warning" for f in platform))

    def test_c_library_lists_from_the_sdk_package(self) -> None:
        """With the SDK package in the NuGet cache, each OS's C library list decides what links."""
        with tempfile.TemporaryDirectory() as tmp:
            stubs = os.path.join(tmp, "packages", "asmfoundation.sdk", "0.3.0", "stubs")
            write_tree(tmp, {
                "packages/asmfoundation.sdk/0.3.0/stubs/macos.symbols": "# macOS\nputs strlen\ndata __stdoutp 8\n",
                "packages/asmfoundation.sdk/0.3.0/stubs/ucrtbase.symbols": "puts\nstrlen\n",
                "packages/asmfoundation.sdk/0.3.0/stubs/kernel32.symbols": "ExitProcess\n",
                "w/global.json": '{ "msbuild-sdks": { "AsmFoundation.Sdk": "0.3.0" } }\n',
                "w/app/App.asmproj": proj("<OutputType>Exe</OutputType><TargetFramework>libc</TargetFramework>",
                                          rids="win-x64;linux-x64;osx-x64"),
                "w/app/main.asm": ('default rel\n%include "asmsdk.inc"\nextern puts, epoll_create\nsection .text\nFUNCTION main\n'
                                   "    sub rsp, SHADOW_SPACE + 8\n    call puts PLT\n    call epoll_create PLT\n"
                                   "    add rsp, SHADOW_SPACE + 8\n    RETURN\nENDFUNCTION\n"),
            })
            self.assertTrue(os.path.isdir(stubs))
            with nuget_packages(os.path.join(tmp, "packages")):
                code, findings = run_json(check_asmproj, [os.path.join(tmp, "w")])
        missing = [f for f in findings if f["code"] == "ASMSRC012"]
        # epoll_create is in Linux's list, not in macOS's or Windows'; puts is in all three.
        self.assertEqual(1, len(missing), json.dumps(findings, indent=1))
        self.assertIn("epoll_create", missing[0]["message"])
        self.assertIn("Windows (win64) and macOS (macho64)", missing[0]["message"])
        self.assertEqual(1, code)

    def test_source_selection_mirrors_the_sdk(self) -> None:
        """Qualifier scores, languages and ties follow the SDK's AsmSelectSources."""
        select = check_asmproj.select_sources
        files = ["/p/crc.asm", "/p/crc.linux.asm", "/p/crc.s", "/p/crc.win-arm64.s", "/p/io.unix.asm", "/p/io.asm"]
        self.assertEqual(["/p/crc.linux.asm", "/p/io.unix.asm"], [f.replace("\\", "/") for f in select(files, "linux-x64")[0]])
        self.assertEqual(["/p/crc.asm", "/p/io.asm"], [f.replace("\\", "/") for f in select(files, "win-x64")[0]])
        self.assertEqual(["/p/crc.s"], [f.replace("\\", "/") for f in select(files, "linux-arm64")[0]])
        self.assertEqual(["/p/crc.win-arm64.s"], [f.replace("\\", "/") for f in select(files, "win-arm64")[0]])
        _, ties = select(["/p/a.linux.asm", "/p/a.linux.s"], "linux-x64")
        self.assertEqual(1, len(ties))
        self.assertTrue(check_asmproj.qualifier_is_arm64_only("osx-arm64"))
        self.assertFalse(check_asmproj.qualifier_is_arm64_only("linux"))

    def test_missing_global_json(self) -> None:
        """A project with no global.json above it cannot resolve the SDK."""
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, {"p/P.asmproj": proj(), "p/a.asm": GOOD_FN.format(n="x")})
            # Only meaningful when no global.json exists in the temp folder's ancestors.
            if any(os.path.isfile(os.path.join(d, "global.json")) for d in _ancestors(tmp)):
                self.skipTest("a global.json exists above the temporary folder")
            _, findings = run_json(check_asmproj, [os.path.join(tmp, "p")])
            self.assertIn("ASMSLN001", {f["code"] for f in findings})

    def test_no_project_is_usage_error(self) -> None:
        """A folder with no project or solution is a usage error (exit 2), not a clean pass."""
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(2, check_asmproj.main([tmp]))

    def test_dotnet_project_without_asm_reference_is_no_input(self) -> None:
        """A .NET project that references no .asmproj is not judged, so a folder holding only
        such a project is a usage error too, as an empty folder is (exit 2)."""
        with nuget_packages(None), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(2, check_asmproj.main([os.path.join(self.tmp.name, "v050/unrelated")]))

    def test_llvm_mc_codes_by_sdk_version(self) -> None:
        """0.5.0 knows six mc- codes and llvm-mc: an mc- entry outside them matches nothing (a
        warning naming it), the known ones and NASM's names pass; on 0.4.0, where llvm-mc's
        warnings had no stable codes, any such entry does nothing (info)."""
        with nuget_packages(None):
            _, v050 = run_json(check_asmproj, [os.path.join(self.tmp.name, "v050/codes/Codes.asmproj")])
            _, v040 = run_json(check_asmproj, [os.path.join(self.tmp.name, "v040/codes/Codes.asmproj")])
        found = [(f["severity"], f["message"]) for f in v050 if f["code"] == "ASMPRJ027"]
        self.assertEqual(1, len(found), found)
        self.assertEqual("warning", found[0][0])
        self.assertIn("'mc-fill-truncated'", found[0][1])
        self.assertEqual(["info"], [f["severity"] for f in v040 if f["code"] == "ASMPRJ027"])

    def test_removed_target_names_its_line(self) -> None:
        """GetAsmRuntimeIdentifiers, removed in 0.5.0, is reported at the line that calls it,
        with GetAsmConsumerInfo as the fix."""
        with nuget_packages(None):
            _, findings = run_json(check_asmproj, [os.path.join(self.tmp.name, "v050/getrids/GetRids.asmproj")])
        found = [f for f in findings if f["code"] == "ASMPRJ025"]
        self.assertEqual([(4, "error")], [(f["line"], f["severity"]) for f in found])
        self.assertIn("GetAsmConsumerInfo", found[0]["fix"])

    def test_late_assembly_name_by_sdk_version(self) -> None:
        """AssemblyName in Directory.Build.targets: 0.5.0 renames no output with it, 0.4.0
        split the outputs; each finding says its version's effect, at the targets file."""
        with nuget_packages(None):
            _, v050 = run_json(check_asmproj, [os.path.join(self.tmp.name, "v050/late/Late/Late.asmproj")])
            _, v040 = run_json(check_asmproj, [os.path.join(self.tmp.name, "v040/late/Late/Late.asmproj")])
        new = [f for f in v050 if f["code"] == "ASMPRJ026"]
        old = [f for f in v040 if f["code"] == "ASMPRJ026"]
        self.assertIn("renames no output", new[0]["message"])
        self.assertIn("splits", old[0]["message"])
        self.assertTrue(new[0]["path"].endswith("Directory.Build.targets"))

    def test_dotnet_framework_rules(self) -> None:
        """ASM0058's twin is an error on 0.5.0 and names the way out; the Windows x86 default
        is a warning, an explicit x86 an error (ASM0040); a 0.4.0 AnyCPU app is warned that
        it gets no loader at all."""
        with nuget_packages(None):
            _, anycpu = run_json(check_asmproj, [os.path.join(self.tmp.name, "v050/net/AnyCpuApp")])
            _, default = run_json(check_asmproj, [os.path.join(self.tmp.name, "v050/net/DefaultApp")])
            _, x86 = run_json(check_asmproj, [os.path.join(self.tmp.name, "v050/net/X86App")])
            _, old = run_json(check_asmproj, [os.path.join(self.tmp.name, "v040/net/AnyCpuApp")])
        first = next(f for f in anycpu if f["code"] == "ASMNET001")
        self.assertEqual("error", first["severity"])
        self.assertIn("ASM0058", first["message"])
        self.assertIn("<LangVersion>latest</LangVersion>", first["fix"])
        self.assertEqual(["warning"], [f["severity"] for f in default if f["code"] == "ASMNET002"])
        self.assertEqual(["error"], [f["severity"] for f in x86 if f["code"] == "ASMNET002"])
        self.assertIn("no loader", next(f for f in old if f["code"] == "ASMNET001")["message"])

    def test_bindings_below_net7_are_info(self) -> None:
        """C# and F# below .NET 7 get no generated bindings: info naming what a use of them
        gives (ASM0151 in C#, FS0039 in F#); .NET 8, and Visual Basic (no bindings at any
        framework), get nothing."""
        with nuget_packages(None):
            results = {name: run_json(check_asmproj, [os.path.join(self.tmp.name, "v050/net", name)])[1]
                       for name in ("Std", "FsOld", "Modern", "VbApp")}
        infos = {name: [f for f in found if f["code"] == "ASMNET004"] for name, found in results.items()}
        self.assertEqual(["info"], [f["severity"] for f in infos["Std"]])
        self.assertIn("ASM0151", infos["Std"][0]["message"])
        self.assertIn("FS0039", infos["FsOld"][0]["message"])
        self.assertEqual([], infos["Modern"])
        self.assertEqual([], infos["VbApp"])

    def test_bindings_shapes_follow_the_sdk_rules(self) -> None:
        """ASM0146's four rules, with an item's metadata winning over the properties option by
        option: the item's Static takes ProtectedInternal and the properties' Virtual and
        Sealed down with it; the properties alone break only Virtual-with-Sealed."""
        with nuget_packages(None):
            _, mixed = run_json(check_asmproj, [os.path.join(self.tmp.name, "v050/net/BadShape")])
            _, props = run_json(check_asmproj, [os.path.join(self.tmp.name, "v050/net/BadShapeProps")])
        mixed_message = next(f for f in mixed if f["code"] == "ASMNET005")["message"]
        props_message = next(f for f in props if f["code"] == "ASMNET005")["message"]
        for rule in ("ProtectedInternal needs ClassKind Instance", "Virtual needs ClassKind Instance",
                     "Sealed needs ClassKind Instance", "Virtual and Sealed exclude each other"):
            self.assertIn(rule, mixed_message)
        self.assertIn("Virtual and Sealed exclude each other", props_message)
        self.assertNotIn("needs ClassKind Instance", props_message)

    def test_fsharp_settings_are_one_finding(self) -> None:
        """Both settings F# cannot follow, written on one AsmBindings item, are one ASM0150
        twin that names both."""
        with nuget_packages(None):
            _, findings = run_json(check_asmproj, [os.path.join(self.tmp.name, "v050/net/FsApp")])
        found = [f for f in findings if f["code"] == "ASMNET003"]
        self.assertEqual(1, len(found))
        self.assertIn("ProtectedInternal", found[0]["message"])
        self.assertIn("SpanOverloads", found[0]["message"])


def _ancestors(path: str) -> List[str]:
    """The folder and all its parents, for the global.json skip check.

    Args:
        path: Starting folder.

    Returns:
        Absolute folders from path up to the filesystem root.
    """
    result, current = [], os.path.abspath(path)
    while True:
        result.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            return result
        current = parent


class NewAsmprojTests(unittest.TestCase):
    """Scaffolds are lint-clean on every RID, never overwrite, and register in the .slnx."""

    def test_every_kind_is_lint_clean(self) -> None:
        """All kinds and target frameworks, on their default RIDs, scaffold into one solution with no error or warning."""
        with tempfile.TemporaryDirectory() as tmp:
            cases = [["Lib", "--assembly-name", "fastmath"], ["Static", "--kind", "static", "--package-id", "Acme.S"],
                     ["App", "--kind", "exe"], ["LApp", "--kind", "exe", "--framework", "libc"],
                     ["LLib", "--framework", "libc", "--package-id", "Acme.L", "--version", "2.0.0"],
                     ["Objs", "--kind", "objects"]]
            for case in cases:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(0, new_asmproj.main([os.path.join(tmp, case[0])] + case[1:]
                                                         + ["--sln", os.path.join(tmp, "App.slnx"), "--root", tmp]))
            with nuget_packages(None):
                _, findings = run_json(check_asmproj, [tmp])
            bad = [f for f in findings if f["severity"] in ("error", "warning")]
            self.assertEqual([], bad)
            with open(os.path.join(tmp, "App.slnx"), encoding="utf-8") as f:
                slnx = f.read()
            self.assertEqual(6, slnx.count(new_asmproj.ASMPROJ_TYPE_GUID))
            with open(os.path.join(tmp, "global.json"), encoding="utf-8") as f:
                self.assertEqual(new_asmproj.DEFAULT_SDK_VERSION, json.load(f)["msbuild-sdks"]["AsmFoundation.Sdk"])
            # Every RID by default: an x64 source and an ARM64 one per project.
            self.assertTrue(os.path.isfile(os.path.join(tmp, "Lib", "fastmath.asm")))
            self.assertTrue(os.path.isfile(os.path.join(tmp, "Lib", "fastmath.s")))
            with open(os.path.join(tmp, "App", "App.asmproj"), encoding="utf-8") as f:
                # A freestanding program cannot target macOS (ASM0015).
                self.assertIn("<RuntimeIdentifiers>win-x64;win-arm64;linux-x64;linux-arm64;linux-musl-x64;linux-musl-arm64</RuntimeIdentifiers>", f.read())

    def test_rids_option(self) -> None:
        """--rids sets the list in the SDK's order, and only the CPUs listed get a source."""
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, new_asmproj.main([os.path.join(tmp, "Lib"), "--rids", "linux-x64,win-x64", "--root", tmp]))
            with open(os.path.join(tmp, "Lib", "Lib.asmproj"), encoding="utf-8") as f:
                self.assertIn("<RuntimeIdentifiers>win-x64;linux-x64</RuntimeIdentifiers>", f.read())
            self.assertTrue(os.path.isfile(os.path.join(tmp, "Lib", "lib.asm")))
            self.assertFalse(os.path.isfile(os.path.join(tmp, "Lib", "lib.s")))

    def test_impossible_rids_are_refused(self) -> None:
        """An unknown RID, or a freestanding program for macOS, is a usage error (exit 2)."""
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(2, new_asmproj.main([os.path.join(tmp, "A"), "--rids", "linux-x86", "--root", tmp]))
                self.assertEqual(2, new_asmproj.main([os.path.join(tmp, "B"), "--kind", "exe", "--rids", "osx-arm64", "--root", tmp]))
            self.assertFalse(os.path.exists(os.path.join(tmp, "B", "B.asmproj")))

    def test_wasm_scaffolds_are_lint_clean(self) -> None:
        """WebAssembly scaffolds (a library for both RIDs, beside a native RID, a WASI program) lint clean with a later SDK."""
        with tempfile.TemporaryDirectory() as tmp:
            cases = [["Calc", "--rids", "browser-wasm;wasi-wasm"], ["Mixed", "--rids", "linux-x64;browser-wasm"],
                     ["Hello", "--kind", "exe", "--rids", "wasi-wasm"], ["Arch", "--kind", "static", "--rids", "browser-wasm"]]
            for case in cases:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(0, new_asmproj.main([os.path.join(tmp, case[0])] + case[1:]
                                                         + ["--root", tmp, "--sdk-version", "0.4.0"]))
            with nuget_packages(None):
                _, findings = run_json(check_asmproj, [tmp])
            bad = [f for f in findings if f["severity"] in ("error", "warning")]
            self.assertEqual([], bad)
            with open(os.path.join(tmp, "Calc", "calc.wasm.s"), encoding="utf-8") as f:
                self.assertIn("PROTO int32_t calc_add(int32_t a, int32_t b)", f.read())
            # Beside a native RID every source carries the same PROTO lines: the SDK requires
            # one API for every RID (ASM0133), and the C# bindings come from them.
            for source in ("mixed.wasm.s", "mixed.asm"):
                with open(os.path.join(tmp, "Mixed", source), encoding="utf-8") as f:
                    self.assertIn("PROTO int32_t mixed_add(int32_t a, int32_t b)", f.read())
            self.assertTrue(os.path.isfile(os.path.join(tmp, "Mixed", "mixed.asm")))
            self.assertTrue(os.path.isfile(os.path.join(tmp, "Hello", "main.wasi.s")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "Calc", "include")))

    def test_wasm_refusals(self) -> None:
        """A browser program, a libc module and a WASI program beside native RIDs are usage errors; an SDK
        before 0.4.0 gets a note (it has no WebAssembly)."""
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(2, new_asmproj.main([os.path.join(tmp, "A"), "--kind", "exe", "--rids", "browser-wasm", "--root", tmp]))
                self.assertEqual(2, new_asmproj.main([os.path.join(tmp, "B"), "--framework", "libc", "--rids", "wasi-wasm", "--root", tmp]))
                self.assertEqual(2, new_asmproj.main([os.path.join(tmp, "C"), "--kind", "exe", "--rids", "linux-x64;wasi-wasm", "--root", tmp]))
            self.assertIn("ASM0017", err.getvalue())
            self.assertIn("ASM0016", err.getvalue())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(0, new_asmproj.main([os.path.join(tmp, "D"), "--rids", "browser-wasm", "--root", tmp,
                                                      "--sdk-version", "0.3.0"]))
            self.assertIn("ASM0011", out.getvalue())

    def test_never_overwrites(self) -> None:
        """A second run keeps every file and leaves its content unchanged."""
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "Lib")
            with contextlib.redirect_stdout(io.StringIO()):
                new_asmproj.main([target, "--root", tmp])
            path = os.path.join(target, "Lib.asmproj")
            with open(path, "w", encoding="utf-8") as f:
                f.write("<!-- edited by hand -->")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                new_asmproj.main([target, "--root", tmp])
            with open(path, encoding="utf-8") as f:
                self.assertEqual("<!-- edited by hand -->", f.read())
            self.assertIn("kept", out.getvalue())

    def test_existing_global_json_is_merged(self) -> None:
        """An existing global.json keeps its settings and gains only the msbuild-sdks entry."""
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "global.json"), "w", encoding="utf-8") as f:
                json.dump({"sdk": {"version": "10.0.100"}}, f)
            with contextlib.redirect_stdout(io.StringIO()):
                new_asmproj.main([os.path.join(tmp, "Lib"), "--root", tmp])
            with open(os.path.join(tmp, "global.json"), encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual("10.0.100", data["sdk"]["version"])
            self.assertEqual(new_asmproj.DEFAULT_SDK_VERSION, data["msbuild-sdks"]["AsmFoundation.Sdk"])


#: llvm-readobj's text style for a PE DLL (abridged from a real AsmSdk win-x64 build).
PE_TEXT = """File: x.dll
Format: COFF-x86-64
Arch: x86_64
AddressSize: 64bit
ImageFileHeader {
  Machine: IMAGE_FILE_MACHINE_AMD64 (0x8664)
  Characteristics [ (0x2022)
    IMAGE_FILE_DLL (0x2000)
    IMAGE_FILE_EXECUTABLE_IMAGE (0x2)
  ]
}
ImageOptionalHeader {
  AddressOfEntryPoint: 0x0
  Characteristics [ (0x160)
    IMAGE_DLL_CHARACTERISTICS_DYNAMIC_BASE (0x40)
    IMAGE_DLL_CHARACTERISTICS_NX_COMPAT (0x100)
  ]
}
Export {
  Ordinal: 1
  Name: x_add
  RVA: 0x1000
}
Import {
  Name: ucrtbase.dll
  ImportLookupTableRVA: 0x20D8
  ImportAddressTableRVA: 0x2128
  Symbol: strlen (0)
}
"""

#: The same for a Mach-O dylib (an export, a private extern, an import).
MACHO_TEXT = """File: libx.dylib
Format: Mach-O 64-bit x86-64
Arch: x86_64
AddressSize: 64bit
MachHeader {
  Magic: Magic64 (0xFEEDFACF)
  FileType: DynamicLibrary (0x6)
  Flags [ (0x100085)
    MH_DYLDLINK (0x4)
    MH_NOUNDEFS (0x1)
  ]
}
NeededLibraries [
  /usr/lib/libSystem.B.dylib
  @rpath/libx.dylib
]
Symbols [
  Symbol {
    Name: _x_add (10)
    Extern
    Type: Section (0xE)
    Section: __text (0x1)
    RefType: UndefinedNonLazy (0x0)
    Flags [ (0x0)
    ]
    Value: 0x338
  }
  Symbol {
    Name: _x_helper (20)
    PrivateExtern
    Extern
    Type: Section (0xE)
    Section: __text (0x1)
    Flags [ (0x0)
    ]
    Value: 0x340
  }
  Symbol {
    Name: _strlen (30)
    Extern
    Type: Undef (0x0)
    Section:  (0x0)
    Flags [ (0x100)
      SymbolResolver (0x100)
    ]
    Value: 0x0
  }
]
"""

#: A COFF static library with one member: a defined function and an undefined reference.
COFF_ARCHIVE_TEXT = """File: lib.lib(a.o)
Format: COFF-x86-64
Arch: x86_64
AddressSize: 64bit
Symbols [
  Symbol {
    Name: .text
    Value: 0
    Section: .text (1)
    StorageClass: Static (0x3)
    AuxSymbolCount: 1
    AuxSectionDef {
      Length: 8
    }
  }
  Symbol {
    Name: a_fn
    Value: 0
    Section: .text (1)
    StorageClass: External (0x2)
    AuxSymbolCount: 0
  }
  Symbol {
    Name: memcpy
    Value: 0
    Section: IMAGE_SYM_UNDEFINED (0)
    StorageClass: External (0x2)
    AuxSymbolCount: 0
  }
]
"""


class InspectOutputTests(unittest.TestCase):
    """Summaries and expectations from llvm-readobj's output, without running llvm-readobj."""

    DOC = {
        "ElfHeader": {"Type": "SharedObject (0x3)", "Entry": 0},
        "ProgramHeaders": [{"ProgramHeader": {"Type": {"Name": "PT_GNU_STACK"}, "Flags": {"Flags": [{"Name": "PF_R"}, {"Name": "PF_W"}]}}}],
        "DynamicSection": [{"Type": "NEEDED", "Library": "libc.so.6"}, {"Type": "SONAME", "Name": "libx.so"},
                           {"Type": "RUNPATH", "Path": ["$ORIGIN"]}, {"Type": "FLAGS_1", "Flags": ["NOW"]}],
        "DynamicSymbols": [
            {"Symbol": {"Name": {"Name": "x_add"}, "Size": 4, "Binding": {"Name": "Global"}, "Type": {"Name": "Function"}, "Section": {"Name": ".text", "Value": 5}}},
            {"Symbol": {"Name": {"Name": "strlen"}, "Size": 0, "Binding": {"Name": "Global"}, "Type": {"Name": "None"}, "Section": {"Name": "Undefined", "Value": 0}}},
        ],
        "NoteSections": [{"NoteSection": {"Notes": [{"Build ID": "abc"}]}}],
    }

    #: hello.wasm: a WASI command built from the WASI example of references/webassembly.md
    #: (imports fd_write and proc_exit, exports _start and memory, one asmapi record).
    WASI_COMMAND = "AGFzbQEAAAABEANgBH9/f38Bf2ABfwBgAAACRgIWd2FzaV9zbmFwc2hvdF9wcmV2aWV3MQhmZF93cml0ZQAAFndhc2lfc25hcHNob3RfcHJldmlldzEJcHJvY19leGl0AAEDAgECBQMBAAIHEwIGbWVtb3J5AgAGX3N0YXJ0AAIKIwEhAEEBQZiAhIAAQQFBoICEgAAQgICAgAAaQQAQgYCAgAALCzICAEGAgAQLF2hlbGxvIGZyb20gV2ViQXNzZW1ibHkKAEGYgAQLDAAAAQAXAAAAAAAAAAAcBmFzbWFwaWZuIDEgX3N0YXJ0ICgpIC0+ICgpAABFBG5hbWUACwpIZWxsby53YXNtAR4DAAhmZF93cml0ZQEJcHJvY19leGl0AgZfc3RhcnQJEQIABy5yb2RhdGEBBS5kYXRh"

    #: SumLib.a: the archive of a browser-wasm library with one function, sum_i32, and its PROTO.
    WASM_ARCHIVE = "ITxhcmNoPgovICAgICAgICAgICAgICAgMCAgICAgICAgICAgMCAgICAgMCAgICAgMCAgICAgICAxNiAgICAgICAgYAoAAAABAAAAVHN1bV9pMzIAc3VtLndhc20uby8gICAgIDAgICAgICAgICAgIDAgICAgIDAgICAgIDY0NCAgICAgMzUyICAgICAgIGAKAGFzbQEAAAABh4CAgAABYAJ/fwF/ApiAgIAAAQNlbnYPX19saW5lYXJfbWVtb3J5AgAAA4KAgIAAAQAMgYCAgAABCq2AgIAAASsBAX8CQANAIAFFDQEgAiAAKAIAaiECIABBBGohACABQQFrIQEMAAsLIAILC4aAgIAAAQBBAAsAAOSAgIAABmFzbWFwaXByb3RvIGludDMyX3Qgc3VtX2kzMihjb25zdCBpbnQzMl90KiB2YWx1ZXMsIGludDMyX3QgY291bnQpAGZuIDEgc3VtX2kzMiAoaTMyLCBpMzIpIC0+IChpMzIpAADvgICAAAdsaW5raW5nAgjCgICAAAUBAgdSRUxFQVNFAAAAAQIMRlJFRVNUQU5ESU5HAAAAAQIHQlJPV1NFUgAAAAECBFdBU00AAAAAAAAHc3VtX2kzMgWYgICAAAEULmRhdGEuYXNtc2RrX2RlZmluZXMAAA=="

    @staticmethod
    def expectations(**values) -> object:
        """An argparse namespace with every --expect-* option, unset unless given.

        Args:
            **values: The options to set (expect_type=..., expect_export=[...], ...).

        Returns:
            The namespace check_expectations reads.
        """
        defaults = dict(expect_type=None, expect_export=None, expect_needed=None, expect_no_needed=False,
                        expect_runpath=None, expect_nonexec_stack=False, expect_import=None)
        defaults.update(values)
        return inspect_output.argparse.Namespace(**defaults)

    @contextlib.contextmanager
    def canned(self, text: str):
        """Make run_readobj_text return canned output, so no llvm-readobj is needed.

        Args:
            text: The output to return for every call.

        Yields:
            Nothing; the real function is restored afterwards.
        """
        real = inspect_output.run_readobj_text
        inspect_output.run_readobj_text = lambda readobj, path, options: text
        try:
            yield
        finally:
            inspect_output.run_readobj_text = real

    def test_summary(self) -> None:
        """Kind, SONAME, NEEDED, RUNPATH, stack, exports and imports come out of the ELF JSON."""
        s = inspect_output.summarize_elf("libx.so", self.DOC)
        self.assertEqual("shared", s["kind"])
        self.assertEqual("libx.so", s["soname"])
        self.assertEqual(["libc.so.6"], s["needed"])
        self.assertEqual(["$ORIGIN"], s["runpath"])
        self.assertIs(False, s["executable_stack"])
        self.assertEqual(["x_add"], [e["name"] for e in s["exports"]])
        self.assertEqual(["strlen"], s["imports"])

    def test_expectations(self) -> None:
        """Met expectations pass; a missing export and a wrong kind both fail."""
        s = inspect_output.summarize_elf("libx.so", self.DOC)
        ok = self.expectations(expect_type="shared", expect_export=["x_add"], expect_needed=["libc.so.6"],
                               expect_runpath="$ORIGIN", expect_nonexec_stack=True)
        self.assertEqual([], inspect_output.check_expectations(s, ok))
        bad = self.expectations(expect_type="pie", expect_export=["missing"], expect_no_needed=True)
        self.assertEqual(3, len(inspect_output.check_expectations(s, bad)))

    def test_wasm_command_summary(self) -> None:
        """A WASI command: its kind, imports, exports, memory and asmapi record, read without llvm-readobj."""
        import base64
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "hello.wasm")
            with open(path, "wb") as f:
                f.write(base64.b64decode(self.WASI_COMMAND))
            self.assertTrue(inspect_output.is_wasm_file(path))
            s = inspect_output.inspect(path, None)
        self.assertEqual(("Wasm", "command"), (s["format"], s["kind"]))
        self.assertEqual(["wasi_snapshot_preview1.fd_write", "wasi_snapshot_preview1.proc_exit"], s["imports"])
        self.assertEqual([("memory", "memory"), ("_start", "func")], [(e["name"], e["kind"]) for e in s["exports"]])
        self.assertEqual((2, None, False), (s["memory"]["min_pages"], s["memory"]["max_pages"], s["memory"]["imported"]))
        self.assertEqual(["fn 1 _start () -> ()"], s["asmapi"])
        ok = self.expectations(expect_type="command", expect_export=["_start"], expect_import=["wasi_snapshot_preview1.fd_write"])
        self.assertEqual([], inspect_output.check_expectations(s, ok))
        bad = self.expectations(expect_type="module", expect_import=["env.missing"])
        self.assertEqual(2, len(inspect_output.check_expectations(s, bad)))
        self.assertIn("kind: WASI command", inspect_output.format_text(s))

    def test_wasm_archive_summary(self) -> None:
        """A wasm RID's static library: its member, the global it defines (the define labels are local) and the PROTO records."""
        import base64
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "SumLib.a")
            with open(path, "wb") as f:
                f.write(base64.b64decode(self.WASM_ARCHIVE))
            s = inspect_output.inspect(path, None)
        self.assertEqual(("Wasm", "archive"), (s["format"], s["kind"]))
        self.assertEqual([{"member": "sum.wasm.o", "defines": ["sum_i32"], "references": []}], s["members"])
        self.assertEqual(["proto int32_t sum_i32(const int32_t* values, int32_t count)", "fn 1 sum_i32 (i32, i32) -> (i32)"], s["asmapi"])

    def test_pe_summary(self) -> None:
        """A DLL: its kind, DEP/ASLR flags, imported DLL and functions, and its exports."""
        with self.canned(PE_TEXT):
            s = inspect_output.summarize_pe("x.dll", "llvm-readobj")
        self.assertEqual(("PE", "dll"), (s["format"], s["kind"]))
        self.assertEqual(["ucrtbase.dll"], s["needed"])
        self.assertEqual(["strlen"], s["imports"])
        self.assertEqual(["x_add"], [e["name"] for e in s["exports"]])
        self.assertIn("NX_COMPAT", s["flags"])
        ok = self.expectations(expect_type="dll", expect_export=["x_add"], expect_needed=["UCRTBASE.DLL"], expect_nonexec_stack=True)
        self.assertEqual([], inspect_output.check_expectations(s, ok))
        self.assertEqual(1, len(inspect_output.check_expectations(s, self.expectations(expect_runpath="$ORIGIN"))))

    def test_macho_summary(self) -> None:
        """A dylib: install name apart from needed libraries, C names, private externs not exported."""
        with self.canned(MACHO_TEXT):
            s = inspect_output.summarize_macho("libx.dylib", "llvm-readobj")
        self.assertEqual(("MachO", "dylib"), (s["format"], s["kind"]))
        self.assertEqual("@rpath/libx.dylib", s["install_name"])
        self.assertEqual(["/usr/lib/libSystem.B.dylib"], s["needed"])
        self.assertEqual(["x_add"], [e["name"] for e in s["exports"]])
        self.assertEqual(["strlen"], s["imports"])
        self.assertEqual([], inspect_output.check_expectations(s, self.expectations(expect_type="dylib", expect_export=["x_add"])))

    def test_coff_archive_summary(self) -> None:
        """A .lib: each member's defined globals and references."""
        with self.canned(COFF_ARCHIVE_TEXT):
            s = inspect_output.summarize_text_archive("lib.lib", "llvm-readobj", "COFF")
        self.assertEqual("archive", s["kind"])
        self.assertEqual([{"member": "a.o", "defines": ["a_fn"], "references": ["memcpy"]}], s["members"])

    def test_file_format(self) -> None:
        """The Format line decides the reader: ELF, COFF or Mach-O."""
        for text, expected in (("Format: elf64-x86-64\n", "ELF"), ("Format: COFF-ARM64\n", "COFF"),
                               ("Format: Mach-O arm64\n", "MachO")):
            with self.canned(text):
                self.assertEqual(expected, inspect_output.file_format("llvm-readobj", "x"))


if __name__ == "__main__":
    unittest.main()
