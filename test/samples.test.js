import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createSamples } from '../server/samples.mjs';

test('exemples d\'entraînement : image + lecture gardées, étiquette jamais dégradée, réserve limitée', () => {
  const dir = mkdtempSync(join(tmpdir(), 'samples-'));
  try {
    const s = createSamples(dir, { max: 2 });
    const jpg = Buffer.from([0xff, 0xd8, 0xff, 0x00]);
    assert.equal(s.save(jpg, 'image/png', {}), null);                       // seulement du JPEG
    const id = s.save(jpg, 'image/jpeg', { num: 5, street: 'Rue Basse', cp: '5500', city: 'Dinant', raw: '5 rue basse', handwritten: true });
    assert.match(id, /^\d{13}-[0-9a-f]{8}$/);
    assert.deepEqual(readFileSync(join(dir, id + '.jpg')), jpg);
    const meta = () => JSON.parse(readFileSync(join(dir, id + '.json'), 'utf8'));
    assert.equal(meta().status, 'lu');
    assert.equal(meta().teacher.street, 'Rue Basse');
    assert.equal(meta().teacher.handwritten, undefined);                    // seuls les champs d'adresse sont gardés

    assert.equal(s.label(id, { num: 5, street: 'Rue Basse', cp: '5500', city: 'Dinant', tournee: '012' }, 'facteur'), true);
    assert.equal(s.label(id, { street: 'Autre' }, 'tableau'), true);         // moins sûr : ignoré
    assert.equal(meta().status, 'facteur');
    assert.equal(meta().label.tournee, '012');

    assert.equal(s.label('../../etc', {}, 'facteur'), false);               // identifiant invalide
    assert.equal(s.label(id, {}, 'n importe quoi'), false);
    assert.equal(s.label('1234567890123-deadbeef', {}, 'lu'), false);        // inconnu

    assert.ok(s.save(jpg, 'image/jpeg', {}));
    assert.equal(s.save(jpg, 'image/jpeg', {}), null);                      // réserve pleine
    assert.deepEqual(s.stats(), { total: 2, lu: 1, tableau: 0, facteur: 1 });
    assert.equal(readdirSync(dir).filter(f => f.endsWith('.tmp')).length, 0);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
