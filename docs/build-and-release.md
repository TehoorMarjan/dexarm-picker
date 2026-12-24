# Build and release

[Back to the README](../README.md#contributing)

## Build a standalone executable

Install the build tools, then build with PyInstaller:

```sh
pdm install --frozen-lockfile -G build
pdm run build-exe
```

The result is a single file: `dist/pick.exe` on Windows or `dist/pick` on
Linux/macOS. It includes Python, the application dependencies, and Qt plugins;
the target machine does not need Python or PDM installed. The executable accepts
the same options as `pdm run pick`, including `--help`.

Build on the target operating system and architecture; PyInstaller does not
cross-compile a Windows `.exe` from Linux. Use Python 3.14 for builds; Python
3.15 requires a PyInstaller release that supports it. Linux builds still rely on
compatible system libraries (including glibc and display drivers), so build on
the oldest Linux distribution you intend to support. Settings and logs remain
in the normal user directories, outside the executable.

### Windows releases

Windows users can download `pick.exe` from this repository's
[GitHub Releases](https://github.com/TehoorMarjan/dexarm-picker/releases) and run
it directly, without installing Python or PDM. Releases contain a Windows x64
executable built on a Windows runner, not a Linux binary renamed to `.exe`.

To publish a release, first push the release commit (including the workflow and
current lockfile) to `main`, then tag that commit and push the tag:

```sh
git switch main
git pull --ff-only
git tag v1.2.3
git push origin v1.2.3
```

Use the desired version instead of `v1.2.3`. The release workflow accepts only
`vX.Y.Z` tags whose commits are reachable from `main`. It installs locked build
dependencies, runs `pdm run build-exe` on Windows with Python 3.14, and checks
the standalone executable's `--help` and offscreen Qt startup before creating
the GitHub release with `pick.exe` attached. Re-running a successful release
replaces the asset on the existing release. Authentication uses GitHub's built-in
workflow token; no additional secret is required.

The workflow is defined in [release.yml](../.github/workflows/release.yml).
