# .NET languages and package chains: AsmFoundation.Sdk 0.5.0

An asm library reaches .NET code the way any native library does, through as many packages and
projects as a solution has: an asm package, a C# or F# library that wraps it and is packed in
turn, a second package over that one, and an app that names only the last. This file says what
each language gets, what travels through each kind of hop, and the limits found while testing
it. Every claim here is a test in `tests/AsmSdk.Tests/Integration` or a scenario in
`tests/scenarios/Chain*`.


## Contents

1. [What each language gets](#what-each-language-gets)
2. [Through packages](#through-packages)
3. [In one repository](#in-one-repository)
4. [Where the files land along a chain](#where-the-files-land-along-a-chain)
5. [Publishing the end of a chain](#publishing-the-end-of-a-chain)
6. [Target frameworks](#target-frameworks)
7. [Kinds of app](#kinds-of-app)
8. [NuGet's features](#nugets-features)
9. [Known limits (OpenBugs)](#known-limits-openbugs)

## What each language gets

| | C# | F# | Visual Basic |
|---|---|---|---|
| the asm library's files (every RID, `deps.json`) | yes | yes | yes |
| generated bindings | yes ([Generated bindings](interop.md#generated-bindings)) | yes ([F# bindings](interop.md#f-bindings)) | no: `<DllImport>` |
| `[AsmLibrary]` copies (the generator) | yes | no | no |
| the generated native library loader | yes | no | no |
| span overloads | yes | no (`ASM0150` when asked for) | no |

The loader matters only where `deps.json` is not read: NativeAOT, and files handed on by a
private reference (below). There a C# project finds its library and an F# or VB one does not.

## Through packages

- **A wrapper that depends on the asm package** (a plain `PackageReference`): its package
  holds its assembly and a dependency on the asm package (NuGet's default
  `exclude="Build,Analyzers"`), no native file. Its users get the asm package's files and its
  `buildTransitive` targets, however many levels up. The bindings compile into the direct
  consumer only: NuGet hands a package's content files to its direct users.
- **A wrapper that embeds the asm project** (`PrivateAssets="all"` on its `ProjectReference`):
  its package carries every RID's library under `runtimes/<rid>/native/` and a `buildTransitive`
  targets file, and depends on nothing. Two wrappers that embed one library give the app one
  copy: its `deps.json` lists the files under one of them, and a publish keeps one file.
- **A wrapper that embeds the asm package** (`PrivateAssets="all"` on its `PackageReference`):
  its package carries every RID's library under `runtimes/<rid>/native/`, at the paths they
  have in the asm package, and depends on nothing, so its users run. The asm package's own
  targets put them in, since such a wrapper never imports AsmFoundation.Sdk's, so the asm
  package must be packed by 0.5.0 or later: one packed by 0.4.0 has no such targets, and its
  wrapper's package holds no library. A wrapper for several frameworks packs them once. Its
  package carries no targets: its users have NuGet's layout, and `BinariesCopyPath` on their
  reference to it does not move the files.
- **Three levels and more** work in every combination of languages and hops that was tried:
  eleven pairwise rows over the three levels' languages, package or project at each hop, and
  the wrapper's shape, each built and run.
- **Package source mapping** keeps an asm package to the source its prefix maps to, whatever
  else a feed holds under the same id and version.
- **`dotnet nuget why <project> <asm package>`** traces the asm package through every level,
  and `dotnet package list --include-transitive` lists it as a transitive package.

## In one repository

`ProjectReference`s from C#, F# and VB projects to an `.asmproj`, and between the .NET
projects, build and run as one solution. `dotnet pack` of the solution turns each
`ProjectReference` into a package dependency, and a consumer outside the solution restores the
top package by version.

## Where the files land along a chain

- **An app's own `BinariesCopyPath`** moves an asm library that arrives two packages down: the
  asm package's `buildTransitive` targets run in the app. Its `deps.json` names each file with
  its `localPath`, which is how F# and VB find it; C# also gets the loader.
- **A wrapper's `BinariesCopyPath`** on its asm reference shapes the output of an app that
  references the wrapper by project, in any language. It does not reach the users of the
  wrapper's package (OB-5, below).

## Publishing the end of a chain

An app three packages above the asm library publishes and runs in each of .NET's forms, in C#
and in F#: for one RID, self-contained, as a single file (the library stays beside the bundle),
NativeAOT (beside the executable), trimmed and ReadyToRun.

- **F# and NativeAOT:** FSharp.Core's `printf` is not NativeAOT-safe. The publish warns
  `IL2104` and `IL3053` for FSharp.Core, and the program throws `NotSupportedException` at the
  first `printfn`, after its asm calls worked. Print with `Console.WriteLine` in an F#
  NativeAOT app.
- **F#, NativeAOT and a layout:** NativeAOT reads no `deps.json`, and F# has no loader, so an F#
  NativeAOT app cannot load a library its layout put in a subfolder. Without a layout the
  library is beside the executable, and it loads.

## Target frameworks

- **.NET 8, 10 and 11 apps** take the same asm package. Each needs its own runtime installed.
- **A wrapper packed for `net8.0;net10.0`** has an assembly and a dependency group per
  framework, and serves an app of each.
- **A `netstandard2.0` wrapper** gets no generated bindings: they need .NET 7 (their string
  wrappers use `Utf8StringMarshaller`), and a package ships them as `contentFiles/cs/net7.0`,
  which NuGet gives no netstandard2.0 project, whatever its `LangVersion`. Code that names them
  anyway fails with `ASM0151` at the name, which says so and what to do (before 0.5.0, and from
  an asm package packed before it, only C#'s own `CS0103` or `CS0400`). The same holds for .NET
  Framework and .NET 6, by package or by project. Declare the import with `[DllImport]` there;
  it works on every framework the wrapper serves, also in a namespace and class named as the
  bindings would be. NuGet writes such a package's dependency group as `.NETStandard2.0`.

## Kinds of app

- **Tests:** an xunit v3 project two packages above the asm library passes on
  Microsoft.Testing.Platform (`xunit.v3.mtp-v2`; `dotnet test` needs
  `"test": { "runner": "Microsoft.Testing.Platform" }` in `global.json`) and on VSTest
  (`xunit.v3.mtp-off`, `xunit.runner.visualstudio`, `Microsoft.NET.Test.Sdk`). The test host
  loads the library through the test project's `deps.json`.
- **ASP.NET Core:** a minimal API's endpoint answers with the asm result, and its publish keeps
  the library beside the app.
- **A worker service** (`Microsoft.NET.Sdk.Worker` with `Microsoft.Extensions.Hosting`) calls
  the asm code and stops.

## NuGet's features

- **Central package management:** a chain restores with no version on any reference. F#
  projects must name FSharp.Core then (`<PackageReference Include="FSharp.Core" />` with a
  `PackageVersion`): the F# SDK adds no implicit FSharp.Core under central management, and an
  F# app without it compiles against the compiler's own FSharp.Core and fails at run time
  ("Could not load file or assembly 'FSharp.Core'").
- **Transitive pinning** (`CentralPackageTransitivePinningEnabled`) lifts an asm package two
  levels down to the version the repository pins, past the version a wrapper asks for.
- **Lock files:** the framework's section lists the wrapper as Direct and the asm package as
  Transitive; each RID's section (`net10.0/win-x64`) lists only the asm package, the one
  package with RID-specific assets. A locked restore stops with `NU1403` when the asm package
  is not the one locked; a restore that finds the project up to date does not look, so build
  machines restore with `--locked-mode --force` or from clean.
- **Versions:** a range on a wrapper's reference stays a range in its package, and its users
  get the lowest asm package it allows. A floating version gives the wrapper the newest asm
  package, and the wrapper's package depends on the version it resolved, so its users get
  that one too.

## Known limits (OpenBugs)

Each has a failing test that asserts the right behavior; CI leaves them out, and
`--filter-trait "Category=OpenBugs"` runs them.

- **OB-4:** an F# or VB wrapper with a private asm `ProjectReference` breaks an app of the same
  solution: the files arrive without `deps.json` entries, and only C# has the loader. Keep the
  reference public there, or write the wrapper in C#.
- **OB-5:** a wrapper's `BinariesCopyPath` on its asm `PackageReference` does not reach the
  users of its package. Set the layout in the app.
- **OB-7:** an F# `netstandard2.0` wrapper that names the bindings fails with F#'s own `FS0039`,
  no ASM code: `ASM0151` comes from a C# analyzer. Declare the import with `[<DllImport>]`.
- **OB-8:** a wrapper for several target frameworks that embeds the asm *project*
  (`PrivateAssets="all"` on its `ProjectReference`) stops its pack with NU5118 under
  `TreatWarningsAsErrors`: each framework packs every library again. Embed the asm *package*
  instead (packed once), or add `NU5118` to `WarningsNotAsErrors` (the package is right: NuGet
  keeps one copy).

Fixed in 0.5.0, after they were filed: OB-3, a wrapper that took the asm *package*
with `PrivateAssets="all"` and packed no library (above, "A wrapper that embeds the asm
package"), and OB-6, a `netstandard2.0` wrapper that failed with C#'s bare `CS0103` (now
`ASM0151`, under Target frameworks).
