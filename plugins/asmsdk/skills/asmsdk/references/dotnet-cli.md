# The dotnet CLI with asm projects: AsmFoundation.Sdk 0.5.0

An `.asmproj` works with the `dotnet` commands the way a `.csproj` does. This file lists each
command, what it does with asm projects, and the switches the test suite runs against them on
every build machine (the scenarios under `tests/scenarios`, see
[Scenario tests](https://asmfoundation.github.io/AsmSdk/ecosystem/scenarios.html)). The few places where the .NET CLI itself draws a
line are at the end.


## Contents

1. [Commands](#commands)
2. [Where the CLI draws the line](#where-the-cli-draws-the-line)

## Commands

| Command | With asm projects | Checked by |
|---|---|---|
| `dotnet build` | Builds each RID the project or its users ask for. `-c`, `-f`, `-r`, the arch switch (`-a arm64`: this OS, that CPU), the os switch (`--os linux`), the use-current-runtime switch (`--ucr`: this machine's RID, as `-r` would), `-o` (one folder per RID inside it), an artifacts path (`--artifacts-path`, or `UseArtifactsOutput`), `--no-incremental`, `--no-dependencies`, `--no-restore`, `-graph` and `-graph -isolate` (MSBuild's static graph, below), `-p:`, `-bl`, `-tl`; `-nowarn:`, `-warnaserror:` and `-warnnotaserror:` with NASM's warning names (`label-orphan`), which are its warnings' codes, and with the codes the SDK gives llvm-mc's warnings (`mc-fill-size-truncated`, `llvm-mc` for the rest: [Projects](projects.md#warnings-and-diagnostics)); `-p:GeneratePackageOnBuild=true` (one package, after every RID was built; none from a build with `-r`, as none comes from `-f` in .NET); a solution's x64 or ARM64 platform (`-p:Platform=`, Visual Studio's dropdown): every RID still builds, into `bin/<Platform>/`; a solution configuration or platform the solution maps per project (`<BuildType Solution="Staging\|*" Project="Release" />` and `<Platform … />` in a `.slnx`): each project builds with its mapped pair, a reference too | CliBuild, CliGraph, PlugAndPlay, WarningSwitchTests, `Build/` (llvm-mc's codes: `Build/GivenThatWeWantStableLlvmMcWarningCodes`), Pack/GivenThatWeWantToPackAnAsmLibrary |
| `dotnet clean` | Deletes every RID build and the library's own `<name>.h` and `<name>.api.json`, with the same `-c`, `-o` or artifacts path the build had; `-graph -isolate` too | CliBuild, CliGraph, Clean/GivenThatWeWantToCleanAnAsmProject |
| `dotnet restore` | Lock files (`--use-lock-file`, `--locked-mode`, `RestoreLockedMode`), `--packages`, `-r`, `--force`, `--no-cache`; the toolchain download is a `PackageDownload`, which lock files do not list | CliBuild, Integration/GivenThatWeWantToLockAChain |
| `dotnet run` | Runs a program: on this machine, its emulation, wasmtime, WSL or Docker ([Programs](programs.md#dotnet-run)). Arguments after `--`, launch profiles (`-lp`, `--no-launch-profile`; through wasmtime, WSL and Docker a profile's arguments reach the program through a launcher the SDK starts in between), `-e`, `--no-build`, `-c`, `-f`, an artifacts path, a run from the project's folder | CliRun, ProgramTests, WebAssemblyTests |
| `dotnet test` | Tests asm code from C# tests, with Microsoft.Testing.Platform or VSTest (`--filter`, `--logger`, `-r` on the test project, `--no-build`). `dotnet test` of an `.asmproj` itself finds no test project, as for any library | PlugAndPlay, PlugAndPlayVSTest, AsmUnitTests, Integration/GivenThatWeWantToTestThroughAChain |
| `dotnet pack` | Packs the libraries and programs of every RID ([References and packages](dependencies-and-packaging.md)). `--version`, `--version-suffix`, `--no-build`, `--include-source`. `--include-symbols` with `SymbolPackageFormat=snupkg` makes no `.snupkg`: that format holds portable PDBs, and an asm package has none. Release unless `-c` says otherwise, the NuGet metadata properties, `IsPackable=false` (no package), a solution (one package per packable project). `--no-build` before any build fails with `ASM0057`, which names the missing files | CliPack, ChainCSharp, ChainFSharp, ChainMixed, ChainInRepo, Pack/GivenThatWeWantToPackAnAsmLibrary, Pack/SolutionPackTests |
| `dotnet publish` | Publishes a program or a library for each RID, or the one of `-r`, `--ucr` or a publish profile (`-p:PublishProfile=<name>`: its `RuntimeIdentifier` and `PublishDir`); `-o`, `--no-build`, an artifacts path, `-graph -isolate`. Release unless `-c` says otherwise; the project's own files by `CopyToPublishDirectory` (or `CopyToOutputDirectory` alone), a Windows build's PDB unless `CopyOutputSymbolsToPublishDirectory=false`; `PublishItemsOutputGroup` lists the same files, and asked of a project with several RIDs and no `-r`, every RID's under `<rid>/`, where the publish puts them (before 0.5.0, that group was empty). A .NET app's `-p:PublishTrimmed=true` writes its own `deps.json`, which lists the asm libraries too. `-t:PublishContainer` puts them in the image's app layer, and the image runs (tested with an image archive) | CliBuild, CliGraph, ChainCSharp, ChainFSharp, ChainMixed, ChainInRepo, ProgramTests, `Publish/` |
| `dotnet sln` | `.sln` and `.slnx`: `add` (with the SDK's project type, `--solution-folder`, `--in-root`), `list`, `remove`, `migrate` | CliSolution, PlugAndPlay |
| `dotnet reference` | `add` from an asm project to another, `list`, `remove`. From a `.csproj` to an `.asmproj`, `add` is refused by the CLI (below) | CliSolution, PlugAndPlay |
| `dotnet package` | `add` (central package management too), `list` (`--include-transitive`, `--outdated`, `--vulnerable`, `--format json`), `remove`; `dotnet nuget why` | CliPack, ChainCSharp, ChainFSharp, ChainMixed, ChainInRepo, Integration/GivenThatWeWantToMapChainSources |
| `dotnet tool` | A program packed with `PackAsTool`: `install` (global, local, tool path), `run`, the tool's own `dotnet <command>`, `exec` and `dnx`, `list`, `update`, `uninstall`, `restore`. A `PackageId` on the command line names every RID package `<id>.<rid>` | CliPack, ToolTests |
| `dotnet new` | The AsmSdk templates (`asmlib`, `asmexe`, `asmstatic`, `asmnet`, `asmwasm`, `asmwasmapp`), and `list`, `details`, `--dry-run` | CliSolution, PlugAndPlay |
| `dotnet watch` | Builds and runs a program, and again when a `.asm`, `.s` or `.inc` file changes. Asm code is native, so it restarts the program: its notice that the project "does not support Hot Reload" is expected. With SDKs before 10.0.300 (10.0.1xx, 10.0.2xx) pass `--no-hot-reload`: their `dotnet watch` refuses a project that is not .NET 6 or later in its default mode ("Hot Reload based watching is only supported in .NET 6.0 or newer apps") | WatchTests |
| `dotnet format` | Formats a solution's C# projects and skips the `.asmproj` ones, which Roslyn cannot read; `--verify-no-changes` passes | CliSolution |
| `dotnet run app.cs` | A C# file-based app takes an asm library with `#:project <path>.asmproj`, and gets its C# bindings | CliSolution |
| `dotnet build-server shutdown` | Stops what an asm build left running, which holds the SDK's task assembly: its MSBuild nodes, and with the .NET 11 SDK the MSBuild server, which `dotnet build` uses by default. An asm build starts no C# compiler or Razor server, so `--msbuild` stops all of it and leaves the other builds' compiler server alone. The next build is still incremental | `Build/GivenThatWeWantToShutDownTheBuildServers` |

## Where the CLI draws the line

- **`dotnet reference add` into a `.csproj`:** the CLI reads the referenced project's
  `TargetFramework` text and does not know the asm names (`freestanding`, `libc`), so it refuses
  the reference ("incompatible targeted frameworks"), although NuGet and the build accept it
  (dotnet/sdk#57317). Write the `ProjectReference` line yourself.
- **A launch profile's `commandLineArgs`** reach a program run through wasmtime, WSL or Docker
  only through the SDK's launcher, because the CLI applies a profile's arguments only to a command
  that has none of its own ([Programs](programs.md#dotnet-run)). On Windows the launcher is built
  with the bundled toolchain: with `AsmToolchain=System` there is none, so pass the arguments
  after `--` there. `-e` reaches all three from SDK 10.0.300 on, the first band to tell a build
  its `-e` variables (WSL through the launcher: only the .NET 11 SDK's CLI applies the `WSLENV`
  a build asks for). With the .NET 10.0.4xx SDKs, a comment or trailing comma inside the profile
  that runs drops it ([Programs](programs.md#dotnet-run)).
- **Static graph builds** (`dotnet build -graph`, and `-graph -isolate`, where a project may call
  only the project instances the graph predicted, with the targets it was told of): restore
  first and build with `--no-restore`, because NuGet's restore fails `-isolate` for any project,
  C# alone included. A build with a global RuntimeIdentifier (`-r`) fails `-isolate` at .NET's
  own framework negotiation for a C# reference (also C# alone; measured with SDK 11.0.100); asm
  references pass. In a graph build an asm reference builds into its own `bin/`, not the
  referencing program's `-o` folder.
- **`dotnet run` has no use-current-runtime switch**: `dotnet run --ucr` passes `--ucr` to the
  program. Use `-r <rid>`, or `-p:UseCurrentRuntimeIdentifier=true`, the property `--ucr` sets
  for `dotnet build`: it builds and runs this machine's RID (measured with SDK 10.0.101 and
  11.0.100, a C# app and an asm project alike). `-p:UseCurrentRuntime=true` is no property
  and does nothing.
- **The .NET SDK bands differ** (measured with 10.0.101, 10.0.404 and 11.0.100): `dotnet run -e`
  reaches wasmtime, WSL and Docker from SDK 10.0.300 on; `dotnet watch` needs `--no-hot-reload`
  before 10.0.300; the 10.0.4xx SDKs' `dotnet run` drops a launch profile that holds a comment or
  a trailing comma inside it ([Programs](programs.md#dotnet-run),
  [Troubleshooting](troubleshooting.md)).
