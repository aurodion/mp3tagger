(() => {
  const $ = (s, el=document) => el.querySelector(s);
  const $$ = (s, el=document) => Array.from(el.querySelectorAll(s));
  const THEME_KEY = 'mt-theme';
  const state = {
    step: 0,
    folder: '',
    tracks: [],
    job: null,
    sourcesMeta: [],
    fieldsMeta: [],
    settings: {},
    selectedIdx: null,
    browsePath: '',
  };

  function toast(msg, ms=2600) {
    const t = $('#toast'); t.textContent = msg; t.classList.remove('hidden');
    clearTimeout(toast._tm); toast._tm = setTimeout(() => t.classList.add('hidden'), ms);
  }
  async function api(url, opts={}) {
    const res = await fetch(url, {headers: {'Content-Type':'application/json', ...(opts.headers||{})}, ...opts});
    const text = await res.text();
    let data; try { data = text ? JSON.parse(text) : null; } catch { data = text; }
    if (!res.ok) throw new Error((data && data.detail) || (data && data.error) || res.statusText || 'Помилка');
    return data;
  }
  function esc(s){ return (s??'').toString().replace(/[&<>"']/g, c=>({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c])); }
  function fmtScore(s){ return Math.round((s||0)*100) + '%'; }
  function coverUrl(t){ return t && t.has_cover ? `/api/tracks/${t.idx}/cover?ts=${t._coverTs||0}` : ''; }
  function stampTracks(tracks){ return (tracks||[]).map(t=>({...t, _coverTs: Date.now()})); }

  function setStep(n) {
    state.step = n;
    $$('.step').forEach(btn => {
      const i = Number(btn.dataset.step);
      btn.classList.toggle('active', i===n);
      btn.classList.toggle('done', i < n);
    });
    $$('.view').forEach((v,i)=> v.classList.toggle('hidden', i!==n));
    if (n===2) renderReview();
    if (n===3) renderWrite();
  }

  function trackByIdx(idx){ return state.tracks.find(t=>t.idx===idx); }
  function upsertTrack(t){
    const i = state.tracks.findIndex(x=>x.idx===t.idx);
    if (i>=0) state.tracks[i]=t; else state.tracks.push(t);
  }

  // ---- load initial ----
  applyTheme();
  async function init() {
    const auth = await api('/api/auth/status').catch(()=>({auth_enabled:false, authenticated:true}));
    if (auth.auth_enabled && !auth.authenticated) { window.location.href = '/login'; return; }
    const [settings, sources, tracks] = await Promise.all([api('/api/settings'), api('/api/sources'), api('/api/tracks')]);
    state.settings = settings;
    state.sourcesMeta = sources.sources;
    state.fieldsMeta = sources.fields;
    $('#music-root').textContent = (await api('/api/health')).music_root;
    $('#folder-input').value = tracks.folder || settings.last_folder || '';
    state.folder = tracks.folder || '';
    state.tracks = stampTracks(tracks.tracks);
    state.job = tracks.job || null;
    renderSources();
    renderFields();
    renderTrackPreview();
    bindEvents();
    connectSSE();
    const logoutBtn = $('#btn-logout');
    if (auth.auth_enabled) {
      logoutBtn.classList.remove('hidden');
      logoutBtn.onclick = async ()=>{ await api('/api/logout',{method:'POST'}); window.location.href='/login'; };
    }
    if (state.tracks.length) {
      const done = state.tracks.filter(t=>t.state==='done').length;
      if (done>0) setStep(2); else setStep(0);
    }
  }

  function renderSources() {
    const root = $('#sources-list'); root.innerHTML = '';
    for (const s of state.sourcesMeta) {
      const checked = !!(state.settings.sources && state.settings.sources[s.key]);
      const id = `src-${s.key}`;
      const label = document.createElement('label');
      label.className = 'check';
      label.innerHTML = `<input type="checkbox" id="${id}" ${checked?'checked':''} ${!s.available?'disabled':''}>
        <span>${esc(s.name)} ${!s.available ? `<span class="muted small">— ${esc(s.reason||'недоступно')}</span>`:''}</span>`;
      root.appendChild(label);
      label.querySelector('input').addEventListener('change', async (e)=>{
        state.settings.sources = state.settings.sources || {}; state.settings.sources[s.key] = e.target.checked;
        await api('/api/settings', {method:'POST', body: JSON.stringify({sources: state.settings.sources})});
      });
    }
  }
  function renderFields() {
    const root = $('#fields-list'); root.innerHTML = '';
    const order = ['cover','artist','date','track','title','album','genre','isrc'];
    const byKey = Object.fromEntries(state.fieldsMeta.map(f=>[f[0], f]));
    for (const k of order) {
      const f = byKey[k]; if (!f) continue;
      const checked = !!(state.settings.fields && state.settings.fields[k]);
      const label = document.createElement('label');
      label.className='check';
      label.innerHTML = `<input type="checkbox" ${checked?'checked':''}> <span>${esc(f[1])}</span>`;
      root.appendChild(label);
      label.querySelector('input').addEventListener('change', async (e)=>{
        state.settings.fields = state.settings.fields || {}; state.settings.fields[k] = e.target.checked;
        await api('/api/settings', {method:'POST', body: JSON.stringify({fields: state.settings.fields})});
      });
    }
  }

  function renderTrackPreview() {
    const root = $('#track-list-preview');
    $('#track-count').textContent = state.tracks.length ? `(${state.tracks.length})` : '';
    root.innerHTML = state.tracks.length ? state.tracks.slice(0,200).map(t => trackRowMini(t)).join('') : `<div class="muted" style="padding:14px 0">Папка не відсканована.</div>`;
    if (state.tracks.length>200) root.innerHTML += `<div class="muted small" style="padding:10px 0">Показано перших 200 з ${state.tracks.length}.</div>`;
  }
  function trackRowMini(t) {
    const img = coverUrl(t);
    const art = t.cover_data ? '' : `<div class="thumb" style="background:${colorFor(t.path)}">${esc((t.name||'?').slice(0,1).toUpperCase())}</div>`;
    const thumb = t.has_cover ? `<img class="thumb" src="${img}" loading="lazy">` : art;
    const sub = [t.artist, t.fname].filter(Boolean).join(' · ');
    return `<div class="track-row">${thumb}<div class="track-main"><div class="track-name">${esc(t.name||t.fname)}</div><div class="track-sub">${esc(sub)}</div></div><div class="muted small">${esc(t.kind||'')}</div></div>`;
  }
  function colorFor(str){ const colors=["#c2410c","#0e7490","#6d28d9","#15803d","#be123c","#b45309","#1d4ed8","#7c3aed","#0f766e","#a21caf"]; let h=0; for(let i=0;i<str.length;i++) h=(h*31+str.charCodeAt(i))>>>0; return colors[h%colors.length]; }

  // ---- browse ----
  async function openBrowse() {
    let v = $('#folder-input').value.trim();
    // folder input may contain an absolute path; /api/browse expects a path relative to the music root
    const root = (await api('/api/health')).music_root;
    if (v.startsWith(root)) v = v.slice(root.length).replace(/^\//, '');
    if (v.startsWith('/')) v = '';
    state.browsePath = v;
    $('#browse-filter').value = '';
    try {
      await loadBrowse(state.browsePath);
      $('#modal-browse').classList.remove('hidden');
      $('#browse-filter').focus();
    } catch (e) { toast('Не вдалося відкрити огляд: ' + e.message); }
  }

  function renderBrowseList(data) {
    const list = $('#browse-list');
    const q = ($('#browse-filter').value || '').trim().toLowerCase();
    list.innerHTML = '';
    if (!q && data.parent !== null && data.parent !== undefined) {
      const up = document.createElement('div'); up.className='browse-item'; up.innerHTML='📁 ..';
      up.onclick=()=>{ $('#browse-filter').value=''; loadBrowse(data.parent); }; list.appendChild(up);
    }
    const items = (data.items || []).filter(it => !q || it.name.toLowerCase().includes(q));
    for (const it of items) {
      const el = document.createElement('div'); el.className='browse-item';
      const name = esc(it.name);
      if (q) {
        const idx = it.name.toLowerCase().indexOf(q);
        const before = esc(it.name.slice(0, idx));
        const match = esc(it.name.slice(idx, idx + q.length));
        const after = esc(it.name.slice(idx + q.length));
        el.innerHTML = `📁 <span>${before}<mark>${match}</mark>${after}</span>`;
      } else {
        el.innerHTML = `📁 <span>${name}</span>`;
      }
      el.onclick = () => { $('#browse-filter').value=''; loadBrowse(it.rel); };
      list.appendChild(el);
    }
    if (!items.length) list.innerHTML = `<div class="muted" style="padding:14px">${q ? 'Нічого не знайдено' : 'Порожньо'}</div>`;
  }

  async function loadBrowse(path) {
    const data = await api('/api/browse?path=' + encodeURIComponent(path||''));
    state.browseData = data;
    state.browsePath = data.path || '';
    $('#browse-path').textContent = (data.root || '/music') + (data.path ? '/' + data.path : '');
    renderBrowseList(data);
    $('#btn-browse-up').onclick = () => { if (data.parent !== null && data.parent !== undefined) { $('#browse-filter').value=''; loadBrowse(data.parent); } };
    $('#btn-browse-select').onclick = () => { $('#folder-input').value = state.browsePath; closeModals(); };
  }

  async function scanFolder() {
    const path = $('#folder-input').value.trim();
    $('#scan-status').textContent = 'Скануємо…';
    try {
      const data = await api('/api/scan', {method:'POST', body: JSON.stringify({path})});
      state.folder = data.folder;
      state.tracks = stampTracks(data.tracks);
      state.job = null;
      state.selectedIdx = null;
      $('#scan-status').textContent = `Знайдено треків: ${data.count}`;
      renderTrackPreview();
      toast('Сканування завершено');
    } catch(e) {
      $('#scan-status').textContent = 'Помилка: ' + e.message;
    }
  }

  // ---- search ----
  async function startSearch() {
    if (!state.tracks.length) { toast('Спочатку виберіть папку й скануйте треки'); return; }
    const selSources = state.sourcesMeta.filter(s=> $(`#src-${s.key}`)?.checked && s.available).map(s=>s.key);
    if (!selSources.length) { toast('Виберіть хоча б одного джерела'); return; }
    try {
      const data = await api('/api/search/start', {method:'POST', body: JSON.stringify({sources: selSources})});
      state.job = data.job;
      setStep(1);
      renderSearch();
    } catch(e) { toast(e.message); }
  }

  function renderSearch() {
    const tracks = state.tracks;
    const n = tracks.length;
    const done = tracks.filter(t=>t.state==='done');
    const ready = done.filter(t=>t.best>=0.90).length;
    const attn = done.length - ready;
    const queue = n - done.length;
    $('#search-sub').textContent = `Оброблено ${done.length} з ${n}`;
    $('#search-bar').style.width = (n? (done.length/n*100):0) + '%';
    $('#search-counts').textContent = `Готово: ${ready} · Потрібна увага: ${attn} · У черзі: ${queue}`;
    $('#btn-to-review').textContent = `Перевірити знайдене (${done.length}) →`;
    $('#btn-to-review').disabled = done.length===0;
    $('#search-title').textContent = queue===0 ? 'Пошук завершено' : (state.job?.status==='paused' ? 'Пауза' : 'Шукаємо метадані…');
    $('#btn-pause').textContent = state.job?.status==='paused' ? 'Продовжити' : 'Пауза';
    $('#btn-pause').disabled = queue===0;

    const root = $('#search-list');
    root.innerHTML = tracks.map(t => searchRow(t)).join('');
  }

  function searchRow(t) {
    const img = t.has_cover ? `<img class="thumb" src="${coverUrl(t)}" loading="lazy">` : `<div class="thumb" style="background:${colorFor(t.path)}">${esc((t.name||'?').slice(0,1).toUpperCase())}</div>`;
    let pills = '';
    if (t.read_error) pills = `<span class="pill red" title="${esc(t.read_error)}">Файл не можна прочитати</span>`;
    else if (t.state==='queued') pills = `<span class="pill light">У черзі</span>`;
    else if (t.state==='running' && Object.keys(t.source_status||{}).length===0) pills = `<span class="pill">Пошук…</span>`;
    else {
      const entries = Object.entries(t.source_status||{});
      pills = entries.filter(([k,v]) => !(t.state==='done' && v.kind==='light')).map(([k,v])=>{
        const cls = v.kind==='green'?'green':v.kind==='amber'?'amber':v.kind==='red'?'red':v.kind==='light'?'light':'';
        const tip = (t.errors && t.errors[k]) ? ` title="${esc(t.errors[k])}"` : '';
        return `<span class="pill ${cls}"${tip}>${esc(v.text)}</span>`;
      }).join('');
      if (!pills && t.state==='done') pills = `<span class="pill amber">Немає збігів</span>`;
    }
    const sub = [t.artist, t.fname].filter(Boolean).join(' · ');
    return `<div class="track-row">
      ${img}
      <div class="track-main"><div class="track-name">${esc(t.name||t.fname)}</div><div class="track-sub">${esc(sub)}</div></div>
      <div class="pills">${pills}</div>
    </div>`;
  }

  // ---- review ----
  function reviewableTracks() { return state.tracks.filter(t=>t.state==='done' && !t.read_error); }

  function renderReview() {
    const list = reviewableTracks();
    const root = $('#review-list');
    if (!list.length) { root.innerHTML = '<div class="muted" style="padding:12px 0">Поки немає треків для перевірки.</div>'; return; }
    if (state.selectedIdx===null || !list.find(t=>t.idx===state.selectedIdx)) {
      state.selectedIdx = (list.find(t=>t.review==='pending') || list[0]).idx;
    }
    const pos = list.findIndex(t=>t.idx===state.selectedIdx) + 1;
    $('#review-pos').textContent = `· ${pos} з ${list.length}`;
    const conf = list.filter(t=>t.review==='confirmed').length;
    $('#review-conf').textContent = `Підтверджено ${conf} з ${list.length}`;
    root.innerHTML = list.map(t => {
      const sel = t.idx===state.selectedIdx ? 'selected':'';
      const img = t.has_cover ? `<img class="thumb" src="${coverUrl(t)}" loading="lazy">` : `<div class="thumb" style="background:${colorFor(t.path)}">${esc((t.name||'?').slice(0,1).toUpperCase())}</div>`;
      let pill = '<span class="pill">чекає</span>';
      if (t.idx===state.selectedIdx) pill = '<span class="pill indigo">зараз</span>';
      else if (t.review==='confirmed') pill = '<span class="pill green">✓</span>';
      else if (t.review==='skipped') pill = '<span class="pill light">пропущено</span>';
      else if (!t.matched) pill = '<span class="pill amber">немає</span>';
      return `<div class="track-row clickable ${sel}" onclick="window.__selTrack(${t.idx})">${img}<div class="track-main"><div class="track-name">${esc(t.name||t.fname)}</div><div class="track-sub">${esc(t.artist||'')}</div></div>${pill}</div>`;
    }).join('');
    renderReviewDetail();
    updateReviewButtons();
  }
  window.__selTrack = (idx)=>{ state.selectedIdx = idx; renderReview(); };

  function renderReviewDetail() {
    const t = trackByIdx(state.selectedIdx);
    if (!t) return;
    $('#review-file').textContent = t.fname;
    $('#review-title').textContent = t.current ? (t.current_title_display || t.candidates[t.sel]?.title || t.name) : t.name;
    // better title
    const cand = t.candidates && t.candidates[t.sel];
    $('#review-title').textContent = cand ? cand.title : t.name;
    const extra = (t.manual && t.sel===0) ? ' · вибрано вручну' : '';
    $('#review-sub').textContent = cand ? `Збіг ${fmtScore(cand.score)}${extra}` : 'Збіг не знайдено — можна шукати вручну';

    // covers
    const old = $('#old-cover');
    if (t.has_cover) { old.style.backgroundImage = `url('${coverUrl(t)}')`; old.textContent=''; $('#old-cover-cap').textContent = (t.cover_size&&t.cover_size[0]) ? `${t.cover_size[0]}×${t.cover_size[1]}` : 'є'; }
    else { old.style.backgroundImage=''; $('#old-cover-cap').textContent='немає обложки'; }

    const newCover = $('#new-cover');
    const wanted = t.cover_wanted;
    const cov = (t.covers||[])[0];
    $('#cover-toggle').checked = !!wanted;
    $('#cover-toggle').disabled = !(t.covers && t.covers.length);
    if (!wanted || !cov) {
      newCover.style.backgroundImage = t.has_cover ? `url('${coverUrl(t)}')` : '';
      $('#new-cover-cap').textContent = !cov ? 'обложку не знайдено' : 'без змін';
    } else {
      newCover.style.backgroundImage = `url('/api/cover_proxy?url=${encodeURIComponent(cov.url)}&ts=${Date.now()}')`;
      $('#new-cover-cap').textContent = `${cov.size||'?'}px · ${cov.source_name||cov.source}`;
    }

    const coverChoices = [];
    for (const c of (t.covers||[])) coverChoices.push({url:c.url, size:c.size, source:c.source_name||c.source});
    for (const c of (t.candidates||[])) {
      if (c.cover_url && !coverChoices.some(x=>x.url===c.cover_url)) {
        coverChoices.push({url:c.cover_url, size:c.cover_size, source:c.source_name||c.source});
      }
    }
    const activeCover = t.cover_sel || coverChoices[0]?.url;
    $('#cover-choices').innerHTML = coverChoices.map(x=>`
      <button type="button" class="cover-choice ${x.url===activeCover?'selected':''}"
        style="background-image:url('/api/cover_proxy?url=${encodeURIComponent(x.url)}')"
        title="${esc(x.source||'')} · ${esc(x.size||'?')}px"
        onclick="window.__selectCover(${t.idx}, '${encodeURIComponent(x.url)}')"></button>`).join('');

    // candidates
    const croot = $('#candidates');
    if (!t.candidates || !t.candidates.length) croot.innerHTML = '<div class="muted small">Немає варіантів. Використовуйте ручний пошук.</div>';
    else croot.innerHTML = t.candidates.map((c,i)=>`
      <div class="cand ${i===t.sel?'selected':''}" onclick="window.__pickCand(${t.idx},${i})">
        <div class="cand-score">${fmtScore(c.score)}</div>
        <div class="cand-meta">
          <div class="cand-title">${esc((c.artists||[]).join(', '))} — ${esc(c.title||'')}</div>
          <div class="cand-sub">${esc(c.source_name||c.source)} · ${esc(c.album_label||c.album||'—')} ${c.date?('· '+esc(c.date)):''}</div>
        </div>
      </div>`).join('');

    // fields table
    const tbody = $('#fields-tbody');
    const fields = (state.settings.fields||{});
    const rows = ['title','artist','album','date','genre','track','isrc'].filter(f=>fields[f]);
    tbody.innerHTML = rows.map(f=>{
      const label = (state.fieldsMeta.find(x=>x[0]===f)||[])[2] || f;
      const cur = t.cur_display?.[f] || '—';
      const prop = (t.proposal_display||{})[f] || '';
      const ov = (t.overrides||{});
      const val = (f in ov) ? (displayValue(f, ov[f])) : prop;
      const changed = val && val !== (t.cur_display?.[f]||'');
      return `<tr>
        <td>${esc(label)}</td>
        <td><span class="old ${cur==='—'?'empty':''}">${esc(cur)}</span></td>
        <td><input data-field="${esc(f)}" value="${esc(val||'')}" class="${changed?'changed':''}" placeholder="${cand?'':'—'}"></td>
      </tr>`;
    }).join('');
    $$('#fields-tbody input').forEach(inp=>{
      inp.addEventListener('change', async (e)=>{
        const f = e.target.dataset.field;
        try {
          const updated = await api(`/api/tracks/${t.idx}/override`, {method:'POST', body: JSON.stringify({field:f, value:e.target.value})});
          upsertTrack(updated); renderReview();
        } catch(err){ toast(err.message); }
      });
    });
  }
  function displayValue(f, v){ if(!v) return ''; if(f==='date') return fmtDate(v); if(f==='track') return fmtTrack(v); return v; }
  function fmtDate(s){ let m=s.match(/^(\d{4})-(\d{2})-(\d{2})/); if(m) return `${m[3]}.${m[2]}.${m[1]}`; m=s.match(/^(\d{4})-(\d{2})/); if(m) return `${m[2]}.${m[1]}`; return s; }
  function fmtTrack(s){ let m=s.match(/^\s*(\d+)\s*\/\s*(\d+)\s*$/); if(m) return `${parseInt(m[1])} з ${parseInt(m[2])}`; return s; }

  window.__selectCover = async (idx, urlEncoded) => {
    const url = decodeURIComponent(urlEncoded);
    try {
      const t = await api(`/api/tracks/${idx}/cover_select`, {method:'POST', body: JSON.stringify({url})});
      upsertTrack(t); renderReviewDetail();
      try { await api(`/api/tracks/${idx}/cover_fetch`, {method:'POST', body:'{}'}); }
      catch(e){ toast('Обложку не вдалося завантажити: ' + e.message); }
    } catch(e){ toast(e.message); }
  };

  window.__pickCand = async (idx, i) => {
    try {
      const t = await api(`/api/tracks/${idx}/select`, {method:'POST', body: JSON.stringify({candidate:i})});
      upsertTrack(t); renderReview();
      if (t.candidates?.[i]?.cover_url) {
        try { await api(`/api/tracks/${idx}/cover_fetch`, {method:'POST', body:'{}'}); }
        catch(e){ toast('Обложку не вдалося завантажити: ' + e.message); }
      }
    }
    catch(e){ toast(e.message); }
  };

  async function confirmAndNext() {
    try {
      const t = trackByIdx(state.selectedIdx); if (!t) return;
      const updated = await api(`/api/tracks/${t.idx}/review`, {method:'POST', body: JSON.stringify({action:'confirm'})});
      upsertTrack(updated);
      const list = reviewableTracks();
      const curPos = list.findIndex(x=>x.idx===t.idx);
      const next = list.slice(curPos+1).find(x=>x.review==='pending') || list.find(x=>x.review==='pending');
      if (next) { state.selectedIdx = next.idx; renderReview(); }
      else { renderReview(); toast('Всі треки перевірені'); }
    } catch(e){ toast(e.message); }
  }
  async function skipTrack() {
    try {
      const t = trackByIdx(state.selectedIdx); if(!t) return;
      const updated = await api(`/api/tracks/${t.idx}/review`, {method:'POST', body: JSON.stringify({action:'skip'})});
      upsertTrack(updated);
      const list = reviewableTracks();
      const curPos = list.findIndex(x=>x.idx===state.selectedIdx);
      const next = list.slice(curPos+1).find(x=>x.review==='pending') || list.find(x=>x.review==='pending');
      if (next) state.selectedIdx = next.idx;
      renderReview();
    } catch(e){ toast(e.message); }
  }
  async function bulkConfirm() {
    const res = await api('/api/tracks/bulk_confirm', {method:'POST', body: JSON.stringify({min_score:0.95})});
    // refresh tracks
    const data = await api('/api/tracks');
    state.tracks = stampTracks(data.tracks);
    renderReview();
    toast(`Підтверджено: ${res.confirmed}`);
  }
  function updateReviewButtons() {
    const list = reviewableTracks();
    const conf = list.filter(t=>t.review==='confirmed').length;
    const pending95 = list.filter(t=>t.review==='pending' && t.best>=0.95 && t.sel===0).length;
    $('#btn-bulk').textContent = pending95 ? `Підтвердити всі з 95%+ (${pending95})` : 'Підтвердити всі з 95%+';
    $('#btn-bulk').disabled = pending95===0;
    $('#review-counts').textContent = `Підтверджено ${conf} з ${list.length}`;
  }

  // ---- manual search ----
  function openManual() {
    const t = trackByIdx(state.selectedIdx); if(!t) return;
    $('#manual-file').textContent = t.fname;
    $('#manual-artist').value = t.query?.artist || t.artist || '';
    $('#manual-title').value = t.query?.title || t.name || '';
    $('#manual-status').textContent = '';
    $('#manual-results').innerHTML = '';
    $('#modal-manual').classList.remove('hidden');
  }
  async function runManualSearch() {
    const t = trackByIdx(state.selectedIdx); if(!t) return;
    $('#manual-status').textContent = 'Шукаю…';
    $('#manual-results').innerHTML = '';
    try {
      const data = await api(`/api/tracks/${t.idx}/manual_search`, {method:'POST', body: JSON.stringify({
        artist: $('#manual-artist').value, title: $('#manual-title').value
      })});
      const cands = data.candidates || [];
      $('#manual-status').textContent = cands.length ? `Знайдено варіантів: ${cands.length}` : 'Немає результатів';
      if (data.errors?.length) $('#manual-status').textContent += ' · Помилки: ' + data.errors.join('; ');
      $('#manual-results').innerHTML = cands.map((c,i)=>`
        <div class="track-row clickable" onclick='window.__applyManual(${t.idx}, ${JSON.stringify(JSON.stringify(c))})'>
          <div class="thumb" style="background:#6d7280">${esc((c.source_name||'?').slice(0,2))}</div>
          <div class="track-main">
            <div class="track-name">${esc((c.artists||[]).join(', '))} — ${esc(c.title||'')}</div>
            <div class="track-sub">${esc(c.source_name||c.source)} · ${fmtScore(c.score)} · ${esc(c.album_label||c.album||'—')} ${c.date?('· '+esc(c.date)):''}</div>
          </div>
        </div>`).join('');
    } catch(e) { $('#manual-status').textContent = 'Помилка: ' + e.message; }
  }
  window.__applyManual = async (idx, candJsonStr) => {
    const cand = JSON.parse(candJsonStr);
    try {
      const t = await api(`/api/tracks/${idx}/apply_candidate`, {method:'POST', body: JSON.stringify({candidate:cand})});
      upsertTrack(t);
      closeModals();
      renderReview();
      if (cand.cover_url) {
        try { await api(`/api/tracks/${idx}/cover_fetch`, {method:'POST', body:'{}'}); }
        catch(e){ toast('Обложку не вдалося завантажити: ' + e.message); }
      }
      toast('Варіант застосовано');
    } catch(e) { toast(e.message); }
  };

  // ---- settings ----
  async function renderProxyStatus() {
    const box = $('#proxy-status');
    if (!box) return;
    try {
      const d = await api('/api/proxy_status');
      const fmt = (x, name) => {
        if (!x.proxies.length) return `${name}: немає`;
        const paused = x.failed.length ? ` · на паузі: ${x.failed.length}` : '';
        return `${name}: ${x.proxies.length} шт. · зараз ${esc(x.current || '—')}${paused}`;
      };
      box.innerHTML = fmt(d.general, 'Загальний') + '<br>' + fmt(d.yandex, 'Яндес');
    } catch(e) { box.textContent = ''; }
  }

  function renderSettingsSources() {
    const root = $('#settings-sources');
    if (!root) return;
    root.innerHTML = '';
    for (const s of state.sourcesMeta) {
      const checked = !!(state.settings.sources && state.settings.sources[s.key]);
      const id = `set-src-${s.key}`;
      const label = document.createElement('label');
      label.className = 'check';
      const reason = !s.available ? ` <span class="muted small">— ${esc(s.reason||'потрібні налаштування')}</span>` : '';
      label.innerHTML = `<input type="checkbox" id="${id}" ${checked?'checked':''}> <span>${esc(s.name)}${reason}</span>`;
      root.appendChild(label);
      label.querySelector('input').addEventListener('change', (e) => {
        state.settings.sources = state.settings.sources || {};
        state.settings.sources[s.key] = e.target.checked;
        renderSources();
      });
    }
  }

  async function openSettings() {
    const s = await api('/api/settings');
    state.settings = s;
    try {
      const sources = await api('/api/sources');
      state.sourcesMeta = sources.sources;
    } catch {}
    $('#set-spotify-id').value = s.spotify_id || '';
    $('#set-spotify-secret').value = s.spotify_secret || '';
    $('#set-yandex-token').value = s.yandex_token || '';
    $('#set-discogs-token').value = s.discogs_token || '';
    $('#set-apple-country').value = s.apple_country || 'US';
    $('#set-proxy').value = s.proxy || '';
    $('#set-yandex-proxy').value = s.yandex_proxy || '';
    $('#set-cover-max').value = s.cover_max ?? 1200;
    $('#set-sep').value = s.artist_sep || '; ';
    $('#set-id3').value = String(s.id3_version || 3);
    $('#set-keep-days').value = s.keep_days ?? 30;
    $('#set-auto-clean').checked = !!s.auto_clean;
    $('#set-backup-covers').checked = !!s.backup_covers;
    renderSettingsSources();
    $('#modal-settings').classList.remove('hidden');
    renderProxyStatus();
  }
  async function saveSettings() {
    const sources = { ...(state.settings.sources || {}) };
    for (const s of state.sourcesMeta) {
      const el = $(`#set-src-${s.key}`);
      if (el) sources[s.key] = el.checked;
    }
    const payload = {
      spotify_id: $('#set-spotify-id').value.trim(),
      spotify_secret: $('#set-spotify-secret').value.trim(),
      yandex_token: $('#set-yandex-token').value.trim(),
      discogs_token: $('#set-discogs-token').value.trim(),
      apple_country: $('#set-apple-country').value.trim() || 'US',
      proxy: $('#set-proxy').value.trim(),
      yandex_proxy: $('#set-yandex-proxy').value.trim(),
      cover_max: parseInt($('#set-cover-max').value || '1200', 10),
      artist_sep: $('#set-sep').value || '; ',
      id3_version: parseInt($('#set-id3').value, 10),
      keep_days: parseInt($('#set-keep-days').value || '30', 10),
      auto_clean: $('#set-auto-clean').checked,
      backup_covers: $('#set-backup-covers').checked,
      sources,
    };
    try {
      state.settings = await api('/api/settings', {method:'POST', body: JSON.stringify(payload)});
      await renderProxyStatus();
      // refresh sources availability
      const sources = await api('/api/sources');
      state.sourcesMeta = sources.sources;
      renderSources();
      closeModals();
      toast('Налаштування збережено');
    } catch(e) { toast(e.message); }
  }

  // ---- backups ----
  async function openBackups() {
    await renderBackups();
    $('#modal-backups').classList.remove('hidden');
  }
  async function renderBackups() {
    const data = await api('/api/backups');
    $('#backups-root').textContent = `Папка: ${data.root} · зберігати ${data.keep_days} дн. · автоочищення: ${data.auto_clean ? 'увімк' : 'вимк'}`;
    const root = $('#backups-list');
    if (!data.items.length) { root.innerHTML = '<div class="muted" style="padding:12px 0">Резервних копій поки немає.</div>'; return; }
    root.innerHTML = data.items.map(b => {
      const name = b.path.split('/').pop();
      const dt = (b.created||'').replace('T',' ').slice(0,16);
      const status = b.all_restored ? '<span class="pill light">повернута</span>' : '<span class="pill green">актуальна</span>';
      return `<div class="track-row">
        <div class="thumb" style="background:#7c3aed">B</div>
        <div class="track-main">
          <div class="track-name">${esc(dt)} · ${esc(b.folder_name||'')}</div>
          <div class="track-sub">${b.entries} файлів · ${fmtBytes(b.size)} · ${esc(name)}</div>
        </div>
        ${status}
        <button class="btn" onclick="window.__restoreBackup('${esc(name)}')">Повернути теги</button>
      </div>`;
    }).join('');
  }
  function fmtBytes(b){ if(b>=1024*1024) return Math.max(1,Math.round(b/1024/1024))+' МБ'; return Math.max(1,Math.round(b/1024))+' КБ'; }
  window.__restoreBackup = async (name) => {
    if (!confirm(`Вернути теги з копії ${name}?`)) return;
    try {
      const res = await api(`/api/backups/${encodeURIComponent(name)}/restore`, {method:'POST', body: JSON.stringify({})});
      toast(`Повернуто файлів: ${res.restored}` + (res.errors?.length?`. Помилки: ${res.errors.length}`:''));
      await renderBackups();
      // refresh tracks
      const data = await api('/api/tracks'); state.tracks = stampTracks(data.tracks); renderTrackPreview(); renderReview(); renderWrite();
    } catch(e) { toast(e.message); }
  };

  // ---- write ----
  function renderWrite() {
    const list = state.tracks;
    const conf = list.filter(t=>t.review==='confirmed').length;
    $('#write-sub').textContent = conf ? `Готово до запису: ${conf} трек(ів). Перед записом буде створена резервна копія.` : 'Немає підтверджених треків. Поверніться до перевірки.';
    $('#btn-write').disabled = conf===0;
    const job = state.job;
    if (job && job.type==='write') {
      const pct = job.total ? (job.done/job.total*100) : 0;
      $('#write-bar').style.width = pct + '%';
      $('#write-title').textContent = job.status==='running' ? 'Записуємо теги…' : (job.status==='done' ? 'Готово' : 'Запис');
      if (job.status==='running') $('#write-sub').textContent = `${job.done} з ${job.total}`;
    }
    renderWriteResults(job?.results || null);
  }

  function renderWriteResults(results) {
    const root = $('#write-results');
    const backupInfo = $('#backup-info');
    const undo = $('#undo-card');
    if (!results) { root.innerHTML = '<div class="muted" style="padding:12px 0">Поки нічого не записано.</div>'; backupInfo.textContent="З'явиться після запису."; undo.style.display='none'; return; }
    const upd = results.filter(r=>r.status==='updated').length;
    const err = results.filter(r=>r.status==='error').length;
    const skip = results.filter(r=>r.status==='skipped').length;
    $('#write-summary').textContent = `Оновлено ${upd} · пропущено ${skip} · помилок ${err}`;
    root.innerHTML = results.map(r=>{
      const pill = r.status==='updated' ? '<span class="pill green">оновлено</span>' :
                   r.status==='error' ? `<span class="pill red" title="${esc(r.error||'')}">помилка</span>` :
                   r.status==='same' ? '<span class="pill light">без змін</span>' :
                   '<span class="pill">пропущено</span>';
      const t = trackByIdx(r.idx);
      const img = (t && t.has_cover) ? `<img class="thumb" src="${coverUrl(t)}">` : `<div class="thumb" style="background:${colorFor(r.path||'')}">${esc((r.name||'?').slice(0,1).toUpperCase())}</div>`;
      return `<div class="track-row">${img}<div class="track-main"><div class="track-name">${esc(r.name||r.fname||'')}</div><div class="track-sub">${esc(r.detail||'')}</div></div>${pill}</div>`;
    }).join('');
    const b = state.job?.backup;
    if (b) {
      const name = b.path.split('/').pop();
      backupInfo.innerHTML = `<div><b>Копія:</b> ${esc((b.created||'').replace('T',' ').slice(0,16))}</div><div class="small muted" style="margin-top:4px">${esc(name)} · ${b.entries} файлів · ${fmtBytes(b.size)}</div>`;
      undo.style.display = 'block';
      undo.dataset.backupName = name;
    } else {
      backupInfo.textContent = 'Файли не змінилися, резервна копія не потрібна.';
      undo.style.display = 'none';
    }
  }

  async function startWrite() {
    const conf = state.tracks.filter(t=>t.review==='confirmed').length;
    if (!conf) { toast('Немає підтверджених треків'); return; }
    if (!confirm(`Записати теги у ${conf} файл(ів)? Буде створена резервна копія.`)) return;
    try {
      const data = await api('/api/write', {method:'POST', body: JSON.stringify({})});
      state.job = data.job;
      renderWrite();
    } catch(e) { toast(e.message); }
  }

  // ---- SSE ----
  function connectSSE() {
    let after = 0;
    const es = new EventSource('/api/events?after=0');
    es.addEventListener('track', (e)=>{
      try { const d = JSON.parse(e.data); if (d.track) { d.track._coverTs = Date.now(); upsertTrack(d.track); }
        if (state.step===1) renderSearch();
        if (state.step===2 && d.track && d.track.idx===state.selectedIdx) { renderReview(); } else if (state.step===2) { /* update list pills */ }
      } catch(err) { console.error(err); }
    });
    es.addEventListener('job', (e)=>{
      try { state.job = JSON.parse(e.data); if (state.step===1) renderSearch(); if (state.step===3) renderWrite(); } catch(err){}
    });
    es.addEventListener('write_done', async (e)=>{
      try {
        const d = JSON.parse(e.data);
        state.job = {...(state.job||{}), status:'done', results:d.results, backup:d.backup};
        // refresh tracks
        const tr = await api('/api/tracks'); state.tracks = stampTracks(tr.tracks);
        renderWrite(); renderTrackPreview(); renderReview();
        toast('Запис завершено');
      } catch(err) { console.error(err); }
    });
    es.onerror = () => { /* browser auto-reconnects */ };
  }

  function closeModals() { $$('.modal').forEach(m=>m.classList.add('hidden')); }

  // ---- theme ----
  function applyTheme(theme) {
    const t = theme || (localStorage.getItem(THEME_KEY) === 'dark' ? 'dark' : 'light');
    document.documentElement.dataset.theme = t;
    const btn = $('#btn-theme');
    if (btn) btn.textContent = t === 'dark' ? 'Тема: Темна' : 'Тема: Сонячна';
  }
  function toggleTheme() {
    const cur = document.documentElement.dataset.theme || 'light';
    const next = cur === 'dark' ? 'light' : 'dark';
    localStorage.setItem(THEME_KEY, next);
    applyTheme(next);
  }

  function bindEvents() {
    $$('.step').forEach(btn=>btn.addEventListener('click', ()=>setStep(Number(btn.dataset.step))));
    $('#btn-theme').onclick = toggleTheme;
    $('#btn-browse').onclick = openBrowse;
    $('#browse-filter').addEventListener('input', ()=>{ if (state.browseData) renderBrowseList(state.browseData); });
    $('#btn-scan').onclick = scanFolder;
    $('#btn-start-search').onclick = startSearch;
    $('#btn-to-review').onclick = ()=>setStep(2);
    $('#btn-pause').onclick = async ()=>{
      try {
        if (state.job?.status==='paused') await api('/api/search/resume',{method:'POST'});
        else await api('/api/search/pause',{method:'POST'});
      } catch(e){ toast(e.message); }
    };
    $('#btn-stop').onclick = async ()=>{ try{ await api('/api/search/stop',{method:'POST'}); toast('Зупинено'); }catch(e){toast(e.message);} };
    $('#btn-confirm-next').onclick = confirmAndNext;
    $('#btn-skip').onclick = skipTrack;
    $('#btn-bulk').onclick = bulkConfirm;
    $('#btn-manual').onclick = openManual;
    $('#btn-manual-search').onclick = runManualSearch;
    $('#btn-settings').onclick = openSettings;
    $('#btn-save-settings').onclick = saveSettings;
    $('#btn-backups').onclick = openBackups;
    $('#btn-cleanup-backups').onclick = async ()=>{ await api('/api/backups/cleanup',{method:'POST'}); await renderBackups(); toast('Готово'); };
    $('#btn-write').onclick = startWrite;
    $('#btn-back-review').onclick = ()=>setStep(2);
    $('#btn-undo-all').onclick = async ()=>{
      const name = $('#undo-card').dataset.backupName;
      if (!name) return;
      if (!confirm('Повернути попередні теги й обложки у всіх файлах цієї копії?')) return;
      try {
        const res = await api(`/api/backups/${encodeURIComponent(name)}/restore`, {method:'POST', body: JSON.stringify({})});
        toast(`Повернуто файлів: ${res.restored}` + (res.errors?.length?`. Помилки: ${res.errors.length}`:''));
        const data = await api('/api/tracks'); state.tracks = stampTracks(data.tracks); renderWrite(); renderReview(); renderTrackPreview();
      } catch(e) { toast(e.message); }
    };

    $('#cover-toggle').addEventListener('change', async (e)=>{
      const t = trackByIdx(state.selectedIdx); if(!t) return;
      try {
        if (e.target.checked) {
          // Fail early: otherwise the write would silently keep the old cover.
          await api(`/api/tracks/${t.idx}/cover_fetch`, {method:'POST', body:'{}'});
        }
        const updated = await api(`/api/tracks/${t.idx}/cover_toggle`, {method:'POST', body: JSON.stringify({on:e.target.checked})});
        upsertTrack(updated); renderReviewDetail();
      } catch(err) {
        e.target.checked = false;
        try {
          const updated = await api(`/api/tracks/${t.idx}/cover_toggle`, {method:'POST', body: JSON.stringify({on:false})});
          upsertTrack(updated); renderReviewDetail();
        } catch {}
        toast('Обложку не вдалося завантажити: ' + err.message);
      }
    });

    $$('.modal [data-close]').forEach(b=>b.addEventListener('click', closeModals));
    $$('.modal').forEach(m=>m.addEventListener('click', (e)=>{ if(e.target===m) closeModals(); }));
    $('#folder-input').addEventListener('keydown', (e)=>{ if(e.key==='Enter') scanFolder(); });
  }

  init().catch(e => { console.error(e); toast('Помилка завантаження: ' + e.message, 5000); });
})();
