// Réglages : adresse du serveur de lecture et code d'accès, enregistrés sur ce téléphone uniquement.
// Rien de secret n'est écrit dans le site ni dans l'APK : chaque téléphone est réglé une fois, à la main.
import { $ } from './util.js';
import { readerSettings, saveReaderSettings, testReaderServer, hasReaderServer, keepSamples, setKeepSamples, sampleStats, readMode, setReadMode } from './reader.js';
import { syncBoardFromServer } from './ui-table.js';
import { cameraLog } from './scanner.js';

/** Pastille sur l'onglet Réglages : verte si le serveur de lecture est réglé. */
function showState() {
  const b = document.querySelector('[data-t=rg]');
  if (b) b.dataset.s = hasReaderServer() ? 'ok' : '';
}

export function initSettings() {
  const msg = $('#setmsg');
  const fill = () => { const s = readerSettings(); $('#seturl').value = s.url; $('#setcode').value = s.code; };
  fill();
  document.querySelector('[data-t=rg]').addEventListener('click', () => { fill(); msg.textContent = ''; msg.className = 'hint'; });
  // Diagnostic caméra : journal des derniers événements, et remise à zéro des objectifs écartés.
  const showLog = () => {
    let bad = []; try { bad = JSON.parse(localStorage.getItem('badLenses') || '[]'); } catch { /* */ }
    $('#camlog').textContent = [...cameraLog(), bad.length ? `objectifs écartés : ${bad.length}` : 'aucun objectif écarté'].join('\n') || '(rien pour l\'instant)';
  };
  $('#camdiag').addEventListener('toggle', showLog);
  document.querySelector('[data-t=rg]').addEventListener('click', showLog);
  $('#lensreset').onclick = () => { try { localStorage.removeItem('badLenses'); } catch { /* */ } showLog(); };
  $('#setmode').value = readMode();
  $('#setmode').onchange = e => setReadMode(e.target.value);
  // Exemples d'entraînement : interrupteur et compte des lettres gardées sur le PC.
  const keep = $('#setkeep'), kmsg = $('#keepmsg');
  const showKeep = async () => {
    keep.checked = keepSamples();
    if (!keep.checked || !hasReaderServer()) { kmsg.textContent = keep.checked ? 'Réglez d\'abord le serveur de lecture.' : ''; return; }
    try {
      const s = await sampleStats();
      kmsg.textContent = !s.enabled ? 'Le PC refuse de garder des exemples (KEEP_SAMPLES=0).'
        : `${s.total} lettre${s.total > 1 ? 's' : ''} gardée${s.total > 1 ? 's' : ''} : ${s.facteur} confirmée${s.facteur > 1 ? 's' : ''} à la main, ${s.tableau} par le tableau, ${s.lu} à vérifier.`;
    } catch { kmsg.textContent = 'Compte indisponible : serveur injoignable.'; }
  };
  keep.onchange = () => { setKeepSamples(keep.checked); showKeep(); };
  document.querySelector('[data-t=rg]').addEventListener('click', showKeep);
  showKeep();
  const v = document.querySelector('meta[name=app-version]')?.content;
  $('#appver').textContent = v ? 'Version ' + v : '';
  $('#setsave').onclick = async () => {
    const url = $('#seturl').value.trim(), code = $('#setcode').value.trim();
    if (url && !/^https:\/\/|^http:\/\/(localhost|127\.0\.0\.1)\b/.test(url)) {
      msg.textContent = 'L\'adresse doit commencer par https://'; msg.className = 'hint ko'; return;
    }
    saveReaderSettings({ url, code });
    showState();
    if (!url) { msg.textContent = 'Serveur retiré : lecture sur le téléphone uniquement.'; msg.className = 'hint'; return; }
    msg.textContent = 'Vérification…'; msg.className = 'hint';
    const r = await testReaderServer();
    msg.textContent = r.ok ? `Connecté au serveur (modèle ${r.model}). Import du tableau et seconde lecture disponibles.` : r.error;
    msg.className = 'hint ' + (r.ok ? 'ok' : 'ko');
    if (r.ok) syncBoardFromServer();                  // récupère le tableau gardé sur le PC (réinstallation, autre téléphone)
  };
  showState();
}
