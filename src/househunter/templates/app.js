// The page of `house-hunter app`. Everything that comes from listings, files or the
// server is written with textContent, never as HTML.
'use strict';

const KEY = new URLSearchParams(location.search).get('key') || '';
const TIER_COLORS = ['#00422b', '#633199', '#866a00', '#287e82', '#6d6cbb'];
const FAIL_COLOR = '#b3262b';
const NO_TIER_COLOR = '#5a5e5b';
const FLOOD_COLORS = ['#2a4ee5', '#dd6786', '#0a6e78', '#6a2c91'];
const PAGE = 60;
const CEILING = { rent: 'max_monthly_total', buy: 'max_price' };

let app = null; // answer of /api/state
let current = null; // id of the open search
let tab = 'results';
let form = null; // {id, version, data, saved, region}
let results = null; // answer of /api/searches/<id>/results
let failing = null; // the properties that fail, once asked for
let view = null; // the results screen: filters, map, selection
let polling = null;
let screen = 0; // counts the screens opened: an answer that comes after another one opened is dropped
let showLog = false;

// --- helpers --------------------------------------------------------------------------

const $ = (id) => document.getElementById(id);

function t(key, values) {
  let text = app && app.text[key] !== undefined ? app.text[key] : key;
  for (const [name, value] of Object.entries(values || {})) {
    text = text.split('{' + name + '}').join(value);
  }
  return text;
}

// el('div', {class: 'x', onclick: f}, child, 'text', [more])
function el(tag, attributes, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
    else if (name === 'value') node.value = value;
    else if (name === 'checked') node.checked = true;
    else if (name === 'style') node.style.cssText = value; // the page's policy refuses the attribute
    else node.setAttribute(name, value === true ? '' : value);
  }
  node.append(...children.flat(3).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

// What a screen reader hears, without anything on the screen. Only the last text of a
// quick series is said.
let sayTimer = null;
function say(text) {
  clearTimeout(sayTimer);
  sayTimer = setTimeout(() => { if ($('live').textContent !== text) $('live').textContent = text; }, 500);
}

const CONTROLS = 'button, input, select, summary, a[href]';
const sign = (n) => n.id || n.dataset.id || n.tagName + (n.getAttribute('aria-label') || (n.tagName === 'SELECT' ? '' : n.textContent.replace(' •', '')));

// Draws a part of the page again without taking the keyboard out of it: the same control
// is focused again or, when it is gone, the one now in its place.
function keepFocus(root, draw) {
  const held = document.activeElement;
  const inside = held && root().contains(held);
  const list = () => [...root().querySelectorAll(CONTROLS)].filter((n) => !n.disabled && n.offsetParent !== null);
  const before = inside ? list() : [];
  const at = before.indexOf(held);
  draw();
  if (!inside || document.contains(document.activeElement) && document.activeElement !== document.body) return;
  const now = list();
  const same = now.filter((n) => sign(n) === sign(held));
  const next = same.sort((a, b) => Math.abs(now.indexOf(a) - at) - Math.abs(now.indexOf(b) - at))[0]
    || now[Math.min(Math.max(at, 0), now.length - 1)];
  if (next) next.focus({ preventScroll: true });
}

function focusOn(node) {
  if (!node) return;
  if (!node.matches(CONTROLS)) node.tabIndex = -1;
  node.focus({ preventScroll: true });
}

const narrow = window.matchMedia('(max-width: 900px)');
const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

const button = (text, onclick, kind, more) =>
  el('button', { type: 'button', class: 'btn ' + (kind || ''), onclick, ...more }, text);

function link(url, text, attributes) {
  // Only web addresses open; anything else is shown as text.
  if (!/^https?:\/\//i.test(String(url))) return el('span', null, String(url));
  return el('a', { href: url, target: '_blank', rel: 'noopener noreferrer', ...attributes }, text);
}

const lang = () => app.language;
const number = (v, digits) =>
  new Intl.NumberFormat(lang(), { maximumFractionDigits: digits === undefined ? 1 : digits }).format(v);
const money = (v) => 'R$ ' + number(v, 0);
const given = (v) => v !== null && v !== undefined;
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const copy = (v) => JSON.parse(JSON.stringify(v));

// How neighborhood names are compared; the program does the same.
const SHORT = { cel: 'coronel', gen: 'general', dr: 'doutor', sta: 'santa', sto: 'santo' };
function nameKey(name) {
  const plain = name.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  return (plain.match(/[a-z0-9]+/g) || []).map((w) => SHORT[w] || w).join('');
}

// "400.000", "400 mil", "1,2 milhão", "R$ 1.500,50". null when empty, NaN when unclear.
function parseNumber(raw) {
  let text = raw.toLowerCase().replace(/r\$|%|m²|\s/g, '');
  if (text === '') return null;
  let times = 1;
  const unit = text.match(/(mil|k|milhão|milhao|milhões|milhoes|mi)$/);
  if (unit) {
    times = unit[1] === 'mil' || unit[1] === 'k' ? 1e3 : 1e6;
    text = text.slice(0, -unit[1].length);
  }
  if (/^\d{1,3}(\.\d{3})+(,\d+)?$/.test(text)) text = text.replace(/\./g, '');
  else if (/^\d+,\d{3}$/.test(text) && times === 1) return NaN; // thousands or decimals?
  text = text.replace(',', '.');
  if (!/^\d+(\.\d+)?$/.test(text)) return NaN;
  return Math.round(Number(text) * times * 100) / 100;
}

// Distances in km and coordinates never have thousands: "2.125" is two and a bit.
function parseDecimal(raw) {
  const text = raw.trim().replace(',', '.');
  if (text === '') return null;
  return /^-?\d+(\.\d+)?$/.test(text) ? Number(text) : NaN;
}

function parsePoint(raw) {
  const text = raw.trim();
  let parts = text.split(';');
  if (parts.length !== 2) parts = text.split(/,\s+|\s+/);
  // One comma alone may be a decimal comma: it only parts numbers written with a dot.
  if (parts.length !== 2 && /^-?\d+\.\d+,-?\d+\.\d+$/.test(text)) parts = text.split(',');
  const values = parts.map(parseDecimal);
  return values.length === 2 && values.every(Number.isFinite) ? values : null;
}

async function api(path, sent) {
  const options = { headers: { 'X-House-Hunter': KEY } };
  if (sent !== undefined) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(sent);
  }
  let reply;
  try {
    reply = await fetch('/api/' + path, options);
  } catch (error) {
    throw { problems: [{ key: 'err_offline' }] };
  }
  if (reply.ok) return reply;
  let problems = [{ key: 'err_not_found' }];
  try {
    problems = (await reply.json()).problems || problems;
  } catch (error) { /* keep the general one */ }
  throw { problems, status: reply.status };
}

const ask = async (path, sent) => (await api(path, sent)).json();

function explain(problem) {
  if (problem.key === 'raw') return problem.text;
  const values = {};
  for (const [name, value] of Object.entries(problem)) {
    values[name] = typeof value === 'number' ? number(value, 2) : value;
  }
  return t(problem.key, values);
}

let toastTimer = null;
function toast(text, bad) {
  const node = $('toast');
  const hide = () => { node.hidden = true; };
  node.replaceChildren(el('span', null, text), el('button', { type: 'button', 'aria-label': t('close'), onclick: hide }, '×'));
  node.className = bad ? 'bad' : '';
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(hide, 6000 + 60 * text.length);
}
// A warning about one screen means nothing in the next one.
const forget = () => { if ($('toast').className === 'bad') $('toast').hidden = true; };

function complain(error) {
  if (!error || !error.problems) {
    console.error(error);
    toast(String(error), true);
    return;
  }
  toast(error.problems.map(explain).join(' '), true);
}

const guard = (work) => (...args) => Promise.resolve(work(...args)).catch(complain);

function dialog(wide, ...children) {
  const node = $('dialog');
  node.className = wide ? 'wide' : '';
  node.replaceChildren(...children.flat().filter(Boolean));
  node.querySelector('h2').id = 'dialog-title';
  if (!node.open) node.showModal();
  return node;
}
const closeDialog = () => $('dialog').close();

// --- frame ------------------------------------------------------------------------------

const search = () => app.searches.find((s) => s.id === current);
const running = () => app.job && (app.job.status === 'running' || app.job.status === 'stopping');
const dirty = () => form !== null && !same(form.data, form.saved);

function drawTop() {
  keepFocus(() => $('top'), drawTopNow);
}

function drawTopNow() {
  document.documentElement.lang = lang();
  document.title = t('title');
  const making = tab === 'new' || (form !== null && !form.id);
  const chosen = making ? null : search();
  const busy = running();
  const pick = el('select', { 'aria-label': t('search_pick'), onchange: guard((e) => open(e.target.value)) },
    making ? el('option', { value: '' }, t('new_search')) : null,
    app.searches.map((s) => el('option', { value: s.id }, s.name + (s.mode ? ' · ' + t('mode_' + s.mode) : ''))));
  pick.value = making ? '' : current || '';
  const tabs = el('nav', { class: 'tabs', 'aria-label': t('title') },
    ['results', 'form'].map((name) => el('button', {
      type: 'button', 'aria-current': tab === name ? 'page' : null,
      onclick: guard(() => showTab(name)),
    }, t('tab_' + name) + (name === 'form' && dirty() ? ' •' : ''))));
  $('top').replaceChildren(...[
    el('h1', null, t('title')),
    app.searches.length ? pick : null,
    making ? null : button('+ ' + t('new_search'), guard(startNew), 'plain'),
    chosen && !chosen.problems ? tabs : null,
    chosen && !chosen.problems ? el('div', { class: 'row push' },
      button(t('run_update'), guard(() => run('update')), '', { disabled: busy, title: t('run_update_hint') }),
      button(t('run_search'), confirmSearch, 'primary', { disabled: busy })) : null,
  ].filter(Boolean));
}

function leave() {
  if (!dirty() || confirm(t('discard_confirm'))) { form = null; return true; }
  return false;
}

async function open(id) {
  if (!id || !leave()) { drawTop(); return; }
  current = id;
  results = failing = view = null;
  try { localStorage.setItem('search', id); } catch (error) { /* private window */ }
  await showTab('results');
}

// The answer of ``work``, or null when another screen opened meanwhile.
async function load(mine, work) {
  const say = (text) => $('main').replaceChildren(el('div', { class: 'blank' }, el('p', { class: 'muted' }, text)));
  say(t('loading'));
  try {
    const answer = await work();
    return mine === screen ? answer : null;
  } catch (error) {
    if (mine === screen) say((error.problems || []).map(explain).join(' ') || String(error));
    throw error;
  }
}

async function showTab(name) {
  const mine = ++screen;
  forget();
  cover(false);
  tab = name;
  const chosen = search();
  if (!chosen) { startNew(); return; }
  drawTop();
  if (chosen.problems) {
    $('main').replaceChildren(el('div', { class: 'sheet' }, el('div', { class: 'card' },
      el('h2', null, chosen.id), el('p', null, t('bad_file')),
      el('ul', null, chosen.problems.map((p) => el('li', null, p))))));
    return;
  }
  if (name === 'results') {
    if (!results) {
      const answer = await load(mine, loadResults);
      if (!answer) return;
      results = answer;
    }
    drawResults();
  } else {
    if (!form || form.id !== current) {
      const answers = await load(mine, loadForm);
      if (!answers) return;
      openForm(current, ...answers);
    }
    drawForm();
  }
}

// --- runs ---------------------------------------------------------------------------------

function confirmSearch() {
  const chosen = search();
  dialog(false,
    el('h2', null, t('run_confirm_title')),
    el('p', null, t('run_confirm', { sites: chosen.sites.join(', '), pause: number(chosen.pause) })),
    el('div', { class: 'row' }, button(t('cancel'), closeDialog),
      button(t('run_start'), guard(async () => { closeDialog(); await run('search'); }), 'primary')));
}

async function run(kind, more) {
  app.job = await ask('job', { kind, search: current, ...more });
  showLog = false;
  follow();
  // The button pressed is now off: the keyboard goes to the one that stops the run.
  focusOn([...document.querySelectorAll('#job .btn')].pop());
}

function follow() {
  drawTop();
  drawJob();
  clearTimeout(polling);
  if (running()) polling = setTimeout(guard(poll), 1200);
}

async function poll() {
  const before = app.job;
  try {
    app.job = await ask('job');
  } catch (error) {
    polling = setTimeout(guard(poll), 5000);
    throw error;
  }
  if (!running() && before && (before.status === 'running' || before.status === 'stopping')) {
    await ended(app.job);
  }
  follow();
}

async function ended(job) {
  if (job.kind === 'region') {
    const known = new Set(app.regions.map((r) => r.id));
    await refresh();
    const added = app.regions.find((r) => !known.has(r.id));
    if (added && fresh && tab === 'new') { fresh.region = added.id; drawNew(); }
    return;
  }
  if (job.search !== current) return;
  const filters = view && view.filters;
  results = failing = null;
  if (tab === 'results') {
    const mine = ++screen;
    const answer = await loadResults();
    if (mine !== screen) return;
    results = answer;
    drawResults(filters);
  }
}

async function refresh() {
  const job = app && app.job;
  app = await ask('state');
  if (job && !app.job) app.job = job;
}

function drawJob() {
  const node = $('job');
  const job = app.job;
  node.hidden = !job || job.dismissed;
  if (node.hidden) return;
  node.className = job.status;
  node.setAttribute('aria-label', t('job'));
  keepFocus(() => node, () => drawJobNow(node, job));
}

let told = ''; // the last step or ending said to a screen reader

function drawJobNow(node, job) {
  const minutes = Math.floor(job.seconds / 60);
  const time = minutes + ':' + String(job.seconds % 60).padStart(2, '0');
  let text = t('job_' + job.status);
  if (job.status === 'running') {
    if (job.kind === 'region') text = t('job_region');
    else if (!job.step) text = t('job_starting');
    else text = t('job_running', { step: job.step, steps: job.steps, name: t('step_' + job.step_name) });
  }
  if (told !== text) { told = text; say(text); }
  const asked = Object.entries(job.requests).map(([site, n]) =>
    t('job_requests', { n, site: site.replace(/^www\./, '') })).pop();
  const old = node.querySelector('pre');
  const atEnd = !old || old.scrollTop + old.clientHeight >= old.scrollHeight - 8;
  node.replaceChildren(...[
    el('div', { class: 'row' },
      el('strong', null, text),
      job.status === 'running' && asked ? el('span', { class: 'muted' }, asked) : null,
      el('span', { class: 'muted' }, time),
      el('span', { class: 'push' }),
      job.lines.length ? button(t(showLog ? 'log_hide' : 'log'), () => { showLog = !showLog; drawJob(); }, 'plain') : null,
      running()
        ? button(t('stop'), guard(async () => { app.job = await ask('job/stop', {}); follow(); }), '',
          { disabled: job.status === 'stopping' })
        : button(t('close'), () => { job.dismissed = true; drawJob(); }, 'plain')),
    job.steps && running() ? el('div', { class: 'steps', 'aria-hidden': 'true' },
      Array.from({ length: job.steps }, (_, i) =>
        el('i', { class: i + 1 < job.step ? 'past' : i + 1 === job.step ? 'now' : '' }))) : null,
    showLog ? el('pre', { tabindex: '0' }, job.lines.join('\n')) : null,
  ].filter(Boolean));
  const log = node.querySelector('pre');
  if (log && atEnd) log.scrollTop = log.scrollHeight;
}

// --- new search -----------------------------------------------------------------------------

let fresh = null; // the choices of the first screen

function startNew() {
  if (!leave()) return;
  screen += 1;
  forget();
  cover(false);
  tab = 'new';
  fresh = { mode: null, region: app.regions.length ? app.regions[0].id : 'other', place: '' };
  drawTop();
  drawNew();
}

function drawNew() {
  view = null;
  keepFocus(() => $('main'), drawNewNow);
}

function drawNewNow() {
  $('main').replaceChildren(el('div', { class: 'start' },
    el('h2', null, t('welcome')),
    el('p', null, t('welcome_hint')),
    el('div', { class: 'modes' }, ['rent', 'buy'].map((mode) => el('button', {
      type: 'button', 'aria-pressed': String(fresh.mode === mode),
      onclick: () => { fresh.mode = mode; drawNew(); },
    }, el('strong', null, t('mode_' + mode)), el('span', { class: 'muted' }, t('mode_' + mode + '_hint'))))),
    el('div', { class: 'field' },
      el('label', { for: 'city' }, t('city')),
      (() => {
        const pick = el('select', { id: 'city', onchange: (e) => { fresh.region = e.target.value; drawNew(); } },
          app.regions.map((r) => el('option', { value: r.id }, r.name)),
          el('option', { value: 'other' }, t('other_city')));
        pick.value = fresh.region;
        return pick;
      })()),
    fresh.region === 'other' ? el('div', { class: 'field', style: 'margin-top:12px' },
      el('label', { for: 'place' }, t('other_city')),
      el('div', { class: 'with' },
        el('input', { id: 'place', type: 'text', value: fresh.place, placeholder: 'Canoas, RS',
          oninput: (e) => { fresh.place = e.target.value; } }),
        button(t('add_city'), guard(() => run('region', { place: fresh.place.trim() })), '', { disabled: running() })),
      el('span', { class: 'hint' }, t('other_city_hint'))) : null,
    el('div', { class: 'row', style: 'margin-top:20px' },
      button(t('continue'), guard(newForm), 'primary',
        { disabled: !fresh.mode || fresh.region === 'other' }),
      search() ? button(t('cancel'), guard(() => showTab('results'))) : null)));
}

async function newForm() {
  const mine = ++screen;
  const [answer, region] = await Promise.all([
    ask('form/' + fresh.mode + '/' + fresh.region), ask('regions/' + fresh.region)]);
  if (mine !== screen) return;
  openForm(null, answer, region);
  tab = 'form';
  drawTop();
  drawForm();
}

// --- criteria --------------------------------------------------------------------------------

function openForm(id, answer, region) {
  form = { id, version: answer.version, data: answer.form, saved: copy(answer.form), region };
}

async function loadForm() {
  const answer = await ask('searches/' + current);
  return [answer, await ask('regions/' + answer.form.region)];
}

let unread = new Map(); // field -> true while its text is not a number

function changed() {
  const mark = document.querySelector('.tabs button:nth-child(2)');
  if (mark) mark.textContent = t('tab_form') + (dirty() ? ' •' : '');
  drawSave();
}

const hint = (key) => (app.text[key] === undefined ? null : el('span', { class: 'hint', id: 'h-' + key }, t(key)));

// Drawing again waits for the keyboard to reach the next field: done while a field is
// being left, it would take the next one away.
const later = (node, work) => setTimeout(() => { if (node.isConnected) work(); });

function numberInput(object, key, field, options) {
  const { parse = parseNumber, unit, digits = 2, placeholder, label, required } = options || {};
  const shown = () => (given(object[key]) ? number(object[key], digits) : '');
  const input = el('input', {
    type: 'text', inputmode: 'decimal', id: 'f-' + field, value: shown(), placeholder, autocomplete: 'off',
    'aria-label': label, 'aria-required': required ? 'true' : null,
    // Known while it is typed, so that the save button is ready before the field is left.
    oninput: (e) => {
      const value = parse(e.target.value);
      if (Number.isNaN(value) || unread.has(field)) return;
      object[key] = value;
      changed();
    },
    onchange: (e) => {
      const value = parse(e.target.value);
      const box = e.target.closest('[data-field]');
      if (Number.isNaN(value)) {
        unread.set(field, true);
        flag(box, t('err_number'), e.target);
        drawSave();
        return;
      }
      unread.delete(field);
      flag(box, null);
      object[key] = value;
      e.target.value = shown();
      changed();
      if (options && options.then) later(input, options.then);
    },
  });
  if (options && options.before) return el('div', { class: 'with' }, el('span', { class: 'muted' }, options.before), input);
  return unit ? el('div', { class: 'with' }, input, el('span', { class: 'muted' }, unit)) : input;
}

function numberField(key, options) {
  return el('div', { class: 'field', 'data-field': key },
    el('label', { for: 'f-' + key }, t(key), options && options.required ? el('span', { class: 'hint' }, ' (' + t('required') + ')') : null),
    explained(numberInput(form.data, key, key, options), key), hint(key + '_hint'));
}

// The text under a field is read with it.
function explained(node, key) {
  const input = node.matches('input') ? node : node.querySelector('input');
  if (app.text[key + '_hint'] !== undefined) {
    input.dataset.hint = 'h-' + key + '_hint';
    input.setAttribute('aria-describedby', input.dataset.hint);
  }
  return node;
}

function checkField(object, key, field, label, then) {
  return el('div', { class: 'field', 'data-field': field },
    el('label', { class: 'check' },
      el('input', { type: 'checkbox', checked: object[key], onchange: (e) => {
        object[key] = e.target.checked;
        changed();
        if (then) then();
      } }), label), hint(field + '_hint'));
}

function choice(object, key, options, then, attributes) {
  const node = el('select', { onchange: (e) => {
    object[key] = e.target.value;
    changed();
    if (then) then();
  }, ...attributes }, options.map(([value, text]) => el('option', { value }, text)));
  node.value = object[key];
  return node;
}

// Marks a field as wrong, for the eyes and for a screen reader, or clears the mark.
function flag(box, message, input) {
  if (!box) return;
  const describe = (node, more) => {
    const ids = [node.dataset.hint, more].filter(Boolean).join(' ');
    if (ids) node.setAttribute('aria-describedby', ids); else node.removeAttribute('aria-describedby');
  };
  box.classList.toggle('invalid', Boolean(message));
  box.querySelectorAll(':scope > .error').forEach((n) => n.remove());
  box.querySelectorAll('[aria-invalid]').forEach((n) => { n.removeAttribute('aria-invalid'); describe(n); });
  if (!message) return;
  const id = 'e-' + box.dataset.field;
  box.append(el('div', { class: 'error', id }, message));
  const wrong = input || box.querySelector('input:not([type=checkbox]):not([type=range])') || box.querySelector('input, select');
  if (wrong) { wrong.setAttribute('aria-invalid', 'true'); describe(wrong, id); }
}

const card = (id, ...children) =>
  el('section', { class: 'card', id: 's-' + id }, el('h2', null, t('s_' + id)), children);

// A part of the form drawn again by itself when its own answers change it.
function part(draw) {
  const node = el('div');
  const again = () => keepFocus(() => node, () => node.replaceChildren(...[draw(again)].flat(3).filter(Boolean)));
  again();
  return node;
}

const SECTIONS = {
  search: () => {
    const d = form.data;
    return card('search',
      el('div', { class: 'fields' },
        el('div', { class: 'field', 'data-field': 'name' },
          el('label', { for: 'f-name' }, t('name')),
          el('input', { type: 'text', id: 'f-name', value: d.name, maxlength: 120,
            oninput: (e) => { d.name = e.target.value; changed(); } })),
        el('div', { class: 'field', 'data-field': 'mode' },
          el('span', { class: 'label' }, t('mode_' + d.mode)), el('span', null, form.region.name))),
      form.id ? el('p', { class: 'hint', style: 'margin-top:12px' }, t('fixed')) : null);
  },

  values: () => {
    const d = form.data;
    const cash = { before: 'R$', placeholder: t('empty_none') };
    const pct = { unit: '%', placeholder: t('empty_none') };
    return card('values', part((again) => {
      const then = { then: again };
      return [
        el('div', { class: 'fields' },
          numberField(CEILING[d.mode], { before: 'R$', required: true }),
          d.mode === 'buy' ? numberField('max_price_with_parking', cash) : null,
          numberField('max_condo_fee', { ...cash, then: () => { again(); redraw('weights'); } }),
          given(d.max_condo_fee) ? numberField('max_condo_fee_exception', { ...cash, ...then }) : null,
          given(d.max_condo_fee) && given(d.max_condo_fee_exception)
            ? numberField('condo_fee_exception_discount_pct', pct) : null,
          numberField('min_discount_pct', { ...pct, ...then }),
          given(d.min_discount_pct) ? numberField('min_discount_pct_with_parking', pct) : null,
          d.mode === 'buy' && form.region.has_sales
            ? el('div', { class: 'field', 'data-field': 'price_source' },
              el('label', { for: 'f-price_source' }, t('price_source')),
              choice(d, 'price_source', [['sales', t('price_source_sales')], ['listings', t('price_source_listings')]],
                null, { id: 'f-price_source' })) : null),
      ];
    }));
  },

  home: () => {
    const d = form.data;
    return card('home',
      el('div', { class: 'fields' },
        numberField('min_bedrooms', { digits: 0 }), numberField('min_bathrooms', { digits: 0 }),
        numberField('min_area_m2', { unit: 'm²', placeholder: t('empty_none') })),
      el('div', { class: 'field', style: 'margin-top:16px', 'data-field': 'property_types' },
        el('span', { class: 'label' }, t('property_types')),
        el('div', { class: 'row' }, ['apartment', 'house', 'studio', 'penthouse', 'other'].map((type) =>
          el('label', { class: 'check' }, el('input', {
            type: 'checkbox', checked: d.property_types.includes(type),
            onchange: (e) => {
              d.property_types = d.property_types.filter((x) => x !== type).concat(e.target.checked ? [type] : []);
              changed();
            },
          }), t('type_' + type))))),
      el('div', { style: 'margin-top:14px' }, checkField(d, 'require_parking', 'require_parking', t('require_parking'))),
      el('div', { class: 'field', style: 'margin-top:16px', 'data-field': 'min_area_by_bedrooms' },
        el('span', { class: 'label' }, t('min_area_by_bedrooms')), hint('min_area_by_bedrooms_hint'),
        part((again) => [
          d.min_area_by_bedrooms.map((pair, i) => el('div', { class: 'with', style: 'margin:6px 0;max-width:400px' },
            numberInput(pair, 0, 'area-rooms-' + i, { digits: 0, unit: t('rooms'), label: t('rule_rooms', { n: i + 1 }) }),
            numberInput(pair, 1, 'area-m2-' + i, { unit: 'm²', label: t('rule_area', { n: i + 1 }) }),
            button(t('remove'), () => { d.min_area_by_bedrooms.splice(i, 1); changed(); again(); }, 'plain', { 'aria-label': t('remove') + ', ' + t('rule', { n: i + 1 }) }))),
          button('+ ' + t('add_area'), () => { d.min_area_by_bedrooms.push([1, null]); changed(); again(); }, 'plain'),
        ])));
  },

  places: () => {
    const d = form.data;
    return card('places', el('p', { class: 'hint' }, t('places_hint')), part((again) => [
      el('div', { class: 'stack' }, d.places.map((place, i) => {
        const point = el('input', {
          type: 'text', id: 'f-point-' + i, placeholder: '-30,03; -51,22',
          value: given(place.lat) && given(place.lon) ? number(place.lat, 6) + '; ' + number(place.lon, 6) : '',
          onchange: (e) => {
            const found = parsePoint(e.target.value);
            flag(e.target.closest('[data-field]'), found ? null : t('err_place_point'));
            [place.lat, place.lon] = found || [null, null];
            changed();
          },
        });
        return el('div', { class: 'item wide', 'data-field': 'places.' + i },
          el('div', { class: 'head' },
            el('input', { type: 'text', 'aria-label': t('place_name'), placeholder: t('place_name'), value: place.name,
              onchange: (e) => {
                const before = place.name;
                place.name = e.target.value.trim();
                d.tiers.forEach((tier) => { if (tier.near_place === before) tier.near_place = place.name; });
                changed();
                redraw('neighborhoods');
              } }),
            el('span', { class: 'push' }),
            button(t('remove'), () => {
              d.places.splice(i, 1);
              changed();
              again();
              redraw('neighborhoods', 'weights');
            }, 'plain')),
          el('div', { class: 'fields' },
            el('div', { class: 'field' }, el('label', { for: 'f-point-' + i }, t('place_point')), point,
              button(t('mark_map'), () => markPoint(place, () => { changed(); again(); }), '', { disabled: !window.L }),
              hint('place_point_hint')),
            limit(place, 'max_straight_km', i, { parse: parseDecimal, unit: 'km', then: () => redraw('weights') }),
            form.region.has_transit
              ? limit(place, 'max_walk_to_stop_m', i, { unit: 'm', then: () => { again(); redraw('weights'); } }) : null,
            form.region.has_transit && given(place.max_walk_to_stop_m)
              ? limit(place, 'max_transit_minutes', i, { unit: 'min' }) : null),
          el('div', { style: 'margin-top:12px' }, checkField(place, 'required', 'place_required', t('place_required'))));
      })),
      el('div', { style: 'margin-top:10px' }, button('+ ' + t('add_place'), () => {
        d.places.push({ name: '', lat: null, lon: null, max_straight_km: 2,
          max_walk_to_stop_m: null, max_transit_minutes: null, required: true });
        changed();
        again();
        redraw('weights');
      })),
    ]));
  },

  neighborhoods: () => {
    const d = form.data;
    return card('neighborhoods', el('p', { class: 'hint' }, t('tiers_hint')), namesNotice(), part((again) => {
      const kind = (tier) => (tier.near_place !== null ? 'near' : tier.rest ? 'rest' : 'names');
      const used = () => new Set([...d.tiers.flatMap((x) => x.neighborhoods), ...d.excluded].map(nameKey));
      const update = () => { changed(); again(); redraw('weights'); };
      return [
        el('div', { class: 'stack' }, d.tiers.map((tier, i) => el('div', { class: 'item', 'data-field': 'tiers.' + i },
          el('div', { class: 'head' },
            el('input', { type: 'text', 'aria-label': t('tier_label'), value: tier.label,
              onchange: (e) => { tier.label = e.target.value.trim(); changed(); } }),
            choice({ kind: kind(tier) }, 'kind',
              [['names', t('tier_neighborhoods')], ['near', t('tier_near')], ['rest', t('tier_rest')]], null, {
                'aria-label': t('tier_kind'), onchange: (e) => {
                  const next = e.target.value;
                  if (next === 'near' && !d.places.length) toast(t('need_place'), true);
                  tier.rest = next === 'rest';
                  tier.near_place = next === 'near' && d.places.length ? d.places[0].name : null;
                  tier.max_km = next === 'near' && d.places.length ? tier.max_km || 2 : null;
                  if (next !== 'names') tier.neighborhoods = [];
                  update();
                } }),
            el('span', { class: 'push' }),
            i > 0 ? button(t('move_up'), () => {
              [d.tiers[i - 1], d.tiers[i]] = [d.tiers[i], d.tiers[i - 1]];
              update();
            }, 'plain') : null,
            button(t('remove'), () => { d.tiers.splice(i, 1); update(); }, 'plain', { 'aria-label': t('remove') + ' ' + tier.label })),
          kind(tier) === 'names' ? names(tier, 'neighborhoods', used, update) : null,
          kind(tier) === 'near' ? el('div', { class: 'fields' },
            el('div', { class: 'field' }, el('span', { class: 'label' }, t('near_place')),
              choice(tier, 'near_place', d.places.map((p) => [p.name, p.name]), null, { 'aria-label': t('near_place') })),
            el('div', { class: 'field' }, el('label', { for: 'f-km-' + i }, t('max_km')),
              numberInput(tier, 'max_km', 'km-' + i, { parse: parseDecimal, unit: 'km' }))) : null))),
        el('div', { style: 'margin:10px 0 16px' }, button('+ ' + t('add_tier'), () => {
          const labels = new Set(d.tiers.map((x) => x.label));
          let n = 1;
          while (labels.has('P' + n)) n += 1;
          d.tiers.push({ label: 'P' + n, neighborhoods: [], near_place: null, max_km: null, rest: false });
          update();
        })),
        checkField(d, 'only_listed', 'only_listed', t('only_listed'), () => redraw('weights')),
        el('div', { class: 'field', style: 'margin-top:16px', 'data-field': 'excluded' },
          el('span', { class: 'label' }, t('excluded')), names(d, 'excluded', used, update)),
      ];
    }));
  },

  flood: () => {
    const d = form.data;
    const maps = form.region.flood_maps;
    if (!maps.length) return card('flood', el('p', { class: 'hint' }, t('flood_none')));
    return card('flood', part((again) => [
      el('div', { style: 'margin-top:8px' }, checkField(d, 'flood_enabled', 'flood_enabled', t('flood_enabled'),
        () => { again(); redraw('weights'); })),
      d.flood_enabled ? [
        el('p', { class: 'hint', style: 'margin:10px 0' }, t('flood_hint')),
        ...(() => {
          const line = (map) => {
            const asked = d.flood_maps[map.id];
            return el('div', { class: 'flood', 'data-field': 'flood.' + map.id },
              el('label', { class: 'check label' }, el('input', { type: 'checkbox', checked: Boolean(asked), onchange: (e) => {
                if (e.target.checked) d.flood_maps[map.id] = { min_distance_m: map.min_distance_m, required: true };
                else delete d.flood_maps[map.id];
                changed();
                again();
                redraw('weights');
              } }), map.name),
              asked ? el('div', { title: t('flood_distance') }, numberInput(asked, 'min_distance_m', 'flood-' + map.id, { unit: 'm', label: t('flood_distance') + ', ' + map.name })) : null,
              asked ? choice({ effect: asked.required ? 'fail' : 'score' }, 'effect',
                [['fail', t('flood_fail')], ['score', t('flood_score')]], null, {
                  'aria-label': t('flood_effect') + ', ' + map.name,
                  onchange: (e) => { asked.required = e.target.value === 'fail'; changed(); } }) : null);
          };
          const seen = maps.filter((m) => m.usual || d.flood_maps[m.id]);
          const more = maps.filter((m) => !seen.includes(m));
          return [seen.map(line), more.length ? el('details', { class: 'pick wide' },
            el('summary', null, t('flood_more', { n: more.length })), more.map(line)) : null];
        })(),
      ] : null,
    ]));
  },

  weights: () => {
    const d = form.data;
    return card('weights', el('p', { class: 'hint' }, t('weights_hint')),
      el('div', { 'data-field': 'weights' }, (() => {
        const lines = [];
        const write = () => {
          const split = points(d);
          lines.forEach(([name, out]) => {
            out.textContent = t('points', { n: number(split[name] || 0, 1) });
            const slider = out.parentNode && out.parentNode.querySelector('input');
            if (slider) slider.setAttribute('aria-valuetext', out.textContent);
          });
        };
        const rows = Object.keys(d.weights).map((name) => {
          const missing = missingFor(name);
          const out = el('span', { class: 'n' });
          if (!missing) lines.push([name, out]);
          return el('div', { class: 'weight' + (missing ? ' off' : '') },
            el('label', { for: 'w-' + name }, t('c_' + name)),
            missing ? el('span', { class: 'small' }, t('need_' + name))
              : el('input', { type: 'range', id: 'w-' + name, min: 0, max: 100, value: d.weights[name],
                oninput: (e) => { d.weights[name] = Number(e.target.value); write(); changed(); } }),
            out);
        });
        write();
        return rows;
      })()));
  },

  sites: () => {
    const d = form.data;
    const sites = form.region.sites[d.mode];
    return card('sites', el('p', { class: 'hint' }, t(sites.length ? 'sites_hint' : 'sites_none')),
      el('div', { class: 'row', 'data-field': 'sources', style: 'gap:8px 20px;margin-top:10px' }, sites.map((site) =>
        el('label', { class: 'check' }, el('input', { type: 'checkbox', checked: d.sources.includes(site),
          onchange: (e) => {
            d.sources = sites.filter((s) => (s === site ? e.target.checked : d.sources.includes(s)));
            changed();
          } }), site))));
  },

  more: () => {
    const d = form.data;
    return card('more', el('div', { class: 'fields' },
      el('div', { class: 'field', 'data-field': 'google_sheet_id' },
        el('label', { for: 'f-sheet' }, t('google_sheet_id')),
        el('input', { type: 'text', id: 'f-sheet', value: d.google_sheet_id || '',
          oninput: (e) => { d.google_sheet_id = e.target.value.trim() || null; changed(); } }),
        hint('google_sheet_id_hint')),
      numberField('max_requests_per_site', { digits: 0 }), numberField('max_pages_per_site', { digits: 0 })),
    form.id ? el('p', { class: 'hint', style: 'margin-top:12px' }, t('kept_keys')) : null);
  },
};
const ORDER = ['search', 'values', 'home', 'places', 'neighborhoods', 'flood', 'weights', 'sites', 'more'];

function limit(place, key, i, options) {
  return el('div', { class: 'field' }, el('label', { for: 'f-' + key + '-' + i }, t(key)),
    numberInput(place, key, key + '-' + i, options));
}

function redraw(...sections) {
  sections.forEach((name) => {
    if ($('s-' + name)) keepFocus(() => $('s-' + name), () => $('s-' + name).replaceWith(SECTIONS[name]()));
  });
}

function missingFor(name) {
  const d = form.data;
  if (name === 'access') return !d.places.some((p) => given(p.max_straight_km) || given(p.max_walk_to_stop_m));
  if (name === 'flood') return !d.flood_enabled || !Object.keys(d.flood_maps).length;
  if (name === 'condo_fee') return !given(d.max_condo_fee);
  if (name === 'neighborhood') return !d.tiers.some((x) => x.neighborhoods.length || x.near_place !== null || x.rest);
  return false;
}

// The same division the program does when it saves: 100 points, largest remainders.
function points(d) {
  const asked = Object.entries(d.weights).filter(([name, v]) => v > 0 && !missingFor(name));
  const total = asked.reduce((sum, [, v]) => sum + v, 0);
  if (!total) return {};
  if (Math.abs(total - 100) < 1e-9) return Object.fromEntries(asked);
  const shares = asked.map(([name, v]) => [name, (100 * v) / total]);
  const out = Object.fromEntries(shares.map(([name, v]) => [name, Math.floor(v)]));
  const left = 100 - Object.values(out).reduce((a, b) => a + b, 0);
  shares.sort((a, b) => (b[1] % 1) - (a[1] % 1)).slice(0, left).forEach(([name]) => { out[name] += 1; });
  return out;
}

function namesNotice() {
  const region = form.region;
  if (!region.has_neighborhoods) return el('p', { class: 'hint', style: 'margin-top:6px' }, t('names_none'));
  if (region.neighborhoods !== null) return null;
  return el('div', { class: 'row', style: 'margin-top:8px' }, el('span', { class: 'hint' }, t('names_missing')),
    button(t('names_download'), guard(async (e) => {
      e.target.disabled = true;
      e.target.textContent = t('names_downloading');
      try {
        form.region = await ask('regions/' + region.id + '/neighborhoods', {});
      } finally {
        redraw('neighborhoods');
      }
    })));
}

function names(object, key, used, update) {
  const official = form.region.neighborhoods || [];
  const byKey = new Map(official.map((n) => [nameKey(n), n]));
  const add = (raw) => {
    const found = raw.split(',').map((n) => n.trim()).filter((n) => nameKey(n));
    const taken = used();
    const repeated = found.filter((n) => taken.has(nameKey(n)));
    if (repeated.length) toast(t('err_repeated', { name: repeated.join(', ') }), true);
    const fresh = found.filter((n) => !taken.has(nameKey(n))).map((n) => byKey.get(nameKey(n)) || n);
    if (!fresh.length) return;
    object[key] = object[key].concat(fresh);
    update();
  };
  const listId = 'names-' + form.region.id;
  if (!$(listId)) {
    document.body.append(el('datalist', { id: listId }, official.map((n) => el('option', { value: n }))));
  } else if ($(listId).childElementCount !== official.length) {
    $(listId).replaceChildren(...official.map((n) => el('option', { value: n })));
  }
  const free = official.filter((n) => !used().has(nameKey(n)));
  return el('div', null,
    el('div', { class: 'chips' },
      object[key].map((name) => {
        const unknown = official.length > 0 && !byKey.has(nameKey(name));
        return el('span', { class: 'chip' + (unknown ? ' unknown' : '') },
          name + (unknown ? ' (' + t('name_unknown') + ')' : ''),
          el('button', { type: 'button', 'aria-label': t('remove') + ' ' + name, onclick: () => {
            object[key] = object[key].filter((n) => n !== name);
            update();
          } }, '×'));
      }),
      el('input', { type: 'text', list: listId, placeholder: t('add_name'), 'aria-label': t('add_name'),
        onkeydown: (e) => { if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); add(e.target.value); } },
        onchange: (e) => later(e.target, () => add(e.target.value)) })),
    free.length ? el('details', { class: 'pick' }, el('summary', null, t('pick_names')),
      el('div', null, free.map((n) => el('button', { type: 'button', onclick: (e) => {
        // Keeps the list open: the chip goes in and only this name leaves the list.
        object[key] = object[key].concat([n]);
        const chips = e.target.closest('.pick').previousElementSibling;
        document.querySelectorAll('.pick button').forEach((b) => {
          if (b !== e.target && b.textContent === n) b.remove();
        });
        chips.insertBefore(el('span', { class: 'chip' }, n, el('button', { type: 'button',
          'aria-label': t('remove') + ' ' + n, onclick: () => {
            object[key] = object[key].filter((x) => x !== n);
            update();
          } }, '×')), chips.lastElementChild);
        e.target.remove();
        changed();
      } }, n)))) : null);
}

function markPoint(place, done) {
  const [south, west, north, east] = form.region.bbox;
  const box = el('div', { id: 'pointmap', role: 'region', 'aria-label': t('mark_map') });
  let point = given(place.lat) ? [place.lat, place.lon] : null;
  const use = button(t('use_point'), () => {
    [place.lat, place.lon] = point.map((v) => Math.round(v * 1e6) / 1e6);
    closeDialog();
    done();
  }, 'primary', { disabled: !point });
  dialog(true, el('h2', null, t('mark_map_hint', { name: place.name || t('this_place') })),
    el('p', { class: 'hint' }, t('mark_map_keys')), box,
    el('div', { class: 'row' }, button(t('cancel'), closeDialog), use));
  const map = L.map(box, still());
  tiles().addTo(map);
  let pin = null;
  const put = () => {
    if (pin) pin.remove();
    pin = L.circleMarker(point, { radius: 9, color: '#fff', weight: 2, fillColor: TIER_COLORS[0], fillOpacity: 1 }).addTo(map);
    use.disabled = false;
  };
  if (point) { map.setView(point, 15); put(); } else map.fitBounds([[south, west], [north, east]]);
  map.on('click', (e) => { point = [e.latlng.lat, e.latlng.lng]; put(); });
  box.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.target !== box) return;
    const at = map.getCenter();
    point = [at.lat, at.lng];
    put();
    say(t('point_marked'));
  });
  $('dialog').addEventListener('close', () => map.remove(), { once: true });
}

function drawForm() {
  view = null;
  unread = new Map();
  $('main').replaceChildren(el('div', { class: 'criteria' },
    el('nav', { 'aria-label': t('sections') }, ORDER.map((name) => el('button', { type: 'button', 'data-section': name,
      onclick: () => goTo(name) }, t('s_' + name)))),
    el('div', { class: 'sheet' },
      el('div', { class: 'field jump' }, el('label', { for: 'jump' }, t('go_to')),
        el('select', { id: 'jump', onchange: (e) => goTo(e.target.value) }, ORDER.map((name) => el('option', { value: name }, t('s_' + name))))),
      ORDER.map((name) => SECTIONS[name]()), el('div', { class: 'savebar', id: 'savebar' }))));
  drawSave();
  const sheet = document.querySelector('.sheet');
  sheet.addEventListener('scroll', markSection, { passive: true });
  markSection();
}

function goTo(name) {
  $('s-' + name).scrollIntoView();
  focusOn($('s-' + name).querySelector('h2'));
}

// Which section is on the screen, in the index at the side.
function markSection() {
  const sheet = document.querySelector('.sheet');
  if (!sheet) return;
  const top = sheet.getBoundingClientRect().top + 120;
  const atEnd = sheet.scrollTop + sheet.clientHeight >= sheet.scrollHeight - 4;
  const here = atEnd && sheet.scrollTop > 0 ? ORDER[ORDER.length - 1]
    : ORDER.filter((name) => $('s-' + name).getBoundingClientRect().top <= top).pop() || ORDER[0];
  document.querySelectorAll('[data-section]').forEach((b) => {
    if (b.dataset.section === here) b.setAttribute('aria-current', 'true'); else b.removeAttribute('aria-current');
  });
}

function drawSave() {
  // The same buttons stay: replaced under the mouse, a click on them would be lost.
  const now = String([form && form.id, dirty(), unread.size > 0, Boolean(running())]);
  if (!$('savebar') || $('savebar').dataset.now === now) return;
  $('savebar').dataset.now = now;
  keepFocus(() => $('savebar'), () => drawSaveNow($('savebar')));
}

function drawSaveNow(bar) {
  if (!form.id) {
    bar.replaceChildren(
      button(t('save_search'), guard(() => save('search')), 'primary', { disabled: running() }),
      button(t('create'), guard(() => save(null))),
      button(t('cancel'), guard(async () => { form = null; if (search()) await showTab('results'); else startNew(); drawTop(); }), 'plain'));
    return;
  }
  const clean = !dirty() && !unread.size;
  bar.replaceChildren(...[
    button(t('save_update'), guard(() => save('update')), 'primary', { disabled: clean || running() }),
    button(t('save'), guard(() => save(null)), '', { disabled: clean }),
    clean ? null : button(t('discard'), () => { form.data = copy(form.saved); drawTop(); drawForm(); }, 'plain'),
    clean ? null : el('span', { class: 'muted push' }, t('unsaved')),
  ].filter(Boolean));
}

async function save(then) {
  document.querySelectorAll('.sheet [data-field]').forEach((box) => flag(box, null));
  if (unread.size) { // text the page could not read as a number
    unread.forEach((_, field) => {
      const input = $('f-' + field);
      if (input) flag(input.closest('[data-field]'), t('err_number'), input);
    });
    toast(t('fix'), true);
    showFirst();
    return;
  }
  let answer;
  const freeze = (on) => { $('main').inert = on; $('top').inert = on; };
  freeze(true); // nothing typed meanwhile is lost, and one click saves once
  try {
    answer = await ask(form.id ? 'searches/' + form.id : 'searches', { form: form.data, version: form.version });
  } catch (error) {
    if (!error.problems || error.status !== 422) throw error;
    showProblems(error.problems);
    return;
  } finally {
    freeze(false);
  }
  const created = !form.id;
  form = null;
  await refresh();
  current = answer.id;
  results = failing = null;
  toast(answer.backup ? t('saved_backup', { path: answer.backup }) : t('saved'));
  if (then) {
    await run(then);
    await showTab('results');
  } else {
    await showTab(created ? 'results' : 'form');
  }
}

function showProblems(problems) {
  const loose = [];
  problems.forEach((problem) => {
    const boxes = [...document.querySelectorAll('.sheet [data-field]')];
    const box = boxes.find((b) => b.dataset.field === problem.field);
    if (box) flag(box, explain(problem));
    else loose.push(explain(problem));
  });
  toast([t('fix'), ...loose].join(' '), true);
  showFirst();
}

function showFirst() {
  const first = document.querySelector('.sheet .invalid');
  if (!first) return;
  first.scrollIntoView({ block: 'center' });
  focusOn(first.querySelector('[aria-invalid]'));
}

// --- results ----------------------------------------------------------------------------------

const loadResults = () => ask('searches/' + current + '/results');

const amount = (p) => (results.mode === 'rent' ? (given(p.total) ? p.total : p.price) : p.price);
const located = (p) => given(p.lat) && given(p.lon);
const place = (p) => p.neighborhood || p.neighborhood_listing;

function color(p) {
  if (!p.passes) return FAIL_COLOR;
  const i = results.tiers.indexOf(p.tier);
  return i < 0 ? NO_TIER_COLOR : TIER_COLORS[Math.min(i, TIER_COLORS.length - 1)];
}

function drawResults(filters) {
  if (!results.total) {
    view = null;
    const now = running() && app.job.search === current;
    $('main').replaceChildren(el('div', { class: 'blank' },
      el('h2', null, t(now ? 'first_run' : 'never_ran')), el('p', null, t(now ? 'first_run_hint' : 'never_ran_hint')),
      now ? null : el('div', { class: 'row' }, button(t('tab_form'), guard(() => showTab('form'))),
        button(t('run_search'), confirmSearch, 'primary', { disabled: running() }))));
    return;
  }
  view = {
    filters: filters || { failing: false, text: '', neighborhood: '', max: null, area: null, bedrooms: '', parking: false, located: false, sort: 'score' },
    limit: PAGE, selected: null, markers: new Map(), map: null, floods: new Map(),
  };
  const f = view.filters;
  const box = el('div', { class: 'mapbox' }, el('div', { id: 'map', role: 'region', 'aria-label': t('map_label') }), legend());
  const again = () => { view.limit = PAGE; drawList(); };
  const small = (key, label, options) => el('div', { 'data-field': 'q-' + key },
    numberInput(f, key, 'q-' + key, { placeholder: label, then: again, ...options }));
  const text = el('input', { type: 'text', placeholder: t('filter_text'), 'aria-label': t('filter_text'), value: f.text,
    oninput: (e) => { f.text = e.target.value; again(); } });
  cover(false);
  // On a narrow screen the list and the map take turns.
  const turns = el('div', { class: 'segment turns', role: 'group', 'aria-label': t('see') }, ['list', 'map'].map((name) =>
    el('button', { type: 'button', 'aria-pressed': String(name === 'list'), onclick: (e) => {
      document.querySelector('.results').dataset.see = name;
      press(e.target);
    } }, t('see_' + name))));
  $('main').replaceChildren(el('div', { class: 'results', 'data-see': 'list' }, turns,
    el('div', { class: 'side' },
      el('h2', { class: 'heard' }, t('tab_results')),
      results.outdated ? el('div', { class: 'notice small' }, t('outdated'),
        button(t('run_update'), guard(() => run('update')), 'plain', { disabled: running() })) : null,
      el('div', { class: 'filters' },
        el('div', { class: 'segment', role: 'group', 'aria-label': t('show') }, [false, true].map((value) =>
          el('button', { type: 'button', 'aria-pressed': String(f.failing === value), onclick: guard(async (e) => {
            const mine = view;
            if (value && !failing) {
              const answer = await ask('searches/' + current + '/results?failing=1');
              if (view !== mine) return;
              failing = answer.properties;
            }
            f.failing = value;
            press(e.target);
            f.neighborhood = '';
            fillNeighborhoods();
            select(null);
            again();
          }) }, t(value ? 'show_failing' : 'show_passing')))),
        el('div', { class: 'grid' }, text, el('select', { id: 'q-neighborhood', 'aria-label': t('filter_neighborhood'),
          onchange: (e) => { f.neighborhood = e.target.value; again(); } })),
        el('div', { class: 'three' }, small('max', t('filter_max')), small('area', t('filter_area')),
          choice(f, 'bedrooms', [['', t('filter_bedrooms')], ...['1', '2', '3', '4'].map((n) => [n, n + '+ ' + t('filter_bedrooms').toLowerCase()])],
            again, { 'aria-label': t('filter_bedrooms') })),
        el('div', { class: 'row small' }, ['parking', 'located'].map((key) => el('label', { class: 'check' },
          el('input', { type: 'checkbox', checked: f[key], onchange: (e) => { f[key] = e.target.checked; again(); } }), t('filter_' + key))),
        choice(f, 'sort', ['score', 'price', 'm2', 'discount', 'area'].map((k) => [k, t('sort_' + k)]), again,
          { 'aria-label': t('sort'), class: 'sort' }))),
      el('div', { class: 'list', id: 'list' }),
      footer()),
    box, el('aside', { class: 'detail', id: 'detail', 'aria-labelledby': 'detail-title', hidden: true })));
  fillNeighborhoods();
  drawMap();
  drawList(true);
}

const press = (chosen) => chosen.parentNode.querySelectorAll('button')
  .forEach((b) => b.setAttribute('aria-pressed', String(b === chosen)));

// The panel of a home takes the whole narrow screen: what is under it is out of reach.
function cover(on) {
  [$('top'), $('job'), document.querySelector('.side'), document.querySelector('.turns'), document.querySelector('.mapbox')]
    .filter(Boolean).forEach((node) => { node.inert = Boolean(on && narrow.matches); });
}
narrow.addEventListener('change', () => cover(view && view.selected));

function fillNeighborhoods() {
  const all = new Map();
  shownSet().forEach((p) => { if (place(p)) all.set(nameKey(place(p)), place(p)); });
  const pick = $('q-neighborhood');
  pick.replaceChildren(el('option', { value: '' }, t('filter_neighborhood')),
    ...[...all].sort((a, b) => a[1].localeCompare(b[1])).map(([key, name]) => el('option', { value: key }, name)));
  pick.value = view.filters.neighborhood;
  if (pick.value !== view.filters.neighborhood) { view.filters.neighborhood = ''; pick.value = ''; }
}

const shownSet = () => (view.filters.failing ? failing || [] : results.properties);

function filtered() {
  const f = view.filters;
  const words = nameKey(f.text);
  const least = Number(f.bedrooms) || 0;
  const list = shownSet().filter((p) =>
    (!words || nameKey((p.address || '') + ' ' + (p.neighborhood || '') + ' ' + (p.neighborhood_listing || '')).includes(words)) &&
    (!f.neighborhood || (place(p) && nameKey(place(p)) === f.neighborhood)) &&
    (!given(f.max) || (given(amount(p)) && amount(p) <= f.max)) &&
    (!given(f.area) || (given(p.area) && p.area >= f.area)) &&
    (!least || (given(p.bedrooms) && p.bedrooms >= least)) &&
    (!f.parking || p.parking > 0) &&
    (!f.located || located(p)));
  // What was not stated goes last, whatever the order.
  const by = { price: [amount, 1], m2: [(p) => p.price_per_m2, 1], discount: [(p) => p.discount, -1], area: [(p) => p.area, -1] }[f.sort];
  if (by) {
    const [value, sign] = by;
    list.sort((a, b) => {
      const [x, y] = [value(a), value(b)];
      if (!given(x) || !given(y)) return given(y) - given(x) || a.position - b.position;
      return sign * (x - y) || a.position - b.position;
    });
  }
  return list;
}

// A type this program does not know is shown in the site's own word.
const typeName = (type) => (app.text['type_' + type] === undefined ? type : t('type_' + type));
const onlyRent = (p) => results.mode === 'rent' && !given(p.total) && given(p.price);

function facts(p) {
  const out = [];
  if (given(p.area)) out.push(number(p.area, 0) + ' m²');
  if (given(p.bedrooms)) out.push(p.bedrooms === 1 ? t('bedrooms_1') : t('bedrooms_n', { n: p.bedrooms }));
  if (given(p.parking)) out.push(p.parking < 2 ? t('parking_' + p.parking) : t('parking_n', { n: p.parking }));
  return out;
}

function comparison(p) {
  if (!given(p.discount)) return null;
  const n = Math.round(p.discount);
  if (n > 0) return el('span', { class: 'good' }, t('off', { n }));
  return n < 0 ? el('span', null, t('over', { n: -n })) : null;
}

const joined = (parts) => parts.filter(Boolean).flatMap((x, i) => (i ? [' · ', x] : [x]));
const where = (p) => p.neighborhood || (p.neighborhood_listing ? t('stated_neighborhood', { name: p.neighborhood_listing }) : null);

function homeCard(p) {
  return el('li', null, el('button', { type: 'button', class: 'home', 'data-id': p.id, 'aria-current': String(view.selected === p.id),
    onclick: () => select(p, true) },
  el('span', { class: 'mark', style: 'background:' + color(p) }, number(p.score, 1), el('small', null, p.tier || '–')),
  el('span', { class: 'where' }, p.address || t('no_address')),
  el('span', { class: 'money' }, given(amount(p)) ? money(amount(p)) : t('ni')),
  el('span', { class: 'facts' }, joined([where(p), ...facts(p)])),
  el('span', { class: 'facts' }, joined([onlyRent(p) ? el('span', { class: 'warn' }, t('rent_only')) : null, comparison(p),
    p.failures.length ? el('span', { class: 'bad' }, p.failures.join('; ')) : null,
    !p.failures.length && p.to_confirm.length ? el('span', { class: 'warn' }, t('to_confirm_n', { n: p.to_confirm.length })) : null,
    located(p) ? null : t('unlocated_chip')]))));
}

function drawList(fit) {
  const list = filtered();
  const f = view.filters;
  view.shown = list;
  const off = list.filter((p) => !located(p)).length;
  const all = f.failing ? results.total - results.passing : results.passing;
  const some = t('count_some', { shown: number(list.length), all: number(all) });
  const count = list.length === all ? t('count_homes', { n: number(all) }) : some;
  say(list.length === all ? t(f.failing ? 'count_all_failing' : 'count_all', { n: number(all) }) : some);
  const nodes = [el('div', { class: 'sum small' },
    el('p', null, el('strong', null, count), off ? el('span', { class: 'muted' }, t('unlocated', { n: number(off) })) : null),
    button(t('files'), files))];
  if (!list.length) {
    const none = !shownSet().length && !f.failing;
    nodes.push(el('div', { class: 'blank', style: 'margin-top:40px' }, el('p', null, el('strong', null, t(none ? 'none_pass' : 'none_match'))),
      none ? el('p', null, t('none_pass_hint')) : button(t('clear_filters'), () => drawResults({ failing: f.failing, text: '', neighborhood: '',
        max: null, area: null, bedrooms: '', parking: false, located: false, sort: f.sort }))));
  }
  nodes.push(el('ol', null, list.slice(0, view.limit).map(homeCard)));
  if (list.length > view.limit) {
    nodes.push(el('div', { style: 'padding:12px 14px' }, button(t('more', { n: number(Math.min(PAGE, list.length - view.limit)) }), () => {
      const top = $('list').scrollTop;
      view.limit += PAGE;
      drawList();
      $('list').scrollTop = top;
      focusOn(document.querySelectorAll('.home')[view.limit - PAGE]);
    })));
  }
  $('list').replaceChildren(...nodes);
  $('list').scrollTop = 0;
  drawMarkers(list, fit);
}

function footer() {
  return el('details', { class: 'foot small' },
    el('summary', null, t('analysed', { total: number(results.total) })),
    el('p', { style: 'margin:8px 0 2px;font-weight:550' }, t('runs')),
    results.runs.map((r) => el('p', { class: 'muted' }, t('run_line', {
      site: r.site, when: new Date(r.started_at).toLocaleString(lang(), { dateStyle: 'short', timeStyle: 'short' }),
      seen: number(r.seen), new: number(r.new), gone: number(r.gone) }) + (r.complete ? '' : ' (' + t('run_partial') + (r.note ? ': ' + r.note : '') + ')'))),
    results.attribution.length ? el('p', { class: 'muted', style: 'margin-top:8px' }, results.attribution.join(' ')) : null);
}

async function download(kind, ending) {
  const name = search().name.replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-|-$/g, '') || current;
  const blob = await (await api('searches/' + current + '/' + kind)).blob();
  const url = URL.createObjectURL(blob);
  el('a', { href: url, download: name + ending }).click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

// The files of the result: the spreadsheet and the map to install inside it.
function files() {
  const id = results.google_sheet_id;
  dialog(true,
    el('h2', null, t('files')),
    results.outdated ? el('div', { class: 'box warn' }, t('files_outdated')) : null,
    el('div', { class: 'file' },
      el('div', null, el('h3', null, t('file_sheet')), el('p', { class: 'muted' }, t(results.has_sheet ? 'file_sheet_hint' : 'err_no_sheet'))),
      button(t('download'), guard(() => download('sheet', '.xlsx')), 'primary', { disabled: !results.has_sheet, 'aria-label': t('download') + ': ' + t('file_sheet') })),
    el('div', { class: 'file' },
      el('div', null, el('h3', null, t('file_map')), el('p', { class: 'muted' }, t('file_map_hint'))),
      button(t('download'), guard(() => download('map', '-' + t('file_map_ending') + '.zip')), 'primary', { 'aria-label': t('download') + ': ' + t('file_map') })),
    el('details', null, el('summary', null, t('map_steps')),
      el('ol', { class: 'steps-list' }, [1, 2, 3, 4, 5].map((n) => el('li', null, t('map_step_' + n, { tab: results.tab, menu: results.map_menu }))))),
    el('div', { class: 'row' },
      id ? link('https://docs.google.com/spreadsheets/d/' + encodeURIComponent(id), t('open_google')) : null,
      button(t('close'), closeDialog)));
}

// --- map ------------------------------------------------------------------------------------------

const tiles = () => L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
  maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
});

function legend() {
  const maps = results.flood_maps.filter((m) => m.drawable);
  return el('details', { class: 'legend', open: true }, el('summary', null, t('legend')),
    el('p', null, t('map_tiers')),
    el('div', { class: 'dots' }, results.tiers.map((name, i) => el('span', null,
      el('span', { class: 'dot', style: 'background:' + TIER_COLORS[Math.min(i, TIER_COLORS.length - 1)] }), name)),
    el('span', null, el('span', { class: 'dot', style: 'background:' + NO_TIER_COLOR }), t('no_tier')),
    el('span', null, el('span', { class: 'dot hollow', style: 'border-color:' + FAIL_COLOR }), t('map_failing'))),
    maps.length ? [el('p', { title: t('map_flood_hint') }, t('map_flood')), maps.map((m, i) => el('label', { class: 'check' },
      el('input', { type: 'checkbox', 'data-flood': m.id, onchange: guard((e) => toggleFlood(m.id, i, e.target.checked)) }),
      el('span', null, el('span', { class: 'dot area', style: 'background:' + FLOOD_COLORS[i % FLOOD_COLORS.length] }), m.name)))] : null);
}

// No sliding or zooming motion for who asked the system for less of it.
const still = () => (calm ? { zoomAnimation: false, fadeAnimation: false, markerZoomAnimation: false, inertia: false } : {});

function drawMap() {
  const node = $('map');
  if (!window.L) {
    node.className = 'none';
    node.textContent = t('map_offline');
    return;
  }
  const map = L.map(node, { preferCanvas: true, ...still() });
  view.map = map;
  tiles().addTo(map);
  map.createPane('flood').style.zIndex = 350; // under the homes
  map.getPane('flood').style.pointerEvents = 'none';
  view.floodCanvas = L.canvas({ pane: 'flood' });
  view.homes = L.layerGroup().addTo(map);
  const [south, west, north, east] = results.bbox;
  map.fitBounds([[south, west], [north, east]]);
  results.places.forEach((p) => L.marker([p.lat, p.lon], {
    title: p.name, alt: p.name,
    icon: L.divIcon({ className: 'pin', html: '★', iconSize: [26, 26] }),
  }).bindTooltip(el('span', null, p.name)).addTo(map));
}

async function toggleFlood(id, i, on) {
  const mine = view;
  if (!mine.map) return;
  if (!on) {
    if (mine.floods.has(id)) mine.floods.get(id).remove();
    return;
  }
  if (!mine.floods.has(id)) {
    const shapes = await ask('searches/' + current + '/flood/' + encodeURIComponent(id));
    const tint = FLOOD_COLORS[i % FLOOD_COLORS.length];
    mine.floods.set(id, L.polygon(shapes, { pane: 'flood', renderer: mine.floodCanvas, interactive: false,
      stroke: true, weight: 1, color: tint, opacity: 0.6, fillColor: tint, fillOpacity: 0.3 }));
  }
  const box = document.querySelector('[data-flood="' + id + '"]');
  if (view === mine && box && box.checked) mine.floods.get(id).addTo(mine.map);
}

// What fails is a ring, not a dot: for some people its red looks like the color of a tier.
const look = (p) => (p.passes
  ? { radius: 7, color: '#fff', weight: 1.2, fillColor: color(p), fillOpacity: 0.95 }
  : { radius: 5, color: color(p), weight: 2.5, fillColor: '#fff', fillOpacity: 1 });

// The selected home grows and gets a dark ring apart from its color; what fails stays a ring.
function highlight(p) {
  const marker = view.markers.get(p.id);
  if (!marker) return;
  view.halo = L.circleMarker(marker.getLatLng(), { radius: 14, stroke: false, fillColor: '#16231d', fillOpacity: 1, interactive: false })
    .addTo(view.homes);
  marker.setStyle(p.passes ? { color: '#fff', weight: 2.5, fillOpacity: 1 } : { weight: 4.5 }).setRadius(p.passes ? 10 : 8).bringToFront();
}

function drawMarkers(list, fit) {
  if (!view.map) return;
  view.homes.clearLayers();
  view.markers = new Map();
  const points = list.filter(located);
  // The best ones last, on top.
  [...points].reverse().forEach((p) => {
    const marker = L.circleMarker([p.lat, p.lon], look(p));
    marker.on('click', () => select(p, false));
    marker.bindTooltip(() => el('span', null, [p.tier || t('no_tier'), t('score') + ' ' + number(p.score, 1),
      given(amount(p)) ? money(amount(p)) : t('ni')].join(' · ')));
    marker.addTo(view.homes);
    view.markers.set(p.id, marker);
  });
  const chosen = points.find((p) => p.id === view.selected);
  if (chosen) highlight(chosen);
  const all = points.map((p) => [p.lat, p.lon]);
  if (fit && all.length) view.map.fitBounds(all, { padding: [30, 30], maxZoom: 15 });
}

function select(p, move) {
  const before = view.selected;
  view.selected = p ? p.id : null;
  const old = before && shownSet().find((x) => x.id === before);
  if (view.halo) view.homes.removeLayer(view.halo);
  if (old && view.markers.has(before)) view.markers.get(before).setStyle(look(old)).setRadius(look(old).radius);
  document.querySelectorAll('.home').forEach((n) => n.setAttribute('aria-current', String(p !== null && n.dataset.id === p.id)));
  const panel = $('detail');
  const had = !panel.hidden && panel.contains(document.activeElement);
  panel.hidden = !p;
  cover(p);
  const cardOf = (id) => [...document.querySelectorAll('.home')].find((n) => n.dataset.id === id);
  if (!p) {
    if (had) focusOn(cardOf(before));
    return;
  }
  const marker = view.markers.get(p.id);
  if (marker) {
    highlight(p);
    if (move) {
      const zoom = Math.max(view.map.getZoom(), 15);
      const wide = panel.offsetWidth < view.map.getSize().x * 0.8;
      const at = view.map.project([p.lat, p.lon], zoom).add([wide ? panel.offsetWidth / 2 : 0, 0]);
      view.map.setView(view.map.unproject(at, zoom), zoom);
    }
  }
  if (!move) {
    const item = cardOf(p.id);
    if (item) item.scrollIntoView({ block: 'nearest' });
  }
  panel.replaceChildren(...detail(p));
  panel.scrollTop = 0;
  focusOn($('detail-title'));
}

function lines(pairs) {
  return el('dl', null, pairs.filter(Boolean).map(([name, value, bad]) =>
    [el('dt', null, name), el('dd', { class: bad ? 'bad' : '' }, given(value) ? value : t('ni'))]));
}

function detail(p) {
  const cash = (key) => (given(p[key]) ? money(p[key]) : null);
  const flagText = (v) => (v === true ? t('yes') : v === false ? t('no') : null);
  const rent = results.mode === 'rent';
  const twins = located(p) ? view.shown.filter((x) => x.id !== p.id && x.lat === p.lat && x.lon === p.lon) : [];
  const priced = given(amount(p));
  return [
    el('header', null, el('h2', { id: 'detail-title' }, p.address || t('no_address')), button(t('close'), () => select(null), 'plain')),
    el('p', { class: 'muted' }, joined([where(p), p.type ? typeName(p.type) : null, p.tier ? t('tier_name', { name: p.tier }) : null])),
    el('p', { class: 'big' }, priced ? money(amount(p)) : t('ni')),
    rent && priced ? el('p', { class: 'muted' }, t(given(p.total) ? 'per_month' : 'rent_only')) : null,
    el('p', null, joined([...facts(p), comparison(p)])),
    el('p', { style: 'margin-top:12px' }, link(p.link, t('open_listing') + ' (' + p.site + ')', { class: 'btn primary', style: 'display:inline-block;text-decoration:none' })),
    p.failures.length ? el('div', { class: 'box bad' }, el('strong', null, t('fails')), el('ul', null, p.failures.map((x) => el('li', null, x)))) : null,
    p.to_confirm.length ? el('div', { class: 'box warn' }, el('strong', null, t('to_confirm')), el('ul', null, p.to_confirm.map((x) => el('li', null, x)))) : null,
    el('h3', null, t('d_points')),
    el('div', { class: 'points' }, Object.entries(results.weights).filter(([, max]) => max > 0).map(([name, max]) => {
      const earned = p.points[name] || 0;
      return [el('span', null, t('c_' + name)),
        el('i', null, el('b', { style: 'width:' + Math.min(100, (100 * earned) / max) + '%' })),
        el('span', { class: 'n' }, t('d_points_of', { earned: number(earned), max: number(max) }))];
    }), el('strong', null, t('score')), el('span'), el('strong', { class: 'n' }, number(p.score))),
    el('h3', null, t('d_costs')),
    lines([
      [t('f_price_' + results.mode), cash('price')], [t('f_condo_fee'), cash('condo_fee')], [t('f_property_tax'), cash('property_tax')],
      rent ? [t('f_other_fees'), cash('other_fees')] : null, rent ? [t('f_total'), cash('total')] : null,
      [t('f_price_per_m2'), cash('price_per_m2')], [t('f_reference_per_m2'), cash('reference_per_m2')]]),
    el('h3', null, t('d_home')),
    lines([
      [t('f_area'), given(p.area) ? number(p.area) + ' m²' : null], [t('f_bedrooms'), given(p.bedrooms) ? String(p.bedrooms) : null],
      [t('f_bedrooms_text'), given(p.bedrooms_text) ? String(p.bedrooms_text) : null], [t('f_bathrooms'), given(p.bathrooms) ? String(p.bathrooms) : null],
      [t('f_parking'), given(p.parking) ? String(p.parking) : null], [t('f_floor'), given(p.floor) ? String(p.floor) : null],
      [t('f_elevator'), flagText(p.elevator)], [t('f_furnished'), p.furnished ? t(p.furnished) : null], [t('f_pets'), flagText(p.pets)]]),
    el('h3', null, t('d_place')),
    lines([
      [t('f_neighborhood'), p.neighborhood], [t('f_neighborhood_listing'), p.neighborhood_listing],
      ...results.flood_maps.map((m) => {
        const known = Object.prototype.hasOwnProperty.call(p.flood, m.id);
        const far = p.flood[m.id];
        return [t('distance_to', { name: m.name }), !known ? null : far === null ? t('far') : number(far, 0) + ' m',
          known && far !== null && far < m.min_distance_m];
      }),
      ...Object.entries(p.access_km).map(([name, km]) => [t('distance_to', { name }), given(km) ? number(km) + ' km' : null]),
      ...Object.entries(p.transit).map(([name, text]) => [t('line_to', { name }), text])]),
    p.others.length ? [el('h3', null, t('also_at')), el('p', { class: 'row' }, p.others.map((o) => link(o.link, o.site)))] : null,
    twins.length ? [el('h3', null, t('same_point')), el('div', { class: 'row' }, twins.slice(0, 12).map((x) =>
      button(number(x.score) + ' · ' + (given(amount(x)) ? money(amount(x)) : t('ni')), () => select(x, false), 'plain')))] : null,
  ].flat().filter(Boolean);
}

// --- start ------------------------------------------------------------------------------------------

window.addEventListener('beforeunload', (e) => { if (app && dirty()) e.preventDefault(); });

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && view && view.selected && !$('dialog').open) select(null);
});

(async () => {
  try {
    await refresh();
  } catch (error) {
    // The texts come with the state: without it, both languages.
    const refused = error.status === 403;
    $('main').replaceChildren(el('div', { class: 'blank' }, el('p', null, refused
      ? 'Este endereço não vale mais. Abra a página de novo pela janela do House Hunter ou pelo endereço que apareceu no terminal. / This address is no longer valid. Open the page again from the House Hunter window or by the address shown in the terminal.'
      : 'O programa não está respondendo. O House Hunter ainda está aberto? / The program is not answering. Is House Hunter still open?')));
    return;
  }
  let last = null;
  try { last = localStorage.getItem('search'); } catch (error) { /* private window */ }
  const first = app.searches.find((s) => s.id === last) || app.searches[0];
  if (app.job && app.job.status !== 'running' && app.job.status !== 'stopping') app.job.dismissed = true;
  follow();
  if (first) { current = first.id; await showTab('results'); } else startNew();
  drawTop();
})().catch(complain);
