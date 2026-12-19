# Third-party notices for Runfacet for macOS

Runfacet includes CPython 3.13.11 from Astral's [python-build-standalone
20260127 release](https://github.com/astral-sh/python-build-standalone/releases/tag/20260127).
The Apple silicon package uses the `aarch64-apple-darwin-install_only` archive
with SHA-256 `835af2197a3d77b515bfe141909e3c715d4b0913beb9af5dd247bbbba0195cdf`.

The distribution includes the CPython interpreter and standard library,
including native modules with statically linked third-party dependencies.
CPython and its dependencies retain their own license terms. License texts
from the corresponding upstream full archive are provided in
`python-runtime-licenses/` (including notices for components omitted from the
trimmed package). The CPython license is also installed with the interpreter
under `SyntheticHelper/python/lib/python3.13/LICENSE.txt`.

Runfacet's release packaging removes the bundled pip and its vendored
packages, ensurepip, development headers and configuration, Tcl/Tk and its
Python interface, and selected documentation and testing modules. It includes
no additional Python packages. The upstream project supplies the corresponding
source build configuration and dependency notices. See also
[CPython licensing](https://docs.python.org/3.13/license.html) and
[python-build-standalone](https://github.com/astral-sh/python-build-standalone).
