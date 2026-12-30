# Third-party notices

Semagentic is under the MIT License in [LICENSE](LICENSE).

This repository also contains works from other projects, each under its own
license. The table lists them. The wheel includes the runtime assets under
`semagentic/` and `chat_serv/` together with this notice.

| Work | Files | License |
| --- | --- | --- |
| [CodeMirror 6](https://codemirror.net/) and [Lezer](https://lezer.codemirror.net/), by Marijn Haverbeke and others | `semagentic/web/code-editor.js` | MIT |
| [Tabler Icons 3.6.0](https://github.com/tabler/tabler-icons/tree/v3.6.0), by Paweł Kuna | `semagentic/web/icons.js`, `chat_serv/shared/semagentic-chat.js`, `chat_serv/viewer/chat.svg` | MIT |
| [Font Awesome Free 7.3.1](https://github.com/FortAwesome/Font-Awesome/tree/7.3.1/svgs/brands) brand icons, by Fonticons, Inc. | `semagentic/web/icons.js`, `images/*.svg` | CC BY 4.0 |
| [Inter 4.001](https://github.com/rsms/inter/tree/66647c0bb), by The Inter Project Authors | `semagentic/web/inter.woff2` | SIL OFL 1.1 |
| [JetBrains Mono 2.211](https://github.com/JetBrains/JetBrainsMono), by The JetBrains Mono Project Authors | `semagentic/web/jetbrains-mono.woff2` | SIL OFL 1.1 |
| [models.dev model catalog](https://github.com/sst/models.dev) | `semagentic/known_models.yaml` | MIT |
| [Leaflet 1.9.4](https://github.com/Leaflet/Leaflet/tree/v1.9.4), by Volodymyr Agafonkin and CloudMade | `chat_serv/viewer/vendor/leaflet.js` and `leaflet.css` | [BSD 2-Clause](chat_serv/viewer/vendor/leaflet.LICENSE.txt) |
| Mapbox attribution logo, from the Mapbox GL JS 3.14.0 stylesheet | `chat_serv/viewer/vendor/mapbox-logo.css` | [Mapbox attribution](https://docs.mapbox.com/help/dive-deeper/attribution/) |

## CodeMirror and Lezer

`semagentic/web/code-editor.js` bundles 23 npm packages: CodeMirror 6, the
Lezer parsers, and the small libraries they use. All are under the MIT License.
`semagentic/web/code-editor/build.mjs` writes each package's name, version and
full license text at the top of the bundle. The build uses [esbuild](https://github.com/evanw/esbuild/blob/main/LICENSE.md)
(MIT).

## Tabler Icons

`semagentic/web/icons.js` and `chat_serv/shared/semagentic-chat.js` use outline
symbols from https://tabler.io/icons. The viewer tab icon in
`chat_serv/viewer/chat.svg` adapts the chat bubble with a solid fill and three dots.

```text
MIT License

Copyright (c) 2020-2024 Paweł Kuna

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Font Awesome brand icons

The Discord, Slack and Telegram marks come from Font Awesome Free 7.3.1
(https://fontawesome.com), Copyright 2026 Fonticons, Inc. They are under the
Creative Commons Attribution 4.0 International license,
https://creativecommons.org/licenses/by/4.0/. Font Awesome provides them as is,
without warranties. Section 5 of the license states the disclaimer.

The files in `images/` are Font Awesome's SVG files, unchanged.
`semagentic/web/icons.js` extracts the original paths into sprite symbols
and lets the page set their color.

The marks are trademarks of their owners. Semagentic uses them only to name the
services it connects to.

## Inter and JetBrains Mono

`semagentic/web/inter.woff2` and `semagentic/web/jetbrains-mono.woff2` are
Latin subsets of the two fonts. Each font file also carries its copyright line.
Neither font declares a Reserved Font Name. Both are under the SIL Open Font
License 1.1, copied below.

Copyright (c) 2016 The Inter Project Authors (https://github.com/rsms/inter)

Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono)

```text
-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION AND CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```

## models.dev

Many of the prices, token limits and reasoning options in
`semagentic/known_models.yaml` come from the models.dev catalog
(https://models.dev), through `tools/update_known_models.py`. models.dev is
under the MIT License.

```text
MIT License

Copyright (c) 2025 models.dev

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Container images

A release also publishes two container images, built from `Dockerfile` and
`Dockerfile.proxy`. They hold third-party software from Debian and Python that
this repository does not contain.

- The runtime image starts from `python:3.12-slim`, which is Debian plus
  CPython and pip. CPython's bundled license is under
  `/usr/local/lib/python3.12/LICENSE.txt`, and pip carries its own licenses.
- The proxy image also starts from `python:3.12-slim`, and adds Debian's
  `squid` package. Squid is under the GNU General Public License, version 2 or
  later. Semagentic runs squid as a separate program and does not link to it.

Debian package notices are at `/usr/share/doc/<package>/copyright`, with
shared license texts at `/usr/share/common-licenses`. Both images include
Semagentic's license and notices in `/usr/share/semagentic/`.

### Source of the Debian packages

Debian keeps the source of every package version it has published at
[snapshot.debian.org](https://snapshot.debian.org/). To find the source for an
image, list its source packages and their versions. Replace `<tag>` with the
release's tag, such as `v0.2.0`. For the proxy image, replace `runtime` with
`proxy`.

```bash
docker run --rm --entrypoint dpkg-query ghcr.io/semagentic/runtime:<tag> \
    -W -f '${source:Package} ${source:Version}\n'
```

The source of each version is at
`https://snapshot.debian.org/package/<package>/<version>/`.

Some packages include code under the GNU GPL version 2, or the GNU LGPL
version 2 or 2.1, without the option of a later version.
[sh/build/debian-packages.txt](sh/build/debian-packages.txt) marks them with
`ship`. Their source is also published beside the images, as
`ghcr.io/semagentic/gpl-source:<tag>`, with the release's tag. It holds the Debian
source package of each version in the images, in `/source/<package>_<version>/`.
To copy it out:

```bash
docker create --name semagentic-gpl-source ghcr.io/semagentic/gpl-source:<tag> none
docker cp semagentic-gpl-source:/source ./source
docker rm semagentic-gpl-source
```

`dpkg-source -x <file>.dsc` unpacks a source package.

## Dependencies installed separately

Semagentic's wheel declares these runtime dependencies. The installer obtains
them and their transitive dependencies from their own distributions. The
licenses below describe the main projects. A platform-specific wheel can
contain additional third-party libraries with its own notices.

| Dependency | Main license |
| --- | --- |
| [keyring](https://pypi.org/project/keyring/) | MIT |
| [pywin32-ctypes](https://pypi.org/project/pywin32-ctypes/) (Windows) | BSD-3-Clause |
| [keyrings.cryptfile](https://pypi.org/project/keyrings.cryptfile/) (Linux) | MIT |
| [PyYAML](https://pypi.org/project/PyYAML/) | MIT |
| [faiss-cpu](https://pypi.org/project/faiss-cpu/) | MIT |
| [NumPy](https://pypi.org/project/numpy/) | BSD-3-Clause |
| [telegramify-markdown](https://pypi.org/project/telegramify-markdown/) | MIT |

The reviewed Python 3.12 dependency graph includes MIT-licensed components
such as Jeepney, the `jaraco` libraries, `more-itertools`, Argon2 bindings and
Pyromark. It also includes SecretStorage and `pycparser` (BSD-3-Clause),
`packaging` (Apache-2.0 or BSD-2-Clause), `cryptography` (Apache-2.0 or
BSD-3-Clause), `typing_extensions` (PSF-2.0), and `cffi` (MIT-0). PyCryptodome
contains BSD-licensed and public-domain code. The selected versions depend on
the Python version and platform. NumPy and Faiss wheels may ship
OpenBLAS, GCC runtime libraries under the GPL with the GCC Runtime Library
Exception, or the LLVM OpenMP runtime under Apache-2.0 with LLVM Exceptions.
Their wheel notices cover the specific components they ship. Semagentic's
test extra installs pytest (MIT) and Playwright (Apache-2.0) separately.

Docker, local model runners, model weights, benchmark datasets, and cloudflared
for chat demos come from separate providers under their own terms.

## Documentation and examples

The user guide's route example depicts map data credited to Mapbox and
OpenStreetMap contributors. See the [attribution beside the image](docs/user/users.md#interactive-maps-from-mcp-servers).
The Paul Graham example expects locally supplied documents. The essay index is
available from [Paul Graham's site](https://paulgraham.com/articles.html).
