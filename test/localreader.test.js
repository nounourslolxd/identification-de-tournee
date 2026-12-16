import { test } from 'node:test';
import assert from 'node:assert/strict';
import { components, linesFromMap, cropRect, lineWidth, decodeCTC, deskewAngle, median255, IW, IH, S } from '../src/js/localreader.js';
import { parseLines, parseTable } from '../src/js/match.js';

test('zones connexes : boîtes, petites taches ignorées', () => {
  const w = 10, h = 5, m = new Uint8Array(w * h);
  for (let x = 1; x <= 6; x++) m[1 * w + x] = 1;          // 6 pixels : gardé
  m[3 * w + 8] = m[3 * w + 9] = 1;                         // 2 pixels : bruit
  assert.deepEqual(components(m, w, h), [[1, 1, 7, 2]]);
});

test('carte du détecteur → lignes de haut en bas, hauteur rendue entière, bords écartés', () => {
  const mw = IW / S, mh = IH / S, map = new Float32Array(mw * mh).fill(-5);
  const fill = (y0, y1, x0, x1) => { for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) map[y * mw + x] = 3; };
  fill(50, 53, 10, 60);       // ligne du bas
  fill(30, 33, 10, 80);       // ligne du haut
  fill(0, 2, 10, 80);         // collée au bord : écartée
  const W = 1024, H = 704;    // 2× l'entrée : 1 case = 8 px
  const b = linesFromMap(map, W, H);
  assert.equal(b.length, 2);
  assert.deepEqual(b[0].map(Math.round), [80, Math.round(31.5 * 8 - 3 * 8 / 0.6 / 2), 640, Math.round(31.5 * 8 + 3 * 8 / 0.6 / 2)]);
  assert.ok(b[1][1] > b[0][1]);
});

test('découpe d\'une ligne : marge de 15 % de la hauteur, bornée à l\'image', () => {
  assert.deepEqual(cropRect([10, 20, 110, 60], 500, 500), { x: 4, y: 14, w: 112, h: 52 });
  assert.deepEqual(cropRect([0, 0, 50, 40], 45, 500), { x: 0, y: 0, w: 45, h: 46 });
  assert.equal(lineWidth(400, 40), 400);
  assert.equal(lineWidth(4000, 40), 800);
  assert.equal(lineWidth(2, 40), 8);
});

test('décodage CTC : doublons fusionnés, blancs retirés', () => {
  const cs = 'ab', C = 3, seq = [1, 1, 0, 1, 2, 2, 0];   // a a _ a b b _ → « aab »
  const lg = new Float32Array(seq.length * C);
  seq.forEach((k, t) => { lg[t * C + k] = 1; });
  assert.equal(decodeCTC(lg, seq.length, C, cs), 'aab');
});

test('redressement : retrouve l\'inclinaison de lignes penchées', () => {
  const w = 300, h = 200;
  for (const tilt of [0, 3, -5]) {
    const g = new Uint8Array(w * h).fill(230);
    const r = tilt * Math.PI / 180;
    for (const y0 of [60, 90, 120, 150]) for (let x = 20; x < 280; x++) {
      // Une ligne qui « monte » vers la droite (y diminue) est penchée dans le sens inverse des aiguilles d'une montre.
      const y = Math.round(y0 - (x - w / 2) * Math.tan(r));
      for (let d = 0; d < 4; d++) if (y + d >= 0 && y + d < h) g[(y + d) * w + x] = 30;
    }
    const a = deskewAngle(g, w, h);
    assert.ok(Math.abs(a - -tilt) <= 0.5, `penché ${tilt}° → ${a}`);
  }
  assert.equal(median255(new Uint8Array([1, 2, 3, 200, 201])), 3);
});

const board = parseTable(`5000 Rue de Fer 1-99 - tournée 12
5000 Kerkstraat 1-50 - tournée 7
5000 Avenue Cardinal Mercier 2-40 - tournée 3`, 'Namur');

test('lignes lues → adresse : la ligne qui ressemble au tableau est la rue', () => {
  const a = parseLines(['Madame Julie Dupont', 'Rue de Fer 1O', '5000 Namur'], board);
  assert.deepEqual([a.num, a.street, a.cp, a.city], [10, 'Rue de Fer', '5000', 'Namur']);
  const b = parseLines(['M. Peeters', 'Kerkstraat 5 bus 2', '5000 NAMUR'], board);
  assert.deepEqual([b.num, b.street, b.cp], [5, 'Kerkstraat', '5000']);
  const c = parseLines(['Famille Lambert', 'Av. Cardinal Mercier, l2', '5000 Namur'], board);
  assert.deepEqual([c.num, c.street], [12, 'Av. Cardinal Mercier']);
  // Sans tableau : analyse classique.
  assert.equal(parseLines(['Rue de Fer 3', '5000 Namur']).street, 'Rue de Fer');
});
