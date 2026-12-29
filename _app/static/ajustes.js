/* Ajustes por lo que hace el usuario (07/11/2026): «Al grabar» abre con «Así se graba ahora una
   reunión de [proyecto]», el mismo plan del servidor que la tarjeta de grabar y Ctrl+Alt+R (/api/grabar/plan), con lo
   que se ve (cada cambio se guarda al momento, app.js); debajo, solo las reglas, en una pantalla. «Proyectos» dice la carpeta y el idioma de
   cada proyecto y workstream y si son suyos o heredados. «Calendario y Teams» dice el estado en una frase. */
// orden de arranque: este fichero se evalúa justo después de recibir.js (la cadena, en main.js)
import './recibir.js';
import { $, $$, allAudios, api, APP_NAME, ask, copy, esc, flatFolders, fold, I, LANGS, nfc, openSettings, S, setConfig, toast,
  txtPlatNodo } from './app.js';
import { loadVocab, openVocabEditor } from './notas.js';
import { reunionEstadoHtml, reunionFieldsetHtml } from './reunion.js';
import {
  PERFIL_AUTO, perfilCarpetaTxt, perfilGroups, perfilLangLabel, perfilReglasHtml, perfilVocabOpts,
} from './perfil.js';
import { GR_FILAS, grDevsAviso } from './grabar.js';
import { bindConservarAjustes, conservarReglaHtml } from './conservar.js';

/* ---------------------------------------------------------------- Al grabar */
function ajAlGrabarHtml() {
  const c = S.config || {};
  return `<div class="ag-cab"><h4>Al grabar</h4><div class="help" style="margin-top:2px">Se usa con el botón Grabar, con Ctrl+Alt+R y con el aviso de Teams. <button type="button" class="ag-como-btn" aria-expanded="false" aria-controls="agComo">¿Cómo funciona?</button></div><div class="help" id="agComo" hidden>Lo de arriba sale de tres capas, de más a menos fuerte: lo que cambies para una reunión en la tarjeta de grabar, el proyecto o workstream (<a href="#" data-sec-ir="proyectos">Proyectos</a>) y estas reglas. <b>Español + inglés</b>, <b>Español + portugués</b> e <b>Inglés + portugués</b> detectan el idioma cada pocos segundos, pero solo entre esos dos, y dejan cada frase en su idioma; si una reunión es solo en uno, fijarlo es algo más preciso. El contexto lo recibe Whisper detrás del vocabulario (si no cabe todo, se recorta antes que el vocabulario) y lo tiene en cuenta el resumen.</div></div>
    <div class="ag-plan">
      <div class="ag-plan-h"><span id="agPlanT">Así se graba ahora una reunión<span class="solo-proy"> de</span></span><select id="agProy" class="solo-proy" aria-labelledby="agPlanT" title="El proyecto que quieres comprobar"></select></div>
      <div id="agFilas" aria-live="polite"><div class="gr-cargando">Calculando…</div></div>
    </div>
    <div class="ag-reglas">
      ${perfilReglasHtml()}
      ${'carpeta_por_reunion' in c ? `<div class="ag-regla"><label for="agPorReunion">Una carpeta por reunión</label><div><label class="ag-sw"><input type="checkbox" id="agPorReunion"${c.carpeta_por_reunion !== false ? ' checked' : ''}>fecha y nombre<span class="solo-proy">, dentro de la carpeta del proyecto</span></label></div></div>` : ''}
      <div class="ag-regla"><label for="agMic">Micrófono · audio del PC</label><div class="ag-dos"><select id="agMic" aria-label="Micrófono">${ajDispositivos(null)[0]}</select><select id="agSys" aria-label="Audio del PC">${ajDispositivos(null)[1]}</select><span id="agDevsAviso" class="hidden"></span></div></div>
      ${conservarReglaHtml()}
      <div class="ag-regla"><label for="agDirecto">Texto en directo</label><div><label class="ag-sw"><input type="checkbox" id="agDirecto"${c.rec_directo !== false ? ' checked' : ''}>si el portátil va lento, quítalo: transcribe al terminar</label></div></div>
      <div class="ag-regla"><label for="lMeet">Llamada detectada</label><div><label class="ag-sw"><input type="checkbox" id="lMeet"${c.meeting_detect !== false ? ' checked' : ''}>avisarme si estoy en una llamada y no estoy grabando</label></div></div>
      ${'parar_al_colgar' in c ? `<div class="ag-regla"><label for="agParar">Al colgar</label><div><label class="ag-sw"><input type="checkbox" id="agParar"${c.parar_al_colgar !== false ? ' checked' : ''}>parar la grabación, con 30 s para decir «No terminar»</label></div></div>` : ''}
    </div>`;
}
/* «Ocultar Tenca al compartir pantalla» (window.py), en Calendario y Teams (las reglas de «Al grabar» ya
   llenan una pantalla): se aplica al marcarlo con su propia petición, como «Arrancar con Windows».
   o: /api/config → ocultar_captura ({activado, soportado, motivo, error}). */
function ajOcultarHtml(o) {
  if (!o) return '';
  const no = o.soportado === false, mal = no || !!o.error;
  return `<fieldset><legend>${I.monitor}Al compartir pantalla</legend>
      <label style="display:flex;gap:8px;align-items:center;font-weight:500" id="agOcultarSw"><input type="checkbox" id="agOcultar"${o.activado && !no ? ' checked' : ''}${no ? ' disabled' : ''}> <span>Ocultar ${esc(APP_NAME)} al compartir pantalla <span class="muted" style="font-weight:400">(también su aviso «Grabar»)</span></span></label>
      <div class="help${mal ? ' warn-txt' : ''}" id="agOcultarNota">${esc(ajOcultarAyuda(o))}</div>
    </fieldset>`;
}
function ajOcultarAyuda(o) {
  if (o && o.soportado === false) return o.motivo || 'No se puede en este equipo.';
  if (o && o.error) return `Windows no lo ha aplicado: ${o.error}`;
  return `Quien vea tu pantalla en Teams, Zoom o Meet no ve ${APP_NAME}: ve lo que haya detrás. Tú la sigues viendo. Tampoco sale en tus capturas de pantalla: para enseñar ${APP_NAME} en una demo o hacerle una captura, quítalo (vale al momento).`;
}
function bindAjOcultar(d) {
  const x = $('#agOcultar', d);
  if (!x) return;
  x.onchange = async () => {
    const on = x.checked;
    x.disabled = true;
    d.ajMarca?.(x, 'guardando');
    try {
      const r = await api('/api/ocultar-captura', { activado: on });
      if (S.config) S.config.ocultar_captura = r;
      x.checked = !!r.activado;
      const n = $('#agOcultarNota', d);
      if (n) { n.textContent = ajOcultarAyuda(r); n.classList.toggle('warn-txt', !!r.error || r.soportado === false); }
      if (d.ajMarca) d.ajMarca(x, r.error ? 'err' : 'ok', r.error ? `Windows no lo ha aplicado: ${r.error}` : '');
      else toast(r.error ? esc(`No se ha podido aplicar: ${r.error}`) : r.activado ? `${esc(APP_NAME)} no saldrá al compartir pantalla` : `${esc(APP_NAME)} vuelve a salir al compartir pantalla`, r.error ? 'err' : '');
    } catch (err) { x.checked = !on; if (d.ajMarca) d.ajMarca(x, 'err', err.message, err.detalle); else toast(esc(err.message), 'err'); }
    finally { x.disabled = false; }
  };
}
/* opciones de micrófono y audio del PC con lo guardado elegido (sin la lista de dispositivos: las genéricas) */
function ajDispositivos(devs) {
  const c = S.config || {}, def = list => nfc(((list || []).find(x => x.default) || {}).name || '');
  const o = (v, l, s, t = '') => `<option value="${esc(v)}"${v === s ? ' selected' : ''}${t ? ` title="${esc(t)}"` : ''}>${esc(l)}</option>`;
  const mic = c.rec_mic || 'default', sys = c.rec_sys || 'all';
  // cortos: van dos en una fila («Micrófono · audio del PC»); cuál es ahora el de Windows, al pasar el ratón (title)
  const ahora = list => def(list) ? `ahora: ${def(list)}` : '';
  let m = o('default', 'El de Windows', mic, ahora(devs?.mics))
    + (devs?.mics?.length ? `<optgroup label="Fijar un micrófono">${devs.mics.map(x => o(x.id, nfc(x.name), mic)).join('')}</optgroup>` : '')
    + o('none', 'Sin micrófono', mic);
  let s = o('all', 'Todo lo que suena', sys) + o('default', 'La de Windows', sys, ahora(devs?.outputs))
    + (devs?.outputs?.length ? `<optgroup label="Fijar una salida">${devs.outputs.map(x => o(x.id, nfc(x.name), sys)).join('')}</optgroup>` : '')
    + o('none', 'Sin el audio del PC', sys);
  // un dispositivo guardado que no está en la lista se enseña tal cual, para no cambiarlo sin querer
  if (!['default', 'none'].includes(mic) && !(devs?.mics || []).some(x => x.id === mic)) m += o(mic, 'El elegido, desconectado', mic);
  if (!['all', 'default', 'none'].includes(sys) && !(devs?.outputs || []).some(x => x.id === sys)) s += o(sys, 'La elegida, desconectada', sys);
  return [m, s];
}
/* Las listas de vocabulario, una sola petición por cada vez que se abre Ajustes (Al grabar y Proyectos las piden a la
   vez). loadVocab (notas.js) no falla: deja S.vocabError si no se han podido leer. */
function ajListas(d) {
  return d.ajListas || (d.ajListas = loadVocab(S.config?.language ?? 'es-en'));
}
/* sin las listas no se puede decir qué proyectos hay: una frase con «Probar otra vez» (las vuelve a pedir aquí mismo,
   sin cerrar Ajustes) en vez de «Todavía no hay proyectos» */
function ajListasFalloHtml(extra = '') {
  return `<div class="notice ag-sin-listas">No se han podido leer las listas de vocabulario${extra}. <button class="btn sm" type="button" data-aj-listas-otra>Probar otra vez</button></div>`;
}
/* lo que Al grabar enseña ahora, para el plan de arriba (se pide al cambiar algo, mientras se guarda) */
function ajAlGrabarValores(d) {
  const v = id => $('#' + id, d);
  const out = { language: v('sLang')?.value ?? '', rec_directo: !!v('agDirecto')?.checked };
  if (v('agMic')?.value) out.rec_mic = v('agMic').value;
  if (v('agSys')?.value) out.rec_sys = v('agSys').value;
  const f = v('pfFolder')?.value, voc = v('pfVocab')?.value;
  out.perfil = { context: (v('pfContext')?.value || '').trim() };
  if (f != null && f !== '__pick') out.perfil.folder = f === PERFIL_AUTO ? null : f;
  if (voc != null) out.perfil.vocab = voc === PERFIL_AUTO ? null : voc;
  // lo que se cambia en otras secciones y también cambia el plan: motores (Procesado › Motores), resumir al terminar
  // (el de la opción marcada, como al guardar), vocabulario de las reuniones sin proyecto y una carpeta por reunión
  if (v('lPreset')?.value) out.live_preset = v('lPreset').value;
  if (v('pfPreset')?.value) out.preset = v('pfPreset').value;
  // «Resumir solo al terminar»: la casilla de la opción que tienes (Procesado enseña solo la suya)
  const auto = v('sAutoAg') || v('sAuto');
  if (auto) out.summary = { auto: auto.checked, local: !!v('sAutoLocal')?.checked };
  if (v('sPrompt')) out.prompt = v('sPrompt').value;
  if (v('agPorReunion')) out.carpeta_por_reunion = v('agPorReunion').checked;
  return out;
}
function bindAjAlGrabar(d) {
  bindConservarAjustes(d);  // Audios: lo de las reuniones de antes (conservar.js)
  const proy = $('#agProy', d), box = $('#agFilas', d);
  if (!proy || !box) return;
  let seq = 0, t = null, elegido = false;
  const pintar = plan => {
    const tmp = document.createElement('div');
    // qué pasa con el audio es de cada reunión, sin ajuste fijo: aquí no sale
    tmp.innerHTML = plan.lineas.filter(l => (l.clave !== 'contexto' || l.valor) && l.clave !== 'conservar').map(l => {
      const ir = { proyecto: 'proyectos', workstream: 'proyectos', procesado: 'procesado' }[l.origen];
      const origen = ir ? `<a href="#" class="gr-origen ag-ir" data-sec-ir="${ir}">${esc(l.origen_txt)}</a>` : `<span class="gr-origen">${esc(l.origen_txt)}</span>`;
      // la ruta en una línea (la entera, al pasar el ratón): con la carpeta por reunión puede ser larga
      // y el contexto, también en una línea: está entero justo debajo, en su casilla
      const v = (l.clave === 'carpeta' ? `<code class="gr-ruta usr" title="${esc(l.valor)}">${esc(l.valor)}</code>`
        : l.clave === 'contexto' ? `<b class="gr-ctx usr" title="${esc(l.valor)}">${esc(l.valor)}</b>` : `<b>${esc(l.valor)}</b>`)
        + (l.aviso ? `<span class="gr-aviso">${esc(l.aviso)}</span>` : '');
      const icon = (GR_FILAS.find(([k]) => k === l.clave) || [])[1];
      return `<div class="gr-fila" data-fila="${l.clave}"><span class="gr-ic">${icon ? I[icon] : ''}</span><span class="gr-et">${esc(l.etiqueta)}</span><span class="gr-v">${v}</span>${origen}<span></span></div>`;
    }).join('');
    // solo se cambian las filas que cambian: con aria-live, un lector de pantalla dice lo que ha cambiado, no el plan
    // entero tras cada pausa al escribir. Lo nuevo, con los textos del sistema (en Mac, txtPlat), como lo que ya se ve
    txtPlatNodo(tmp);
    const ant = [...box.children], nue = [...tmp.children];
    if (ant.length !== nue.length || ant.some((x, i) => !x.dataset.fila || x.dataset.fila !== nue[i].dataset.fila)) {
      box.replaceChildren(...nue);
      return;
    }
    nue.forEach((x, i) => { if (ant[i].outerHTML !== x.outerHTML) ant[i].replaceWith(x); });
  };
  const pedir = async (extra = {}) => {
    const n = ++seq;
    try {
      const plan = await api('/api/grabar/plan', { nombre: '', participantes: '', vocab: proy.value, ajustes: ajAlGrabarValores(d), ...extra });
      if (n === seq && document.body.contains(box)) pintar(plan);
      return plan;
    } catch (err) {
      if (n !== seq || !document.body.contains(box)) return null;
      box.innerHTML = `<div class="notice" title="${esc(err.message)}">No se ha podido calcular cómo se grabaría ahora. <button class="btn sm" type="button" data-ag-reintentar>Probar otra vez</button></div>`;
      return null;
    }
  };
  box.addEventListener('click', e => { if (e.target.closest('[data-ag-reintentar]')) pedir(); });
  // «Probar otra vez» de las listas (aquí o en Proyectos): se vuelven a pedir aquí mismo, sin cerrar Ajustes (lo escrito
  // sigue en el formulario); el bloque de las listas y Proyectos se rehacen con ellas
  d.addEventListener('click', e => {
    if (!e.target.closest('[data-aj-listas-otra]')) return;
    e.preventDefault();
    d.ajListas = null;
    ajListas(d).then(() => { d.ajPintarListas?.(); otraVez(); });
  });
  const como = $('.ag-como-btn', d), comoTxt = $('#agComo', d);
  if (como && comoTxt) como.onclick = () => { comoTxt.hidden = !comoTxt.hidden; como.setAttribute('aria-expanded', String(!comoTxt.hidden)); };
  const luego = () => { clearTimeout(t); t = setTimeout(pedir, 250); };
  const listas = () => {
    const sel = proy.value;
    proy.innerHTML = `<option value="">Sin proyecto</option>${(S.vocab || []).map(v => `<option value="${esc(v.id)}">${esc(v.project)} › ${esc(v.name)}</option>`).join('')}`;
    // sin haberlo elegido tú, el primer proyecto (si lo hay): lo normal es querer ver el de un proyecto
    proy.value = elegido && [...proy.options].some(o => o.value === sel) ? sel : (S.vocab?.[0]?.id || '');
  };
  listas();
  proy.onchange = () => { elegido = true; pedir(); };
  // «Proyecto al grabar» fijo: el plan de arriba pasa a ese proyecto, para que se vea lo que cambia (el selector de
  // arriba elige qué plan enseñar y, si no, lo taparía)
  $('#pfVocab', d)?.addEventListener('change', e => {
    const v = e.target.value;
    if (v === PERFIL_AUTO || ![...proy.options].some(o => o.value === v)) return;
    proy.value = v;
    elegido = true;
  });
  // las reglas de abajo cambian el plan de arriba al momento, aunque no se hayan guardado
  ['sLang', 'agMic', 'agSys', 'agDirecto', 'pfFolder', 'pfVocab', 'pfContext', 'agPorReunion', 'lPreset', 'pfPreset',
    'sAuto', 'sAutoAg', 'sAutoLocal', 'sPrompt', 'agAudio'].forEach(id => {
    const el = $('#' + id, d);
    if (el) { el.addEventListener('change', luego); el.addEventListener('input', luego); }
  });
  // micrófono y audio del PC: los de Ajustes (lo de una reunión se cambia en su tarjeta). Con la lista de
  // dispositivos, sin cambiar lo elegido (ni lo que ya hayas tocado)
  const c = S.config || {}, mic = $('#agMic', d), sys = $('#agSys', d);
  const titulo = s => {  // el texto entero y, con el de Windows, cuál es ahora
    const x = s.options[s.selectedIndex];
    s.title = [x?.textContent, x?.title].filter(Boolean).join(' · ');
  };
  mic.addEventListener('change', () => titulo(mic));
  sys.addEventListener('change', () => titulo(sys));
  titulo(mic); titulo(sys);
  api('/api/rec/devices').then(r => {
    if (!document.body.contains(mic)) return;
    const [m, s] = ajDispositivos(r);
    const vm = mic.value, vs = sys.value, antes = [mic.value, sys.value];
    mic.innerHTML = m; sys.innerHTML = s;
    if ([...mic.options].some(x => x.value === vm)) mic.value = vm;
    if ([...sys.options].some(x => x.value === vs)) sys.value = vs;
    titulo(mic); titulo(sys);
    // si ha cambiado lo que se ve, que lo sepan el plan de arriba y el guardado (app.js)
    if (mic.value !== antes[0]) mic.dispatchEvent(new Event('change', { bubbles: true }));
    if (sys.value !== antes[1]) sys.dispatchEvent(new Event('change', { bubbles: true }));
  }).catch(err => {
    const av = $('#agDevsAviso', d);
    if (!av || !document.body.contains(av)) return;
    av.outerHTML = grDevsAviso(err.message).replace('<span ', '<span id="agDevsAviso" ');  // en una línea
  });
  // al volver a Al grabar (quizá tras guardar algo en Proyectos), otra vez; y cuando cambian las listas
  d.addEventListener('click', e => { if (e.target.closest('.aj-nav [data-sec="algrabar"], [data-sec-ir="algrabar"]')) pedir(); });
  // las listas pueden llegar (o cambiar) después de abrir Ajustes: el plan se pide otra vez solo si cambia el selector.
  // «Proyecto al grabar» también se rehace, con lo elegido (guardado o no) y, si no está, dicho
  const otraVez = () => {
    if (!document.body.contains(proy)) return;
    const antes = [...proy.options].map(o => o.value).join('|') + '#' + proy.value;
    listas();
    const pv = $('#pfVocab', d);
    // con las listas ya aquí, con lo que había (lo guardado o lo que has elegido)
    if (pv) pv.innerHTML = perfilVocabOpts(pv.value);
    // el de Al grabar (el bloque de las listas y Proyectos ponen el suyo: con ese, este no salía)
    const av = $('[data-secc="algrabar"] .ag-sin-listas', d);
    // aquí, en una línea (Al grabar tiene que caber en una pantalla); en Proyectos y en las listas, con su recuadro
    if (S.vocabError && !S.vocab?.length && !av) $('.ag-plan', d)?.insertAdjacentHTML('afterend', '<div class="ag-sin-listas help" style="margin-top:4px"><span class="warn-txt">No se han podido leer las listas de vocabulario: solo se puede comprobar «Sin proyecto».</span> <a href="#" data-aj-listas-otra>Probar otra vez</a></div>');
    else if (av && !S.vocabError) av.remove();
    if ([...proy.options].map(o => o.value).join('|') + '#' + proy.value !== antes) pedir();
  };
  d.ajListasCambiadas = otraVez;
  d.ajPlanPedir = () => pedir();
  ajListas(d).then(otraVez);
  // el primero, con la carpeta de cada proyecto: Proyectos la toma de aquí al abrir (una petición menos)
  d.ajPrimerPlan = pedir({ proyectos: true });
}

/* ---------------------------------------------------------------- Proyectos: carpeta e idioma de cada uno */
/* «Mostrar proyectos y destinos» (mostrar_proyectos; app.js verProyectos lo aplica con html.sin-proy): encendido, todo
   como siempre; apagado, la tabla, «Copias en otras carpetas» y los proyectos de la tarjeta de grabar, de Hoy y de cada
   reunión se esconden. Se guarda al cambiar (AJ_GUARDA) */
function ajProyectosHtml() {
  const on = !document.documentElement.classList.contains('sin-proy');
  return `<div class="ag-cab"><h4>Proyectos y workstreams</h4>
    <label class="aj-mostrar-proy"><input type="checkbox" id="ajMostrarProy"${on ? ' checked' : ''}> <span>Mostrar proyectos y destinos</span></label>
    <div class="help">Un proyecto agrupa sus reuniones con su carpeta, su idioma y su vocabulario, repartido en workstreams. Los destinos son las copias de cada reunión en otras carpetas, como OneDrive o SharePoint. Si no los usas, apágalo y ${esc(APP_NAME)} se queda en lo básico: grabar, transcribir y resumir. Apagado solo los esconde: lo que ya tengas sigue funcionando.</div>
    <div class="help solo-proy" style="margin-top:8px">La carpeta y el idioma con los que se graba cada uno. En negro, lo asignado a ese proyecto o workstream; en gris, lo heredado (el workstream usa lo del proyecto, y el proyecto, su carpeta y el idioma de <a href="#" data-sec-ir="algrabar">Al grabar</a>).</div></div>
    <div id="pjTabla" class="solo-proy"><div class="gr-cargando">Cargando…</div></div>`;
}
/* la carpeta de un proyecto que no tiene una asignada, en palabras (car: /api/grabar/plan con proyectos) */
function ajCarpetaHeredada(x) {
  if (!x) return 'sin asignar';
  if (x.origen === 'proyecto') return 'su carpeta';
  if (x.origen === 'ultima') return 'la última usada';
  return x.rel ? 'la de Al grabar' : `la carpeta de ${APP_NAME}`;
}
/* car: {proyectos: {p: {rel, ruta, origen, texto, sin_asignar}}, workstreams: {id: {...}}}, del mismo cálculo que la
   tarjeta de grabar; null mientras llega, false si no se ha podido calcular. idioma0: el de Al grabar, guardado o no */
function ajProyectosTabla(car, idioma0) {
  const c = S.config || {}, pl = c.project_langs || {}, wl = c.workstream_langs || {}, wf = c.workstream_folders || {};
  // con la rama de carpetas, project_folders llega resuelta (con la del árbol) y las asignadas van aparte
  const asig = c.project_folders_asignadas || c.project_folders || {};
  const grupos = perfilGroups(S.vocab || []);
  if (!grupos.length && S.vocabError) return ajListasFalloHtml(', así que aquí no salen tus proyectos');
  if (!grupos.length) {
    const conectar = ' o conecta la carpeta donde ya tienes tus listas';
    return `<div class="help" style="margin-top:0">Todavía no hay proyectos. Crea uno con «Nuevo proyecto» en <a href="#" data-sec-ir="vocabulario">Vocabulario</a>${conectar}: cada proyecto tiene sus workstreams, y cada workstream, su lista de nombres y siglas.</div>`;
  }
  const lang = code => esc(perfilLangLabel(code));
  const ruta = x => `<code class="usr" title="${esc(x.ruta)}">${esc(x.ruta)}</code>`;
  const perdida = '<span class="warn-txt">La asignada ya no se encuentra</span> · ';
  const sinCalculo = '<span class="warn-txt">No se ha podido calcular</span>';
  const carpeta = p => {
    const x = car?.proyectos?.[p];
    if (car === false) return sinCalculo;
    if (!x) return '<span class="pj-her">…</span>';
    if (p in asig && x.rel === asig[p]) return ruta(x);
    return `${p in asig ? perdida : ''}<span class="pj-her">${esc(ajCarpetaHeredada(x))} · ${ruta(x)}</span>`;
  };
  const carpetaW = id => {
    const x = car?.workstreams?.[id];
    if (car === false) return sinCalculo;
    if (x && x.origen === 'workstream') return ruta(x);
    return `${id in wf ? perdida : ''}<span class="pj-her">la del proyecto</span>`;
  };
  const filas = grupos.map(([p, vs]) => {
    const cab = `<tr class="pj-p" data-pj="${esc(p)}"><td class="usr" title="${esc(p)}"><b>${esc(p)}</b></td>
      <td>${carpeta(p)}</td>
      <td>${p in pl ? lang(pl[p]) : `<span class="pj-her">el de Al grabar · ${lang(idioma0)}</span>`}</td>
      <td><button class="btn ghost sm" type="button" data-pj-editar="${esc(p)}" aria-label="Editar ${esc(p)}">Editar</button></td></tr>`;
    // (14/11/2026) el nombre se recorta con «…» y entero al pasar el ratón: «› Infraestructura · 2 términos» se montaba
    // sobre la columna de al lado
    return cab + vs.map(v => `<tr class="pj-w" data-pjw="${esc(v.id)}"><td class="usr" title="${esc(v.name)} · ${v.terms} ${v.terms === 1 ? 'término' : 'términos'}"><span class="pj-nom">› ${esc(v.name)}</span> <span class="muted">· ${v.terms} ${v.terms === 1 ? 'término' : 'términos'}</span></td>
      <td>${carpetaW(v.id)}</td>
      <td>${v.id in wl ? lang(wl[v.id]) : `<span class="pj-her">el del proyecto · ${lang(pl[p] ?? idioma0)}</span>`}</td>
      <td><button class="btn ghost sm" type="button" data-pjw-editar="${esc(v.id)}" aria-label="Editar ${esc(p)} › ${esc(v.name)}">Editar</button></td></tr>`).join('');
  }).join('');
  const aviso = car === false ? `<div class="notice" style="margin-top:10px">No se ha podido calcular la carpeta de cada proyecto. <button class="btn sm" type="button" data-pj-reintentar>Probar otra vez</button></div>` : '';
  // anchos fijos: al editar una fila la tabla no salta y los desplegables no se cortan más de la cuenta
  return `${aviso}<div class="pj-scroll"><table class="vtable pj-tabla"><colgroup><col style="width:28%"><col style="width:32%"><col style="width:26%"><col style="width:14%"></colgroup><thead><tr><th>Proyecto › workstream</th><th>Carpeta principal</th><th>Idioma</th><th></th></tr></thead><tbody>${filas}</tbody></table></div>`;
}
/* opciones de carpeta de una fila: la heredada primero y la asignada aunque ya no exista (para no perderla en silencio) */
function ajCarpetaOpts(sel, heredadaTxt) {
  const falta = sel !== PERFIL_AUTO && S.folders.size > 0 && !S.folders.has(sel);  // sin árbol aún, no se sabe
  // con la ruta entera («Alfa › Reuniones»): cerrado, el desplegable solo enseña la opción elegida, y «Reuniones» a
  // secas no decía de qué proyecto era
  const ruta = f => f.path ? perfilCarpetaTxt(f.path, ' › ') : f.name;
  return `<option value="${PERFIL_AUTO}"${sel === PERFIL_AUTO ? ' selected' : ''}>${esc(heredadaTxt)}</option>`
    + (falta ? `<option class="usr" value="${esc(sel)}" selected>${esc(perfilCarpetaTxt(sel))} (no se encuentra)</option>` : '')
    + flatFolders().filter(f => fold(f.name) !== 'vocabulario')
      .map(f => `<option value="${esc(f.path)}"${!falta && f.path === sel ? ' selected' : ''}>${esc(ruta(f))}</option>`).join('');
}
function bindAjProyectos(d) {
  const box = $('#pjTabla', d);
  if (!box) return;
  let car = null, seq = 0;
  const idioma0 = () => $('#sLang', d)?.value ?? S.config.language;
  const dibujar = () => { if (document.body.contains(box)) box.innerHTML = ajProyectosTabla(car, idioma0()); };
  // las carpetas, del servidor (el mismo cálculo que la tarjeta, con lo escrito en Al grabar aunque no se haya guardado)
  const pintar = async () => {
    const n = ++seq;
    try {
      const p = await api('/api/grabar/plan', { nombre: '', participantes: '', vocab: '', proyectos: true, ajustes: ajAlGrabarValores(d) });
      if (n === seq) car = p.carpetas || false;
    } catch { if (n === seq) car = false; }
    if (n === seq && !box.querySelector('.pj-ed')) dibujar();  // una fila a medio editar no se pisa
  };
  // al abrir, la carpeta de cada proyecto llega con el primer plan de Al grabar; si no, se pide
  Promise.all([ajListas(d), d.ajPrimerPlan]).then(([, p]) => {
    if (seq === 0 && p?.carpetas) { car = p.carpetas; dibujar(); } else if (seq === 0) pintar();
  });
  // al volver a Proyectos (quizá con otra carpeta en Al grabar), otra vez
  d.addEventListener('click', e => { if (e.target.closest('.aj-nav [data-sec="proyectos"], [data-sec-ir="proyectos"]')) pintar(); });
  // cuando cambian las listas (una carpeta de listas conectada o quitada, rama vocab-carpeta), la tabla y el plan
  const sv = $('#sVocab', d);
  // sin poder leer las listas, el bloque diría «Todavía no hay listas»: lo dice tal cual, con «Probar otra vez»
  const sinListas = () => {
    if (!S.vocabError || S.vocab?.length || $('.ag-sin-listas', sv) || sv.textContent.trim() === 'Cargando…') return false;
    sv.insertAdjacentHTML('afterbegin', ajListasFalloHtml());
    [...sv.children].find(x => x.textContent.startsWith('Todavía no hay listas'))?.classList.add('hidden');
    return true;
  };
  if (sv && typeof MutationObserver === 'function') {
    let t = null, primera = true;  // el primer pintado del bloque (al abrir) no es un cambio: ya se pide arriba
    const obs = new MutationObserver(() => {
      if (sinListas()) obs.takeRecords();  // lo que se acaba de poner no es un cambio de las listas
      if (primera) { primera = false; return; }
      clearTimeout(t);
      t = setTimeout(() => { pintar(); d.ajListasCambiadas?.(); }, 150);
    });
    obs.observe(sv, { childList: true });
  }
  // cada cambio de una fila se guarda al momento, con su propia petición (la carpeta y el idioma de cada proyecto)
  const guardarCampo = async (tr, sel) => {
    const est = $('.pj-estado', tr), valor = sel.value === PERFIL_AUTO ? null : sel.value, carpeta = sel.matches('[data-pj-f]');
    const cuerpo = { clave: carpeta ? 'carpeta' : 'idioma', alcance: tr.dataset.alcance, vocab: tr.dataset.vocab, valor };
    const hechos = tr.hechos || (tr.hechos = new Set());  // lo guardado en esta fila, por campo
    est.textContent = 'Guardando…';
    try {
      await api('/api/grabar/recordar', cuerpo);
      setConfig(await api('/api/config'));
      sel.dataset.ini = sel.value;
      hechos.add(carpeta ? 'Carpeta guardada' : 'Idioma guardado');
      est.textContent = [...hechos].join(' · ');
      pintar();
      d.ajPlanPedir?.();
    } catch (err) {
      sel.value = sel.dataset.ini;
      est.innerHTML = `<span class="warn-txt">${esc(err.message)}</span>`;
      // la fila ya se ha cerrado (o se ha abierto otra): que no se pierda en silencio
      if (!document.body.contains(est)) toast(`No se ha guardado ${carpeta ? 'la carpeta' : 'el idioma'} de ${esc(tr.dataset.nom || '')}: ${esc(err.message)}`, 'err');
    }
  };
  // un temporizador por desplegable: con el teclado, cada flecha es un «change» y se guarda el último; dos campos (o
  // dos filas) seguidos no se pisan. Lo pendiente se guarda ya al cerrar la fila o al abrir otra
  const pendientes = new Map();
  const guardarYa = () => {
    const van = [...pendientes].map(([sel, t]) => { clearTimeout(t); return guardarCampo(sel.closest('tr'), sel); });
    pendientes.clear();
    return Promise.all(van);
  };
  box.addEventListener('change', e => {
    const sel = e.target.closest('[data-pj-f], [data-pj-l]');
    if (!sel) return;
    clearTimeout(pendientes.get(sel));
    pendientes.delete(sel);
    if (sel.value === sel.dataset.ini) return;
    pendientes.set(sel, setTimeout(() => { pendientes.delete(sel); guardarCampo(sel.closest('tr'), sel); }, 300));
  });
  const cerrar = async tr => {
    const id = tr.dataset.alcance === 'proyecto' ? `[data-pj-editar="${CSS.escape(tr.dataset.pj)}"]` : `[data-pjw-editar="${CSS.escape(tr.dataset.vocab)}"]`;
    await guardarYa();  // la fila cerrada ya enseña lo guardado
    dibujar();
    $(id, box)?.focus();
  };
  box.addEventListener('click', async e => {
    const pe = e.target.closest('[data-pj-editar]'), we = e.target.closest('[data-pjw-editar]');
    if (e.target.closest('[data-pj-reintentar]')) return pintar();
    const listo = e.target.closest('[data-pj-no]');
    if (listo) return cerrar(listo.closest('tr'));
    if (e.target.closest('[data-pj-lista]')) {
      const v = (S.vocab || []).find(x => x.id === e.target.closest('[data-pj-lista]').dataset.pjLista);
      // editar la lista sale de Ajustes: antes, lo que quede por guardar se guarda (app.js)
      if (v && await d.ajAntesDeSalir?.() !== false) openVocabEditor(v, openSettings);
      return;
    }
    if (!pe && !we) return;
    await guardarYa();  // lo que quedara de otra fila
    dibujar();
    const c = S.config, langs = (sel, her) => `<option value="${PERFIL_AUTO}"${sel == null ? ' selected' : ''}>${esc(her)}</option>`
      + LANGS.map(([v, t]) => `<option value="${v}"${v === sel ? ' selected' : ''}>${esc(t)}</option>`).join('');
    const acc = extra => `<td class="pj-acc">${extra}<button class="btn sm" type="button" data-pj-no>Listo</button><span class="pj-estado" aria-live="polite"></span></td>`;
    let tr;
    if (pe) {
      const p = pe.dataset.pjEditar, v = (S.vocab || []).find(x => x.project === p);
      const asig = c.project_folders_asignadas || c.project_folders || {}, fsel = asig[p] ?? PERFIL_AUTO, lsel = c.project_langs?.[p];
      // sin asignar: cuál quedaría (sin el cálculo, solo «Sin asignar»)
      const sa = car?.proyectos?.[p]?.sin_asignar, sinTxt = sa ? `Sin asignar (${ajCarpetaHeredada(sa)}: ${sa.ruta})` : 'Sin asignar';
      tr = $(`tr[data-pj="${CSS.escape(p)}"]`, box);
      tr.outerHTML = `<tr class="pj-ed" data-pj="${esc(p)}" data-vocab="${esc(v?.id || '')}" data-alcance="proyecto" data-nom="${esc(p)}"><td><b class="usr">${esc(p)}</b></td>
        <td><select data-pj-f data-ini="${esc(fsel)}" title="Dónde se guardan las reuniones de ${esc(p)}" aria-label="Carpeta principal de ${esc(p)}">${ajCarpetaOpts(fsel, sinTxt)}</select></td>
        <td><select data-pj-l data-ini="${esc(lsel ?? PERFIL_AUTO)}" aria-label="Idioma de ${esc(p)}">${langs(lsel, `El de Al grabar · ${perfilLangLabel(idioma0())}`)}</select></td>
        ${acc('')}</tr>`;
      tr = $(`tr.pj-ed[data-pj="${CSS.escape(p)}"]`, box);
    } else {
      const id = we.dataset.pjwEditar, v = (S.vocab || []).find(x => x.id === id);
      const lsel = c.workstream_langs?.[id], pl = c.project_langs?.[v?.project], fsel = c.workstream_folders?.[id] ?? PERFIL_AUTO;
      const delP = car?.proyectos?.[v?.project], nom = `${v?.project || ''} › ${v?.name || ''}`;
      tr = $(`tr[data-pjw="${CSS.escape(id)}"]`, box);
      tr.outerHTML = `<tr class="pj-ed" data-vocab="${esc(id)}" data-alcance="workstream" data-nom="${esc(nom)}"><td>› <span class="usr">${esc(v?.name || '')}</span><div style="margin-top:6px"><button class="btn ghost sm" type="button" data-pj-lista="${esc(id)}">${I.edit}Editar la lista</button></div></td>
        <td><select data-pj-f data-ini="${esc(fsel)}" title="Dónde se guardan las reuniones de ${esc(nom)}" aria-label="Carpeta principal de ${esc(nom)}">${ajCarpetaOpts(fsel, `La del proyecto${delP ? ` (${delP.ruta})` : ''}`)}</select></td>
        <td><select data-pj-l data-ini="${esc(lsel ?? PERFIL_AUTO)}" aria-label="Idioma de ${esc(nom)}">${langs(lsel, `El del proyecto · ${perfilLangLabel(pl ?? idioma0())}`)}</select></td>
        ${acc('')}</tr>`;
      tr = $(`tr.pj-ed[data-vocab="${CSS.escape(id)}"]`, box);
    }
    $('select', tr)?.focus();  // con el teclado, se sigue en la fila
  });
}

/* ---------------------------------------------------------------- Calendario y Teams: el estado en una frase */
/* Teams y Outlook, una fila cada uno, y Outlook una sola vez. La casilla de reunion.js se
   queda en el DOM pero no se enseña: «Activar» y «Desactivar» van en la fila y guardan al momento. La frase es su
   #rnEstado (GET /api/calendario/estado). */
function ajCalendarioHtml() {
  return `<div class="ag-cab"><h4>Calendario y Teams</h4><div class="help" style="margin-top:2px">De dónde saca ${esc(APP_NAME)} el nombre de la reunión. Sin calendario también funciona: el nombre sale de Teams o de tus reuniones recientes.</div></div>
    <div class="ct-filas">
      <div class="ct-fila"><span class="ct-n">${I.phone}Teams</span><span class="ct-estado" id="ctTeamsEstado">…</span><span class="ct-frase" id="ctTeamsFrase"></span><span class="ct-acc"></span></div>
      <div class="ct-fila hidden" id="ctOutFila"><span class="ct-n">${I.calendar}Outlook</span><span class="ct-estado" id="ctOutEstado"></span><span class="ct-frase" id="ctOutFrase"></span><span class="ct-acc" id="ctOutAcc"></span></div>
    </div>
    ${reunionFieldsetHtml()}
    ${ajOcultarHtml((S.config || {}).ocultar_captura)}`;
}
function bindAjCalendario(d) {
  bindAjOcultar(d);
  const te = $('#ctTeamsEstado', d), tf = $('#ctTeamsFrase', d);
  if (!te) return;
  const chip = (el, cls, txt) => { el.textContent = txt; el.className = 'ct-estado ' + cls; };
  const fueraWin = S.config?.hotkey?.error === 'el atajo global solo existe en Windows' || !/win/i.test(navigator.platform || '');
  if (fueraWin) {
    chip(te, 'aviso', 'Solo en Windows');
    tf.textContent = 'Lee el título de la ventana de la reunión de Teams en Windows.';
  } else {
    chip(te, 'ok', 'Funciona');
    tf.textContent = 'Lee el título de la reunión en curso. No hace falta nada.';
    // solo Teams: sin despertar a Outlook (por COM, hasta 8 s) cada vez que se abre Ajustes
    api('/api/reunion/actual?outlook=0').then(r => {
      if (r?.teams?.title && document.body.contains(tf)) tf.innerHTML = `Ahora: <b>${esc(r.teams.title)}</b>. No hace falta nada.`;
    }).catch(() => { });
  }
  // el aviso flotante depende de «Llamada detectada» (Al grabar), que es el interruptor general: sin él, no sale
  const meet = $('#lMeet', d), aviso = $('#rnAviso', d);
  if (meet && aviso) {
    const atar = () => { aviso.disabled = !meet.checked; aviso.closest('label')?.classList.toggle('ct-off', !meet.checked); };
    meet.addEventListener('change', atar);
    atar();
  }
  // la ayuda larga («¿Cómo funciona?») explica Teams y Outlook: bajo sus filas, no bajo el aviso de llamada
  const como = $('[data-secc="calendario"] fieldset details.ag-como', d);
  if (como) $('.ct-filas', d)?.after(como);
  const fila = $('#ctOutFila', d), oe = $('#ctOutEstado', d), of = $('#ctOutFrase', d), oa = $('#ctOutAcc', d);
  const casilla = $('#rnOutlook', d), probar = $('#rnProbar', d)?.closest('.row'), est = $('#rnEstado', d);
  if (!fila || !casilla) return;
  casilla.closest('label')?.classList.add('hidden');
  of.innerHTML = '<span></span>';
  const frase = of.firstChild;
  if (est) { est.style.marginTop = '0'; of.append(est); }
  if (probar) { probar.style.marginTop = '6px'; of.append(probar); }  // «Probar» es de Outlook: en su fila
  fila.classList.remove('hidden');
  // con su nombre entero para un lector de pantalla: «Activar» a secas no dice qué activa
  const boton = (on, txt, off = false) => `<button class="btn sm" type="button" data-ct-outlook="${on ? '1' : '0'}" aria-label="${txt} el calendario de Outlook"${off ? ' disabled' : ''}>${txt}</button>`;
  if (est) {
    // «Activar» y «Desactivar» guardan al momento (/api/calendario/activar): la casilla no se guarda por su cuenta
    const pintar = () => {
      const on = casilla.checked, activar = $('[data-rn-accion="activar"]', est);
      activar?.classList.add('hidden');  // el suyo, en la columna de la derecha, como «Desactivar»
      const soloWin = fueraWin && !on && !activar;  // fuera de Windows el servidor no ofrece nada
      // activado, el color es el de su estado: verde si conecta, aviso si la frase dice que no (falta pywin32…)
      const tono = $('span[style*="--ok"]', est) ? 'ok' : $('span[style*="--warn"], span[style*="--err"]', est) ? 'aviso' : '';
      chip(oe, on ? tono : soloWin ? 'aviso' : '', on ? 'Activado' : soloWin ? 'Solo en Windows' : 'Apagado');
      // «Probar» ya está en la frase cuando es lo que toca (Outlook cerrado): no dos veces (su resultado, sí). Fuera
      // de Windows no hay nada que probar
      $('#rnProbar', d)?.classList.toggle('hidden', soloWin || !!$('[data-rn-accion="probar"]', est));
      // mientras reunion.js activa, su botón está desactivado: el de aquí, igual
      const nuevo = on ? boton(false, 'Desactivar') : activar ? boton(true, 'Activar', activar.disabled) : '';
      if (oa.innerHTML === nuevo) return;
      // con el teclado, el foco no se pierde: si el botón nuevo está desactivado (activando), se espera al siguiente
      const foco = oa.contains(document.activeElement) || oa.dataset.foco;
      oa.innerHTML = nuevo;
      if (!foco) return;
      const b = $('[data-ct-outlook]', oa), destino = b ? (b.disabled ? null : b) : ($('#rnProbar:not(.hidden)', d) || $('.aj-nav [data-sec="calendario"]', d));
      if (destino) { destino.focus(); delete oa.dataset.foco; } else oa.dataset.foco = '1';
    };
    new MutationObserver(pintar).observe(est, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled'] });
    pintar();
    oa.addEventListener('click', async e => {
      const b = e.target.closest('[data-ct-outlook]');
      if (!b) return;
      if (document.activeElement === b) oa.dataset.foco = '1';
      if (b.dataset.ctOutlook === '1') return $('[data-rn-accion="activar"]', est)?.click();  // lo hace reunion.js
      b.disabled = true;
      try {
        const r = await api('/api/calendario/activar', { activar: false });
        casilla.checked = false;
        if (S.config) S.config.outlook_on = false;
        est.innerHTML = reunionEstadoHtml(r);  // y pintar(), al verlo
      } catch (err) { b.disabled = false; toast(esc(err.message), 'err'); }
    });
    return;
  }
}

/* ---------------------------------------------------------------- Asistentes de IA (MCP)
   Ajustes › Avanzado (mcp_tenca.py): apagado de serie. Encendido, enseña lo que hay que pegar en Claude Desktop y en
   Claude Code, las carpetas que no verán y los últimos accesos. Se guarda al marcar, con su propia petición
   (/api/mcp), como «Ocultar al compartir pantalla». m: /api/config → mcp. */
function ajMcpHtml() {
  const m = (S.config || {}).mcp;
  if (!m) return '';
  return `<fieldset id="mcpSet"><legend>${I.link}Asistentes de IA (MCP)</legend>
      <label class="ag-sw" id="mcpSw"><input type="checkbox" id="mcpOn"${m.activado ? ' checked' : ''}> <span>Dejar que Claude y otras apps con MCP lean mis reuniones <span class="muted">· solo lectura</span></span></label>
      <div class="help">La app de IA que conectes podrá listar, buscar y leer tus reuniones: transcripción, resumen y notas. No puede cambiar ni borrar nada, ni oír el audio, y los participantes sin confirmar no salen. <b>Ojo:</b> lo que lea se lo manda a su modelo, normalmente en la nube, igual que si lo pegaras tú en el chat. Apágalo y deja de leer al momento.</div>
      <div id="mcpDetalle"${m.activado ? '' : ' hidden'}>${ajMcpDetalleHtml(m)}</div>
    </fieldset>`;
}
function ajMcpDetalleHtml(m) {
  const excl = new Set(m.excluidas || []);
  const tops = (S.tree?.folders || []).map(f => ({ path: f.path, name: (f.linked ? '🔗 ' : '') + nfc(f.name) }));
  // las excluidas que no son de primer nivel; si ya no están (renombrada o borrada fuera de Tenca), se dice
  const hay = new Set(flatFolders().map(f => f.path));
  // (la de una carpeta que ya no está vinculada no se enseña: el servidor la conserva)
  const sueltas = [...excl].filter(p => !tops.some(t => t.path === p) && (!p.startsWith(':') || tops.some(t => p.startsWith(t.path + '/'))))
    .map(p => ({ path: p, name: nfc(p), nota: S.tree && !hay.has(p) ? ' (ya no está)' : '' }));
  const nuevas = ajMcpNuevas(m, excl);
  const carpetas = [...tops, ...sueltas, ...nuevas.filter(p => !tops.some(t => t.path === p)).map(p => ({ path: p, name: nfc(p) }))];
  for (const c of carpetas) if (nuevas.includes(c.path)) c.nota = ' (nueva)';
  return `<div id="mcpFalta">${ajMcpFaltaHtml(m)}</div>
      <div class="mcp-t">Claude Desktop</div>
      <div class="help" style="margin-top:2px">En los ajustes de Claude Desktop (los de la app, no los de tu cuenta): Settings… › Developer › Edit Config, que abre <code>claude_desktop_config.json</code> (suele estar en <code>${esc(m.config_desktop)}</code>). Pega esto; si ya tienes otros servidores, añade solo «${esc(APP_NAME.toLowerCase())}» dentro de «mcpServers». Después, cierra Claude Desktop del todo y vuelve a abrirlo.</div>
      <pre class="mcp-bloque">${esc(m.claude_desktop)}</pre>
      <div class="row"><button class="btn sm" type="button" data-mcp-copiar="claude_desktop">${I.clipboard}Copiar</button></div>
      <div class="mcp-t">Claude Code</div>
      <div class="help" style="margin-top:2px">En una terminal (vale para todas tus carpetas):</div>
      <pre class="mcp-bloque">${esc(m.claude_code)}</pre>
      <div class="row"><button class="btn sm" type="button" data-mcp-copiar="claude_code">${I.clipboard}Copiar</button></div>
      <div class="help">¿Otra app con MCP? Es un servidor «stdio»: el programa y los argumentos son los de «command» y «args» de arriba.</div>
      <div class="mcp-t">Carpetas que no ven</div>
      ${carpetas.length ? `<div class="mcp-excl">${carpetas.map(c => `<label class="ag-sw"><input type="checkbox" data-mcp-excl="${esc(c.path)}"${excl.has(c.path) ? ' checked' : ''}><span><span class="usr">${esc(c.name)}</span>${c.nota || ''}</span></label>`).join('')}</div>` : '<div class="help" style="margin-top:2px">Todavía no hay carpetas.</div>'}
      <div class="help">Lo que esté en una carpeta marcada (y en las de dentro) no sale en ninguna lista ni búsqueda.</div>
      <div class="mcp-t">Últimos accesos</div>
      <div id="mcpAcc">${ajMcpAccHtml(m)}</div>`;
}
/* falta una excluida: los asistentes solo ven lo que ya veían (mcp_tenca.py). Se dice, y se confirma aquí */
function ajMcpFaltaHtml(m) {
  const f = m.faltan || [];
  if (!f.length) return '';
  const una = f.length === 1;
  return `<div class="notice">${f.map(x => `«<span class="usr">${esc(nfc(x.nombre))}</span>»`).join(', ')} ya no ${una ? 'es la carpeta que marcaste' : 'son las carpetas que marcaste'} en «Carpetas que no ven»: puede que ${una ? 'esté' : 'estén'} con otro nombre, en otro sitio o en un disco sin conectar. Por si acaso, los asistentes no ven ninguna reunión nueva hasta que lo revises. Si la renombraste o la moviste, marca la nueva más abajo antes de pulsar el botón. Si es un disco sin conectar, seguirá sin verse cuando vuelva.
      <div class="row" style="margin-top:6px"><button class="btn sm" type="button" data-mcp-revisado>Ya está revisado</button></div></div>`;
}
/* las carpetas con reuniones que los asistentes aún no ven, por la más alta que es nueva */
function ajMcpNuevas(m, excl) {
  if (!(m.faltan || []).length) return [];
  const prefijos = p => p.split('/').map((_, i, t) => t.slice(0, i + 1).join('/'));
  const vistas = new Set((m.conocidas || []).flatMap(prefijos)), out = new Set();
  for (const a of allAudios()) {
    const ps = prefijos(a.folder || '');
    if (ps.some(p => excl.has(p))) continue;
    const nueva = ps.find(p => p && !vistas.has(p));
    if (nueva) out.add(nueva);
  }
  return [...out];
}
function ajMcpAccHtml(m) {
  const fecha = t => String(t || '').replace('T', ' ').slice(0, 16);
  const acc = (m.ultimos || []).map(a => `<li>${esc(fecha(a.t))} · ${esc(a.cliente || 'una app')} · ${esc(a.herramienta || '')}${a.reunion ? ` · <span class="muted">${esc(nfc(a.reunion))}</span>` : ''}${a.ok === false ? ' · <span class="warn-txt">no leída</span>' : ''}</li>`).join('');
  return acc ? `<ul class="mcp-acc">${acc}</ul>` : '<div class="help" style="margin-top:2px">Ninguno todavía.</div>';
}
function bindAjMcp(d) {
  const x = $('#mcpOn', d), det = $('#mcpDetalle', d);
  if (!x || !det) return;
  const guardar = async (cuerpo, el, volver) => {
    el.disabled = true;
    d.ajMarca?.(el, 'guardando');
    try {
      const r = await api('/api/mcp', cuerpo);
      if (S.config) S.config.mcp = r;
      x.checked = !!r.activado;
      if ('activado' in cuerpo || 'revisadas' in cuerpo) { det.hidden = !r.activado; det.innerHTML = ajMcpDetalleHtml(r); }
      else { const f = $('#mcpFalta', det); if (f) f.innerHTML = ajMcpFaltaHtml(r); }
      if (d.ajMarca) d.ajMarca(el, 'ok');
      else toast('activado' in cuerpo ? (r.activado ? 'Los asistentes ya pueden leer tus reuniones' : 'Los asistentes ya no pueden leer tus reuniones') : 'Guardado');
    } catch (err) {
      volver();
      if (d.ajMarca) d.ajMarca(el, 'err', err.message, err.detalle); else toast(esc(err.message), 'err');
    } finally { el.disabled = false; }
  };
  /* «Ya está revisado» abre lo que estaba cerrado por si acaso: antes se dice qué carpetas pasan a verse. La que se
     renombró y no se marcó quedaba a la vista sin una palabra */
  const revisar = async el => {
    const m = S.config?.mcp || {}, f = m.faltan || [];
    const excl = $$('[data-mcp-excl]', det).filter(i => i.checked).map(i => i.dataset.mcpExcl);
    const nombre = p => `«<span class="usr">${esc(nfc(p))}</span>»`;
    const ven = ajMcpNuevas(m, new Set(excl)).map(nombre).join(', ');
    const ok = await ask('¿Seguro que está revisado?', `<p>${ven ? `Los asistentes de IA van a poder leer lo que hay en <b>${ven}</b>.` : 'Los asistentes de IA van a poder leer lo que hay en las carpetas sin marcar.'}</p>
      <p>Si ${f.map(q => nombre(q.nombre)).join(', ')} ahora se llama de otra manera, pulsa «Cancelar», marca su nombre nuevo en «Carpetas que no ven» y vuelve aquí.</p>`, ven ? 'Sí, que lo lean' : 'Sí, está revisado');
    if (ok) guardar({ revisadas: f.map(q => q.path) }, el, () => {});
  };
  x.onchange = () => { const on = x.checked; guardar({ activado: on }, x, () => { x.checked = !on; }); };
  // los accesos de ahora (los de /api/config son de cuando arrancó la página): solo esa lista, sin tocar lo demás
  if (x.checked) {
    api('/api/mcp').then(r => {
      if (!S.config || !document.body.contains(det)) return;
      // también las excluidas: al renombrar una desde Tenca cambian, y guardar con la lista vieja le quitaría la marca
      const ve = m => JSON.stringify([(m || {}).faltan || [], (m || {}).excluidas || []]);
      if (ve(r) !== ve(S.config.mcp)) { S.config.mcp = r; det.innerHTML = ajMcpDetalleHtml(r); return; }
      S.config.mcp = Object.assign(S.config.mcp || {}, { ultimos: r.ultimos });
      const box = $('#mcpAcc', det);
      if (box) box.innerHTML = ajMcpAccHtml(r);
    }).catch(() => {});
  }
  det.addEventListener('change', e => {
    const c = e.target.closest('[data-mcp-excl]');
    if (!c) return;
    const excl = $$('[data-mcp-excl]', det).filter(i => i.checked).map(i => i.dataset.mcpExcl);
    guardar({ excluidas: excl }, c, () => { c.checked = !c.checked; });
  });
  det.addEventListener('click', e => {
    const rev = e.target.closest('[data-mcp-revisado]');
    if (rev) return revisar(rev);
    const b = e.target.closest('[data-mcp-copiar]');
    if (b) copy((S.config?.mcp || {})[b.dataset.mcpCopiar] || '', b.dataset.mcpCopiar === 'claude_code' ? 'Copiado: pégalo en una terminal' : 'Copiado: pégalo en la configuración de Claude Desktop');
  });
}

export {
  ajAlGrabarHtml, ajCalendarioHtml, ajMcpHtml, ajProyectosHtml, bindAjAlGrabar, bindAjCalendario, bindAjMcp,
  bindAjProyectos,
};
