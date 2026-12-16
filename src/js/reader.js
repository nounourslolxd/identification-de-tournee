// Lecture d'une lettre. Par défaut : petit modèle spécialisé sur le téléphone (manuscrit + imprimé, hors ligne) ;
// en cas de doute, serveur de vision auto-hébergé s'il est réglé et joignable. Tesseract en dernier recours.
import { ocr } from './ocr.js';
import { readLocal, loadLocalReader } from './localreader.js';
import { parseLines } from './match.js';
import { accessToken } from './backend.js';

// Adresse du serveur : celle saisie dans les réglages de ce téléphone, sinon celle fixée à la construction du site.
// Le code d'accès n'existe que dans les réglages du téléphone (jamais dans le site ni dans l'APK, qui sont publics).
const KEY = 'readerServer';
const clean = url => String(url || '').trim().replace(/\/+$/, '');
const stored = () => { try { return JSON.parse(localStorage.getItem(KEY) || 'null') || {}; } catch { return {}; } };
let builtUrl = '', serverUrl = '', accessCode = '';
function apply() { const s = stored(); serverUrl = clean(s.url) || builtUrl; accessCode = String(s.code || '').trim(); }

export const setReaderServer = url => { builtUrl = clean(url); apply(); };
export const hasReaderServer = () => !!serverUrl;
export const readerSettings = () => ({ url: clean(stored().url) || builtUrl, code: String(stored().code || '') });
export function saveReaderSettings({ url, code }) {
  try { localStorage.setItem(KEY, JSON.stringify({ url: clean(url), code: String(code || '').trim() })); } catch { /* stockage indisponible */ }
  apply();
}

/** En-têtes d'accès : code partagé s'il est réglé, et jeton Supabase du facteur s'il est connecté. */
async function authHeaders() {
  const token = await accessToken();
  return { ...(accessCode ? { 'X-Access-Code': accessCode } : {}), ...(token ? { Authorization: 'Bearer ' + token } : {}) };
}

/** Vérifie l'adresse et le code. Retourne { ok, model } ou { ok: false, error } avec un message lisible. */
export async function testReaderServer() {
  if (!serverUrl) return { ok: false, error: 'Aucune adresse de serveur.' };
  const ctrl = new AbortController(), t = setTimeout(() => ctrl.abort(), 15000);
  try {
    const res = await fetch(serverUrl + '/auth', { signal: ctrl.signal, headers: await authHeaders() });
    const data = await res.json().catch(() => ({}));
    if (res.ok) return { ok: true, model: data.model || '' };
    return { ok: false, error: res.status === 401 ? 'Serveur joint, mais le code d\'accès est refusé.' : 'Le serveur répond par une erreur (' + res.status + ').' };
  } catch (e) {
    return { ok: false, error: e.name === 'AbortError' ? 'Le serveur ne répond pas (délai dépassé).' : 'Serveur injoignable : vérifiez l\'adresse et que le PC est allumé.' };
  } finally { clearTimeout(t); }
}

/** Appel JSON au serveur (tableau, rues). Lève une erreur lisible si le serveur ne répond pas. */
async function call(path, { method = 'GET', body } = {}) {
  if (!serverUrl) throw new Error('Serveur de lecture non réglé');
  const ctrl = new AbortController(), t = setTimeout(() => ctrl.abort(), 30000);
  try {
    const res = await fetch(serverUrl + path, {
      method, signal: ctrl.signal, body: body && JSON.stringify(body),
      headers: { ...(body ? { 'Content-Type': 'application/json' } : {}), ...(await authHeaders()) },
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'HTTP ' + res.status);
    return data;
  } finally { clearTimeout(t); }
}
/* ----- Où lire : 'phone' (téléphone d'abord, serveur si doute ; défaut) ou 'server' (toujours le serveur) ----- */
const MODE = 'readMode';
export const readMode = () => { try { return localStorage.getItem(MODE) === 'server' ? 'server' : 'phone'; } catch { return 'phone'; } };
export const setReadMode = m => { try { localStorage.setItem(MODE, m === 'server' ? 'server' : 'phone'); } catch { /* stockage indisponible */ } };
export { loadLocalReader };

/* ----- « Aider à entraîner » : le PC garde les images lues et l'adresse retenue (désactivé par défaut) ----- */
const KEEP = 'keepSamples';
export const keepSamples = () => { try { return localStorage.getItem(KEEP) === '1'; } catch { return false; } };
export const setKeepSamples = on => { try { localStorage.setItem(KEEP, on ? '1' : '0'); } catch { /* stockage indisponible */ } };
/** Adresse retenue pour un exemple gardé. status : 'lu' | 'tableau' | 'facteur'. Sans effet si l'envoi échoue. */
export const labelSample = (id, label, status) =>
  call('/sample?id=' + encodeURIComponent(id), { method: 'POST', body: { label, status } }).catch(e => console.warn('Exemple', e.message));
/** { enabled, total, lu, tableau, facteur } */
export const sampleStats = () => call('/samples');

/** Tableau conservé sur le serveur : { text, checks, updated }. */
export const getBoard = () => call('/board');
export const putBoard = board => call('/board', { method: 'PUT', body: board });
/** Rues de ces codes postaux avec leur village : [{ cp, street, city }]. */
export const getStreets = async cps => (await call('/streets?cps=' + cps.join(','))).streets ?? [];

const MAX_SIDE = 1600, TIMEOUT = 45000;

/** Canvas → JPEG réduit (côté max 1600 px) : assez pour l'écriture manuscrite, léger sur réseau mobile. */
export function toJpeg(canvas, max = MAX_SIDE, quality = 0.85) {
  const k = Math.min(1, max / Math.max(canvas.width, canvas.height));
  const c = document.createElement('canvas');
  c.width = Math.round(canvas.width * k); c.height = Math.round(canvas.height * k);
  c.getContext('2d').drawImage(canvas, 0, 0, c.width, c.height);
  return new Promise((ok, ko) => c.toBlob(b => (b ? ok(b) : ko(new Error('Encodage JPEG impossible'))), 'image/jpeg', quality));
}

/** Erreur « lecture annulée par le facteur » (distincte d'un délai dépassé). */
export const cancelled = () => Object.assign(new Error('Lecture annulée'), { name: 'Cancelled' });

// Serveur injoignable (PC éteint, pas de réseau) : on ne le réessaie pas avant 2 minutes,
// pour ne pas faire attendre chaque lettre.
let serverDownUntil = 0;
const serverUp = () => Date.now() >= serverDownUntil;

async function readOnServer(canvas, signal, timeout = TIMEOUT) {
  const auth = await authHeaders();
  const ctrl = new AbortController(), t = setTimeout(() => ctrl.abort(), timeout);
  const stop = () => ctrl.abort();
  signal?.addEventListener('abort', stop);
  try {
    const res = await fetch(serverUrl + '/read', {
      method: 'POST',
      signal: ctrl.signal,
      headers: { 'Content-Type': 'image/jpeg', ...auth, ...(keepSamples() ? { 'X-Keep-Sample': '1' } : {}) },
      body: await toJpeg(canvas),
    });
    const data = await res.json().catch(() => ({}));
    if (res.status >= 502) serverDownUntil = Date.now() + 120000;          // passerelle sans PC derrière
    if (!res.ok) throw new Error(data.error || 'HTTP ' + res.status);
    serverDownUntil = 0;
    return data;
  } catch (e) {
    if (signal?.aborted) throw cancelled();
    if (e.name === 'AbortError' || e instanceof TypeError) serverDownUntil = Date.now() + 120000;
    throw e;
  } finally { clearTimeout(t); signal?.removeEventListener('abort', stop); }
}

/**
 * Lit un morceau de photo du tableau de tri (une colonne) sur le serveur.
 * `zone` : codes postaux déjà rencontrés, pour aider à corriger un code postal mal lu.
 * Retourne [{ cp, tournee, street, segs, note, check, why }]. Lève une erreur si le serveur ne répond pas.
 */
export async function readTablePiece(blob, zone = []) {
  if (!serverUrl) throw new Error('Serveur de lecture non configuré');
  const auth = await authHeaders();
  const ctrl = new AbortController(), t = setTimeout(() => ctrl.abort(), 120000);
  try {
    const res = await fetch(serverUrl + '/table?zone=' + zone.slice(0, 60).join(','), {
      method: 'POST',
      signal: ctrl.signal,
      headers: { 'Content-Type': 'image/jpeg', ...auth },
      body: blob,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'HTTP ' + res.status);
    return data.rows ?? [];
  } finally { clearTimeout(t); }
}

/**
 * Retourne { addr, via } : adresse prête pour l'affichage (téléphone ou serveur),
 * ou { text, via: 'téléphone', warn? } : texte brut Tesseract (dernier recours), à passer à parseAddr.
 * `ranges` : plages du tableau, pour choisir la bonne ligne de rue. `good(addr)` : la lecture du téléphone
 * suffit-elle (tournée trouvée avec assez de confiance) ? Sinon on demande au serveur, s'il est joignable.
 */
export async function readAddress(canvas, { signal, ranges = [], good = () => false } = {}) {
  let warn = '', local = null;
  const online = serverUrl && navigator.onLine !== false && serverUp();
  if (readMode() === 'phone' || !online) {
    try {
      const r = await readLocal(canvas, { signal });
      if (signal?.aborted) throw cancelled();
      local = { addr: { ...parseLines(r.lines, ranges), raw: r.lines.join('\n') }, via: 'téléphone', model: true, ms: r.ms };
      if (!local.addr.cp && !local.addr.street) local.empty = true;      // rien d'utile : on essaiera autre chose
      else if (!online || good(local.addr)) return local;
    } catch (e) {
      if (e.name === 'Cancelled') throw e;
      console.warn('Lecteur du téléphone', e);
    }
  }
  if (online) {
    // Avec une lecture du téléphone en réserve, on n'attend pas le serveur plus de 12 s.
    try { return { addr: await readOnServer(canvas, signal, local && !local.empty ? 12000 : TIMEOUT), via: local ? 'serveur (après le téléphone)' : 'serveur', phoneMs: local?.ms }; }
    catch (e) {
      if (e.name === 'Cancelled') throw e;
      console.warn('Serveur de lecture', e);
      warn = e.name === 'AbortError' ? 'Serveur de lecture trop lent' : 'Serveur de lecture indisponible (' + e.message + ')';
    }
  }
  if (local && !local.empty) return { ...local, warn };
  if (signal?.aborted) throw cancelled();
  const text = await ocr(canvas);
  if (signal?.aborted) throw cancelled();        // Tesseract ne s'interrompt pas : son résultat est ignoré
  return { text, via: 'téléphone', warn };
}
