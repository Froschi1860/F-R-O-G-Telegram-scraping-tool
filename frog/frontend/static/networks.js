import { apiGet, apiPost } from "./api.js"

// Channel network view: filters, key figures, force-directed graph (top
// chats by PageRank, laid out in the browser) and a ranking table.

const $ = id => document.getElementById(id)
const esc = value => String(value ?? "")
  .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;")
const fmt = (n, d = 0) => Number(n ?? 0).toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d })
const EDGE_COLORS = { forward: "#4f9e3d", link: "#3d6fb0", mention: "#c27b1d" }
const W = 1000, H = 640

let current = null

const params = () => {
  const p = new URLSearchParams()
  p.set("types", [...document.querySelectorAll(".net-type:checked")].map(b => b.value).join(","))
  if ($("net-from").value) p.set("from", $("net-from").value)
  if ($("net-to").value) p.set("to", $("net-to").value)
  p.set("min_weight", $("net-min").value || "1")
  p.set("collected_only", $("net-collected").checked)
  p.set("include_unresolved", $("net-unresolved").checked)
  return p
}

// Deterministic pseudo-random numbers so the same network looks the same.
const seeded = seed => () => { seed = (seed * 16807) % 2147483647; return (seed - 1) / 2147483646 }

// Fruchterman-Reingold layout with gravity (good enough for <= 150 nodes).
const layout = (nodes, edges, radius) => {
  const rand = seeded(42)
  const pos = new Map(nodes.map(n => [n.id, { x: W / 2 + (rand() - 0.5) * W * 0.8, y: H / 2 + (rand() - 0.5) * H * 0.8, dx: 0, dy: 0 }]))
  const k = Math.sqrt((W * H) / Math.max(nodes.length, 1)) * 0.9
  let temperature = W / 8
  for (let iteration = 0; iteration < 300; iteration++) {
    for (const p of pos.values()) { p.dx = 0; p.dy = 0 }
    const list = [...pos.values()]
    for (let i = 0; i < list.length; i++) {
      for (let j = i + 1; j < list.length; j++) {
        const a = list[i], b = list[j]
        let dx = a.x - b.x, dy = a.y - b.y
        const d = Math.max(Math.hypot(dx, dy), 0.01)
        const force = (k * k) / d
        dx /= d; dy /= d
        a.dx += dx * force; a.dy += dy * force
        b.dx -= dx * force; b.dy -= dy * force
      }
    }
    for (const e of edges) {
      const a = pos.get(e.source), b = pos.get(e.target)
      if (!a || !b || a === b) continue
      let dx = a.x - b.x, dy = a.y - b.y
      const d = Math.max(Math.hypot(dx, dy), 0.01)
      const force = (d * d) / k * Math.min(1 + Math.log(e.weight), 3) / 6
      dx /= d; dy /= d
      a.dx -= dx * force; a.dy -= dy * force
      b.dx += dx * force; b.dy += dy * force
    }
    for (const p of pos.values()) {
      p.dx += (W / 2 - p.x) * 0.02 * k / 50
      p.dy += (H / 2 - p.y) * 0.02 * k / 50
      const d = Math.max(Math.hypot(p.dx, p.dy), 0.01)
      p.x += (p.dx / d) * Math.min(d, temperature)
      p.y += (p.dy / d) * Math.min(d, temperature)
      p.x = Math.min(W - 20, Math.max(20, p.x))
      p.y = Math.min(H - 20, Math.max(20, p.y))
    }
    temperature *= 0.985
  }
  // Collision pass: keep circles (plus room for labels) apart.
  const list = nodes.map(n => ({ p: pos.get(n.id), r: radius(n) + 14 }))
  for (let pass = 0; pass < 60; pass++) {
    let moved = false
    for (let i = 0; i < list.length; i++) {
      for (let j = i + 1; j < list.length; j++) {
        const a = list[i], b = list[j]
        let dx = b.p.x - a.p.x, dy = b.p.y - a.p.y
        const d = Math.hypot(dx, dy) || 0.01
        const overlap = a.r + b.r - d
        if (overlap > 0) {
          dx /= d; dy /= d
          a.p.x -= dx * overlap / 2; a.p.y -= dy * overlap / 2
          b.p.x += dx * overlap / 2; b.p.y += dy * overlap / 2
          moved = true
        }
      }
    }
    for (const item of list) {
      item.p.x = Math.min(W - 20, Math.max(20, item.p.x))
      item.p.y = Math.min(H - 20, Math.max(20, item.p.y))
    }
    if (!moved) break
  }
  return pos
}

const drawGraph = graph => {
  const svg = $("net-graph")
  if (!graph.nodes.length) {
    svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" text-anchor="middle">No edges with these settings.</text>`
    return
  }
  const maxRank = Math.max(...graph.nodes.map(n => n.pagerank))
  const radius = n => 4 + 18 * Math.sqrt(n.pagerank / maxRank)
  const pos = layout(graph.nodes, graph.edges, radius)
  const byId = new Map(graph.nodes.map(n => [n.id, n]))
  const maxWeight = Math.max(...graph.edges.map(e => e.weight), 1)
  const arrows = Object.entries(EDGE_COLORS).map(([type, color]) =>
    `<marker id="arrow-${type}" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="${color}"/></marker>`).join("")
  const edges = graph.edges.filter(e => e.source !== e.target).map(e => {
    const a = pos.get(e.source), b = pos.get(e.target)
    const r = radius(byId.get(e.target))
    const d = Math.max(Math.hypot(b.x - a.x, b.y - a.y), 1)
    const x2 = b.x - (b.x - a.x) / d * (r + 2), y2 = b.y - (b.y - a.y) / d * (r + 2)
    const width = 0.6 + 3 * Math.sqrt(e.weight / maxWeight)
    return `<line x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="${EDGE_COLORS[e.type]}" stroke-opacity="0.55" stroke-width="${width.toFixed(2)}" marker-end="url(#arrow-${e.type})"><title>${esc(byId.get(e.source).label)} → ${esc(byId.get(e.target).label)}: ${e.weight} ${e.type}(s)</title></line>`
  }).join("")
  const labelled = new Set([...graph.nodes].sort((a, b) => b.pagerank - a.pagerank).slice(0, 25).map(n => n.id))
  const nodes = graph.nodes.map(n => {
    const p = pos.get(n.id)
    const cls = n.kind === "unresolved" ? "dot-unresolved" : n.collected ? "dot-collected" : "dot-other"
    const label = labelled.has(n.id) ? `<text x="${(p.x + radius(n) + 3).toFixed(1)}" y="${(p.y + 4).toFixed(1)}" class="net-label">${esc(n.label.length > 28 ? n.label.slice(0, 27) + "…" : n.label)}</text>` : ""
    return `<g class="net-node" data-id="${esc(n.id)}"><circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${radius(n).toFixed(1)}" class="${cls}"><title>${esc(n.label)}</title></circle>${label}</g>`
  }).join("")
  svg.innerHTML = `<defs>${arrows}</defs><g>${edges}</g><g>${nodes}</g>`
}

const showNode = id => {
  if (!current) return
  const node = current.nodes.find(n => n.id === id)
  if (!node) return
  const name = n => current.nodes.find(x => x.id === n)?.label || n
  const incoming = current.graph.edges.filter(e => e.target === id).sort((a, b) => b.weight - a.weight)
  const outgoing = current.graph.edges.filter(e => e.source === id).sort((a, b) => b.weight - a.weight)
  const list = (edges, key) => edges.slice(0, 8).map(e => `${name(e[key])} (${e.weight} ${e.type})`).join(", ") || "–"
  $("net-node").innerHTML = `<strong>${esc(node.label)}</strong> · ${esc(node.kind)}${node.username ? " · @" + esc(node.username) : ""}${node.channel_id ? " · ID " + esc(node.channel_id) : ""}
    · ${node.collected ? fmt(node.messages) + " messages collected" : "not collected"}${node.subscribers ? " · " + fmt(node.subscribers) + " subscribers" : ""}<br>
    Referred to by: ${esc(list(incoming, "source"))}<br>Refers to: ${esc(list(outgoing, "target"))}`
}

const render = res => {
  current = res
  const s = res.summary
  const types = Object.entries(s.messages_by_type).map(([t, n]) => `${fmt(n)} ${t}s`).join(", ") || "none"
  $("net-summary").innerHTML = `<dl>
    <dt>Chats (nodes)</dt><dd>${fmt(s.nodes)} (${fmt(s.collected_nodes)} collected)</dd>
    <dt>Connections (edges)</dt><dd>${fmt(s.edges)}</dd>
    <dt>Messages behind edges</dt><dd>${esc(types)}</dd>
    <dt>Density</dt><dd>${fmt(s.density, 4)}</dd>
    <dt>Reciprocity</dt><dd>${fmt(100 * s.reciprocity, 1)} %</dd>
    <dt>Components</dt><dd>${fmt(s.components)}</dd></dl>`
  $("net-info").textContent = res.graph.truncated
    ? `The graph shows the ${res.graph.nodes.length} most central of ${s.nodes} chats; the table and the export contain all.`
    : ""
  drawGraph(res.graph)
  $("net-table").innerHTML = res.nodes.slice(0, 100).map((n, i) => `<tr data-id="${esc(n.id)}">
    <td>${i + 1}</td><td>${esc(n.label)}${n.username ? ` <span class="badge">@${esc(n.username)}</span>` : ""}</td>
    <td>${esc(n.kind)}</td><td>${n.collected ? "yes" : "no"}</td>
    <td class="num">${fmt(n.in_degree)}</td><td class="num">${fmt(n.in_strength)}</td><td class="num">${fmt(n.out_degree)}</td>
    <td class="num">${fmt(n.pagerank, 4)}</td><td class="num">${fmt(n.betweenness, 4)}</td></tr>`).join("")
  $("net-node").textContent = ""
}

$("net-form").addEventListener("submit", async e => {
  e.preventDefault()
  $("net-show").disabled = true
  $("net-info").textContent = "Building network…"
  const res = await apiGet(`/analysis/network?${params()}`)
  $("net-show").disabled = false
  if (res.status !== 200) return $("net-info").textContent = res.message || "Error."
  render(res)
})

$("net-export").addEventListener("click", async () => {
  $("net-export").disabled = true
  const res = await apiPost(`/analysis/network/export?${params()}`, {})
  $("net-export").disabled = false
  $("net-info").textContent = res.status === 201
    ? `Exported (nodes.csv, edges.csv, network.gexf, network.graphml): ${res.path}`
    : (res.message || "Error.")
})

$("net-graph").addEventListener("click", e => {
  const g = e.target.closest(".net-node")
  if (g) showNode(g.dataset.id)
})
$("net-table").addEventListener("click", e => {
  const row = e.target.closest("tr")
  if (row) showNode(row.dataset.id)
})

$("net-form").requestSubmit()
