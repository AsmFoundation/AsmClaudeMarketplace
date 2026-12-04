# asmsdk: a Claude Code plugin for AsmSdk

[AsmSdk](https://github.com/AsmFoundation/AsmSdk) (`AsmFoundation.Sdk`; documentation at
<https://asmfoundation.github.io/AsmSdk/>) is the
AsmFoundation's project, dependency and build management for assembly, on MSBuild and NuGet.
This plugin gives Claude the knowledge to build, reference, package, test and release
`.asmproj` projects without guessing.

```text
/plugin marketplace add AsmFoundation/AsmClaudeMarketplace
/plugin install asmsdk@asmfoundation
```

The skill loads by itself when a task involves an `.asmproj`, `AsmFoundation.Sdk`, NASM
built with `dotnet build`, asm NuGet packages, or a linker error from such a build. You can
also ask for it by name: `/asmsdk:asmsdk`.

## What it covers

It documents **AsmFoundation.Sdk 0.5.0** (toolchain 0.2.1). A project lists its runtime
identifiers (ten: x86-64 and ARM64 on Windows, Linux (glibc and musl) and macOS, and
WebAssembly's `browser-wasm` and `wasi-wasm`), or builds the build machine's own, and one
`dotnet build` builds each:

- NASM for the x64 RIDs, GNU syntax through llvm-mc for ARM64, LLVM's WebAssembly assembly
  for wasm, each source without boilerplate (`ImplicitUsings`), and both tools' warnings with
  codes that `NoWarn` and `-warnaserror:` name;
- the C library of every OS;
- C#, F# and Visual Basic consumers, by project or by package and through wrapper packages,
  in .NET and .NET Framework apps; C# and F# call the library through bindings the SDK
  writes from its `PROTO` and `STRUCT` lines, and C through a generated header;
- programs that `dotnet run` starts (with `-e` variables and launch profiles, through
  wasmtime, WSL or Docker too), `dotnet publish` delivers and `PackAsTool` packs;
- every `dotnet` command, MSBuild's static graph with `-isolate`, and the .NET 10 and 11 SDKs;
- the `dotnet new` templates (`asmlib`, `asmexe`, `asmstatic`, `asmnet`, `asmwasm`,
  `asmwasmapp`).

What the skill marks *verified* was measured. Each behavior was built with an AsmSdk release
and its bundled tools, or is covered by AsmSdk's end-to-end tests on five build machines.
What each output format's NASM accepts was measured directive by directive. For a 0.1.0 to
0.4.0 project, the skill and the linter name each removed or renamed setting's replacement
(0.4.0's `Compile`, `None` and `NativeLibrary` items among them) and what 0.5.0 changed
(llvm-mc's warnings under `TreatWarningsAsErrors`, `GetAsmRuntimeIdentifiers`, a late
`AssemblyName`, asm packages to pack again, `NativeLibrary.TryLoad` and the no-fit exception).

| Part | Content |
|---|---|
| `SKILL.md` | the model, the migrations from 0.4.0 and from 0.3.0, recipes (templates, one source for every OS, C#, F# and VB by RID with the generated bindings, .NET Framework, package chains, C headers, programs, asm references, packages per RID, the C library per OS, defines and warning codes, shared include folders, the dotnet CLI and the SDK bands, WebAssembly), the per-OS NASM rules that decide whether code assembles and links, diagnostics, verified footguns |
| `references/project-reference.md` | every property, item, metadata, target, generated file and error, with exact defaults and evaluation order |
| `references/projects.md` | templates, sources and include files, `ImplicitUsings`, defines, warnings, incremental and reproducible builds, solutions |
| `references/programs.md` | `dotnet run`, the libraries a program links, `dotnet publish`, a program as a dependency, `PackAsTool` |
| `references/platforms.md` | the ten RIDs, the RID outer build, source selection by file name, `asmsdk.inc` and `asmsdk-gnu.inc`, what each OS's linker and loader require |
| `references/runtimes-and-linking.md` | the `freestanding` and `libc` target frameworks, exact link lines per OS, the C library stand-ins, production link options (`-z defs`, `--exclude-libs`, `$ORIGIN`, `ExportsFile`), debug information |
| `references/nasm-for-asmsdk.md` | position-independent code with the exact linker errors, symbols per format (export, hide, size), `PROTO` and `STRUCT` lines, sections, includes, the calling conventions, system calls |
| `references/dependencies-and-packaging.md` | ProjectReference and PackageReference flows, pack layout per RID, consumer props, Central Package Management, feeds, publishing |
| `references/interop.md` | the generated C# and F# bindings (`[AsmLibrary]`, `AsmBindings` items), .NET P/Invoke by RID, when no build fits (the loader's exception, `NativeLibrary.TryLoad`), .NET Framework, publishing (single file, NativeAOT), marshalling, tests, Python `ctypes`, the generated C header |
| `references/dotnet-languages-and-chains.md` | what C#, F# and VB get, what each hop of a package chain carries, where the files land, publishing the end of a chain, frameworks, kinds of app, NuGet's features, the open limits |
| `references/dotnet-cli.md` | every `dotnet` command with asm projects, the switches tested, and where the .NET CLI draws its lines |
| `references/toolchain.md` | bundled vs. system tools, supported build machines, offline and air-gapped builds |
| `references/ci-and-release.md` | GitHub Actions on the three OSes, trusted publishing to nuget.org, reproducible outputs |
| `references/troubleshooting.md` | every error found: exact text, cause, fix |
| `references/internals.md` | the target graph, incremental rules, extension points (generated sources and includes, post-link steps) |
| `references/webassembly.md` | WebAssembly: `browser-wasm` and `wasi-wasm`, `.wasm.s` sources and `asmsdk-wasm.inc`, PROTO on wasm, .NET WebAssembly apps, modules for JavaScript, WASI programs, packages, the measured traps |

## Scripts

All three need only Python 3.8+.

| Script | Does |
|---|---|
| `scripts/new_asmproj.py` | scaffolds a project for every RID its kind can build, or the ones `--rids` names: library, static library, executable or objects, `freestanding` or `libc`, packable or not. Starter sources come for both CPUs, written to assemble and link on every OS (the platform layer comes from `ImplicitUsings`), with the same `PROTO` lines in every source of a library, so the C# bindings and the C header come out; and for WebAssembly when `--rids` names `browser-wasm` or `wasi-wasm` (a `.wasm.s` library, or a WASI command). It also adds the `global.json` entry and the `.slnx` registration. It never overwrites a file. Every kind was built for all its RIDs with SDK 0.5.0 |
| `scripts/check_asmproj.py` | lints projects and sources with 75 checks, by the rules of the SDK version the project pins (0.3.0's, 0.4.0's or 0.5.0's: `ImplicitUsings`, the renamed items, the default RID, llvm-mc's warning codes, the removed `GetAsmRuntimeIdentifiers`, a late `AssemblyName`). It judges each source for the OSes it builds for: its RIDs, its file-name qualifier, its `%ifdef WINDOWS`/`LINUX`/`MACOS` guards. Examples: a directive that macOS's or Windows' NASM rejects, a call to another library without `PLT`, a plain `global` no DLL exports, a symbol hidden on one OS and exported on another, a `hidden` that NASM ignores, a C function outside the OS's C library, a removed or renamed setting, two projects NuGet cannot tell apart, the source-selection errors. The C#, F# and VB projects that reference asm projects get five checks of their own, each held against the real 0.5.0 SDK: a .NET Framework app the AnyCPU way below C# 9 (`ASM0058`), a .NET Framework program that builds for x86 (`ASM0040`), `AsmBindings` options no class shape allows (`ASM0146`) or F# cannot follow (`ASM0150`), and frameworks below .NET 7, which get no bindings (`ASM0151`, `FS0039`). For WebAssembly, 21 more: the project rules (a browser program, a libc module, a define with a value, an export pattern) and llvm-mc's measured traps in `.wasm.s` sources (an assembler constant, a data label without `ENDDATA`, `PROTO` inside a function, an untyped `select`, `return_call` where .NET links the code, a call to a function llvm-mc has not seen, a `PROTO` whose C types lower to another wasm type, a float constant llvm-mc refuses or rounds to f32 unannounced, with the literal to write instead). It exits 1 on errors |
| `scripts/inspect_output.py` | summarizes an output or static library using the toolchain's own `llvm-readobj`, and checks expectations for CI. ELF: type, SONAME, NEEDED, RUNPATH, interpreter, exports, imports, stack. PE: DLL or program, exports, imported DLLs and functions, ASLR and DEP. Mach-O: install name, needed libraries, exports and imports by C name. WebAssembly, read in Python: module, WASI command, object or archive; exports, imports, memory, custom sections and the `asmapi` records (`--expect-import`) |

Two test modules, standard library only:

- **`tests/test_scripts.py`** gives every linter check a fixture that must trigger it, plus
  clean projects that must not trigger anything. It tests the inspector on canned
  `llvm-readobj` output.
- **`tests/test_evals.py`** checks the evaluation suite's graders, prompts and linter against
  its known right and wrong answers, and that the skill's description fits the 1,536
  characters Claude Code lists of it (plugin 0.4.0's had 1,949, and lost its last 413).

```sh
python -m unittest discover -s plugins/asmsdk/tests
```

## Evaluation

`evals/` holds the `claude plugin eval` suite and its committed results. There are two
kinds of case:

- **trigger cases:** prompts that should and should not load the skill;
- **task cases:** run with and without the plugin. What the agent wrote is graded, and then
  built with the real SDK for every RID the task names. The check reads each library's
  exports, and runs the Linux outputs.

`evals/controls/` holds a right answer and wrong ones for every task, which prove both
judges.

**First results (2026-11-17, plugin 0.1.0 with AsmSdk 0.1.0; not re-measured since).** The
suite's controls were run again with AsmSdk 0.4.0 for plugin 0.4.0, and with AsmSdk 0.5.0
for plugin 0.5.0: each passed or failed as its name says.

- **Triggering:** the skill loaded for 30 of 30 should-trigger runs and 0 of 30 near-miss
  runs on Sonnet 5.5, and 10 of 10 and 0 of 10 on Opus 5.5.
- **Tasks:** with the plugin, 12 of 12 agent-written workspaces built and passed their
  checks with the real SDK, against 4 of 12 without it. The runs also took half the time.

See [`evals/README.md`](evals/README.md) for how to run the suite, and the benchmark
summaries for every number.
