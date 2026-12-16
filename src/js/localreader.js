// Lecture sur le téléphone avec le petit modèle spécialisé (dossier training/) :
// photo → redressement → repérage des lignes (detect.onnx) → lecture de chaque ligne (lines.onnx).
// Tout tourne dans le navigateur (onnxruntime-web, wasm), hors ligne, sans rien envoyer.
// Les réglages (tailles, marges, seuils) sont ceux de training/evaluate.py : les changer là-bas = les changer ici.

/* ------------------------------------------------------------------ */
/* Fonctions pures (testées sous Node)                                  */
/* ------------------------------------------------------------------ */

export const IW = 512, IH = 352, S = 4, CORE = 0.6, HEIGHT = 40, MAX_W = 800;

/** Médiane d'un tableau de valeurs 0–255 (par histogramme). */
export function median255(a) {
  const hist = new Uint32Array(256);
  for (let i = 0; i < a.length; i++) hist[a[i] | 0]++;
  let acc = 0;
  for (let v = 0; v < 256; v++) { acc += hist[v]; if (acc * 2 >= a.length) return v; }
  return 255;
}

/**
 * Angle (degrés, sens inverse des aiguilles d'une montre comme PIL) qui rend les rangées d'encre les plus nettes.
 * `gray` : image réduite (≈ 600 px de large) en niveaux de gris 0–255. Retourne 0 si l'écart est négligeable.
 */
export function deskewAngle(gray, w, h) {
  const med = median255(gray);
  const xs = [], ys = [], vs = [];
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const ink = Math.min(255, Math.max(0, med - gray[y * w + x] - 25) * 4);   // nettement plus sombre que le papier
    if (ink > 0) { xs.push(x - w / 2); ys.push(y - h / 2); vs.push(ink); }
  }
  let best = -1, bestAng = 0;
  const rows = new Float64Array(h);
  for (let k = 0; k <= 32; k++) {
    const ang = -8 + k * 0.5, r = ang * Math.PI / 180, c = Math.cos(r), s = Math.sin(r);
    rows.fill(0);
    for (let i = 0; i < xs.length; i++) {
      const y = Math.round(h / 2 - xs[i] * s + ys[i] * c);
      if (y >= 0 && y < h) rows[y] += vs[i];
    }
    let v = 0;
    for (let y = 1; y < h; y++) v += (rows[y] - rows[y - 1]) ** 2;
    if (v > best) { best = v; bestAng = ang; }
  }
  return Math.abs(bestAng) < 0.25 ? 0 : bestAng;
}

/** Zones coloriées connexes (4-voisins, ≥ 6 pixels) → boîtes [x0, y0, x1, y1] (x1, y1 exclus). */
export const components = (mask, w, h) => regions(mask, w, h, 6).map(r => r.box);

/** Zones connexes d'au moins `minN` pixels : [{ n, box: [x0, y0, x1, y1] }]. */
function regions(mask, w, h, minN) {
  const seen = new Uint8Array(w * h), out = [], stack = [];
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const i0 = y * w + x;
    if (!mask[i0] || seen[i0]) continue;
    seen[i0] = 1; stack.push(i0);
    let n = 0, x0 = x, x1 = x, y0 = y, y1 = y;
    while (stack.length) {
      const i = stack.pop(), cx = i % w, cy = (i - cx) / w;
      n++; if (cx < x0) x0 = cx; if (cx > x1) x1 = cx; if (cy < y0) y0 = cy; if (cy > y1) y1 = cy;
      if (cy + 1 < h && mask[i + w] && !seen[i + w]) { seen[i + w] = 1; stack.push(i + w); }
      if (cy > 0 && mask[i - w] && !seen[i - w]) { seen[i - w] = 1; stack.push(i - w); }
      if (cx + 1 < w && mask[i + 1] && !seen[i + 1]) { seen[i + 1] = 1; stack.push(i + 1); }
      if (cx > 0 && mask[i - 1] && !seen[i - 1]) { seen[i - 1] = 1; stack.push(i - 1); }
    }
    if (n >= minN) out.push({ n, box: [x0, y0, x1 + 1, y1 + 1] });
  }
  return out;
}

/**
 * Carte du détecteur (logits, IH/S × IW/S) → boîtes de lignes dans l'image (largeur W, hauteur H), de haut en bas.
 * Seul le cœur (CORE) de la hauteur de chaque ligne est colorié : on rend la hauteur entière ; on écarte
 * les boîtes collées au bord haut/bas (coin ajouté par le redressement).
 */
export function linesFromMap(logits, W, H) {
  const mw = IW / S, mh = IH / S, mask = new Uint8Array(mw * mh);
  for (let i = 0; i < mask.length; i++) mask[i] = logits[i] > 0 ? 1 : 0;
  const sx = W / IW * S, sy = H / IH * S, out = [];
  for (const [x0, y0, x1, y1] of components(mask, mw, mh)) {
    const cy = (y0 + y1) / 2 * sy, hh = (y1 - y0) * sy / CORE;
    const b = [x0 * sx, cy - hh / 2, x1 * sx, cy + hh / 2];
    if (b[1] > H * 0.03 && b[3] < H * 0.97) out.push(b);
  }
  return out.sort((a, b) => a[1] - b[1]);
}

/** Zone à découper pour une ligne : boîte arrondie + marge de 15 % de sa hauteur, bornée à l'image. */
export function cropRect(box, W, H, pad = 0.15) {
  const [x0, y0, x1, y1] = box.map(Math.round);
  const m = Math.trunc(Math.max(4, y1 - y0) * pad);
  const X0 = Math.max(0, x0 - m), Y0 = Math.max(0, y0 - m), X1 = Math.min(W, x1 + m), Y1 = Math.min(H, y1 + m);
  return { x: X0, y: Y0, w: Math.max(1, X1 - X0), h: Math.max(1, Y1 - Y0) };
}
export const lineWidth = (w, h) => Math.max(8, Math.min(MAX_W, Math.round(w * HEIGHT / Math.max(1, h))));

/** Sortie du lecteur (T × 1 × C, à plat) → texte : meilleur chemin, doublons et « blancs » (0) retirés. */
export function decodeCTC(logits, T, C, charset) {
  let prev = 0, s = '';
  for (let t = 0; t < T; t++) {
    let k = 0, m = -Infinity;
    for (let c = 0; c < C; c++) { const v = logits[t * C + c]; if (v > m) { m = v; k = c; } }
    if (k !== prev && k !== 0) s += charset[k - 1];
    prev = k;
  }
  return s;
}

/* ----- Traitement d'image identique à PIL (Pillow), pour lire exactement comme à l'entraînement ----- */

/** Réduction/agrandissement « BILINEAR » de PIL sur une zone {x, y, w, h} d'une image en gris (entiers, 22 bits). */
export function resizeGray(g, W, box, ow, oh) {
  const P = 22, ONE = 1 << P, HALF = 1 << (P - 1);
  const coeffs = (inSize, outSize) => {
    const scale = inSize / outSize, fs = Math.max(scale, 1), support = fs, out = [];
    for (let o = 0; o < outSize; o++) {
      const c = (o + 0.5) * scale;
      const lo = Math.max(0, Math.trunc(c - support + 0.5)), hi = Math.min(inSize, Math.trunc(c + support + 0.5));
      const k = [];
      let sum = 0;
      for (let j = lo; j < hi; j++) { const t = Math.abs((j - c + 0.5) / fs); const v = t < 1 ? 1 - t : 0; k.push(v); sum += v; }
      out.push({ lo, k: k.map(v => { const q = sum ? v / sum : 0; return q < 0 ? Math.trunc(-0.5 + q * ONE) : Math.trunc(0.5 + q * ONE); }) });
    }
    return out;
  };
  const clip = v => (v < 0 ? 0 : v > 255 ? 255 : v);
  // Zone de départ.
  let cw = box.w, ch = box.h, cur = new Uint8Array(cw * ch);
  for (let y = 0; y < ch; y++) cur.set(g.subarray((box.y + y) * W + box.x, (box.y + y) * W + box.x + cw), y * cw);
  if (ow !== cw) {                                     // passe horizontale
    const cf = coeffs(cw, ow), nxt = new Uint8Array(ow * ch);
    for (let y = 0; y < ch; y++) for (let x = 0; x < ow; x++) {
      const { lo, k } = cf[x]; let ss = HALF;
      for (let j = 0; j < k.length; j++) ss += cur[y * cw + lo + j] * k[j];
      nxt[y * ow + x] = clip(Math.floor(ss / ONE));
    }
    cur = nxt; cw = ow;
  }
  if (oh !== ch) {                                     // passe verticale
    const cf = coeffs(ch, oh), nxt = new Uint8Array(cw * oh);
    for (let y = 0; y < oh; y++) {
      const { lo, k } = cf[y];
      for (let x = 0; x < cw; x++) {
        let ss = HALF;
        for (let j = 0; j < k.length; j++) ss += cur[(lo + j) * cw + x] * k[j];
        nxt[y * cw + x] = clip(Math.floor(ss / ONE));
      }
    }
    cur = nxt;
  }
  return cur;
}

/** Rotation « BICUBIC » de PIL (degrés, sens inverse des aiguilles d'une montre, même taille, coins remplis par `fill`). */
export function rotateGray(g, w, h, deg, fill) {
  const r = -deg * Math.PI / 180, a = Math.cos(r), b = Math.sin(r), d = -Math.sin(r), e = Math.cos(r);
  const cx = w / 2, cy = h / 2, c = a * -cx + b * -cy + cx, f = d * -cx + e * -cy + cy;
  const out = new Uint8Array(w * h);
  const px = (x, y) => g[(y < 0 ? 0 : y >= h ? h - 1 : y) * w + (x < 0 ? 0 : x >= w ? w - 1 : x)];
  const cub = (v1, v2, v3, v4, t) => v2 + t * ((-v1 + v3) + t * ((2 * (v1 - v2) + v3 - v4) + t * (-v1 + v2 - v3 + v4)));
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    let xi = a * (x + 0.5) + b * (y + 0.5) + c, yi = d * (x + 0.5) + e * (y + 0.5) + f;
    if (xi < 0 || yi < 0 || xi >= w || yi >= h) { out[y * w + x] = fill; continue; }
    xi -= 0.5; yi -= 0.5;
    const x0 = Math.floor(xi), y0 = Math.floor(yi), dx = xi - x0, dy = yi - y0, v = [];
    for (let j = -1; j <= 2; j++) v.push(cub(px(x0 - 1, y0 + j), px(x0, y0 + j), px(x0 + 1, y0 + j), px(x0 + 2, y0 + j), dx));
    const s = cub(v[0], v[1], v[2], v[3], dy);
    out[y * w + x] = s <= 0 ? 0 : s >= 255 ? 255 : Math.trunc(s);
  }
  return out;
}

/** Seuil d'Otsu (sépare au mieux clair et sombre) d'un tableau 0–255. */
export function otsu(a) {
  const h = new Float64Array(256);
  for (let i = 0; i < a.length; i++) h[a[i]]++;
  let w = 0, m = 0, mt = 0, best = -1, t = 0;
  for (let v = 0; v < 256; v++) mt += v * h[v] / a.length;
  for (let v = 0; v < 256; v++) {
    w += h[v] / a.length; m += v * h[v] / a.length;
    const b = (mt * w - m) ** 2 / (w * (1 - w) + 1e-12);
    if (b > best) { best = b; t = v; }
  }
  return t;
}

/**
 * Où est l'enveloppe dans la photo ? Plus grande zone claire d'un seul tenant (seuil d'Otsu sur une copie de 160 px).
 * Le modèle a appris sur des enveloppes qui remplissent l'image : sans ce recadrage, une photo en portrait
 * ou prise de loin n'est presque jamais lue. Retourne { x, y, w, h } ou null (rien de net : on garde toute la photo).
 */
export function paperBox(g, W, H) {
  const k = 160 / Math.max(W, H), w = Math.max(1, Math.round(W * k)), h = Math.max(1, Math.round(H * k));
  const sm = resizeGray(g, W, { x: 0, y: 0, w: W, h: H }, w, h), t = otsu(sm), m = new Uint8Array(w * h);
  for (let i = 0; i < m.length; i++) m[i] = sm[i] > t ? 1 : 0;
  let best = null;
  for (const r of regions(m, w, h, 1)) if (!best || r.n > best.n) best = r;
  if (!best) return null;
  const [x0, y0, x1, y1] = best.box, area = (x1 - x0) * (y1 - y0);
  if (area < 0.08 * w * h || best.n < 0.6 * area || area > 0.97 * w * h) return null;
  const X0 = Math.round(x0 / k), Y0 = Math.round(y0 / k), X1 = Math.min(W, Math.round(x1 / k)), Y1 = Math.min(H, Math.round(y1 / k));
  return { x: X0, y: Y0, w: X1 - X0, h: Y1 - Y0 };
}

/** Médiane façon numpy (moyenne des deux valeurs centrales), arrondie vers le bas. */
export function medianInt(a) {
  const hist = new Uint32Array(256);
  for (let i = 0; i < a.length; i++) hist[a[i]]++;
  const at = n => { let acc = 0; for (let v = 0; v < 256; v++) { acc += hist[v]; if (acc > n) return v; } return 255; };
  const n = a.length;
  return n % 2 ? at((n - 1) / 2) : Math.trunc((at(n / 2 - 1) + at(n / 2)) / 2);
}

/* ------------------------------------------------------------------ */
/* Navigateur : onnxruntime-web + canvas                                 */
/* ------------------------------------------------------------------ */

const base = () => new URL('vendor/', document.baseURI).href;
const MODELS = 'models/v1/';
let loadP = null;

async function load() {
  const ort = await import(base() + 'ort/ort.wasm.bundle.min.js');
  ort.env.wasm.wasmPaths = { wasm: base() + 'ort/ort-wasm-simd-threaded.wasm' };
  ort.env.wasm.numThreads = 1;              // pas d'isolation cross-origin : un seul fil
  const opt = { executionProviders: ['wasm'], graphOptimizationLevel: 'all' };
  const [det, rec, meta] = await Promise.all([
    ort.InferenceSession.create(base() + MODELS + 'detect.onnx', opt),
    ort.InferenceSession.create(base() + MODELS + 'lines.onnx', opt),
    fetch(base() + MODELS + 'charset.json').then(r => { if (!r.ok) throw new Error('charset.json ' + r.status); return r.json(); }),
  ]);
  // Un premier passage « à vide » : le moteur prépare ses calculs maintenant plutôt qu'à la première lettre.
  await det.run({ image: new ort.Tensor('float32', new Float32Array(IW * IH), [1, 1, IH, IW]) });
  await rec.run({ line: new ort.Tensor('float32', new Float32Array(HEIGHT * 256), [1, 1, HEIGHT, 256]) });
  return { ort, det, rec, charset: meta.charset };
}
/** Charge le moteur et les modèles une seule fois (≈ 26 Mo la première fois, puis depuis le cache). */
export function loadLocalReader() {
  loadP ??= load().catch(e => { loadP = null; throw e; });
  return loadP;
}

/** Canvas ou image → niveaux de gris comme PIL convert('L'). */
function grayOf(src) {
  const w = src.width, h = src.height, c = document.createElement('canvas');
  c.width = w; c.height = h;
  const x = c.getContext('2d', { willReadFrequently: true });
  x.drawImage(src, 0, 0);
  const d = x.getImageData(0, 0, w, h).data, g = new Uint8Array(w * h);
  for (let i = 0; i < g.length; i++) g[i] = (d[i * 4] * 19595 + d[i * 4 + 1] * 38470 + d[i * 4 + 2] * 7471 + 0x8000) >> 16;
  return g;
}
/** Tableau 0–255 → tenseur « encre » 1 − v/255. */
const inkTensor = (ort, g, dims) => { const f = new Float32Array(g.length); for (let i = 0; i < g.length; i++) f[i] = 1 - g[i] / 255; return new ort.Tensor('float32', f, dims); };

const MAX_SIDE = 1600;

/**
 * Lit une photo de lettre. Retourne { lines: [texte…], angle, ms }.
 * Lève une erreur si le moteur ne peut pas se charger (vieux navigateur, fichiers absents).
 */
export async function readLocal(src, { signal } = {}) {
  const { ort, det, rec, charset } = await loadLocalReader();
  const t0 = performance.now(), t = {}, lap = k => { t[k] = Math.round(performance.now() - t0 - Object.values(t).reduce((a, b) => a + b, 0)); };
  // 1. Photo en niveaux de gris, recadrée sur l'enveloppe, côté max 1600 px.
  let W = src.width, H = src.height, gray = grayOf(src);
  const paper = paperBox(gray, W, H);
  if (paper) { gray = resizeGray(gray, W, paper, paper.w, paper.h); W = paper.w; H = paper.h; }
  const k = Math.min(1, MAX_SIDE / Math.max(W, H));
  if (k < 1) {
    const w2 = Math.round(W * k), h2 = Math.round(H * k);
    gray = resizeGray(gray, W, { x: 0, y: 0, w: W, h: H }, w2, h2); W = w2; H = h2;
  }
  lap('image');
  // 2. Redressement (angle cherché sur une copie de 600 px de large).
  const sw = 600, sh = Math.max(8, Math.round(H * sw / W));
  const angle = deskewAngle(resizeGray(gray, W, { x: 0, y: 0, w: W, h: H }, sw, sh), sw, sh);
  lap('angle');
  if (angle) gray = rotateGray(gray, W, H, angle, medianInt(gray));
  lap('rotation');
  // 3. Repérage des lignes.
  const di = resizeGray(gray, W, { x: 0, y: 0, w: W, h: H }, IW, IH);
  const map = (await det.run({ image: inkTensor(ort, di, [1, 1, IH, IW]) })).lines.data;
  const boxes = linesFromMap(map, W, H);
  lap('reperage');
  // 4. Lecture de chaque ligne.
  const lines = [];
  for (const b of boxes) {
    if (signal?.aborted) break;
    const r = cropRect(b, W, H), w = lineWidth(r.w, r.h);
    const li = resizeGray(gray, W, r, w, HEIGHT);
    const out = (await rec.run({ line: inkTensor(ort, li, [1, 1, HEIGHT, w]) })).logits;
    const text = decodeCTC(out.data, out.dims[0], out.dims[2], charset).trim();
    if (text) lines.push(text);
  }
  lap('lignes');
  return { lines, angle, paper: !!paper, ms: Math.round(performance.now() - t0), t };
}
