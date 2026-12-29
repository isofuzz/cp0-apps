# wiki: offline reference reader

An offline reference reader for the CardputerZero that reads
[Kiwix](https://kiwix.org) ZIM files: Wikipedia, Wikivoyage, medical guides,
iFixit and more. It needs no network. It is a line-based terminal app, like
`cp0-notes`.

```
wiki   libzim · 3 sets
────────────────────────
  s  search     z  choose set
  ?  help       q  quit
────────────────────────
 set: Wikipedia (simple)
```

## Files
- `wiki.py`: the reader, with no UI code. `list_zims()`, `search(query, zim_id)`,
  `article(id)`, `strip_html()`. It uses the libzim binding if installed, then
  kiwix-tools (`kiwix-search` and `zimdump`), and otherwise a bundled sample set.
- `cp0-wiki`: the terminal UI, the JSON commands (`find`, `read`, `sets`) and
  `cp0-wiki selftest`.
- `sample/*.html`: a few first-aid articles and the device manuals, used when
  no ZIM or tool is installed (on a desktop, in preview, in the selftest).
- `cp0app`, `run`: launcher entry (`terminal=true`).

## Keys
| Where | Keys | Action |
|---|---|---|
| menu | `s` | search the current set |
| menu | `z` | choose which set (or "all sets") |
| menu | `?` | help |
| menu | `q` / `esc` | quit |
| list / results | `up`/`down` (or `f`/`x`) | move |
| list / results | `enter` / `right` | open article |
| list / results | `/` | new search |
| list / results | `esc` / `left` | back |
| list / results | `q` | quit |
| pager | `up`/`down` (or `f`/`x`) | scroll a line |
| pager | `space` / `right` | page down |
| pager | `esc` / `q` / `left` | back |

Arrows are Fn+F/Z/X/C on the hardware keyboard. With the `f`/`x` aliases you can
use the whole app without Fn.

## Where ZIMs live
ZIM files are read from `~/kiwix/*.zim` and `/data/kiwix/*.zim` (override with
`CP0_WIKI_DIRS`, colon-separated). Article ids are opaque
`"<zim-slug>\x1f<entry-path>"` strings.

## Device setup (on the CardputerZero)

### 1. A reader backend
Install one. `libzim` is lighter and runs in-process. `kiwix-tools` is the
fallback and also gives you `kiwix download`.

```sh
# Option A: the libzim Python binding (preferred)
pip3 install --user libzim          # prebuilt arm64 wheels exist for cpython

# Option B: kiwix-tools (static build, no dependencies)
cd ~/.local && \
curl -L -o kiwix-tools.tar.gz \
  https://download.kiwix.org/release/kiwix-tools/kiwix-tools_linux-armhf.tar.gz
tar xzf kiwix-tools.tar.gz --strip-components=1 -C ~/.local/bin \
  kiwix-tools_linux-armhf/kiwix-search kiwix-tools_linux-armhf/kiwix-manage
# zimdump ships in zim-tools:
curl -L https://download.kiwix.org/release/zim-tools/zim-tools_linux-armhf.tar.gz \
  | tar xz --strip-components=1 -C ~/.local/bin '*/zimdump'
```
(Use the `arm64`/`aarch64` tarball if the CM0 userland is 64-bit; `armhf`
otherwise. Check with `uname -m`.)

### 2. Get ZIM files into `~/kiwix/`
Browse the catalogue at <https://download.kiwix.org/zim/>. Two ways to fetch:

```sh
mkdir -p ~/kiwix

# plain download (resumable)
curl -L -C - -o ~/kiwix/wikipedia_en_simple_all_nopic.zim \
  https://download.kiwix.org/zim/wikipedia/wikipedia_en_simple_all_nopic_YYYY-MM.zim

# or, with kiwix-tools, let it pick the newest build:
kiwix download --output ~/kiwix wikipedia_en_simple_all_nopic
```

### Suggested books
| ZIM (Kiwix name) | approx size | why |
|---|---|---|
| `wikipedia_en_simple_all_nopic` | ~1 GB | whole Simple-English Wikipedia, text only |
| `wikivoyage_en_all_nopic` | ~0.3 GB | travel and regional safety |
| `wikipedia_en_medicine_nopic` | ~1 GB | the medical and first-aid subset |
| `ifixit_en_all` | ~4 GB | repair guides |
| `zimgit-food-preparation_en` / `zimgit-water_en` | <0.1 GB each | food and water how-tos |
| `wikipedia_en_all_nopic` | ~45 GB | all of English Wikipedia, text only |

The text-only (`_nopic`) builds are small enough to carry several. Full English
Wikipedia takes most of a 64 GB card, so choose it or the smaller books.

## Verify
```sh
# logic check against the sample set, no ZIM needed
python3 apps/wiki/cp0-wiki selftest

# force the sample backend even if ZIMs are installed
CP0_FAKE=1 python3 apps/wiki/cp0-wiki selftest
```
On the device, once a backend and a ZIM are installed, open `wiki` from the
launcher and press `s`.
