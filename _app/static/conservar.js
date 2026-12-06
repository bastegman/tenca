/* Qué pasa con el audio de cada reunión (punto 17 del review del 14/11/2026 y punto 13 de la ronda del 29/11/2026; en el
   servidor, conservar.py y app_conservar.py): «Borrar al terminar», «Borrar a los 3 / 15 / 60 días» o «No borrar». El
   valor de serie está en Ajustes › Al grabar › Audios; cada reunión nueva se queda con el que haya al crearla y se cambia
   en la tarjeta de grabar o aquí, en Detalles. Cambiar Ajustes no toca las reuniones que ya hay: para ellas hay una
   confirmación aparte, con cuántas son y cuánto ocupan. Borrar manda solo el audio a la papelera de Windows, y solo
   cuando la reunión ya tiene transcripción y resumen. Sin audio (ya en la papelera), la reunión sigue con sus textos y
   no se reproduce. */
// orden de arranque: este fichero se evalúa justo después de ajustes.js (la cadena, en main.js)
import './ajustes.js';
import { $, api, APP_NAME, ask, enc, esc, fmtSize, I, isLive, jobFor, main, refreshTree, renderAudioHead, S, toast } from './app.js';
import { curAudio, saveProps } from './notas.js';

// las de la cabecera `audio:` del .md y del ajuste `audio_defecto` (sin la clave, «guardar»)
const AUDIO_POL = [['borrar', 'Borrar al terminar'], ['3-dias', 'Borrar a los 3 días'], ['15-dias', 'Borrar a los 15 días'],
  ['60-dias', 'Borrar a los 60 días'], ['guardar', 'No borrar']];
const AUDIO_DIAS = { '3-dias': 3, '15-dias': 15, '60-dias': 60 };
const AUDIO_QUEDAN = 'La transcripción, el resumen y las notas se quedan.';
const AUDIO_POL_AYUDA = {
  guardar: 'El audio se queda junto a la transcripción.',
  borrar: 'El audio va a la papelera de Windows cuando la reunión tenga transcripción, resumen y los nombres de quién habla (como mucho, 2 h después de terminar). Los textos se quedan.',
};
Object.entries(AUDIO_DIAS).forEach(([k, n]) => {
  AUDIO_POL_AYUDA[k] = `A los ${n} días de grabarla, el audio va a la papelera de Windows, si ya tiene transcripción y resumen. Los textos se quedan.`;
});
const audioPolTexto = pol => (AUDIO_POL.find(([k]) => k === pol) || [, 'No borrar'])[1];
/* las que entiende este servidor: las que diga /api/config (audio_politicas); uno de antes solo sabe «guardar»,
   «15-dias» y «borrar», y con «3 días» elegido no borraría nunca aunque la página dijera que sí */
const AUDIO_POL_ANTES = ['borrar', '15-dias', 'guardar'];
function audioPoliticas() {
  const sabe = (S.config || {}).audio_politicas;
  const ok = Array.isArray(sabe) && sabe.length ? sabe : AUDIO_POL_ANTES;
  return AUDIO_POL.filter(([k]) => ok.includes(k));
}
// por qué no se ha mandado aún (conservar.debe_borrar en el servidor: a.audio_espera; y lo que sabe la interfaz)
const AUDIO_ESPERA = {
  grabando: 'cuando termine de grabarse', sin_texto: 'cuando esté transcrita',
  a_medias: 'cuando la transcripción llegue hasta el final («Volver a transcribir» la completa)',
  huecos: 'cuando esté transcrita entera: al directo le faltan trozos («Volver a transcribir» la completa)',
  sin_resumen: 'cuando tenga resumen',
  voces: 'cuando se sepa quién habla en toda la reunión («Volver a identificar»)',
  nombres: 'cuando pongas nombre a quién habla',
  ocupada: `cuando ${APP_NAME} termine con ella`, nube: 'cuando OneDrive la tenga en este PC (ahora está solo en línea)',
};
const AUDIO_NO = {
  sin_papelera: 'Esta carpeta no tiene papelera de Windows (una unidad de red o un USB, o la papelera borra al momento): el audio no se borra. Bórralo a mano si quieres. Si cambias qué hacer con el audio, se vuelve a mirar.',
  grande: 'El audio no cabe en la papelera de Windows (Windows lo borraría para siempre): no se borra. Bórralo a mano si quieres. Si cambias qué hacer con el audio, se vuelve a mirar.',
  en_uso: 'No se ha podido mandar el audio a la papelera: está abierto en otro programa (o en el reproductor). Se vuelve a intentar cada pocos minutos.',
  marca_ajena: `Junto al audio hay un archivo «.audio.json» de otro programa: mientras esté, el audio no se borra (${APP_NAME} usa ese nombre). Cámbiale el nombre o muévelo si quieres que se borre.`,
};
const AUDIO_MESES = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic'];

function audioFecha(iso) {  // «30 nov» (y el año si no es este)
  const d = new Date(iso || '');
  if (isNaN(d)) return '';
  return `${d.getDate()} ${AUDIO_MESES[d.getMonth()]}${d.getFullYear() !== new Date().getFullYear() ? ` de ${d.getFullYear()}` : ''}`;
}
function audioPol(a) { const p = a && a.audio_pol; return AUDIO_POL.some(([k]) => k === p) ? p : 'guardar'; }
const audioHora = iso => { const d = new Date(iso || ''); return isNaN(d) ? '' : `${d.getHours()}:${String(d.getMinutes()).padStart(2, '0')}`; };
function audioEspera(a) {
  if (isLive(a) || a.recording) return 'grabando';
  if (jobFor(a.path)) return 'ocupada';
  return a.audio_espera || null;
}
/* qué pasará con el audio, en una frase (null si se guarda y no hay nada que decir) */
function audioDestinoTxt(a) {
  if (a.sin_audio) {
    const f = audioFecha(a.audio_borrado);
    return `El audio está en la papelera de Windows${f ? ` desde el ${f}` : ''}. La transcripción, el resumen y las notas siguen aquí.`;
  }
  const pol = audioPol(a);
  if (pol === 'guardar') return null;
  if (a.audio_no && AUDIO_NO[a.audio_no]) return AUDIO_NO[a.audio_no];
  const esp = audioEspera(a), hasta = a.audio_hasta ? new Date(a.audio_hasta) : null, dias = AUDIO_DIAS[pol];
  if (dias && hasta && hasta > new Date()) {
    const falta = { sin_texto: 'la transcripción', a_medias: 'la transcripción entera', huecos: 'la transcripción entera', sin_resumen: 'resumen', voces: 'quién habla en toda la reunión' }[esp];
    return `El audio irá a la papelera el ${audioFecha(a.audio_hasta)}, ${dias} días después de grabarla${falta ? ` (si para entonces ya tiene ${falta})` : ''}. Los textos se quedan.`;
  }
  // «al terminar» esperando los nombres (punto 13): hasta las 2 h después de terminar (audio_hasta), luego se borra igual
  if (esp === 'nombres' && hasta && hasta > new Date()) return `El audio irá a la papelera cuando pongas nombre a quién habla, o a las ${audioHora(a.audio_hasta)} aunque no lo hagas. Los textos se quedan.`;
  return `El audio irá a la papelera ${(esp && AUDIO_ESPERA[esp]) || 'en unos minutos'}. Los textos se quedan.`;
}
function conservarLineaHtml(a) {
  const t = audioDestinoTxt(a);
  if (!t) return '';
  return `<div class="audio-destino${a.sin_audio ? ' sin' : ''}${a.audio_no ? ' no' : ''}" data-audio-destino>${I.trash}<span>${esc(t)}</span>${a.sin_audio ? '' : ' <button type="button" class="plink" data-act="audio-cambiar">Cambiar</button>'}</div>`;
}
/* la fila de Detalles */
function conservarPropHtml(a) {
  if (a.sin_audio) {
    const f = audioFecha(a.audio_borrado);
    return `<div class="prow"><span class="pk">${I.trash}Audio</span><span class="pv">En la papelera de Windows${f ? ` desde el ${esc(f)}` : ''}</span></div>`;
  }
  const pol = audioPol(a);
  return `<div class="prow"><span class="pk">${I.trash}Audio</span><span class="pv"><select class="pstate" data-prop="audio" aria-label="Qué pasa con el audio de esta reunión">${audioPoliticas().map(([v, l]) => `<option value="${v}"${v === pol ? ' selected' : ''}>${l}</option>`).join('')}</select>
    <span class="muted audio-ayuda">${esc(AUDIO_POL_AYUDA[pol])}</span></span></div>`;
}
/* escuchar una reunión sin audio: se dice una vez y no se intenta */
function audioNoSeOye(a) {
  if (!a || !a.sin_audio) return false;
  toast(esc(audioDestinoTxt(a)) + ' Para oírlo, recupéralo de la papelera.', 'err');
  return true;
}

main.addEventListener('change', async e => {
  if (e.target.dataset?.prop !== 'audio') return;
  const a = curAudio();
  if (!a) return;
  const v = e.target.value, antes = audioPol(a);
  const r = await saveProps(a, { audio: v });
  if (!r) { e.target.value = antes; return; }
  a.audio_pol = (r.props || {}).audio || 'guardar';
  if (AUDIO_DIAS[v] && a.mtime) a.audio_hasta = new Date((a.mtime + AUDIO_DIAS[v] * 86400) * 1000).toISOString();
  const ay = e.target.closest('.pv')?.querySelector('.audio-ayuda');
  if (ay) ay.textContent = AUDIO_POL_AYUDA[a.audio_pol];
  renderAudioHead(a, true);
  toast(v === 'guardar' ? '«No borrar»: el audio de esta reunión se queda' : esc(audioDestinoTxt(a) || ''));
  refreshTree(true);
});
main.addEventListener('click', e => {
  const b = e.target.closest('[data-act="audio-cambiar"]');
  if (!b) return;
  e.preventDefault();
  const det = $('.pdet');
  if (det) det.open = true;
  const sel = $('select[data-prop="audio"]');
  if (sel) { sel.scrollIntoView({ block: 'center' }); sel.focus(); }
});

/* ---------------------------------------------------------------- Ajustes › Al grabar › Audios (punto 13) */
const AUDIO_AJ_NOTA = 'Cada reunión se puede cambiar en la tarjeta de grabar o en su página.';
function conservarReglaHtml() {
  const c = S.config || {};
  if (!('audio_defecto' in c)) return '';  // un servidor de antes, sin el ajuste: nada que enseñar
  const v = AUDIO_POL.some(([k]) => k === c.audio_defecto) ? c.audio_defecto : 'guardar';
  return `<div class="ag-regla ag-arriba"><label for="agAudio">Audios<small class="ag-sub">de las reuniones nuevas</small></label><div>
      <select id="agAudio" aria-describedby="agAudioAyuda" title="${esc(AUDIO_AJ_NOTA)}">${audioPoliticas().map(([k, l]) => `<option value="${k}"${k === v ? ' selected' : ''}>${l}</option>`).join('')}</select>
      <div class="help" id="agAudioAyuda">${esc(AUDIO_POL_AYUDA[v])}</div>
      <div id="agAudioAntes" aria-live="polite"></div></div></div>`;
}
/* Las reuniones que ya tienes no cambian solas (borrar en bloque audios viejos no es lo que se pide al elegir el valor
   de serie): se dice cuántas son y cuánto ocupan, y solo se les aplica si lo confirmas aparte. Se pide siempre al
   servidor (GET /api/conservar/anteriores); «aplicar» lleva el número que se enseñó y, si ya no coincide (409), se
   vuelve a enseñar y a preguntar */
function bindConservarAjustes(d) {
  const sel = $('#agAudio', d), ayuda = $('#agAudioAyuda', d), box = $('#agAudioAntes', d);
  if (!sel || !box) return;
  let pedido = 0;
  const pintar = async () => {
    const pol = sel.value, yo = ++pedido;
    ayuda.textContent = AUDIO_POL_AYUDA[pol] || '';
    box.innerHTML = '';
    if (pol === 'guardar') return;
    let r;
    try { r = await api('/api/conservar/anteriores?pol=' + enc(pol)); } catch { return; }  // sin el dato no se ofrece
    if (yo !== pedido || !document.body.contains(box) || !r || !(r.n > 0)) return;
    box._r = { ...r, pol };
    // una línea (Al grabar tiene que caber en poco más de una pantalla): cuántas, cuánto y el enlace para aplicarlo
    box.innerHTML = `<div class="aud-antes"><span>${r.n === 1 ? '1 reunión anterior' : `${r.n} reuniones anteriores`} con su audio (${fmtSize(r.bytes || 0)}) no cambian.</span>
      <button type="button" class="plink" data-aud-aplicar>Aplicarles también «${esc(audioPolTexto(pol))}»…</button></div>`;
  };
  sel.addEventListener('change', pintar);
  box.addEventListener('click', async e => {
    if (!e.target.closest('[data-aud-aplicar]') || !box._r) return;
    const r = box._r, t = audioPolTexto(r.pol), n = r.n;
    // con «Borrar al terminar» no hay plazo: cuentan las que ya tienen transcripción y resumen
    const fin = r.pol === 'borrar';
    const listas = fin ? ['Todas tienen ya transcripción y resumen', 'tienen ya transcripción y resumen', 'cuando los tengan']
      : ['Todas cumplen ya el plazo', 'cumplen ya el plazo', 'cuando lo cumplan'];
    const cuando = r.ya > 0
      ? `${r.ya === n ? listas[0] : `${r.ya} de ellas (${fmtSize(r.ya_bytes || 0)}) ${listas[1]}`}: irán a la papelera en los próximos minutos${r.ya === n ? '' : `; las demás, ${listas[2]}`}.`
      : fin ? 'Cada una irá a la papelera cuando tenga transcripción y resumen.' : 'Cada una irá a la papelera cuando cumpla el plazo.';
    const lleno = r.papelera_bytes != null && (r.ya_bytes || 0) > r.papelera_bytes
      ? `<div class="notice warn">En la papelera de Windows de ese disco caben ${fmtSize(r.papelera_bytes)}: al llenarse, Windows borra para siempre lo más antiguo que haya en ella.</div>` : '';
    const ok = await ask(`¿Aplicar «${t}» a ${n === 1 ? 'la reunión anterior' : `las ${n} reuniones anteriores`}?`,
      `<p>Sus audios ocupan ${fmtSize(r.bytes || 0)}. ${esc(cuando)} ${AUDIO_QUEDAN} Lo que va a la papelera se puede recuperar desde ella.</p>${lleno}`
      // las que se marcaron «Guardar» en una versión anterior no se distinguen (entonces no quedaba apuntado): se dice,
      // y cómo dejarlas fuera («No borrar» en su página sí queda apuntado y ya no cuentan como anteriores)
      + '<p>Incluye las que marcaste «Guardar» en una versión anterior: entonces no quedaba apuntado. Si alguna debe quedarse, ponle «No borrar» en su página antes de confirmar.</p>',
      `Sí, a ${n === 1 ? 'esa reunión' : `las ${n}`}`);
    if (!ok) return;
    try {
      // corte: el momento en que se contaron (lo da /anteriores). Solo se tocan las reuniones terminadas antes: una que
      // se grabe mientras la confirmación está abierta ya lleva su política y no entra (app_conservar)
      const x = await api('/api/conservar/aplicar', r.corte != null ? { pol: r.pol, n, corte: r.corte } : { pol: r.pol, n });
      const fallos = Array.isArray(x.fallos) ? x.fallos.length : (x.fallos || 0);  // las que no se pudieron cambiar
      toast(`«${esc(t)}» en ${x.n === 1 ? '1 reunión anterior' : `${x.n} reuniones anteriores`}. ${esc(AUDIO_QUEDAN)}`
        + (fallos ? ` <b>${fallos === 1 ? '1 no se ha podido cambiar' : `${fallos} no se han podido cambiar`}</b> (abiertas en otro programa o sin permiso): se quedan como estaban.` : ''), fallos ? 'err' : '');
      refreshTree(true);
      pintar();
    } catch (err) {
      if (err.status === 409) { toast('Ha cambiado el número de reuniones: revísalo y vuelve a confirmar', 'err'); return pintar(); }
      toast(esc(err.message), 'err');
    }
  });
  pintar();
}

export {
  AUDIO_POL, AUDIO_POL_AYUDA, audioNoSeOye, audioPoliticas, bindConservarAjustes, conservarLineaHtml, conservarPropHtml,
  conservarReglaHtml,
};
