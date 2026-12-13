(() => {
  const studio = () => window.SonoraStudio;
  const $ = (selector) => document.querySelector(selector);
  let selectedFile = '';
  let stemState = [];

  function toast(message) {
    studio()?.toast(message);
  }

  function currentFile() {
    const edit = $('#edit-song');
    const release = $('#release-song');
    const stage = document.querySelector('.main-content')?.dataset.stage;
    if (stage === 'release' && release?.value) return release.value;
    if (edit?.value) return edit.value;
    return selectedFile || studio()?.currentFilename || '';
  }

  function fillSongSelects() {
    const tracks = studio()?.tracks || [];
    const options = tracks.map((track) => `<option value="${studio().escapeHtml(track.filename)}">${studio().escapeHtml(track.title)}</option>`).join('');
    const empty = '<option value="">No saved songs yet</option>';
    for (const select of [$('#edit-song'), $('#release-song')]) {
      if (!select) continue;
      const previous = select.value || currentFile();
      select.innerHTML = tracks.length ? options : empty;
      if (previous && [...select.options].some((option) => option.value === previous)) select.value = previous;
    }
    selectedFile = currentFile();
  }

  async function readJson(response) {
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || `The studio returned HTTP ${response.status}.`);
    return payload;
  }

  async function loadMeta() {
    const filename = $('#release-song')?.value;
    if (!filename) return;
    const payload = await readJson(await fetch(`/api/songs/${encodeURIComponent(filename)}/meta`, { cache: 'no-store' }));
    $('#meta-title').value = payload.title || '';
    $('#meta-artist').value = payload.artist || '';
    $('#meta-album').value = payload.album || '';
    $('#meta-genre').value = payload.genre || '';
    $('#meta-year').value = payload.year || '';
    $('#meta-isrc').value = payload.isrc || '';
    $('#meta-lyrics').value = payload.lyrics || '';
    const frame = $('#cover-frame');
    if (payload.cover || payload.hasCover) {
      frame.style.backgroundImage = `url("/api/songs/${encodeURIComponent(filename)}/cover?ts=${Date.now()}")`;
      frame.classList.add('has-image');
      frame.textContent = '';
    } else {
      frame.style.backgroundImage = '';
      frame.classList.remove('has-image');
      frame.textContent = 'No cover yet';
    }
    if (payload.loudness?.afterLufs) {
      $('#loudness-readout').textContent = `${payload.loudness.afterLufs} LUFS · ${payload.loudness.afterTruePeakDbtp} dBTP`;
    }
  }

  function renderStems(stems) {
    const mixer = $('#stem-mixer');
    if (!stems.length) {
      mixer.innerHTML = '<p class="engine-note">No stems yet. Separation runs on CPU and keeps the original song.</p>';
      stemState = [];
      return;
    }
    stemState = stems.map((stem) => ({ name: stem.name, gain: 100, mute: false, solo: false }));
    mixer.innerHTML = stemState.map((stem) => `<article class="stem-row" data-stem="${studio().escapeHtml(stem.name)}"><button type="button" data-stem-play="${studio().escapeHtml(stem.name)}" aria-label="Play ${studio().escapeHtml(stem.name)}">▶</button><b>${studio().escapeHtml(stem.name)}</b><button type="button" data-stem-mute="${studio().escapeHtml(stem.name)}">M</button><button type="button" data-stem-solo="${studio().escapeHtml(stem.name)}">S</button><input data-stem-gain="${studio().escapeHtml(stem.name)}" type="range" min="0" max="150" value="100" aria-label="${studio().escapeHtml(stem.name)} volume"><button type="button" data-stem-sample="${studio().escapeHtml(stem.name)}">To samples</button><a data-stem-download="${studio().escapeHtml(stem.name)}" href="/api/songs/${encodeURIComponent(currentFile())}/stems/${encodeURIComponent(stem.name)}">WAV</a></article>`).join('');
  }

  async function loadStems() {
    const filename = $('#edit-song')?.value;
    if (!filename) {
      renderStems([]);
      return;
    }
    const payload = await readJson(await fetch(`/api/songs/${encodeURIComponent(filename)}/stems`, { cache: 'no-store' }));
    renderStems(payload.stems || []);
  }

  async function loadPlatforms() {
    const payload = await readJson(await fetch('/api/publish/platforms', { cache: 'no-store' }));
    const select = $('#publish-platform');
    select.innerHTML = payload.platforms.map((item) => `<option value="${item.id}">${item.primary ? '★ ' : ''}${item.name}</option>`).join('');
    const aethr = payload.platforms.find((item) => item.id === 'aethr');
    $('#publish-steps').innerHTML = (aethr?.specs || []).map((step) => `<li>${studio().escapeHtml(step)}</li>`).join('');
    if (payload.aethr?.saved) $('#aethr-status').textContent = `A key is saved on this PC, ending in ${payload.aethr.last4}.`;
  }

  function showSteps(plan) {
    $('#publish-steps').innerHTML = (plan.steps || []).map((step) => `<li>${studio().escapeHtml(step)}</li>`).join('');
    $('#aethr-status').textContent = plan.message || '';
    if (plan.url) window.open(plan.url, '_blank', 'noopener');
  }

  $('#edit-song')?.addEventListener('change', () => { loadStems().catch((error) => toast(error.message)); loadMeta().catch(() => {}); });
  $('#release-song')?.addEventListener('change', () => { loadMeta().catch((error) => toast(error.message)); });

  $('#measure-loudness')?.addEventListener('click', async () => {
    try {
      const payload = await readJson(await fetch(`/api/songs/${encodeURIComponent(currentFile())}/loudness`, { cache: 'no-store' }));
      $('#loudness-readout').textContent = `${payload.integratedLufs} LUFS · ${payload.truePeakDbtp} dBTP`;
      $('#loudness-detail').textContent = `Target ${payload.targetLufs} LUFS integrated, ${payload.targetTruePeakDbtp} dBTP true peak.`;
    } catch (error) { toast(error.message); }
  });

  async function master(apply) {
    const payload = await readJson(await fetch('/api/songs/master', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filename: currentFile(), apply }),
    }));
    $('#loudness-readout').textContent = `${payload.beforeLufs} → ${payload.afterLufs} LUFS · peak ${payload.afterTruePeakDbtp} dBTP`;
    $('#loudness-detail').textContent = apply ? `Saved ${payload.title}. Gain ${payload.gainDb} dB.` : `Preview only. Gain would be ${payload.gainDb} dB. The original file is unchanged.`;
    if (!apply && payload.previewReady && window.SonoraPlayback) await window.SonoraPlayback.playPreview();
    if (apply) {
      await studio().refreshLibrary();
      fillSongSelects();
      $('#edit-song').value = payload.filename;
      toast(`Saved ${payload.title}.`);
    }
  }
  $('#preview-master')?.addEventListener('click', () => master(false).catch((error) => toast(error.message)));
  $('#apply-master')?.addEventListener('click', () => master(true).catch((error) => toast(error.message)));

  $('#install-stems')?.addEventListener('click', async () => {
    if (!window.confirm('Install Demucs into a local CPU runtime? The weights are not cleared for redistribution and will download only because you asked. This can take a while.')) return;
    try {
      const payload = await readJson(await fetch('/api/stems/install', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirmResearchWeights: true }),
      }));
      $('#stem-notice').textContent = payload.notice;
      toast('Stem install started. It runs in the background.');
    } catch (error) { toast(error.message); }
  });

  $('#separate-stems')?.addEventListener('click', async () => {
    if (!window.confirm('Separate this song on CPU with Demucs? You are downloading or using research weights that Sonora does not distribute.')) return;
    const button = $('#separate-stems');
    button.disabled = true;
    try {
      const payload = await readJson(await fetch('/api/songs/stems', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: currentFile(), model: $('#stem-model').value, confirmResearchWeights: true }),
      }));
      toast(`Separated ${payload.stems.length} stems on CPU.`);
      await loadStems();
    } catch (error) { toast(error.message); }
    finally { button.disabled = false; }
  });

  $('#stem-mixer')?.addEventListener('click', async (event) => {
    const play = event.target.closest('[data-stem-play]');
    const mute = event.target.closest('[data-stem-mute]');
    const solo = event.target.closest('[data-stem-solo]');
    const sample = event.target.closest('[data-stem-sample]');
    const filename = currentFile();
    if (play) {
      const name = play.dataset.stemPlay;
      const stems = stemState.map((stem) => ({ ...stem, solo: stem.name === name, mute: stem.name === name ? false : stem.mute }));
      window.SonoraPlayback?.playStems(filename, stems);
    }
    if (mute || solo) {
      const name = (mute || solo).dataset.stemMute || (mute || solo).dataset.stemSolo;
      const item = stemState.find((stem) => stem.name === name);
      if (!item) return;
      if (mute) item.mute = !item.mute;
      if (solo) item.solo = !item.solo;
      (mute || solo).classList.toggle('active', mute ? item.mute : item.solo);
      window.SonoraPlayback?.updateStems(stemState);
    }
    if (sample) {
      try {
        const payload = await readJson(await fetch('/api/songs/stems/sample', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ filename, stem: sample.dataset.stemSample }),
        }));
        toast(`Added ${payload.sample.name} to the sample library.`);
      } catch (error) { toast(error.message); }
    }
  });
  $('#stem-mixer')?.addEventListener('input', (event) => {
    const gain = event.target.closest('[data-stem-gain]');
    if (!gain) return;
    const item = stemState.find((stem) => stem.name === gain.dataset.stemGain);
    if (item) item.gain = Number(gain.value);
    window.SonoraPlayback?.updateStems(stemState);
  });

  $('#save-stem-mix')?.addEventListener('click', async () => {
    try {
      const payload = await readJson(await fetch('/api/songs/stems/mix', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: currentFile(), stems: stemState }),
      }));
      await studio().refreshLibrary();
      fillSongSelects();
      toast(`Saved ${payload.title}.`);
    } catch (error) { toast(error.message); }
  });
  $('#download-stems')?.addEventListener('click', () => {
    const filename = currentFile();
    if (!filename) return;
    window.location.href = `/api/songs/${encodeURIComponent(filename)}/stems.zip`;
  });

  $('#run-advanced')?.addEventListener('click', async () => {
    try {
      const payload = await readJson(await fetch('/api/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title: $('#meta-title')?.value || 'ACE-Step edit',
          lyrics: $('#meta-lyrics')?.value || '',
          vocals: 'Instrumental',
          bpm: 96,
          takeCount: 1,
          taskType: $('#advanced-task').value,
          trackName: $('#advanced-track').value,
          sourceFilename: currentFile(),
          stylePrompt: $('#style-notes')?.value || '',
        }),
      }));
      toast(`ACE-Step ${$('#advanced-task').value} queued. Watch progress on Generate.`);
      location.hash = '#generate';
      window.SonoraStudioTask = payload.taskId;
    } catch (error) { toast(error.message); }
  });

  $('#metadata-form')?.addEventListener('submit', async (event) => {
    event.preventDefault();
    try {
      const payload = await readJson(await fetch('/api/songs/meta', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          filename: $('#release-song').value,
          title: $('#meta-title').value,
          artist: $('#meta-artist').value,
          album: $('#meta-album').value,
          genre: $('#meta-genre').value,
          year: $('#meta-year').value,
          isrc: $('#meta-isrc').value,
          lyrics: $('#meta-lyrics').value,
        }),
      }));
      await studio().refreshLibrary();
      fillSongSelects();
      $('#release-song').value = payload.filename;
      toast(payload.tagsWritten ? 'Metadata saved and written into the audio file.' : 'Metadata saved beside the song. Install mutagen to embed tags.');
    } catch (error) { toast(error.message); }
  });

  $('#cover-file')?.addEventListener('change', async () => {
    const file = $('#cover-file').files?.[0];
    $('#cover-file').value = '';
    if (!file) return;
    try {
      const response = await fetch('/api/songs/cover', {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream', 'X-Song': encodeURIComponent($('#release-song').value), 'X-Filename': encodeURIComponent(file.name) },
        body: file,
      });
      await readJson(response);
      await loadMeta();
      toast('Cover saved.');
    } catch (error) { toast(error.message); }
  });

  $('#generate-cover')?.addEventListener('click', async () => {
    try {
      await readJson(await fetch('/api/songs/cover/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: $('#release-song').value, prompt: `${$('#meta-title').value} ${$('#meta-genre').value} album cover` }),
      }));
      await loadMeta();
      toast('Cover generated.');
    } catch (error) { toast(error.message); }
  });

  async function exportVideo(mode) {
    const payload = await readJson(await fetch('/api/songs/video', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filename: $('#release-song').value, mode }),
    }));
    $('#package-path').textContent = payload.video;
    toast('Video rendered.');
  }
  $('#export-video-cover')?.addEventListener('click', () => exportVideo('cover').catch((error) => toast(error.message)));
  $('#export-video-waves')?.addEventListener('click', () => exportVideo('waves').catch((error) => toast(error.message)));
  $('#export-package')?.addEventListener('click', async () => {
    try {
      const payload = await readJson(await fetch('/api/songs/release', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: $('#release-song').value }),
      }));
      $('#package-path').textContent = payload.package;
      toast('Release package exported.');
    } catch (error) { toast(error.message); }
  });

  $('#save-aethr-key')?.addEventListener('click', async () => {
    try {
      const payload = await readJson(await fetch('/api/publish/aethr-key', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ apiKey: $('#aethr-key').value, probe: true }),
      }));
      $('#aethr-key').value = '';
      const probe = payload.probe || {};
      $('#aethr-status').textContent = probe.message || (payload.saved?.saved ? `Key saved, ending in ${payload.saved.last4}.` : 'Key removed.');
    } catch (error) { toast(error.message); }
  });

  $('#publish-go')?.addEventListener('click', async () => {
    try {
      const plan = await readJson(await fetch('/api/publish', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ platform: $('#publish-platform').value, filename: $('#release-song').value }),
      }));
      showSteps(plan);
    } catch (error) { toast(error.message); }
  });

  async function enginePost(path, body) {
    const payload = await readJson(await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    }));
    toast(payload.job?.stage || 'Working on the music engine…');
    window.setTimeout(() => fetch('/api/status', { cache: 'no-store' }).then((response) => response.json()).then((status) => {
      const note = $('#engine-note');
      if (note) note.textContent = status.job?.stage || status.error || status.suggestion || note.textContent;
      const log = $('#engine-log');
      if (log && status.log) {
        log.hidden = false;
        log.textContent = status.log;
      }
    }).catch(() => {}), 600);
    return payload;
  }
  $('#engine-start')?.addEventListener('click', () => enginePost('/api/engines/acestep/start').catch((error) => toast(error.message)));
  $('#engine-setup')?.addEventListener('click', async () => {
    const chosen = window.prompt('Paste an existing ACE-Step folder, or leave this blank to download the official Windows package.', '');
    if (chosen === null) return;
    try {
      await enginePost('/api/engines/acestep/setup', chosen.trim() ? { root: chosen.trim() } : {});
    } catch (error) { toast(error.message); }
  });
  $('#engine-switch-flash')?.addEventListener('click', () => enginePost('/api/engines/flash/start').catch((error) => toast(error.message)));
  $('#engine-select')?.addEventListener('change', saveEngine);
  $('#acestep-host')?.addEventListener('change', saveEngine);
  $('#flash-host')?.addEventListener('change', saveEngine);
  async function saveEngine() {
    try {
      await readJson(await fetch('/api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          engine: $('#engine-select').value,
          acestepHost: $('#acestep-host').value,
          flashHost: $('#flash-host').value,
        }),
      }));
      const status = await readJson(await fetch('/api/status', { cache: 'no-store' }));
      $('#engine-note').textContent = status.ok
        ? `${status.engineName} is ready at ${status.host}.`
        : (status.error || `${status.engineName} is not running. Start it on this PC, then refresh.`);
      if (status.engine === 'flash') {
        $('#engine-note').textContent += ' Flash is optional and was not installed by Sonora.';
      }
    } catch (error) { toast(error.message); }
  }

  async function loadAbout() {
    const response = await fetch('/licenses/third-party', { cache: 'no-store' });
    const text = await response.text();
    const html = studio().escapeHtml(text)
      .replace(/^# (.+)$/gm, '<h2>$1</h2>')
      .replace(/^## (.+)$/gm, '<h2>$1</h2>')
      .replace(/\n\n/g, '</p><p>');
    $('#about-copy').innerHTML = `<p>${html}</p>`;
  }

  window.addEventListener('sonora-library', () => fillSongSelects());
  window.addEventListener('sonora-stage', (event) => {
    fillSongSelects();
    if (event.detail === 'edit') {
      loadStems().catch((error) => toast(error.message));
      fetch('/api/stems/status', { cache: 'no-store' }).then((response) => response.json()).then((payload) => {
        $('#stem-notice').textContent = payload.notice || '';
      }).catch(() => {});
    }
    if (event.detail === 'release') {
      loadPlatforms().then(loadMeta).catch((error) => toast(error.message));
    }
    if (event.detail === 'about') loadAbout().catch((error) => toast(error.message));
  });

  const watch = setInterval(() => {
    if (!window.SonoraStudio) return;
    clearInterval(watch);
    fillSongSelects();
    const stage = document.querySelector('.main-content')?.dataset.stage;
    if (stage) window.dispatchEvent(new CustomEvent('sonora-stage', { detail: stage }));
    fetch('/api/status', { cache: 'no-store' }).then((response) => response.json()).then((status) => {
      if (!status.pendingAcestepSetup) return;
      toast('Opening Generate and starting the ACE-Step setup you chose in the installer.');
      location.hash = '#generate';
      return enginePost('/api/engines/acestep/setup', {});
    }).catch(() => {});
  }, 50);
})();
