# nodelinkviz

The two files of a nodelinkviz release, kept here as binaries: `nodelinkviz.wasm`, its Rust layered orthogonal
layout compiled to WebAssembly, and `nodelinkviz.js`, the wasm-bindgen loader that exports `layoutJson`. They are
release v0.2.0 of [dimacurrentai/nodelinkviz](https://github.com/dimacurrentai/nodelinkviz) (commit d290be7),
downloaded from `releases/download/v0.2.0/`. Do not edit them; to update, download both files of a newer release
(`releases/latest/download/nodelinkviz.wasm` and `nodelinkviz.js`) and replace them together.

`scripts/render_report.py` inlines them, with `assets/diagram.js`, into every report that has a component map:
the page measures each card, asks `layoutJson` for the layout and draws the result as SVG. Without Wasm the page
keeps the sketch the renderer drew from each node's `column` and `row`.
