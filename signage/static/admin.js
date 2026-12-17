/* Office Signage admin page. */
'use strict';

const $ = (sel) => document.querySelector(sel);
const itemsEl = $('#items');
let items = [];
let settings = {};
let playingIds = new Set();

// ---- helpers ---------------------------------------------------------------

async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  if (!res.ok) throw new Error(await errorText(res));
  return res.status === 204 ? null : res.json();
}

async function errorText(res) {
  try {
    const data = await res.json();
    if (typeof data.detail === 'string') return data.detail;
    if (Array.isArray(data.detail)) return data.detail.map((d) => d.msg).join('; ');
  } catch { /* not JSON */ }
  return `Request failed (${res.status})`;
}

let toastTimer;
function toast(message, isError = false) {
  const el = $('#toast');
  el.textContent = message;
  el.classList.toggle('error', isError);
  el.classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add('hidden'), isError ? 6000 : 2200);
}

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, '');
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const c of children) el.append(c);
  return el;
}

function formatSize(bytes) {
  if (!bytes) return '';
  const mb = bytes / 1048576;
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.ceil(bytes / 1024)} KB`;
}

const KIND_LABEL = { image: 'Image', video: 'Video', web: 'Website', slides: 'Presentation' };
const MAIN_PLAYLIST = 1;

let playlists = [];
let filterPlaylist = 'all';
try { filterPlaylist = localStorage.getItem('signage.filter') || 'all'; } catch { /* private mode */ }

// ---- content list ------------------------------------------------------------

async function loadItems() {
  items = await api('GET', '/api/items');
  renderItems();
}

function visibleItems() {
  if (filterPlaylist === 'all') return items;
  const id = Number(filterPlaylist);
  return items.filter((i) => (i.playlists || []).includes(id));
}

// Uploads and new websites go on the playlist being viewed (Main when viewing all).
function targetPlaylists() {
  return filterPlaylist === 'all' ? [MAIN_PLAYLIST] : [Number(filterPlaylist)];
}

function renderItems() {
  const shown = visibleItems();
  itemsEl.replaceChildren(...shown.map(renderItem));
  $('#empty').classList.toggle('hidden', shown.length > 0);
  const active = shown.filter((i) => i.enabled).length;
  $('#summary').textContent = shown.length ? `${active} of ${shown.length} active` : '';
  const target = playlists.find((p) => p.id === targetPlaylists()[0]);
  $('#addTarget').textContent = target ? target.name : 'Main';
}

// ---- screenshot mode ---------------------------------------------------------

const DEFAULT_REFRESH = 300;
const DEFAULT_WAIT_SECONDS = 2;

function isScreenshot(item) {
  return item.kind === 'web' && item.mode === 'screenshot';
}

function shotSrc(item) {
  return `${item.shot_url}?t=${encodeURIComponent(item.shot_at || '')}`;
}

function shotStatusText(item) {
  if (item.shot_error) return { text: `Screenshot failed: ${item.shot_error}`, error: true };
  if (item.shot_at) return { text: `Last screenshot ${item.shot_at.replace('T', ' ')}`, error: false };
  return { text: item.enabled ? 'Taking first screenshot…' : 'Turn on Show to take screenshots', error: false };
}

function renderScreenshotRow(item, save) {
  const mode = h('select', {
    'aria-label': 'How to show the website',
    onchange: (e) => save({ mode: e.target.value }, e.target.value === 'screenshot' ? 'Screenshot mode on' : 'Live page'),
  },
  h('option', { value: 'live', selected: !isScreenshot(item) }, 'Live page'),
  h('option', { value: 'screenshot', selected: isScreenshot(item) }, 'Screenshot'));

  const row = h('div', { class: 'row shot-row' }, h('label', { class: 'duration' }, 'Show as', mode));
  if (!isScreenshot(item)) return row;

  const login = h('select', {
    'aria-label': 'Saved sign-in used for the screenshot',
    onchange: (e) => save({ login_id: e.target.value ? Number(e.target.value) : null }),
  },
  h('option', { value: '', selected: !item.login_id }, 'None'),
  ...logins.map((l) => h('option', { value: l.id, selected: item.login_id === l.id }, l.name)));
  row.append(h('label', { class: 'duration', title: 'Add sign-ins under Saved sign-ins' }, 'Sign-in', login));

  const refresh = h('input', {
    type: 'number', min: 30, value: item.refresh ?? '', placeholder: `${DEFAULT_REFRESH} (default)`,
    'aria-label': 'Seconds between screenshots',
    onchange: (e) => save({ refresh: e.target.value ? Number(e.target.value) : null }),
  });
  const wait = h('input', {
    type: 'number', min: 0, max: 60, step: 0.5,
    value: item.wait_ms == null ? '' : item.wait_ms / 1000, placeholder: `${DEFAULT_WAIT_SECONDS} (default)`,
    'aria-label': 'Seconds to wait after the page loads',
    onchange: (e) => save({ wait_ms: e.target.value === '' ? null : Math.round(Number(e.target.value) * 1000) }),
  });
  const status = shotStatusText(item);
  row.append(
    h('label', { class: 'duration', title: 'How often the server takes a new screenshot' }, 'Update every (s)', refresh),
    h('label', { class: 'duration', title: 'Time for charts to draw before the picture is taken' }, 'Wait (s)', wait),
    h('button', {
      class: 'btn small', type: 'button', disabled: !item.enabled,
      onclick: async () => {
        try {
          await api('POST', `/api/items/${item.id}/capture`);
          toast('Taking a new screenshot');
        } catch (err) { toast(err.message, true); }
      },
    }, 'Update now'),
    h('button', {
      class: 'btn small', type: 'button',
      title: 'Open the page in the server browser to accept cookies or close pop-ups; the result is saved',
      onclick: async () => {
        $('#signinName').textContent = `Set up: ${item.title}`;
        openSignIn({ name: `Set up: ${item.title}`, start_url: item.url }, `/api/items/${item.id}/setup`);
      },
    }, 'Set up page'),
    h('span', { class: `shot-status${status.error ? ' error' : ''}` }, status.text),
  );
  return row;
}

// Refreshes screenshot status and thumbnails in place from /api/status.
function updateShots(shots) {
  for (const shot of shots) {
    const item = items.find((i) => i.id === shot.id);
    const li = itemsEl.querySelector(`.item[data-id="${shot.id}"]`);
    if (!item || !li) continue;
    const changed = item.shot_at !== shot.shot_at;
    item.shot_at = shot.shot_at;
    item.shot_error = shot.shot_error;
    item.shot_url = shot.shot_at ? `/shots/${shot.id}.jpg` : null;

    const statusEl = li.querySelector('.shot-status');
    if (statusEl) {
      const status = shotStatusText(item);
      statusEl.textContent = status.text;
      statusEl.classList.toggle('error', status.error);
    }
    if (changed && item.shot_url) {
      const thumb = li.querySelector('.thumb');
      const img = h('img', { class: 'thumb', src: shotSrc(item), alt: '' });
      thumb.replaceWith(img);
    }
  }
}

// Updates the "On screen" marks without rebuilding the list, so focus and edits survive.
function markPlaying() {
  for (const li of itemsEl.children) {
    li.classList.toggle('playing', playingIds.has(Number(li.dataset.id)));
  }
}

function durationPlaceholder(item) {
  if (item.kind === 'video') return 'Full length';
  if (item.kind === 'slides') return `${settings.image_seconds} per slide`;
  return `${item.kind === 'web' ? settings.web_seconds : settings.image_seconds} (default)`;
}

// ---- playlists on an item, and its schedule ------------------------------------

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

function renderPlaylistRow(item, save) {
  const row = h('div', { class: 'row playlist-row' }, h('span', { class: 'muted' }, 'Show on'));
  for (const p of playlists) {
    const box = h('input', {
      type: 'checkbox', checked: (item.playlists || []).includes(p.id),
      onchange: () => {
        const chosen = [...row.querySelectorAll('input:checked')].map((b) => Number(b.value));
        if (!chosen.length) {
          toast('An item needs at least one playlist; untick Show to hide it', true);
          box.checked = true;
          return;
        }
        save({ playlists: chosen }, 'Playlists saved').then(loadPlaylists);
      },
    });
    box.value = p.id;
    row.append(h('label', { class: 'chip-check' }, box, p.name));
  }
  return row;
}

function renderScheduleRow(item, save) {
  const summary = item.schedule_text || 'Always';
  const row = h('div', { class: 'row schedule-row' },
    h('span', { class: 'muted' }, 'Schedule'),
    h('span', { class: item.schedule_text ? 'schedule-text set' : 'schedule-text' }, summary),
    item.exclusive ? h('span', { class: 'badge working', title: 'While active, nothing else is shown' }, 'Only this') : '',
    item.schedule_text && !item.active_now ? h('span', { class: 'badge' }, 'Not showing now') : '',
  );

  const panel = h('div', { class: 'schedule-panel hidden' });
  const days = (item.days || '');
  const dayBoxes = DAYS.map((d, i) => {
    const box = h('input', { type: 'checkbox', checked: days.includes(String(i + 1)) });
    box.value = String(i + 1);
    return h('label', { class: 'chip-check' }, box, d);
  });
  const timeFrom = h('input', { type: 'time', value: item.time_from || '', 'aria-label': 'From time' });
  const timeTo = h('input', { type: 'time', value: item.time_to || '', 'aria-label': 'To time' });
  const dateFrom = h('input', { type: 'date', value: item.date_from || '', 'aria-label': 'From date' });
  const dateTo = h('input', { type: 'date', value: item.date_to || '', 'aria-label': 'To date' });
  const exclusive = h('input', { type: 'checkbox', checked: item.exclusive });
  panel.append(
    h('div', { class: 'row' }, h('span', { class: 'muted' }, 'Days'), ...dayBoxes,
      h('span', { class: 'muted small-note' }, '(none ticked = every day)')),
    h('div', { class: 'row' },
      h('label', { class: 'duration' }, 'From', timeFrom), h('label', { class: 'duration' }, 'to', timeTo),
      h('span', { class: 'muted small-note' }, 'time of day, empty = all day')),
    h('div', { class: 'row' },
      h('label', { class: 'duration' }, 'Dates', dateFrom), h('label', { class: 'duration' }, 'to', dateTo),
      h('span', { class: 'muted small-note' }, 'optional')),
    h('label', { class: 'switch' }, exclusive,
      'Only show this while it is active (e.g. lunch menu at lunch); the rest of the playlist pauses'),
    h('div', { class: 'row' },
      h('button', {
        class: 'btn small primary', type: 'button',
        onclick: () => save({
          days: dayBoxes.map((l) => l.firstChild).filter((b) => b.checked).map((b) => b.value).join('') || null,
          time_from: timeFrom.value || null,
          time_to: timeTo.value || null,
          date_from: dateFrom.value || null,
          date_to: dateTo.value || null,
          exclusive: exclusive.checked,
        }, 'Schedule saved'),
      }, 'Save schedule'),
      h('button', {
        class: 'btn small', type: 'button',
        onclick: () => save({ days: null, time_from: null, time_to: null, date_from: null, date_to: null,
          exclusive: false }, 'Schedule removed: always shown'),
      }, 'Always show'),
    ),
  );
  row.append(h('button', {
    class: 'btn small', type: 'button',
    onclick: () => panel.classList.toggle('hidden'),
  }, 'Edit'));
  return [row, panel];
}

function renderItem(item) {
  let thumb;
  if (item.kind === 'image') thumb = h('img', { class: 'thumb', src: item.url, alt: '', loading: 'lazy' });
  else if (item.kind === 'slides' && item.url) thumb = h('img', { class: 'thumb', src: item.url, alt: '', loading: 'lazy' });
  else if (item.kind === 'slides') thumb = h('div', { class: 'thumb' }, '📊');
  else if (item.kind === 'video') thumb = h('video', { class: 'thumb', src: `${item.url}#t=1`, muted: true, preload: 'metadata' });
  else if (isScreenshot(item) && item.shot_url) thumb = h('img', { class: 'thumb', src: shotSrc(item), alt: '' });
  else thumb = h('div', { class: 'thumb', title: item.url }, '🌐');

  const save = async (patch, message = 'Saved') => {
    try {
      const updated = await api('PATCH', `/api/items/${item.id}`, patch);
      Object.assign(item, updated);
      toast(message);
      renderItems();
    } catch (err) {
      toast(err.message, true);
      renderItems();
    }
  };

  const title = h('input', {
    class: 'title', value: item.title, maxlength: 200, 'aria-label': 'Title',
    onchange: (e) => save({ title: e.target.value }),
  });

  const duration = h('input', {
    type: 'number', min: 1, value: item.duration ?? '', placeholder: durationPlaceholder(item),
    'aria-label': 'Duration in seconds',
    onchange: (e) => save({ duration: e.target.value ? Number(e.target.value) : null }),
  });

  const meta = h('div', { class: 'row' },
    h('span', { class: 'badge on-air' }, 'On screen'),
    h('span', { class: 'badge' }, KIND_LABEL[item.kind]),
    item.processing ? h('span', { class: 'badge working' }, 'Converting…') : '',
    h('label', { class: 'duration' }, item.kind === 'slides' ? 'Seconds per slide' : 'Seconds', duration),
    item.kind === 'slides' && item.slide_count ? h('span', { class: 'muted' }, `${item.slide_count} slides`) : '',
    item.size ? h('span', { class: 'muted' }, formatSize(item.size)) : '',
  );
  if (item.kind === 'video' && item.has_audio === false) {
    meta.append(h('span', { class: 'muted', title: 'The uploaded file has no sound track' }, 'No sound'));
  } else if (item.kind === 'video') {
    meta.append(h('label', { class: 'sound-toggle', title: 'Play the video with sound. Add ?mute=1 to a player address to keep that screen silent.' },
      h('input', {
        type: 'checkbox', checked: item.sound,
        onchange: (e) => save({ sound: e.target.checked }, e.target.checked ? 'Plays with sound' : 'Plays silently'),
      }), 'Sound'));
  }
  if (item.kind === 'video' && !item.processing) {
    meta.append(h('button', {
      class: 'btn small', type: 'button',
      title: 'Convert to H.264 MP4, the format every browser and TV can play',
      onclick: async () => {
        try {
          await api('POST', `/api/items/${item.id}/convert`);
          toast('Converting video…');
          loadItems();
        } catch (err) { toast(err.message, true); }
      },
    }, 'Convert'));
  }

  const fields = h('div', { class: 'fields' }, title, meta);
  if (item.problem) fields.append(h('span', { class: 'shot-status error' }, item.problem));
  if (item.kind === 'web') {
    fields.insertBefore(h('input', {
      class: 'url', type: 'url', value: item.url, 'aria-label': 'Address',
      onchange: (e) => save({ url: e.target.value }),
    }), meta);
    fields.append(renderScreenshotRow(item, save));
  }
  fields.append(renderPlaylistRow(item, save), ...renderScheduleRow(item, save));

  const enabled = h('input', {
    type: 'checkbox', checked: item.enabled,
    onchange: (e) => save({ enabled: e.target.checked }, e.target.checked ? 'Shown on screens' : 'Hidden from screens'),
  });

  const controls = h('div', { class: 'controls' },
    h('label', { class: 'switch' }, enabled, 'Show'),
    h('button', {
      class: 'btn small', type: 'button', disabled: !item.enabled,
      title: item.enabled ? 'Show this on the screens now' : 'Turn on "Show" first',
      onclick: async () => {
        try {
          const r = await api('POST', `/api/items/${item.id}/play`);
          toast(r.screens ? `Showing now on ${r.screens} screen(s)` : 'No screens connected');
        } catch (err) { toast(err.message, true); }
      },
    }, 'Play now'),
    h('button', {
      class: 'btn small danger', type: 'button',
      onclick: async () => {
        if (!confirm(`Delete "${item.title}"?`)) return;
        try {
          await api('DELETE', `/api/items/${item.id}`);
          items = items.filter((i) => i.id !== item.id);
          renderItems();
          toast('Deleted');
        } catch (err) { toast(err.message, true); }
      },
    }, 'Delete'),
  );

  const handle = h('div', { class: 'handle', title: 'Drag to reorder' }, '⠿');
  const li = h('li', {
    class: `item${item.enabled ? '' : ' disabled'}${playingIds.has(item.id) ? ' playing' : ''}`,
  }, handle, thumb, fields, controls);
  li.dataset.id = item.id;

  // Only the handle starts a drag, so text in the inputs can still be selected.
  handle.addEventListener('mousedown', () => { li.draggable = true; });
  li.addEventListener('dragstart', (e) => {
    li.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', String(item.id));
  });
  li.addEventListener('dragend', () => {
    li.draggable = false;
    li.classList.remove('dragging');
    clearDropMarks();
  });
  return li;
}

// ---- drag to reorder ---------------------------------------------------------

function clearDropMarks() {
  itemsEl.querySelectorAll('.drop-before, .drop-after').forEach((el) => el.classList.remove('drop-before', 'drop-after'));
}

function dropTarget(e) {
  const li = e.target.closest('.item');
  if (!li || li.classList.contains('dragging')) return null;
  const rect = li.getBoundingClientRect();
  return { li, after: e.clientY > rect.top + rect.height / 2 };
}

itemsEl.addEventListener('dragover', (e) => {
  if (!itemsEl.querySelector('.dragging')) return;
  e.preventDefault();
  clearDropMarks();
  const t = dropTarget(e);
  if (t) t.li.classList.add(t.after ? 'drop-after' : 'drop-before');
});

itemsEl.addEventListener('drop', async (e) => {
  const dragged = itemsEl.querySelector('.dragging');
  const t = dropTarget(e);
  clearDropMarks();
  if (!dragged || !t) return;
  e.preventDefault();
  t.li[t.after ? 'after' : 'before'](dragged);

  // When viewing one playlist only part of the list is visible: put the visible
  // items in their new order into the slots they occupy in the full list.
  const visibleOrder = [...itemsEl.children].map((li) => Number(li.dataset.id));
  const visibleSet = new Set(visibleOrder);
  const queue = visibleOrder.slice();
  const ids = items.map((i) => (visibleSet.has(i.id) ? queue.shift() : i.id));
  items.sort((a, b) => ids.indexOf(a.id) - ids.indexOf(b.id));
  try {
    await api('PUT', '/api/items/order', { ids });
    toast('Order saved');
  } catch (err) {
    toast(err.message, true);
    loadItems();
  }
});

// ---- uploads -----------------------------------------------------------------

function uploadFile(file) {
  return new Promise((resolve) => {
    const bar = h('progress', { max: 100, value: 0 });
    const row = h('li', {}, h('span', {}, file.name), bar);
    $('#uploads').append(row);

    const form = new FormData();
    form.append('file', file);
    form.append('playlists', targetPlaylists().join(','));
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/items/upload');
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) bar.value = (e.loaded / e.total) * 100; };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        items.push(JSON.parse(xhr.responseText));
        renderItems();
        row.remove();
      } else {
        let msg = `Upload failed (${xhr.status})`;
        try { msg = JSON.parse(xhr.responseText).detail || msg; } catch { /* keep default */ }
        row.append(h('span', { class: 'error' }, msg));
        setTimeout(() => row.remove(), 10000);
      }
      resolve();
    };
    xhr.onerror = () => {
      row.append(h('span', { class: 'error' }, 'Network error'));
      resolve();
    };
    xhr.send(form);
  });
}

async function uploadFiles(fileList) {
  // One at a time keeps the playlist order the same as the selection order.
  for (const file of fileList) await uploadFile(file);
}

const dropzone = $('#dropzone');
$('#fileInput').addEventListener('change', (e) => {
  uploadFiles([...e.target.files]);
  e.target.value = '';
});
dropzone.addEventListener('dragover', (e) => {
  if (!e.dataTransfer.types.includes('Files')) return;
  e.preventDefault();
  dropzone.classList.add('over');
});
dropzone.addEventListener('dragleave', () => dropzone.classList.remove('over'));
dropzone.addEventListener('drop', (e) => {
  e.preventDefault();
  dropzone.classList.remove('over');
  uploadFiles([...e.dataTransfer.files]);
});

// ---- add website -------------------------------------------------------------

$('#webForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const f = e.target;
  try {
    const item = await api('POST', '/api/items/web', {
      url: f.url.value,
      title: f.title.value,
      duration: f.duration.value ? Number(f.duration.value) : null,
      mode: f.mode.value,
      playlists: targetPlaylists(),
    });
    items.push(item);
    renderItems();
    f.reset();
    toast('Website added');
  } catch (err) { toast(err.message, true); }
});

// ---- settings ----------------------------------------------------------------

async function loadSettings() {
  settings = await api('GET', '/api/settings');
  const f = $('#settingsForm');
  for (const [k, v] of Object.entries(settings)) if (f[k]) f[k].value = v;
}

$('#settingsForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const f = e.target;
  try {
    settings = await api('PUT', '/api/settings', {
      image_seconds: Number(f.image_seconds.value),
      web_seconds: Number(f.web_seconds.value),
      transition_ms: Number(f.transition_ms.value),
      fit: f.fit.value,
      reload_hours: Number(f.reload_hours.value),
    });
    renderItems();
    toast('Settings saved');
  } catch (err) { toast(err.message, true); }
});

// ---- playlists -----------------------------------------------------------------

async function loadPlaylists() {
  playlists = await api('GET', '/api/playlists');
  if (filterPlaylist !== 'all' && !playlists.some((p) => String(p.id) === filterPlaylist)) filterPlaylist = 'all';
  renderPlaylists();
}

function playlistOptions(selected) {
  return playlists.map((p) => h('option', { value: p.id, selected: p.id === selected }, p.name));
}

function renderPlaylists() {
  $('#playlistChips').replaceChildren(...playlists.map((p) => h('span', { class: 'chip' },
    h('button', {
      class: 'chip-name', type: 'button', title: 'Rename',
      onclick: async () => {
        const name = prompt('Playlist name', p.name);
        if (!name || name === p.name) return;
        try {
          await api('PATCH', `/api/playlists/${p.id}`, { name });
          await loadPlaylists();
          renderItems();
        } catch (err) { toast(err.message, true); }
      },
    }, p.name),
    h('span', { class: 'muted' }, ` ${p.item_count} items · ${p.screen_count} screens`),
    p.id === MAIN_PLAYLIST ? '' : h('button', {
      class: 'chip-x', type: 'button', title: 'Delete playlist',
      onclick: async () => {
        if (!confirm(`Delete the playlist "${p.name}"? Its screens go back to Main. Items stay on their other playlists.`)) return;
        try {
          await api('DELETE', `/api/playlists/${p.id}`);
          await Promise.all([loadPlaylists(), loadItems()]);
          toast('Playlist deleted');
        } catch (err) { toast(err.message, true); }
      },
    }, '×'),
  )));

  const filter = $('#playlistFilter');
  filter.replaceChildren(h('option', { value: 'all', selected: filterPlaylist === 'all' }, 'All playlists'),
    ...playlists.map((p) => h('option', { value: p.id, selected: String(p.id) === filterPlaylist }, p.name)));
  $('#switchAllForm').playlist.replaceChildren(...playlistOptions(MAIN_PLAYLIST));
}

$('#playlistFilter').addEventListener('change', (e) => {
  filterPlaylist = e.target.value;
  try { localStorage.setItem('signage.filter', filterPlaylist); } catch { /* ignore */ }
  renderItems();
});

$('#playlistForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    const p = await api('POST', '/api/playlists', { name: e.target.name.value });
    e.target.reset();
    filterPlaylist = String(p.id);
    await loadPlaylists();
    renderItems();
    toast(`Playlist "${p.name}" created. New uploads go on it while it is selected under Content.`);
  } catch (err) { toast(err.message, true); }
});

$('#switchAllForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const id = Number(e.target.playlist.value);
  const name = (playlists.find((p) => p.id === id) || {}).name;
  if (!confirm(`Show "${name}" on all screens?`)) return;
  try {
    await api('POST', '/api/screens/all', { playlist_id: id });
    await Promise.all([loadScreens(), loadPlaylists()]);
    toast(`All screens now show "${name}"`);
  } catch (err) { toast(err.message, true); }
});

// ---- screens -----------------------------------------------------------------

let screensKey = '';

async function loadScreens() {
  const list = await api('GET', '/api/screens');
  // Don't rebuild while someone has a playlist dropdown open.
  const box = $('#screens');
  if (box.contains(document.activeElement)) return;
  const key = JSON.stringify(list) + playlists.map((p) => p.name).join();
  if (key === screensKey) return;
  screensKey = key;
  if (!list.length) {
    box.replaceChildren(h('p', { class: 'muted' }, 'No screens yet. Open the player address on a TV.'));
    return;
  }
  box.replaceChildren(...list.map((s) => {
    const select = h('select', {
      'aria-label': `Playlist for ${s.key}`,
      onchange: async (e) => {
        try {
          await api('PUT', `/api/screens/${encodeURIComponent(s.key)}`, { playlist_id: Number(e.target.value) });
          toast(`${s.key} switched to "${e.target.selectedOptions[0].textContent}"`);
          e.target.blur();
          await Promise.all([loadScreens(), loadPlaylists()]);
        } catch (err) { toast(err.message, true); }
      },
    }, ...playlistOptions(s.playlist_id));
    const present = h('label', {
      class: 'sound-toggle',
      title: 'Items stay up until you press OK or an arrow on the TV remote (or use the buttons here)',
    }, h('input', {
      type: 'checkbox', checked: s.present,
      onchange: async (e) => {
        try {
          await api('PUT', `/api/screens/${encodeURIComponent(s.key)}`, { present: e.target.checked });
          toast(e.target.checked ? `${s.key}: presenter mode on` : `${s.key}: plays automatically again`);
          await loadScreens();
        } catch (err) { toast(err.message, true); }
      },
    }), 'Presenter mode');
    const step = (n) => async () => {
      try {
        await api('POST', `/api/screens/${encodeURIComponent(s.key)}/step`, { step: n });
      } catch (err) { toast(err.message, true); }
    };
    const stepButtons = s.present && s.online ? h('span', { class: 'step-buttons' },
      h('button', { class: 'btn small', type: 'button', title: 'Previous item', onclick: step(-1) }, '◀ Previous'),
      h('button', { class: 'btn small', type: 'button', title: 'Next item', onclick: step(1) }, 'Next ▶'),
    ) : '';
    return h('div', { class: `screen-row${s.online ? '' : ' offline'}` },
      h('span', { class: `dot${s.online ? '' : ' off'}`, title: s.online ? 'Online' : 'Offline' }),
      h('strong', { title: s.ua || '' }, s.key),
      h('span', { class: 'muted' }, s.ip && s.ip !== s.key ? s.ip : ''),
      h('label', { class: 'duration' }, 'Playlist', select),
      present,
      stepButtons,
      h('span', {}, s.online
        ? (s.playing && s.playing.id ? `Showing: ${s.playing.title}` : 'Idle')
        : `Offline, last seen ${(s.last_seen || '').replace('T', ' ')}`),
      s.online ? '' : h('button', {
        class: 'btn small', type: 'button', title: 'Remove from the list',
        onclick: async () => {
          try {
            await api('DELETE', `/api/screens/${encodeURIComponent(s.key)}`);
            screensKey = '';
            await loadScreens();
          } catch (err) { toast(err.message, true); }
        },
      }, 'Forget'),
      s.problem ? h('span', { class: 'shot-status error player-problem' },
        `${s.problem.at.slice(11)} ${s.problem.title}: ${s.problem.message}`) : '',
    );
  }));
}

async function loadStatus() {
  try {
    const { players, shots, states } = await api('GET', '/api/status');
    updateShots(shots);
    // Reload the list when a conversion starts/finishes or a problem appears/clears.
    const key = (list) => list.map((s) => `${s.id}:${s.processing}:${s.problem}`).sort().join('|');
    const shown = items.filter((i) => i.processing || i.problem);
    if (key(states) !== key(shown) && !itemsEl.contains(document.activeElement)) loadItems();
    await loadScreens();
    const ids = new Set(players.filter((p) => p.playing && p.playing.id).map((p) => p.playing.id));
    if ([...ids].join() !== [...playingIds].join()) {
      playingIds = ids;
      markPlaying();
    }
  } catch { /* try again next round */ }
}

$('#reloadPlayers').addEventListener('click', async () => {
  try {
    const r = await api('POST', '/api/players/reload');
    toast(r.screens ? `Reloading ${r.screens} screen(s)` : 'No screens connected');
  } catch (err) { toast(err.message, true); }
});

// ---- saved sign-ins -------------------------------------------------------------

let logins = [];

async function loadLogins() {
  logins = await api('GET', '/api/logins');
  renderLogins();
}

function renderLogins() {
  $('#logins').replaceChildren(...logins.map((l) => h('li', { class: 'login-row' },
    h('div', { class: 'grow' },
      h('strong', {}, l.name),
      h('span', { class: 'url', title: l.start_url }, l.start_url),
      h('span', { class: `state${l.saved_at ? ' ok' : ''}` },
        (l.saved_at ? `Signed in, saved ${l.saved_at.replace('T', ' ')}` : 'Not signed in yet') +
        ` · used by ${l.used_by} item(s)`)),
    h('button', { class: 'btn small primary', type: 'button', onclick: () => openSignIn(l) },
      l.saved_at ? 'Sign in again' : 'Sign in'),
    h('button', {
      class: 'btn small danger', type: 'button',
      onclick: async () => {
        if (!confirm(`Delete the saved sign-in "${l.name}"? Items using it stop updating.`)) return;
        try {
          await api('DELETE', `/api/logins/${l.id}`);
          await loadLogins();
          await loadItems();
          toast('Sign-in deleted');
        } catch (err) { toast(err.message, true); }
      },
    }, 'Delete'),
  )));
}

$('#loginForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const f = e.target;
  try {
    const login = await api('POST', '/api/logins', { name: f.name.value, start_url: f.start_url.value });
    f.reset();
    await loadLogins();
    renderItems();
    openSignIn(login);
  } catch (err) { toast(err.message, true); }
});

// ---- remote sign-in browser ------------------------------------------------------

const dialog = $('#signinDialog');
const remote = $('#remote');
const frameImg = $('#remoteFrame');
const hint = $('#remoteHint');
let signinOpen = false;
let actionChain = Promise.resolve();
let typeBuffer = '';
let typeTimer = null;
let scrollBuffer = 0;
let scrollTimer = null;

// Actions run one at a time so typed text arrives in order.
function act(action) {
  actionChain = actionChain
    .then(() => api('POST', '/api/signin/action', action))
    .catch((err) => toast(err.message, true));
  return actionChain;
}

function flushTyping() {
  clearTimeout(typeTimer);
  if (typeBuffer) {
    act({ type: 'type', text: typeBuffer });
    typeBuffer = '';
  }
}

async function openSignIn(login, startPath = `/api/logins/${login.id}/session`) {
  $('#signinName').textContent = login.name;
  $('#signinUrl').value = login.start_url;
  hint.textContent = 'Starting browser on the server…';
  hint.classList.remove('hidden');
  frameImg.removeAttribute('src');
  dialog.showModal();
  signinOpen = true;
  try {
    await api('POST', startPath);
    hint.textContent = 'Click in the picture, then type. Keys go to the remote page.';
    setTimeout(() => hint.classList.add('hidden'), 6000);
    remote.focus();
    refreshFrame();
  } catch (err) {
    hint.textContent = err.message;
  }
}

async function refreshFrame() {
  if (!signinOpen) return;
  try {
    const res = await fetch('/api/signin/frame.jpg', { cache: 'no-store' });
    if (res.status === 409) { closeSignIn(false); return; } // session closed (idle timeout)
    if (res.ok) {
      const blob = await res.blob();
      const old = frameImg.src;
      frameImg.src = URL.createObjectURL(blob);
      if (old.startsWith('blob:')) URL.revokeObjectURL(old);
      const url = res.headers.get('X-Page-Url');
      if (url && document.activeElement !== $('#signinUrl')) $('#signinUrl').value = url;
    }
  } catch { /* try again */ }
  setTimeout(refreshFrame, 400);
}

async function closeSignIn(cancel) {
  signinOpen = false;
  flushTyping();
  if (cancel) {
    try { await api('POST', '/api/signin/cancel'); } catch { /* already closed */ }
  }
  if (dialog.open) dialog.close();
}

frameImg.addEventListener('click', (e) => {
  remote.focus();
  flushTyping();
  const r = frameImg.getBoundingClientRect();
  act({ type: 'click', x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height });
});

remote.addEventListener('wheel', (e) => {
  e.preventDefault();
  scrollBuffer += e.deltaY;
  if (scrollTimer) return;
  const r = frameImg.getBoundingClientRect();
  const x = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
  const y = Math.min(1, Math.max(0, (e.clientY - r.top) / r.height));
  scrollTimer = setTimeout(() => {
    act({ type: 'scroll', x, y, dy: scrollBuffer });
    scrollBuffer = 0;
    scrollTimer = null;
  }, 120);
}, { passive: false });

const SPECIAL_KEYS = new Set(['Enter', 'Backspace', 'Tab', 'Escape', 'Delete', 'ArrowUp', 'ArrowDown',
  'ArrowLeft', 'ArrowRight', 'Home', 'End', 'PageUp', 'PageDown', 'Space']);

remote.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !e.ctrlKey) e.preventDefault(); // don't close the dialog
  const modifier = e.ctrlKey || e.metaKey || e.altKey;
  if (e.key.length === 1 && !modifier) {
    e.preventDefault();
    typeBuffer += e.key;
    clearTimeout(typeTimer);
    typeTimer = setTimeout(flushTyping, 150);
    return;
  }
  if (modifier && e.key.toLowerCase() === 'v') return; // let the paste event handle it
  if (SPECIAL_KEYS.has(e.key) || (modifier && e.key.length === 1)) {
    e.preventDefault();
    flushTyping();
    const prefix = (e.ctrlKey || e.metaKey ? 'Control+' : '') + (e.altKey ? 'Alt+' : '') + (e.shiftKey && e.key.length > 1 ? 'Shift+' : '');
    act({ type: 'key', key: prefix + e.key });
  }
});

remote.addEventListener('paste', (e) => {
  e.preventDefault();
  const text = e.clipboardData.getData('text');
  if (text) { flushTyping(); act({ type: 'type', text }); }
});

$('#signinType').addEventListener('submit', (e) => {
  e.preventDefault();
  const input = $('#signinText');
  if (input.value) { flushTyping(); act({ type: 'type', text: input.value }); }
  input.value = '';
  remote.focus();
});
$('#signinEnter').addEventListener('click', () => { flushTyping(); act({ type: 'key', key: 'Enter' }); remote.focus(); });
$('#signinBack').addEventListener('click', () => act({ type: 'back' }));
$('#signinReload').addEventListener('click', () => act({ type: 'reload' }));
$('#signinGo').addEventListener('submit', (e) => {
  e.preventDefault();
  act({ type: 'goto', url: $('#signinUrl').value });
  remote.focus();
});
$('#signinCancel').addEventListener('click', () => closeSignIn(true));
dialog.addEventListener('cancel', (e) => e.preventDefault()); // Esc must reach the remote page
$('#signinSave').addEventListener('click', async () => {
  flushTyping();
  await actionChain;
  try {
    await api('POST', '/api/signin/save');
    closeSignIn(false);
    toast('Saved. Screenshots using it update now.');
    await loadLogins();
    await loadItems();
  } catch (err) { toast(err.message, true); }
});

// ---- start -------------------------------------------------------------------

(async () => {
  try {
    await loadSettings();
    await loadPlaylists();
    await loadLogins();
    await loadItems();
    const system = await api('GET', '/api/system');
    $('#officeNote').classList.toggle('hidden', system.libreoffice);
  } catch (err) { toast(err.message, true); }
  loadStatus();
  setInterval(loadStatus, 5000);
})();
