// Component maps, laid out by nodelinkviz: its Rust layout runs as Wasm (inlined above this script with its
// wasm-bindgen loader), and this script only measures the cards and draws what layoutJson returns. The sketch
// the renderer drew stays in place when Wasm cannot run, so the page never loses its map.
const SVG_NS = 'http://www.w3.org/2000/svg';
const LABEL_FONT = "600 15px Inter, system-ui, -apple-system, sans-serif";
const DETAIL_FONT = "12px Inter, system-ui, -apple-system, sans-serif";
const PAD = 16;
const MAX_CARD = 260;

function wasmBytes() {
  const raw = atob(NODELINKVIZ_WASM);
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  return bytes;
}

const num = value => Number(value).toFixed(2);

function svg(name, attrs, text) {
  const node = document.createElementNS(SVG_NS, name);
  for (const [key, value] of Object.entries(attrs || {})) node.setAttribute(key, String(value));
  if (text !== undefined) node.textContent = text;
  return node;
}

function fit(context, font, text, width) {
  // One line per text; a detail too long for the widest card ends in an ellipsis and keeps the full text as a title.
  context.font = font;
  if (context.measureText(text).width <= width) return text;
  let cut = text.length;
  while (cut > 1 && context.measureText(text.slice(0, cut) + '…').width > width) cut--;
  return text.slice(0, cut) + '…';
}

function pathData(segments) {
  let d = '';
  segments.forEach((step, i) => {
    if (i === 0 || step.kind === 'line') d += `${i === 0 ? 'M' : 'L'}${num(step.x)} ${num(step.y)}`;
    else d += `A${num(step.radius)} ${num(step.radius)} 0 0 ${step.clockwise ? 1 : 0} ${num(step.x)} ${num(step.y)}`;
  });
  return d;
}

function heading(segments) {
  if (segments.length < 2) return null;
  const end = segments[segments.length - 1];
  const prev = segments[segments.length - 2];
  let ux = end.x - prev.x;
  let uy = end.y - prev.y;
  if (end.kind === 'arc') {
    const rx = end.x - end.cx;
    const ry = end.y - end.cy;
    [ux, uy] = end.clockwise ? [-ry, rx] : [ry, -rx];
  }
  const length = Math.hypot(ux, uy);
  return length < 1e-6 ? null : {x: end.x, y: end.y, ux: ux / length, uy: uy / length};
}

function tipPath(segments) {
  // The arrowhead ends on the card's edge rather than inside it.
  const aim = heading(segments);
  if (!aim) return '';
  const scale = 1.2;
  const ox = aim.x - aim.ux * (0.8 + scale);
  const oy = aim.y - aim.uy * (0.8 + scale);
  return [[1, 1.2], [9, 5], [1, 8.8]].map(([mx, my], index) => {
    const along = (mx - 8) * scale;
    const across = (my - 5) * scale;
    return `${index ? 'L' : 'M'}${num(ox + aim.ux * along - aim.uy * across)} ${num(oy + aim.uy * along + aim.ux * across)}`;
  }).join('') + 'Z';
}

function draw(graph, context, room) {
  const cards = graph.nodes.map(node => {
    const label = fit(context, LABEL_FONT, String(node.label || node.id), MAX_CARD - 2 * PAD);
    const detail = node.detail ? fit(context, DETAIL_FONT, String(node.detail), MAX_CARD - 2 * PAD) : '';
    context.font = LABEL_FONT;
    let width = context.measureText(label).width;
    context.font = DETAIL_FONT;
    width = Math.max(width, detail ? context.measureText(detail).width : 0);
    return {id: node.id, label, detail, full: [node.label, node.detail].filter(Boolean).join(' · '),
            width: Math.ceil(Math.min(MAX_CARD, Math.max(120, width + 2 * PAD))), height: detail ? 60 : 42};
  });
  const edges = graph.edges.map((edge, index) => ({id: 'e' + index, source: edge.source, target: edge.target}));
  const lay = direction => JSON.parse(layoutJson(JSON.stringify({
    nodes: cards.map(({id, width, height}) => ({id, width, height})), edges,
    options: {direction, laneGap: 64, nodeGap: 28},
  })));
  // Left to right unless top to bottom shows the cards larger in the space the page has (a long chain of lanes).
  let laid = lay(graph.direction || 'LR');
  if (!graph.direction && room > 0) {
    const tall = lay('TB');
    const shown = layout => Math.min(1, room / (layout.width + 24));
    if (shown(tall) > shown(laid) * 1.15 && tall.height < 900) laid = tall;
  }
  const margin = 12;
  const root = svg('svg', {class: 'architecture-map laid-out', viewBox: `${-margin} ${-margin} ${laid.width + 2 * margin} ${laid.height + 2 * margin}`,
                           width: laid.width + 2 * margin, role: 'img', 'aria-label': (graph.title || 'Component map') + '. Arrows are explained in the relationship list below.'});
  for (const edge of laid.edges) {
    const source = graph.edges[Number(edge.id.slice(1))];
    const group = svg('g', {class: 'wire'});
    group.append(svg('title', {}, source.label || 'relates to'));
    group.append(svg('path', {d: pathData(edge.segments), fill: 'none', stroke: '#66bf45', 'stroke-width': 2, 'stroke-linejoin': 'round'}));
    group.append(svg('path', {d: tipPath(edge.segments), fill: '#66bf45'}));
    root.append(group);
  }
  const byId = new Map(cards.map(card => [card.id, card]));
  for (const placed of laid.nodes) {
    const card = byId.get(placed.id);
    const group = svg('g', {class: 'card'});
    group.append(svg('title', {}, card.full));
    group.append(svg('rect', {x: placed.x, y: placed.y, width: placed.width, height: placed.height, rx: placed.radius,
                              fill: '#17222f', stroke: '#56b5db', 'stroke-width': 1.25}));
    const middle = placed.x + placed.width / 2;
    if (card.detail) {
      group.append(svg('text', {x: middle, y: placed.y + 25, 'text-anchor': 'middle', fill: '#ffffff', style: 'font:' + LABEL_FONT}, card.label));
      group.append(svg('text', {x: middle, y: placed.y + 44, 'text-anchor': 'middle', fill: '#788ca4', style: 'font:' + DETAIL_FONT}, card.detail));
    } else {
      group.append(svg('text', {x: middle, y: placed.y + placed.height / 2 + 5, 'text-anchor': 'middle', fill: '#ffffff', style: 'font:' + LABEL_FONT}, card.label));
    }
    root.append(group);
  }
  return root;
}

async function drawMaps() {
  const holders = document.querySelectorAll('[data-nodelinkviz]');
  if (!holders.length) return;
  await __wbg_init({module_or_path: wasmBytes()});
  const context = document.createElement('canvas').getContext('2d');
  for (const holder of holders) {
    try {
      holder.replaceChildren(draw(JSON.parse(holder.dataset.nodelinkviz), context, holder.clientWidth));
    } catch (error) {
      console.warn('nodelinkviz could not lay out this map; keeping the sketch.', error);
    }
  }
}

drawMaps().catch(error => console.warn('nodelinkviz did not load; keeping the sketches.', error));
