# Projects: AsmFoundation.Sdk 0.5.0

An `.asmproj` behaves like an SDK-style `.csproj`:

- properties go in a `<PropertyGroup>`, items in an `<ItemGroup>`;
- the properties a `.csproj` uses mean the same here: `TargetFramework(s)`, `OutputType`,
  `AssemblyName`, `DefineConstants`, `DebugSymbols`, `DebugType`, `StartupObject`,
  `ImplicitUsings`, `NoWarn`, `WarningsAsErrors` and `WarningsNotAsErrors`, and so do its
  items: `Compile`, `None` and `NativeLibrary`;
- `Version`, `PackageId`, `Configuration`, `Directory.Build.props`,
  `Directory.Packages.props` and `nuget.config` all work as usual.

This file covers what is specific to assembly. Every setting is in the
[reference](project-reference.md).

## Contents

1. [Templates](#templates)
2. [A project folder](#a-project-folder)
3. [Runtime identifiers](#runtime-identifiers)
4. [Target frameworks](#target-frameworks)
5. [Output kinds and names](#output-kinds-and-names)
6. [Sources and include files](#sources-and-include-files)
7. [Defines and configurations](#defines-and-configurations)
8. [Warnings and diagnostics](#warnings-and-diagnostics)
9. [Incremental builds](#incremental-builds)
10. [Reproducible builds](#reproducible-builds)
11. [Settings for every assembly project](#settings-for-every-assembly-project)
12. [Solutions](#solutions)

## Templates

The `AsmFoundation.Templates` package is released with the SDK, under the same version number.

```sh
dotnet new install AsmFoundation.Templates
```

| Template | Short name | What it creates |
|---|---|---|
| Assembly Library | `asmlib` | a shared library: x64 code in NASM (`add.asm`), ARM64 code in GNU syntax (`add.s`) |
| Assembly Console App | `asmexe` | a program on the platform's C library, which `dotnet run` builds and runs |
| Assembly Static Library | `asmstatic` | a static library with a public `include/` folder, for other asm projects |
| Assembly + .NET Solution | `asmnet` | a `.slnx` with a C# console app, the asm library it calls through the C# bindings the SDK writes from its `PROTO` line (no `[LibraryImport]`), and xunit v3 tests |
| Assembly WebAssembly Library | `asmwasm` | a WebAssembly library for `browser-wasm` and `wasi-wasm` (`add.wasm.s`), and a `run.mjs` that calls its module from Node (see [WebAssembly](webassembly.md)) |
| Assembly + .NET WebAssembly Solution | `asmwasmapp` | a `.slnx` with a .NET `browser-wasm` app and the WebAssembly library it calls; `dotnet run` runs it in Node (needs the `wasm-tools` workload) |

- **`--sdk-version <version>`** sets the AsmFoundation.Sdk version the projects name on their
  first line. It defaults to the templates package's own version, which is released with the
  SDK of the same version, so a fresh install writes the newest one. `dotnet new` says when a
  newer templates package exists.
- **`--test-runner mtp-v2|vstest`** (`asmnet`) picks the test runner, as xunit's own `xunit3`
  template does. `mtp-v2`, the default, sets Microsoft.Testing.Platform in `global.json`,
  creating it at the repository root when there is none; the .NET 10 SDK's `dotnet test`
  needs that. `vstest` leaves `global.json` alone.
- **`--no-restore`** skips the restore that runs after the files are created.
- **The projects list no `RuntimeIdentifiers`**, so they build for this machine (see
  [Runtime identifiers](#runtime-identifiers)). Their comments show the line to add to ship
  more platforms.
- **Names keep their form:** `dotnet new asmnet -n my-app` writes `my-app.Native.asmproj` and
  `<AsmBindings Include="my-app.Native" ... />`, which match the library's name, and the C#
  namespaces `my_app.Tests` and `my_app.Native`. The second is the bindings' namespace, named
  in that item: the SDK's own would be `MyApp.Native`, and the template's code needs the one it
  writes.

## A project folder

```text
Hello/
  Hello.asmproj        <Project Sdk="AsmFoundation.Sdk"> ... </Project>
  include/hello.inc    public include files: referencing projects and package consumers get them
  hello.asm            every *.asm is an x64 source (one NASM run per RID)
  hello.s              every *.s is a GNU-syntax source, the ARM64 code (one llvm-mc run per RID)
  util/strings.asm     subfolders too; each object keeps the subfolder: obj/Debug/freestanding/linux-x64/asm/obj/util/strings.o
  bin/Debug/freestanding/linux-x64/libhello.so
  bin/Debug/freestanding/win-x64/hello.dll
```

## Runtime identifiers

A project lists the platforms its code supports with .NET's property, and `dotnet build`
builds each one, into its own `bin/<Configuration>/<tfm>/<rid>/` folder:

```xml
<RuntimeIdentifiers>win-x64;win-arm64;linux-x64;linux-arm64;osx-arm64</RuntimeIdentifiers>
```

A project that lists none is built for the RIDs its referencing projects ask for, or for
`-r <rid>`, and otherwise for the build machine's own RID. What leaves the machine says when it
carries that one RID only: `dotnet pack` of the project, and a portable `dotnet publish` or
`dotnet pack` of a .NET project that references it, warn `ASM0013` with the line to add.
`<NoWarn>ASM0013</NoWarn>` silences it. ASM0010 stops such a project only on a build machine
that is none of the eight RIDs. Which source builds which RID is decided by the file name:
`.asm` is NASM for the x64 RIDs, `.s` is GNU syntax for the ARM64 ones, `.wasm.s` LLVM's
WebAssembly assembly, and a qualifier (`hello.linux.asm`, `hello.win-arm64.s`) narrows a file
further. [Platforms and runtime identifiers](platforms.md) covers all of it.

## Target frameworks

The target framework says what the code links against, the way `net10.0` says which .NET a
`.csproj` runs on:

| `TargetFramework` | The code | Runs on |
|---|---|---|
| `freestanding` (the default) | links no C library: Linux system calls, kernel32 on Windows | any Linux kernel of its CPU; any Windows. macOS has no freestanding programs, only libraries |
| `libc` | links the platform's C library: glibc or musl, the Universal C Runtime, libSystem; a program starts at `main` | glibc 2.34 or later, musl, Windows 10 or later, macOS 11 or later |

- **Build both** with `<TargetFrameworks>freestanding;libc</TargetFrameworks>`, exactly like
  a multi-targeted `.csproj`. Each build has its own `bin/<Configuration>/<tfm>/<rid>/`
  folders.
- **One source for both:** NASM gets `-DFREESTANDING` or `-DLIBC` (llvm-mc
  `--defsym LIBC=1`). In a Linux source:

  ```nasm
  %ifdef LIBC
      call    puts PLT                ; the C library
  %else
      mov     eax, 1                  ; write(2)
      syscall
  %endif
  ```

- **Who may reference whom** is NuGet's decision, as for a `.csproj`: a `libc` project may
  use `freestanding` projects and packages, never the reverse (`NU1201`, `NU1202`). A
  project that targets both gives each consumer its nearest build, and a .NET project the
  `libc` one.
- [Runtimes and linking](runtimes-and-linking.md) covers what each one links and how.

## Output kinds and names

| `OutputType` | Windows | Linux | macOS |
|---|---|---|---|
| `Library` (default) | `<name>.dll` and its import library `<name>.dll.lib` | `lib<name>.so` | `lib<name>.dylib` |
| `StaticLibrary` | `<name>.lib` | `lib<name>.a` | `lib<name>.a` |
| `Exe` | `<name>.exe` | `<name>`, with no extension | `<name>` (`libc` only) |
| `Objects` | nothing; the objects stay in `obj/` | the same | the same |

All of them go to `bin/<Configuration>/<tfm>/<rid>/`. A Windows output built with debug
symbols also gets `<name>.pdb`.

- **`<name>` is `AssemblyName`,** which defaults to the project name, as in a `.csproj`.
  Libraries get the `lib` prefix on Linux and macOS, which `-l<name>` and .NET's
  `[DllImport("<name>")]` both look for. On Windows, `[DllImport("<name>")]` looks for
  `<name>.dll`.
- **`AsmProduceStaticLibrary=true`** also writes the static library next to the shared one.
  That suits a library that ships both: programs that load it (P/Invoke, `dlopen`) take the
  shared library, and assembly projects that link statically take the static one.
- **The target framework and RID folders** are appended to `bin/` and `obj/`, as in .NET:
  `bin/Debug/freestanding/linux-x64/`, `bin/Release/libc/win-arm64/`.
- **The SDK sets `OutputType` back to `Library`** after reading it, so that the .NET SDK never
  builds an apphost. Its internal `_AsmOutputKind` (`SharedLibrary`, `StaticLibrary`,
  `Executable`, `Objects`) keeps the kind; a target of your own can read it, but it is not a
  stable API.

A `ProjectReference` to an `Objects` project links its object files into the referencing
project, for each of the referencing project's RIDs. (0.1.0 and 0.2.0 passed their paths
relative to the wrong project, and the link failed.) A `StaticLibrary` does the same job, and
the linker takes only the archive members it needs.

## Sources and include files

- **Default items, .NET's item types:** every `**/*.asm` and `**/*.s` is a `Compile` item,
  and every other file a `None` item. `bin/` and `obj/` are excluded.
  `<Compile Remove="helpers.asm" />` takes a source out, and `EnableDefaultCompileItems=false`
  lists them yourself. Listing a default source again is ASM0024, and a `Compile` item that is
  not `.asm` or `.s` is ASM0025.
- **Dependencies:** every `None` item ending in `.inc` is a dependency of every source. Any
  other file a source reads (`%incbin` data) is a `CustomAdditionalCompileInputs` item, .NET's
  item for more inputs of the compile. 0.3.0's names (`AsmSource`, `AsmInclude`,
  `EnableDefaultAsmItems`) are errors (ASM0110 to ASM0112) that show the new line.
- **Name include files `.inc`.** An `.asm` file that another file `%include`s is still a
  source, so its symbols are linked twice: `duplicate symbol`. Rename it, or remove it from
  the sources with `<Compile Remove="helpers.asm" />`.
- **Where `%include "x.inc"` looks:**
  1. NASM tries the working directory first, which is the project folder.
  2. Then it tries the `-I` folders in order: the project's `include/`, the project folder,
     then the include folders of referenced projects and packages, then the SDK's own
     (`asmsdk.inc`, `asmsdk-gnu.inc`). `llvm-mc` gets the same folders.

  NASM does **not** look in the folder of the file that holds the `%include`. In a source
  at `src/x86/a.asm`, `%include "b.inc"` finds neither `src/x86/b.inc` nor anything else
  there. Write `%include "src/x86/b.inc"`, or add `<AsmIncludeDirectory Include="src/x86/" />`.
- **Public include files belong in `include/`.** It is what referencing projects get on
  their include path, and what `dotnet pack` ships. A project without an `include/` folder
  packs **no** include files.

### ImplicitUsings

`ImplicitUsings`, .NET's property for what every source gets without writing it, is on by
default in an `.asmproj`. It puts the SDK's platform layer in front of every source, so a file
is just code:

```nasm
FUNCTION demo_add, 2                ; no %include, no default rel, no .note.GNU-stack
    lea     eax, [ARG1 + ARG2]
    RETURN
ENDFUNCTION
```

- **NASM sources** get `include/asmsdk-implicit.inc` as NASM's pre-include (`-P`):
  `asmsdk.inc`, `default rel`, on Linux the empty `.note.GNU-stack` section, and on every OS
  `section .text`. The last one is for Windows: NASM's COFF output writes a label defined
  before the first section directive as an undefined symbol, so a source that names no
  section, such as the `asmstatic` template's, would not link there (see
  [Writing NASM](nasm-for-asmsdk.md#a-source-file-skeleton)).
- **GNU-syntax sources** get `asmsdk-gnu.inc` and the Linux note through a file the SDK
  writes in `obj/`, because llvm-mc has no pre-include option: the include, then your
  source's text behind a line marker. Messages and debug information (DWARF) still name your
  file and its lines. A WebAssembly source's file includes `asmsdk-wasm.inc` instead (see
  [WebAssembly](webassembly.md)).
- **Code that already writes them keeps building:** both include files have guards, and a
  repeated `default rel` or note changes nothing. A source that relied on NASM's implicit
  `default abs` (which NASM 3 warns about) now gets `default rel`: write `default abs` in it,
  which wins.
- **`<ImplicitUsings>disable</ImplicitUsings>`** gives raw NASM back: for code with macros of
  its own named like `asmsdk.inc`'s, or code assembled outside AsmSdk too.

### Include folders outside the project

```xml
<ItemGroup>
  <AsmIncludeDirectory Include="../common/include/" />   <!-- the -I path -->
  <None Include="../common/include/**/*.inc" />          <!-- makes edits rebuild -->
</ItemGroup>
```

- **Write both lines.** With only the first, editing `../common/include/x.inc` leaves the
  old objects in place: the build reports up to date, but it is stale.
- **What counts as a dependency:** the project's `None` items ending in `.inc` and its
  `CustomAdditionalCompileInputs` items, plus the include folders of packages and referenced
  projects.

## Defines and configurations

| | Debug | Release |
|---|---|---|
| defined | `DEBUG`, and `FREESTANDING` or `LIBC` | `RELEASE`, and `FREESTANDING` or `LIBC` |
| debug information (DWARF; CodeView and a PDB on Windows) | yes | no |

Every build also defines its platform: `WINDOWS`, `LINUX` or `MACOS` (plus `MUSL` on
`linux-musl-x64` and `linux-musl-arm64`), and `X64` or `ARM64` (WebAssembly: `BROWSER` or
`WASI`, and `WASM`). `ASMSDK_EXPORTS_FILE` marks a project with an
`ExportsFile`, and `ASMSDK_EXECUTABLE` a program.

- **Add symbols with `DefineConstants`,** as in C#: semicolon-separated `NAME` or
  `NAME=VALUE`, each passed to NASM as `-D`, and to llvm-mc as `--defsym NAME=1` (numeric
  values only):

  ```xml
  <DefineConstants>$(DefineConstants);FAST_PATH;LEVEL=3</DefineConstants>
  ```

- **The configuration and target framework symbols are never lost.** Like C#, the SDK
  appends them after reading your project, so `<DefineConstants>FAST_PATH</DefineConstants>`
  keeps `DEBUG` too. A `DefineConstants` given on the command line, `-p:DefineConstants=X`,
  keeps them as well (MSBuild ignores an append to a global property, and in 0.3.0 the
  GNU-syntax platform layer then built the ELF way on Windows and macOS).
  `DisableImplicitConfigurationDefines=true` drops `DEBUG`/`RELEASE`, and
  `DisableImplicitFrameworkDefines=true` drops `FREESTANDING`/`LIBC` and the platform
  symbols.
- **Debug information follows `DebugSymbols`:** `<DebugSymbols>true</DebugSymbols>` adds it
  to Release builds, and `<DebugType>none</DebugType>` removes it from Debug builds. Unlike
  .NET, whose Release builds still write a PDB, a Release build carries no debug information
  unless you ask.
- **In MSBuild text, `%` starts an escape sequence.** A target that writes `%define …`
  into a file must write `%25define`; `%de` would decode to the byte `0xDE`.

## Warnings and diagnostics

NASM runs with `-w+all`, except for two warnings that position-independent code always
triggers (`reloc-rel-dword` and `reloc-abs-qword`).

- **`TreatWarningsAsErrors=true`** adds `-w+error`.
- **.NET's own warning lists take NASM's warning names,** as they take a compiler's codes in a
  `.csproj`. The name of each warning is its code in the build's output
  (`orphan.asm(9): warning label-orphan: …`; before 0.5.0, in brackets after the text
  instead):

  | Property | `label-orphan` in it becomes | Effect |
  |---|---|---|
  | `NoWarn` | `-w-label-orphan` | the warning is off |
  | `WarningsAsErrors` | `-w+error=label-orphan` | that warning is an error |
  | `WarningsNotAsErrors` | `-w-error=label-orphan` | that warning stays a warning under `TreatWarningsAsErrors` |

  They are passed after `-w+error`, so they win. Only entries shaped like NASM's names (lower
  case, with hyphens) are passed on, so one list can hold .NET's and NuGet's codes too:
  `<NoWarn>$(NoWarn);NU5128;label-orphan</NoWarn>`.
- **llvm-mc's warnings have codes of the SDK's** (GNU-syntax `.s` sources: ARM64,
  WebAssembly). llvm-mc names none and has no per-warning switches, so the
  SDK names each warning llvm-mc is known to give, and gives every other warning, and every
  llvm-mc error, the code `llvm-mc`:

  | Code | llvm-mc's warning |
  |---|---|
  | `mc-fill-size-truncated` | `'.fill' directive with size greater than 8 has been truncated to 8` |
  | `mc-fill-pattern-truncated` | `'.fill' directive pattern has been truncated to 32-bits` |
  | `mc-fill-negative-count` | `'.fill' directive with negative repeat count has no effect` |
  | `mc-fill-negative-size` | `'.fill' directive with negative size has no effect` |
  | `mc-macro-positional` | `macro defined with named parameters which are not used in macro body, possible positional parameter found in body which will have no effect` |
  | `mc-user` | a `.warning` directive: its own text, or `.warning directive invoked in source file` |
  | `llvm-mc` | any other warning, and every error |

  The same properties take these codes, with the effect they have on NASM's names: `NoWarn`
  turns a warning off (it wins), `WarningsAsErrors` makes it an error, `WarningsNotAsErrors`
  keeps it a warning, and `TreatWarningsAsErrors` makes every other one an error (as it does
  NASM's; before 0.5.0, llvm-mc's warnings stayed warnings under it). The SDK applies them to what
  llvm-mc reports: a source whose warning became an error loses the object llvm-mc wrote anyway,
  so the next build assembles it again, and a change to any of them assembles the `.s` sources
  again. Before 0.5.0, MSBuild gave each llvm-mc warning a code it made up anew in
  every build (`G` and eight hex digits), so no switch could name one.
- **The command line's warning switches take the same names**, because they
  are the codes: `dotnet build -nowarn:label-orphan`, `-warnaserror:label-orphan`, and
  `-warnaserror -warnnotaserror:label-orphan` to make every warning an error but that one;
  `-nowarn:mc-fill-size-truncated` for llvm-mc's. They act on what NASM and llvm-mc reported;
  under `TreatWarningsAsErrors` the build already reports an error (NASM's, or the SDK's for
  llvm-mc), which `-warnnotaserror` does not turn back.
- **`AsmFlags`** passes extra arguments to NASM, and **`AsmLlvmMcFlags`** to llvm-mc.

NASM's messages are MSBuild errors and warnings at their file and line, which IDEs list and
open at the line: `file.asm(12): error : …`, and a warning's name as its code. A warning that
comes from inside a macro names the macro's definition in parentheses. llvm-mc's are MSBuild
errors and warnings at their file, line and column (`add.s(10,14): warning
mc-fill-size-truncated: …`); one from inside a macro's expansion is placed where the source
invokes the macro, and says "(in a macro invoked here)".

## Incremental builds

- **An object is rebuilt** when its source, any include file in its dependency list, or the
  project file is newer.
- **The link reruns** when an object, a link input or the project file is newer.
- **A rebuild with no changes runs no tool.**
- **The assemblers' options are tracked wherever they are set.** The SDK writes them to
  `obj/.../asm/assemble-options.txt`, rewritten only when they change, and the assemble step
  depends on that file, as C#'s compile depends on `CoreCompileInputs.cache`. A define,
  `NoWarn`, `ImplicitUsings` or `AsmFlags` changed in `Directory.Build.props` or on the command
  line assembles again, once.
- **Not tracked:** linker arguments changed in `Directory.Build.props` and other imported
  files. After changing one there, rebuild with `dotnet build --no-incremental`.

## Reproducible builds

A Release build is the same, byte for byte, in every checkout folder, with any NuGet cache, and
on every run: shared and static libraries, freestanding and `libc`, and `libc` programs, for all
eight native RIDs (tested: the same projects built in two folders of different depth, each with
a NuGet cache of its own).

- **Sources are passed by their path relative to the project folder,** so no object records
  where the checkout is (ELF's file symbol, COFF's `.file` record). The SDK's own startup
  and C library sources are assembled in their folder by file name, so no program records
  where the NuGet cache is.
- **NASM runs with `--reproducible`,** which leaves out the timestamp of a COFF object, kept
  verbatim in a Windows `.lib`. lld-link links with `-Brepro`, and llvm-ar writes
  deterministic archives.
- **Debug information still records the folder.** NASM 3.02 has no prefix map, so a Debug
  build, or a Release build with `DebugSymbols`, differs between folders.
- **Messages name the source relative to the project:** `add.asm(3): error : …`. IDEs open
  it from the project folder.

## Settings for every assembly project

`UsingAsmFoundationSdk` is already `true` when `Directory.Build.props` is read, so a single
file can hold settings for both the C# and the assembly projects of a solution:

```xml
<Project>
  <PropertyGroup Condition="'$(UsingAsmFoundationSdk)' == 'true'">
    <TargetFramework>libc</TargetFramework>                <!-- every asm project links its C library -->
    <AsmFlags>-Xvc</AsmFlags>                              <!-- NASM messages become MSBuild errors -->
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
  </PropertyGroup>
  <ItemGroup Condition="'$(UsingAsmFoundationSdk)' == 'true' and $(RuntimeIdentifier.StartsWith('linux-'))">
    <LinkerArg Include="-z defs" />                        <!-- undefined symbols fail the link -->
  </ItemGroup>
</Project>
```

`-z defs` is explained in [Runtimes and linking](runtimes-and-linking.md#production-link-options).

## Solutions

- **`.slnx`:** each `.asmproj` needs the generic MSBuild project type:

  ```xml
  <Project Path="Hello/Hello.asmproj" Type="13B669BE-BB05-4DDF-9536-439F39A36129" />
  ```

  Without it, `dotnet build` fails with `MSB4025 … ProjectType '' not found`.
- **`dotnet sln add`** adds an `.asmproj` and writes its `Type` itself: the SDK sets
  `DefaultProjectTypeGuid`, which the CLI reads. `dotnet add reference` still refuses one
  ("incompatible targeted frameworks", because the CLI does not know NuGet's target framework
  aliases): write the `ProjectReference` line.
- **Classic `.sln`:** an entry needs two parts:
  - the `Project("{13B669BE-BB05-4DDF-9536-439F39A36129}") = …` line;
  - `ProjectConfigurationPlatforms` lines for Debug and Release.

  Without the configuration lines, the build skips the project and still reports
  0 errors. Prefer `.slnx`.
