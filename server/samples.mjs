// Exemples d'entraînement pour le futur modèle de lecture spécialisé (petit, sur téléphone).
// Seulement si le facteur l'a activé dans les réglages de son téléphone (en-tête X-Keep-Sample: 1).
// Tout reste sur ce PC, dans server/data/samples/ (jamais envoyé ailleurs, jamais sur GitHub) :
//   <id>.jpg   l'image envoyée par le téléphone (côté max 1600 px)
//   <id>.json  { t, teacher, label, status }
//     teacher : ce que le grand modèle de vision a lu (étiquette « professeur »)
//     label   : l'adresse retenue sur le téléphone, après comparaison avec le tableau
//     status  : 'lu' (rien de confirmé) · 'tableau' (trouvée dans le tableau, confiance ≥ 90 %) · 'facteur' (tournée confirmée à la main)
import { existsSync, mkdirSync, writeFileSync, readFileSync, readdirSync, renameSync } from 'node:fs';
import { join } from 'node:path';
import { randomBytes } from 'node:crypto';

const ID = /^[0-9]{13}-[0-9a-f]{8}$/;
const STATUS = ['lu', 'tableau', 'facteur'];
const field = (v, max) => (v == null ? null : String(v).slice(0, max));
const addr = a => (a && typeof a === 'object' ? {
  num: field(a.num, 12), street: field(a.street, 120), cp: field(a.cp, 8), city: field(a.city, 80),
  ...(a.raw != null ? { raw: field(a.raw, 600) } : {}), ...(a.tournee != null ? { tournee: field(a.tournee, 12) } : {}),
} : null);

export function createSamples(dir, { max = 50_000 } = {}) {
  let count = null;
  const file = (id, ext) => join(dir, id + ext);
  const write = (path, text) => { writeFileSync(path + '.tmp', text); renameSync(path + '.tmp', path); };
  const list = () => (existsSync(dir) ? readdirSync(dir).filter(f => f.endsWith('.json')) : []);

  return {
    /** Garde l'image et la lecture du modèle. Retourne l'identifiant, ou null si la réserve est pleine. */
    save(image, mime, teacher) {
      if (mime !== 'image/jpeg') return null;                  // le téléphone envoie toujours du JPEG
      mkdirSync(dir, { recursive: true });
      count ??= list().length;
      if (count >= max) return null;
      const id = `${Date.now()}-${randomBytes(4).toString('hex')}`;
      writeFileSync(file(id, '.jpg'), image);
      write(file(id, '.json'), JSON.stringify({ t: Date.now(), teacher: addr(teacher), label: null, status: 'lu' }));
      count++;
      return id;
    },
    /** Le téléphone envoie l'adresse retenue et son degré de confirmation. */
    label(id, label, status) {
      if (!ID.test(String(id)) || !STATUS.includes(status)) return false;
      const path = file(id, '.json');
      if (!existsSync(path)) return false;
      const s = JSON.parse(readFileSync(path, 'utf8'));
      // Une confirmation du facteur n'est jamais remplacée par une moins sûre.
      if (STATUS.indexOf(status) < STATUS.indexOf(s.status)) return true;
      write(path, JSON.stringify({ ...s, label: addr(label), status, labelled: Date.now() }));
      return true;
    },
    stats() {
      const by = { lu: 0, tableau: 0, facteur: 0 };
      for (const f of list()) { try { by[JSON.parse(readFileSync(join(dir, f), 'utf8')).status]++; } catch { /* fichier en cours d'écriture */ } }
      count = by.lu + by.tableau + by.facteur;
      return { total: count, ...by };
    },
  };
}
