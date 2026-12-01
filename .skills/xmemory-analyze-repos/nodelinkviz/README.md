# nodelinkviz

The two files nodelinkviz's build writes, kept here as binaries: `nodelinkviz.wasm`, its Rust layered orthogonal
layout compiled to WebAssembly, and `nodelinkviz.js`, the wasm-bindgen loader that exports `layoutJson`. They come
from `demo/pkg/` of the nodelinkviz repository (dimacurrentai/nodelinkviz-tmp, commit f5de450), built by
`demo/build.sh`. Do not edit them; rebuild there and copy both again.

`scripts/render_report.py` inlines them, with `assets/diagram.js`, into every report that has a component map:
the page measures each card, asks `layoutJson` for the layout and draws the result as SVG. Without Wasm the page
keeps the sketch the renderer drew from each node's `column` and `row`.
