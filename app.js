(() => {
  const $ = (selector) => document.querySelector(selector);
  const $$ = (selector) => [...document.querySelectorAll(selector)];
  const titleInput = $('#song-title');
  const lyricsInput = $('#lyrics');
  const styleNotes = $('#style-notes');
  const sampleLibraryInput = $('#sample-library-upload');
  const tempo = $('#tempo');
  let sampleLibrary = [];
  const selectedSampleIds = new Set();
  let currentEditorSample = null;
  let sampleAudioContext = null;
  let sampleAudioSource = null;
  let sampleAudioFilter = null;
  let sampleAudioGain = null;
  let sampleTrimDuration = 0;
  let sampleWaveformPeaks = [];
  let activeAnalysisTaskId = null;
  let analysisPollTimer = null;
  let latestAudioAnalysis = null;
  let lastGenerationBrief = null;
  let latestPolishedCaption = '';
  let appliedPolishedCaption = '';
  let polishSourceNotes = '';
  let generationTitle = '';
  let lastDirectionIdeaIndex = -1;
  const moodContainer = $('#mood-chips');
  const storageKey = 'sonora-studio-draft-v1';
  let selectedGenre = 'Indie pop';
  let selectedMoods = ['Dreamy'];
  let toastTimer;
  let activeTaskId = null;
  let pollTimer = null;
  let generationTracks = [];
  let libraryTracks = [];
  let playlists = [];
  let selectedPlaylist = 'all';
  let shuffleEnabled = false;
  let repeatMode = 'off';
  let playbackQueue = [];
  let playbackOrder = [];
  let queuePosition = -1;
  let queueSourceKey = '';
  let queueShuffleState = false;
  let currentFilename = null;
  const playlistStorageKey = 'sonora-playlists-v1';
  const audioElement = $('#audio-player');
  audioElement.muted = true;
  $('#sample-audition').muted = true;

  function engineCall(body) {
    const desktop = window.pywebview?.api?.playback;
    if (typeof desktop === 'function') {
      const result = desktop(body);
      return result && typeof result.then === 'function' ? result : Promise.resolve(result);
    }
    return fetch('/api/playback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(async (response) => {
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || 'Playback failed.');
      return payload;
    });
  }

  class SonoraTransport {
    constructor(element) {
      this.dataset = element.dataset;
      this.paused = true;
      this._time = 0;
      this.duration = NaN;
      this.volume = 0.8;
      this.muted = false;
      this._src = '';
      this._listeners = {};
      this._applying = false;
      this._ended = false;
    }
    get src() { return this._src; }
    set src(value) { this._src = value || ''; this._loaded = false; }
    get currentTime() { return this._time; }
    set currentTime(value) {
      this._time = Number(value) || 0;
      if (!this._applying) engineCall({ command: 'seek', seconds: this._time }).catch(() => {});
    }
    addEventListener(type, fn) { (this._listeners[type] || (this._listeners[type] = [])).push(fn); }
    emit(type) { for (const fn of this._listeners[type] || []) fn(); }
    removeAttribute(name) { if (name === 'src') { this.src = ''; this.duration = NaN; } }
    load() {}
    request() {
      if (this.dataset.playbackSource === 'stems') {
        return { command: 'stems', filename: this.dataset.stemSong || '', stems: window.SonoraStemMix || [], autoplay: false };
      }
      if (this.dataset.playbackSource === 'preview') return { command: 'load', source: 'preview', autoplay: false };
      const sample = String(this._src).match(/\/api\/samples\/([^/]+)\/audio/);
      if (sample) {
        return {
          command: 'load', source: 'sample', filename: decodeURIComponent(sample[1]), autoplay: false,
          start: Number(this.dataset.sampleStart) || 0,
          end: Number(this.dataset.sampleEnd) || undefined,
          pitch: Number(this.dataset.samplePitch) || 0,
          gain: (Number(this.dataset.sampleGain) || 100) / 100,
        };
      }
      const song = String(this._src).match(/\/api\/audio\/([^?#]+)/);
      if (!song) return null;
      return { command: 'load', source: 'song', filename: decodeURIComponent(song[1]), autoplay: false };
    }
    async _ensureLoaded() {
      const request = this.request();
      if (!request) throw new Error('Nothing is loaded.');
      const key = JSON.stringify(request);
      if (this._loaded === key) return;
      const state = await engineCall(request);
      if (state.error) throw new Error(state.error);
      this._apply(state);
      this._loaded = key;
      this.emit('loadedmetadata');
    }
    _apply(state) {
      this._applying = true;
      this._time = state.position || 0;
      if (Number.isFinite(state.duration)) this.duration = state.duration;
      this._applying = false;
    }
    async play() {
      await this._ensureLoaded();
      const state = await engineCall({ command: 'play' });
      if (state.error) throw new Error(state.error);
      this._apply(state);
      this.paused = false;
      this._ended = false;
      this.emit('play');
    }
    pause() {
      this.paused = true;
      engineCall({ command: 'pause' }).catch(() => {});
      this.emit('pause');
    }
    note(state) {
      if (!state || state.error) return;
      const wasPaused = this.paused;
      this._apply(state);
      if (state.playing && wasPaused) { this.paused = false; this.emit('play'); }
      if (!state.playing && !wasPaused) { this.paused = true; this.emit('pause'); }
      if (state.ended && !this._ended) { this._ended = true; this.paused = true; this.emit('ended'); }
      else if (!state.ended) this._ended = false;
      this.emit('timeupdate');
      const level = $('#playback-level');
      if (level) level.style.width = `${Math.min(100, Math.round((state.peak || 0) * 100))}%`;
    }
  }
  const audio = new SonoraTransport(audioElement);
  window.SonoraPlayback = {
    playStems(filename, stems) {
      audio.dataset.playbackSource = 'stems';
      audio.dataset.stemSong = filename;
      audio.dataset.libraryTrack = 'false';
      window.SonoraStemMix = stems;
      audio.src = `stems:${filename}`;
      audio._loaded = false;
      return audio.play().catch((error) => toast(error.message || 'Could not play these stems.'));
    },
    updateStems(stems) {
      window.SonoraStemMix = stems;
      if (audio.dataset.playbackSource !== 'stems') return Promise.resolve();
      return engineCall({ command: 'gains', stems }).catch(() => {});
    },
    playPreview() {
      audio.dataset.playbackSource = 'preview';
      audio.dataset.libraryTrack = 'false';
      audio.src = 'preview:master';
      audio._loaded = false;
      return audio.play().catch((error) => toast(error.message || 'Could not play the master preview.'));
    },
  };
  const volumeSlider = $('#volume-slider');
  const volumeValue = $('#volume-value');
  const volumeStorageKey = 'sonora-playback-volume-v1';
  let lastAudibleVolume = 0.8;
  let engineSupportsReference = false;
  let engineStatus = null;
  const generateButton = $('#render-button');
  const contentMain = $('.main-content');

  function waitForDesktopSaveApi() {
    const getSaveApi = () => {
      const save = window.pywebview?.api?.save_mp3;
      return typeof save === 'function' ? save : null;
    };
    const readyApi = getSaveApi();
    if (readyApi) return Promise.resolve(readyApi);

    return new Promise((resolve, reject) => {
      const onReady = () => {
        clearTimeout(timeout);
        const save = getSaveApi();
        if (save) resolve(save);
        else reject(new Error('Sonora’s desktop save bridge did not initialize. Close and reopen Sonora, then try again.'));
      };
      const timeout = setTimeout(() => {
        window.removeEventListener('pywebviewready', onReady);
        reject(new Error('Sonora’s desktop save bridge did not initialize. Close and reopen Sonora, then try again.'));
      }, 5000);
      window.addEventListener('pywebviewready', onReady, { once: true });
      const save = getSaveApi();
      if (save) {
        clearTimeout(timeout);
        window.removeEventListener('pywebviewready', onReady);
        resolve(save);
      }
    });
  }

  function syncVolumeButton() {
    const muted = audio.muted || audio.volume === 0;
    $('#volume-button').textContent = muted ? '◌' : '◖';
    $('#volume-button').setAttribute('aria-label', muted ? 'Unmute playback' : 'Mute playback');
  }

  function setPlaybackVolume(value, persist = true) {
    const volume = Math.max(0, Math.min(1, Number(value) || 0));
    audio._applying = true;
    audio.volume = volume;
    audio.muted = volume <= 0 ? audio.muted : false;
    audio._applying = false;
    engineCall({ command: 'volume', value: volume, muted: audio.muted }).catch(() => {});
    if (volume > 0) {
      lastAudibleVolume = volume;
    }
    const percent = Math.round(volume * 100);
    volumeSlider.value = String(percent);
    volumeSlider.style.background = `linear-gradient(90deg, var(--lime-dark) 0%, var(--lime-dark) ${percent}%, #3a3b34 ${percent}%, #3a3b34 100%)`;
    volumeValue.value = `${percent}%`;
    volumeSlider.setAttribute('aria-valuetext', `${percent} percent`);
    if (persist) {
      try { localStorage.setItem(volumeStorageKey, String(volume)); } catch { /* Volume still works for this session. */ }
    }
    syncVolumeButton();
  }

  function toast(message) {
    const element = $('#toast');
    element.textContent = message;
    element.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => element.classList.remove('show'), 2600);
  }

  function countLyrics() {
    $('#char-count').textContent = `${lyricsInput.value.length.toLocaleString()} / 10,000`;
    $('#direction-count').textContent = `${styleNotes.value.length.toLocaleString()} / 4,000`;
  }

  function wrapLyricsSelection(value, start, end) {
    if (start === end) return null;
    const selected = value.slice(start, end);
    const startsAtLineBoundary = start === 0 || value[start - 1] === '\n';
    const endsAtLineBoundary = end === value.length || value[end] === '\n' || value[end - 1] === '\n';
    const wrapsWholeLines = startsAtLineBoundary && endsAtLineBoundary;
    const wrapped = wrapsWholeLines
      ? selected.split('\n').map((line) => {
        const leading = line.match(/^\s*/)[0];
        const trailing = line.match(/\s*$/)[0];
        const text = line.slice(leading.length, line.length - trailing.length || undefined);
        if (!text) return line;
        return `${leading}(${text})${trailing}`;
      }).join('\n')
      : `(${selected})`;
    return { value: `${value.slice(0, start)}${wrapped}${value.slice(end)}`, start, end: start + wrapped.length };
  }

  function polishSignature() {
    return JSON.stringify({
      caption: buildPolishCaption(),
      bpm: tempo.value,
      keyScale: $('#key-scale').value.trim(),
      timeSignature: $('#time-signature').value,
      language: $('#vocal-language').value.trim(),
    });
  }

  function mixBalanceDirection(value = $('#vocal-balance').value) {
    return {
      'vocal-forward': 'Lead vocal clear and upfront; tuck accompaniment slightly beneath',
      balanced: 'Keep lead vocal and accompaniment clear at similar levels',
      'music-forward': 'Make accompaniment more prominent while keeping vocals clear',
    }[value] || 'Keep lead vocal and accompaniment clear at similar levels';
  }

  function buildPolishCaption() {
    const vocal = [$('#vocal-style').value, $('#vocal-direction').value.trim(), $('#vocal-language').value.trim() ? `sung in ${$('#vocal-language').value.trim()}` : ''].filter(Boolean).join(', ');
    const parts = [
      ['Genre', selectedGenreText(), 55],
      ['Mood', selectedMoodText(), 45],
      ['Instruments/groove', $('#instrument-direction').value.trim(), 65],
      ['Arrangement', $('#structure-direction').value.trim(), 60],
      ['Vocals', vocal, 80],
      ['Direction', styleNotes.value.trim(), 130],
    ];
    const caption = parts.filter(([, value]) => value).map(([label, value, limit]) => `${label}: ${value.slice(0, limit)}`).join('; ').trim();
    const balance = `Mix balance: ${mixBalanceDirection()}`;
    const available = Math.max(0, 512 - balance.length - (caption ? 2 : 0));
    const concise = caption.slice(0, available).trim().replace(/[;,. ]+$/, '');
    return `${concise}${concise ? '; ' : ''}${balance}`;
  }

  function hidePolishPreview() {
    latestPolishedCaption = '';
    $('#polish-preview').hidden = true;
    $('#polish-preview').replaceChildren();
  }

  function invalidatePolish() {
    if (appliedPolishedCaption && styleNotes.value.trim() === appliedPolishedCaption) {
      styleNotes.value = polishSourceNotes;
      countLyrics();
    }
    appliedPolishedCaption = '';
    polishSourceNotes = '';
    hidePolishPreview();
  }

  function updateMasteringState() {
    $('.mastering-options').hidden = !$('#mastering-enabled').checked;
  }

  function clearInspirationReference() {
    selectedSampleIds.clear();
    renderSampleLibrary();
    updateSampleBlendState();
    debounceSave();
  }

  function updateCover() {
    const title = titleInput.value.trim() || 'UNTITLED SONG';
    const words = title.toLocaleUpperCase().split(/\s+/);
    let lines = [];
    let current = '';
    for (const word of words) {
      const next = current ? `${current} ${word}` : word;
      if (next.length > 15 && current) {
        lines.push(current);
        current = word;
      } else current = next;
    }
    if (current) lines.push(current);
    const titleNode = $('#cover-title');
    titleNode.replaceChildren();
    lines.slice(0, 3).forEach((line, index) => {
      if (index) titleNode.append(document.createElement('br'));
      titleNode.append(document.createTextNode(line));
    });
    const accent = document.createElement('span');
    accent.textContent = '✳';
    titleNode.append(accent);
    $('#preview-title').textContent = title.trim() || 'Untitled song';
  }

  function selectedGenreText() {
    return $('#custom-genre').value.trim() || (selectedGenre === 'Other' ? 'Any genre' : selectedGenre);
  }

  function selectedMoodText() {
    return [...selectedMoods, $('#mood-direction').value.trim()].filter(Boolean).join(', ');
  }

  function updateDetails() {
    const genreText = selectedGenreText();
    const moodText = selectedMoodText();
    const details = `${genreText}${moodText ? ` · ${moodText}` : ''} · ${tempo.value} BPM`;
    $('#preview-details').textContent = details;
    const percent = ((Number(tempo.value) - 30) / 270) * 100;
    tempo.style.background = `linear-gradient(90deg, var(--lime-dark) 0%, var(--lime-dark) ${percent}%, #3a3b34 ${percent}%, #3a3b34 100%)`;
    $('#tempo-value').textContent = tempo.value;
  }

  function saveDraft() {
    const draft = {
      title: titleInput.value,
      lyrics: lyricsInput.value,
      genre: selectedGenre,
      customGenre: $('#custom-genre').value,
      moods: selectedMoods,
      moodDirection: $('#mood-direction').value,
      instrumentDirection: $('#instrument-direction').value,
      structureDirection: $('#structure-direction').value,
      vocals: $('#vocal-style').value,
      vocalDirection: $('#vocal-direction').value,
      vocalLanguage: $('#vocal-language').value,
      tempo: tempo.value,
      keyScale: $('#key-scale').value,
      timeSignature: $('#time-signature').value,
      notes: styleNotes.value,
      vocalBalance: $('#vocal-balance').value,
      takeCount: $('#take-count').value,
      sampleIds: [...selectedSampleIds],
      sampleReferenceEnabled: $('#sample-reference-enabled').checked,
      sampleBlendEnabled: $('#sample-blend-enabled').checked,
      sampleBlendLevel: $('#sample-blend-level').value,
      sampleBlendRole: $('#sample-blend-role').value,
      sampleBlendMode: $('#sample-blend-mode').value,
      sampleBlendBeats: $('#sample-beat-spacing').value,
      masteringVersion: 2,
      masteringEnabled: $('#mastering-enabled').checked,
      masteringPreset: $('#mastering-preset').value,
      masteringIntensity: $('#mastering-intensity').value,
    };
    try {
      localStorage.setItem(storageKey, JSON.stringify(draft));
      $('.saved-indicator').innerHTML = '<i></i> All changes saved';
    } catch {
      $('.saved-indicator').innerHTML = '<i></i> Saved for this session';
    }
  }

  function restoreDraft() {
    try {
      const draft = JSON.parse(localStorage.getItem(storageKey) || 'null');
      if (!draft) return;
      const starterLyrics = '[Verse 1]\nThe city holds its breath tonight\nStreetlights blur to gold\nI\'ve been carrying the weight of this\nLonger than I\'m told\n\n[Chorus]\nBut after the rain, the colors come through\nEvery little thing feels a little more new\nIf the sky can break open and start again\nMaybe I can, after the rain';
      const isOldDemo = draft.title === 'After the rain' && draft.lyrics === starterLyrics;
      titleInput.value = isOldDemo ? '' : (draft.title ?? titleInput.value);
      lyricsInput.value = isOldDemo ? '' : (draft.lyrics ?? lyricsInput.value);
      const availableGenres = ['Indie pop', 'R&B', 'Hip-hop', 'Rock', 'Electronic', 'Folk', 'Jazz', 'Other'];
      selectedGenre = availableGenres.includes(draft.genre) ? draft.genre : (draft.genre ? 'Other' : selectedGenre);
      $('#custom-genre').value = draft.customGenre ?? (selectedGenre === 'Other' && draft.genre !== 'Other' ? draft.genre : '');
      selectedMoods = Array.isArray(draft.moods) ? draft.moods.slice(0, 2) : selectedMoods;
      $('#mood-direction').value = draft.moodDirection ?? '';
      $('#instrument-direction').value = draft.instrumentDirection ?? '';
      $('#structure-direction').value = draft.structureDirection ?? '';
      $('#vocal-style').value = draft.vocals ?? $('#vocal-style').value;
      $('#vocal-balance').value = draft.vocalBalance ?? 'balanced';
      $('#vocal-direction').value = draft.vocalDirection ?? '';
      $('#vocal-language').value = draft.vocalLanguage ?? '';
      tempo.value = draft.tempo ?? tempo.value;
      $('#key-scale').value = draft.keyScale ?? '';
      $('#time-signature').value = draft.timeSignature ?? '';
      styleNotes.value = draft.notes ?? '';
      $('#take-count').value = draft.takeCount === '1' || draft.takeCount === 1 ? '1' : '2';
      selectedSampleIds.clear();
      if (Array.isArray(draft.sampleIds)) draft.sampleIds.filter((id) => typeof id === 'string').forEach((id) => selectedSampleIds.add(id));
      $('#sample-reference-enabled').checked = false;
      $('#sample-blend-level').value = draft.sampleBlendLevel ?? 25;
      $('#sample-blend-role').value = draft.sampleBlendRole === 'instrument' ? 'instrument' : 'beat';
      $('#sample-blend-value').textContent = `${$('#sample-blend-level').value}%`;
      $('#sample-blend-mode').value = draft.sampleBlendMode === 'once' ? 'once' : 'repeat';
      $('#sample-beat-spacing').value = ['1', '2', '4'].includes(String(draft.sampleBlendBeats)) ? String(draft.sampleBlendBeats) : '4';
      $('#sample-blend-enabled').checked = Boolean(draft.sampleBlendEnabled);
      updateSampleBlendState();
      $('#mastering-enabled').checked = draft.masteringVersion >= 2 ? Boolean(draft.masteringEnabled) : false;
      $('#mastering-preset').value = draft.masteringPreset ?? 'balanced';
      $('#mastering-intensity').value = draft.masteringIntensity ?? 60;
      $('#mastering-value').textContent = `${$('#mastering-intensity').value}%`;
      $$('.genre-card').forEach((button) => button.classList.toggle('selected', button.dataset.genre === selectedGenre));
      $$('.choice-chip').forEach((button) => button.classList.toggle('active', selectedMoods.includes(button.dataset.mood)));
    } catch {
      // Ignore invalid or unavailable local storage and continue with the starter draft.
    }
  }

  function debounceSave() {
    $('.saved-indicator').innerHTML = '<i></i> Saving…';
    clearTimeout(debounceSave.timer);
    debounceSave.timer = setTimeout(saveDraft, 250);
  }

  restoreDraft();
  document.addEventListener('input', (event) => {
    if (event.target.matches('.lyrics-panel input:not([type="file"]), .lyrics-panel textarea, .lyrics-panel select, #take-count')) debounceSave();
  }, true);
  document.addEventListener('change', (event) => {
    if (event.target.matches('.lyrics-panel input:not([type="file"]), .lyrics-panel textarea, .lyrics-panel select, #take-count')) debounceSave();
  }, true);
  const flushDraft = () => {
    clearTimeout(debounceSave.timer);
    saveDraft();
  };
  window.addEventListener('pagehide', flushDraft);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') flushDraft();
  });
  countLyrics();
  updateMasteringState();
  updateCover();
  updateDetails();

  const waveform = $('#waveform');
  let seed = 1701;
  for (let index = 0; index < 100; index += 1) {
    seed = (seed * 16807) % 2147483647;
    const height = 4 + (seed % 21);
    const bar = document.createElement('span');
    bar.style.height = `${height}px`;
    waveform.append(bar);
  }

  titleInput.addEventListener('input', () => { updateCover(); debounceSave(); });
  lyricsInput.addEventListener('input', () => { countLyrics(); debounceSave(); });
  styleNotes.addEventListener('input', () => {
    invalidatePolish();
    countLyrics();
    debounceSave();
  });
  $('#mastering-enabled').addEventListener('change', () => {
    updateMasteringState();
    debounceSave();
  });
  function showAudioAnalysisState(message, state = '') {
    const panel = $('#audio-analysis-results');
    panel.replaceChildren();
    panel.textContent = message;
    panel.classList.toggle('analysis-error', state === 'error');
    panel.classList.toggle('analysis-success', state === 'success');
    $('#analysis-apply').hidden = true;
  }

  function displayAudioAnalysis(result) {
    latestAudioAnalysis = result;
    const panel = $('#audio-analysis-results');
    panel.replaceChildren();
    const heading = document.createElement('b');
    heading.className = 'analysis-file-name';
    heading.textContent = result.filename || 'Audio analysis';
    panel.append(heading);
    const fields = [
      ['Tempo', result.bpm ? `${result.bpm} BPM` : 'Not detected'],
      ['Key / scale', result.keyScale || 'Not detected'],
      ['Meter', result.timeSignature ? (String(result.timeSignature).includes('/') ? result.timeSignature : `${result.timeSignature}/${String(result.timeSignature) === '6' ? '8' : '4'}`) : 'Not detected'],
      ['Duration', Number(result.duration) > 0 ? `${Math.floor(result.duration / 60)}:${String(Math.floor(result.duration % 60)).padStart(2, '0')}` : 'Not detected'],
      ['Style', result.genre || 'Not detected'],
      ['Language', result.language && result.language !== 'unknown' ? result.language : 'Not detected'],
    ];
    const list = document.createElement('dl');
    list.className = 'analysis-details';
    for (const [label, value] of fields) {
      const row = document.createElement('div');
      const term = document.createElement('dt');
      const description = document.createElement('dd');
      term.textContent = label;
      description.textContent = value;
      row.append(term, description);
      list.append(row);
    }
    panel.append(list);
    if (result.caption) {
      const caption = document.createElement('p');
      caption.className = 'analysis-caption';
      caption.textContent = result.caption;
      panel.append(caption);
    }
    if (result.lyrics) {
      const lyrics = document.createElement('details');
      lyrics.className = 'analysis-lyrics';
      const summary = document.createElement('summary');
      summary.textContent = 'View estimated lyrics';
      const text = document.createElement('p');
      text.textContent = result.lyrics;
      lyrics.append(summary, text);
      panel.append(lyrics);
    }
    panel.classList.remove('analysis-error');
    panel.classList.add('analysis-success');
    const hasMetadata = Boolean(result.bpm || result.keyScale || result.timeSignature || result.genre || result.caption || result.lyrics || (result.language && result.language !== 'unknown'));
    $('#analysis-apply').hidden = !hasMetadata;
  }

  function failAudioAnalysis(message) {
    clearTimeout(analysisPollTimer);
    activeAnalysisTaskId = null;
    const button = $('#analyze-audio');
    button.disabled = false;
    button.textContent = 'Analyze audio locally';
    showAudioAnalysisState(message, 'error');
  }

  async function pollAudioAnalysis(taskId, startedAt) {
    if (activeAnalysisTaskId !== taskId) return;
    if (Date.now() - startedAt > 30 * 60 * 1000) {
      failAudioAnalysis('Analysis took longer than expected. Check the local studio and try a shorter audio file.');
      return;
    }
    try {
      const response = await fetch(`/api/analysis/${encodeURIComponent(taskId)}`, { cache: 'no-store' });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || `Local studio returned HTTP ${response.status}.`);
      if (result.status === 'succeeded') {
        activeAnalysisTaskId = null;
        $('#analyze-audio').disabled = false;
        $('#analyze-audio').textContent = 'Analyze another file';
        displayAudioAnalysis(result.analysis || {});
        return;
      }
      if (result.status === 'failed') {
        failAudioAnalysis(result.error || 'The local model could not analyze this audio.');
        return;
      }
      showAudioAnalysisState(result.progressText || 'Analyzing audio locally…');
      analysisPollTimer = setTimeout(() => pollAudioAnalysis(taskId, startedAt), 2000);
    } catch (error) {
      failAudioAnalysis(error.message || 'Lost the connection to the local audio analyzer.');
    }
  }

  $('#analysis-audio-file').addEventListener('change', () => {
    latestAudioAnalysis = null;
    const file = $('#analysis-audio-file').files?.[0];
    if (file) showAudioAnalysisState(`Selected ${file.name}. Click “Analyze audio locally” to estimate its music details.`);
    else showAudioAnalysisState('Choose a track to estimate its tempo, key, meter, duration, style, and language. Analysis runs locally on this PC; treat results as estimates, especially for short or complex audio.');
  });

  $('#analyze-audio').addEventListener('click', async () => {
    if (activeAnalysisTaskId) return;
    const file = $('#analysis-audio-file').files?.[0];
    if (!file) {
      showAudioAnalysisState('Choose an audio file first.', 'error');
      return;
    }
    if (!file.size || file.size >= 50 * 1024 * 1024) {
      showAudioAnalysisState('Choose a non-empty audio file smaller than 50 MB.', 'error');
      return;
    }
    latestAudioAnalysis = null;
    const button = $('#analyze-audio');
    button.disabled = true;
    button.textContent = 'Sending audio locally…';
    showAudioAnalysisState('Uploading to the local studio for analysis…');
    try {
      const response = await fetch('/api/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream', 'X-Filename': encodeURIComponent(file.name) },
        body: file,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || `Local studio returned HTTP ${response.status}.`);
      activeAnalysisTaskId = result.taskId;
      button.textContent = 'Analyzing on this computer…';
      showAudioAnalysisState('Audio analysis is not supported by ACE Music Flash.');
      pollAudioAnalysis(result.taskId, Date.now());
    } catch (error) {
      failAudioAnalysis(error.message || 'Could not start local audio analysis.');
    }
  });

  $('#analysis-apply').addEventListener('click', () => {
    const result = latestAudioAnalysis;
    if (!result) return;
    const bpm = Math.round(Number(result.bpm));
    if (bpm >= 30 && bpm <= 300) tempo.value = String(bpm);
    if (result.keyScale) $('#key-scale').value = String(result.keyScale).slice(0, 40);
    if (result.timeSignature) {
      const meter = String(result.timeSignature);
      const numerator = meter.includes('/') ? meter.split('/')[0] : meter;
      if (['2', '3', '4', '6'].includes(numerator)) $('#time-signature').value = numerator;
    }
    if (result.genre) $('#custom-genre').value = String(result.genre).slice(0, 160);
    if (result.language && result.language !== 'unknown') $('#vocal-language').value = String(result.language).slice(0, 16);
    if (result.caption) {
      const caption = String(result.caption).trim();
      if (caption && !styleNotes.value.includes(caption)) {
        const prefix = `${styleNotes.value.trim() ? '\n\n' : ''}Audio analysis: `;
        const remaining = Math.max(0, 4000 - styleNotes.value.length - prefix.length);
        if (remaining) styleNotes.value += `${prefix}${caption.slice(0, remaining)}`;
      }
    }
    updateDetails();
    countLyrics();
    debounceSave();
    toast('Detected music details applied. Your lyrics and direction were kept.');
  });

  function updateSampleBlendState() {
    const available = sampleLibrary.some((sample) => selectedSampleIds.has(sample.id));
    const referenceWrap = $('#sample-reference-wrap');
    if (referenceWrap) referenceWrap.hidden = !engineSupportsReference;
    const reference = $('#sample-reference-enabled');
    reference.disabled = !engineSupportsReference || !available;
    if (!engineSupportsReference) reference.checked = false;
    $('#sample-blend-enabled').disabled = !available;
    $('#sample-blend-options').hidden = !$('#sample-blend-enabled').checked || !available;
    $('#sample-beat-spacing-wrap').hidden = $('#sample-blend-mode').value !== 'repeat';
    const selectedCount = sampleLibrary.filter((sample) => selectedSampleIds.has(sample.id)).length;
    $('#reference-meta').textContent = available ? `${selectedCount} local sample${selectedCount === 1 ? '' : 's'} selected. Blend them after generation, or use one as an ACE-Step reference when that engine is active.` : 'Import sounds to save and edit locally. Sample blending is applied after generation.';
    $('#reference-meta').classList.toggle('has-file', available);
  }

  function drawSampleWaveform() {
    const canvas = $('#sample-waveform');
    const bounds = canvas.getBoundingClientRect();
    if (!bounds.width || !bounds.height) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(bounds.width * ratio);
    canvas.height = Math.round(bounds.height * ratio);
    const context = canvas.getContext('2d');
    context.scale(ratio, ratio);
    const width = bounds.width;
    const height = bounds.height;
    const start = Number($('#sample-trim-start').value);
    const end = Number($('#sample-trim-end').value);
    context.fillStyle = '#111210';
    context.fillRect(0, 0, width, height);
    context.fillStyle = '#9dc64c';
    const peaks = sampleWaveformPeaks;
    if (peaks.length) {
      for (let x = 0; x < Math.min(Math.floor(width), peaks.length); x += 1) {
        const peakIndex = Math.floor((x / width) * peaks.length);
        const amplitude = Math.max(2, peaks[peakIndex] * (height * 0.46));
        const time = (x / width) * sampleTrimDuration;
        context.globalAlpha = time >= start && time <= end ? 0.95 : 0.25;
        context.fillRect(x, (height - amplitude) / 2, 1, amplitude);
      }
    }
    context.globalAlpha = 1;
    for (const point of [start, end]) {
      const x = (point / Math.max(0.01, sampleTrimDuration)) * width;
      context.fillStyle = '#d9f69e';
      context.fillRect(Math.max(0, x - 1), 0, 2, height);
    }
    context.fillStyle = '#c8ef78';
    context.fillRect(0, height - 2, width, 2);
  }

  function updateSampleTrimValues() {
    const start = Number($('#sample-trim-start').value);
    const end = Number($('#sample-trim-end').value);
    $('#sample-trim-start-value').textContent = `${start.toFixed(2)}s`;
    $('#sample-trim-end-value').textContent = `${end.toFixed(2)}s`;
    const audio = $('#sample-audition');
    if (audio.paused) audio.currentTime = start;
    drawSampleWaveform();
  }

  function applySampleAudioEffects() {
    const audio = $('#sample-audition');
    const pitch = Number($('#sample-pitch').value) || 0;
    const gain = Number($('#sample-gain').value) || 0;
    const tone = Number($('#sample-tone').value) || 16000;
    if ('preservesPitch' in audio) audio.preservesPitch = false;
    if ('webkitPreservesPitch' in audio) audio.webkitPreservesPitch = false;
    audio.playbackRate = 2 ** (pitch / 12);
    $('#sample-pitch-value').textContent = `${pitch > 0 ? '+' : ''}${pitch} st`;
    $('#sample-gain-value').textContent = `${gain}%`;
    $('#sample-tone-value').textContent = tone >= 1000 ? `${(tone / 1000).toFixed(tone % 1000 ? 1 : 0)} kHz` : `${tone} Hz`;
    if (sampleAudioFilter && sampleAudioContext) sampleAudioFilter.frequency.setTargetAtTime(tone, sampleAudioContext.currentTime, 0.03);
    if (sampleAudioGain && sampleAudioContext) sampleAudioGain.gain.setTargetAtTime(gain / 100, sampleAudioContext.currentTime, 0.03);
  }

  async function ensureSampleAudioGraph() {
    if (!sampleAudioContext) {
      const AudioContextType = window.AudioContext || window.webkitAudioContext;
      if (!AudioContextType) throw new Error('Live audio effects are not supported in this WebView.');
      sampleAudioContext = new AudioContextType();
      const media = $('#sample-audition');
      sampleAudioSource = sampleAudioContext.createMediaElementSource(media);
      sampleAudioFilter = sampleAudioContext.createBiquadFilter();
      sampleAudioFilter.type = 'lowpass';
      sampleAudioGain = sampleAudioContext.createGain();
      sampleAudioSource.connect(sampleAudioFilter).connect(sampleAudioGain).connect(sampleAudioContext.destination);
    }
    if (sampleAudioContext.state === 'suspended') await sampleAudioContext.resume();
    applySampleAudioEffects();
  }

  async function openSampleEditor(sample) {
    const keepEditorSettings = currentEditorSample?.id === sample.id;
    currentEditorSample = sample;
    if (!keepEditorSettings) {
      $('#sample-pitch').value = '0';
      $('#sample-gain').value = '100';
      $('#sample-tone').value = '16000';
      $('#sample-cut-name').value = '';
      applySampleAudioEffects();
    }
    const editor = $('#sample-editor');
    editor.hidden = false;
    $('#sample-editor-name').textContent = sample.name;
    $('#sample-editor-note').textContent = 'Edits preview live; saving creates a uniquely named WAV and keeps the original.';
    const player = $('#sample-audition');
    player.pause();
    player.onloadedmetadata = () => {
      if (currentEditorSample?.id !== sample.id) return;
      sampleTrimDuration = Math.min(30, Number.isFinite(player.duration) ? player.duration : 30);
      const minEnd = Math.min(sampleTrimDuration, 0.02);
      for (const selector of ['#sample-trim-start', '#sample-trim-end']) $(selector).max = String(sampleTrimDuration);
      const initialStart = keepEditorSettings ? Math.min(sampleTrimDuration, Number($('#sample-trim-start').value) || 0) : 0;
      const initialEnd = keepEditorSettings ? Math.min(sampleTrimDuration, Number($('#sample-trim-end').value) || sampleTrimDuration) : sampleTrimDuration;
      $('#sample-trim-start').value = String(Math.min(initialStart, Math.max(0, sampleTrimDuration - minEnd)));
      $('#sample-trim-end').value = String(Math.max(minEnd, initialEnd));
      updateSampleTrimValues();
    };
    player.src = `/api/samples/${encodeURIComponent(sample.id)}/audio`;
    player.load();
    sampleWaveformPeaks = [];
    drawSampleWaveform();
    try {
      const response = await fetch(`/api/samples/${encodeURIComponent(sample.id)}/waveform`, { cache: 'no-store' });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not read this waveform.');
      if (currentEditorSample?.id !== sample.id) return;
      sampleWaveformPeaks = Array.isArray(result.peaks) ? result.peaks : [];
      if (!Number.isFinite(player.duration) && Number(result.duration) > 0) {
        sampleTrimDuration = Math.min(30, Number(result.duration));
        $('#sample-trim-start').max = String(sampleTrimDuration);
        $('#sample-trim-end').max = String(sampleTrimDuration);
        $('#sample-trim-end').value = String(sampleTrimDuration);
      }
      drawSampleWaveform();
      if (result.truncated) $('#sample-editor-note').textContent = 'Trim range is limited to the first 30 seconds. Live edits preview now; Save cut creates a unique WAV and keeps the original.';
    } catch (error) {
      if (currentEditorSample?.id !== sample.id) return;
      $('#sample-editor-note').textContent = error.message || 'Could not load the waveform.';
    }
  }

  async function refreshSampleLibrary(preferredId = '') {
    try {
      const response = await fetch('/api/samples', { cache: 'no-store' });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not load the sample library.');
      sampleLibrary = Array.isArray(result.samples) ? result.samples : [];
      for (const id of [...selectedSampleIds]) if (!sampleLibrary.some((sample) => sample.id === id)) selectedSampleIds.delete(id);
      renderSampleLibrary();
      if (preferredId) {
        const sample = sampleLibrary.find((item) => item.id === preferredId);
        if (sample) await openSampleEditor(sample);
      }
      updateSampleBlendState();
    } catch (error) {
      $('#sample-library-meta').textContent = error.message || 'Sample library unavailable.';
    }
  }

  function renderSampleLibrary() {
    const list = $('#sample-library-list');
    list.innerHTML = sampleLibrary.length ? sampleLibrary.map((sample) => `<article class="sample-library-item"><label class="sample-use-control" title="Use ${escapeHtml(sample.name)} in generation"><input type="checkbox" data-sample-use="${escapeHtml(sample.id)}" ${selectedSampleIds.has(sample.id) ? 'checked' : ''}><span></span></label><div class="sample-library-info"><b title="${escapeHtml(sample.name)}">${escapeHtml(sample.name)}</b><small>${(sample.size / (1024 * 1024)).toFixed(1)} MB</small></div><button class="sample-mini-button" type="button" data-sample-edit="${escapeHtml(sample.id)}">Edit</button><button class="sample-delete-button" type="button" data-sample-delete="${escapeHtml(sample.id)}" aria-label="Delete ${escapeHtml(sample.name)}">×</button></article>`).join('') : '<p class="sample-library-empty">No samples yet. Import a sound file to start your library.</p>';
    $('#sample-library-meta').textContent = sampleLibrary.length ? `${sampleLibrary.length} saved sample${sampleLibrary.length === 1 ? '' : 's'} · Music\\Sonora\\Samples` : 'Import sounds you own or have permission to use. Samples stay in your Music\\Sonora\\Samples folder.';
    updateSampleBlendState();
  }

  $('#sample-reference-enabled').addEventListener('change', debounceSave);
  $('#sample-blend-enabled').addEventListener('change', () => {
    updateSampleBlendState();
    debounceSave();
  });
  $('#sample-blend-level').addEventListener('input', () => {
    $('#sample-blend-value').textContent = `${$('#sample-blend-level').value}%`;
    debounceSave();
  });
  $('#sample-blend-role').addEventListener('change', debounceSave);
  $('#sample-blend-mode').addEventListener('change', () => {
    updateSampleBlendState();
    debounceSave();
  });
  $('#sample-beat-spacing').addEventListener('change', debounceSave);
  $('#mastering-preset').addEventListener('change', debounceSave);
  $('#mastering-intensity').addEventListener('input', () => {
    $('#mastering-value').textContent = `${$('#mastering-intensity').value}%`;
    debounceSave();
  });
  sampleLibraryInput.addEventListener('change', async () => {
    const file = sampleLibraryInput.files?.[0];
    sampleLibraryInput.value = '';
    if (!file) return;
    if (!file.size || file.size >= 50 * 1024 * 1024) {
      toast(file.size ? 'Samples must be smaller than 50 MB.' : 'That audio file is empty. Choose another.');
      return;
    }
    $('#sample-library-meta').textContent = `Importing ${file.name} into your local sample library…`;
    try {
      const response = await fetch('/api/samples', {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream', 'X-Filename': encodeURIComponent(file.name) },
        body: file,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || `Local studio returned HTTP ${response.status}.`);
      selectedSampleIds.add(result.sample.id);
      await refreshSampleLibrary(result.sample.id);
      debounceSave();
      toast(`Saved ${result.sample.name} to your sample library.`);
    } catch (error) {
      $('#sample-library-meta').textContent = error.message || 'Could not import that audio sample.';
      toast($('#sample-library-meta').textContent);
    }
  });
  $('#sample-library-list').addEventListener('change', (event) => {
    const input = event.target.closest('[data-sample-use]');
    if (!input) return;
    if (input.checked) selectedSampleIds.add(input.dataset.sampleUse);
    else selectedSampleIds.delete(input.dataset.sampleUse);
    updateSampleBlendState();
    debounceSave();
  });
  $('#sample-library-list').addEventListener('click', async (event) => {
    const editButton = event.target.closest('[data-sample-edit]');
    const deleteButton = event.target.closest('[data-sample-delete]');
    if (editButton) {
      const sample = sampleLibrary.find((item) => item.id === editButton.dataset.sampleEdit);
      if (sample) await openSampleEditor(sample);
      return;
    }
    if (deleteButton) {
      const sample = sampleLibrary.find((item) => item.id === deleteButton.dataset.sampleDelete);
      if (!sample || !window.confirm(`Permanently delete “${sample.name}” from your local sample library?`)) return;
      try {
        const response = await fetch(`/api/samples/${encodeURIComponent(sample.id)}`, { method: 'DELETE' });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || 'Could not delete this sample.');
        selectedSampleIds.delete(sample.id);
        if (currentEditorSample?.id === sample.id) {
          $('#sample-audition').pause();
          $('#sample-audition').removeAttribute('src');
          $('#sample-editor').hidden = true;
          currentEditorSample = null;
        }
        await refreshSampleLibrary();
        debounceSave();
        toast('Sample deleted from your local library.');
      } catch (error) { toast(error.message || 'Could not delete this sample.'); }
    }
  });
  $('#sample-editor-preview').addEventListener('click', async () => {
    if (!currentEditorSample) return;
    const player = $('#sample-audition');
    if (audio.dataset.playbackSource === 'sample' && !audio.paused) { audio.pause(); return; }
    try {
      audio.dataset.playbackSource = 'sample';
      audio.dataset.sampleStart = String(Number($('#sample-trim-start').value) || 0);
      audio.dataset.sampleEnd = String(Number($('#sample-trim-end').value) || sampleTrimDuration);
      audio.dataset.samplePitch = String(Number($('#sample-pitch').value) || 0);
      audio.dataset.sampleGain = String(Number($('#sample-gain').value) || 100);
      audio.src = `/api/samples/${encodeURIComponent(currentEditorSample.id)}/audio`;
      audio._loaded = false;
      await audio.play();
    } catch (error) { toast(error.message || 'Could not preview this sample.'); }
  });
  $('#sample-audition').addEventListener('play', () => { $('#sample-editor-preview').textContent = 'Ⅱ Stop preview'; });
  $('#sample-audition').addEventListener('pause', () => { $('#sample-editor-preview').textContent = '▶ Preview cut'; });
  $('#sample-audition').addEventListener('timeupdate', () => {
    const player = $('#sample-audition');
    const start = Number($('#sample-trim-start').value) || 0;
    const end = Number($('#sample-trim-end').value) || sampleTrimDuration;
    if (!player.paused && (player.currentTime >= end || player.currentTime < start)) {
      player.pause();
      player.currentTime = start;
    }
  });
  for (const selector of ['#sample-trim-start', '#sample-trim-end']) {
    $(selector).addEventListener('input', () => {
      let start = Number($('#sample-trim-start').value);
      let end = Number($('#sample-trim-end').value);
      if (selector === '#sample-trim-start' && start >= end - 0.02) $('#sample-trim-start').value = String(Math.max(0, end - 0.02));
      if (selector === '#sample-trim-end' && end <= start + 0.02) $('#sample-trim-end').value = String(Math.min(sampleTrimDuration, start + 0.02));
      updateSampleTrimValues();
    });
  }
  for (const selector of ['#sample-pitch', '#sample-gain', '#sample-tone']) $(selector).addEventListener('input', applySampleAudioEffects);
  $('#sample-waveform').addEventListener('pointerdown', (event) => {
    if (!sampleTrimDuration) return;
    const canvas = event.currentTarget;
    const bounds = canvas.getBoundingClientRect();
    const seconds = Math.max(0, Math.min(sampleTrimDuration, ((event.clientX - bounds.left) / bounds.width) * sampleTrimDuration));
    const start = Number($('#sample-trim-start').value);
    const end = Number($('#sample-trim-end').value);
    canvas.dataset.dragHandle = Math.abs(seconds - start) < Math.abs(seconds - end) ? 'start' : 'end';
    canvas.setPointerCapture(event.pointerId);
    const selector = canvas.dataset.dragHandle === 'start' ? '#sample-trim-start' : '#sample-trim-end';
    $(selector).value = String(seconds);
    $(selector).dispatchEvent(new Event('input', { bubbles: true }));
  });
  $('#sample-waveform').addEventListener('pointermove', (event) => {
    const canvas = event.currentTarget;
    if (!canvas.hasPointerCapture(event.pointerId) || !canvas.dataset.dragHandle) return;
    const bounds = canvas.getBoundingClientRect();
    const seconds = Math.max(0, Math.min(sampleTrimDuration, ((event.clientX - bounds.left) / bounds.width) * sampleTrimDuration));
    const selector = canvas.dataset.dragHandle === 'start' ? '#sample-trim-start' : '#sample-trim-end';
    $(selector).value = String(seconds);
    $(selector).dispatchEvent(new Event('input', { bubbles: true }));
  });
  $('#sample-waveform').addEventListener('pointerup', (event) => { event.currentTarget.dataset.dragHandle = ''; });
  $('#sample-save-cut').addEventListener('click', async () => {
    if (!currentEditorSample) return;
    const button = $('#sample-save-cut');
    button.disabled = true;
    $('#sample-editor-note').textContent = 'Rendering the trimmed and modified WAV locally…';
    try {
      const response = await fetch('/api/samples/cut', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          sampleId: currentEditorSample.id,
          name: $('#sample-cut-name').value.trim() || `${currentEditorSample.name}-cut`,
          start: Number($('#sample-trim-start').value),
          end: Number($('#sample-trim-end').value),
          pitch: Number($('#sample-pitch').value),
          gain: Number($('#sample-gain').value),
          tone: Number($('#sample-tone').value),
        }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not save this sample cut.');
      selectedSampleIds.add(result.sample.id);
      $('#sample-cut-name').value = '';
      await refreshSampleLibrary(result.sample.id);
      debounceSave();
      toast(`Saved new sample ${result.sample.name}.`);
    } catch (error) {
      $('#sample-editor-note').textContent = error.message || 'Could not save this sample cut.';
      toast($('#sample-editor-note').textContent);
    } finally { button.disabled = false; }
  });
  ['#custom-genre', '#mood-direction', '#instrument-direction', '#structure-direction', '#vocal-direction', '#vocal-language', '#key-scale'].forEach((selector) => {
    $(selector).addEventListener('input', () => {
      invalidatePolish();
      updateDetails();
      debounceSave();
    });
  });
  styleNotes.addEventListener('input', invalidatePolish);
  $('#polish-prompt').addEventListener('click', async () => {
    const button = $('#polish-prompt');
    const preview = $('#polish-preview');
    const signature = polishSignature();
    const caption = buildPolishCaption();
    if (!caption) {
      toast('Add a genre or music direction first.');
      return;
    }
    button.disabled = true;
    button.textContent = 'Polishing with the local model…';
    preview.hidden = false;
    preview.className = 'polish-preview';
    preview.textContent = 'Polishing your brief on this computer…';
    try {
      const response = await fetch('/api/polish', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          caption,
          bpm: Number(tempo.value),
          keyScale: $('#key-scale').value.trim(),
          timeSignature: $('#time-signature').value,
          language: $('#vocal-language').value.trim(),
          lyrics: '',
        }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || `Local studio returned HTTP ${response.status}.`);
      if (polishSignature() !== signature) throw new Error('Your music controls changed while polishing. Please try again.');
      latestPolishedCaption = String(result.caption || '').trim();
      if (!latestPolishedCaption) throw new Error('ACE Music Flash did not return a polished description.');
      const label = document.createElement('b');
      label.textContent = 'Preview — lyrics remain untouched';
      const text = document.createElement('p');
      text.textContent = latestPolishedCaption;
      const actions = document.createElement('div');
      actions.className = 'polish-actions';
      const apply = document.createElement('button');
      apply.type = 'button';
      apply.className = 'analysis-apply';
      apply.textContent = 'Use polished direction';
      apply.addEventListener('click', () => {
        polishSourceNotes = styleNotes.value;
        styleNotes.value = latestPolishedCaption;
        appliedPolishedCaption = latestPolishedCaption;
        countLyrics();
        debounceSave();
        const confirmed = document.createElement('b');
        confirmed.textContent = 'Polished music direction applied';
        const restored = document.createElement('button');
        restored.type = 'button';
        restored.className = 'polish-dismiss';
        restored.textContent = 'Restore original direction';
        restored.addEventListener('click', () => {
          if (styleNotes.value.trim() === appliedPolishedCaption) styleNotes.value = polishSourceNotes;
          appliedPolishedCaption = '';
          polishSourceNotes = '';
          countLyrics();
          debounceSave();
          hidePolishPreview();
          toast('Your original music direction is restored.');
        });
        preview.replaceChildren(confirmed, restored);
        preview.className = 'polish-preview polish-ready';
        toast('Polished direction added. Structured controls and lyrics remain unchanged.');
      });
      const dismiss = document.createElement('button');
      dismiss.type = 'button';
      dismiss.className = 'polish-dismiss';
      dismiss.textContent = 'Keep my original';
      dismiss.addEventListener('click', () => {
        if (appliedPolishedCaption && styleNotes.value.trim() === appliedPolishedCaption) {
          styleNotes.value = polishSourceNotes;
          appliedPolishedCaption = '';
          polishSourceNotes = '';
          countLyrics();
          debounceSave();
        }
        hidePolishPreview();
      });
      actions.append(apply, dismiss);
      preview.replaceChildren(label, text, actions);
      preview.className = 'polish-preview polish-ready';
    } catch (error) {
      preview.className = 'polish-preview analysis-error';
      preview.textContent = error.message || 'Could not polish the brief locally.';
      latestPolishedCaption = '';
    } finally {
      button.disabled = false;
      button.textContent = 'Polish my music brief locally';
    }
  });
  $('#genre-grid').addEventListener('click', (event) => {
    const button = event.target.closest('.genre-card');
    if (!button) return;
    $$('.genre-card').forEach((item) => item.classList.toggle('selected', item === button));
    selectedGenre = button.dataset.genre;
    invalidatePolish();
    const custom = $('#custom-genre');
    if (selectedGenre === 'Other') custom.focus();
    else custom.value = '';
    updateDetails();
    debounceSave();
  });
  moodContainer.addEventListener('click', (event) => {
    const button = event.target.closest('.choice-chip');
    if (!button) return;
    const mood = button.dataset.mood;
    invalidatePolish();
    if (selectedMoods.includes(mood)) {
      selectedMoods = selectedMoods.filter((item) => item !== mood);
      button.classList.remove('active');
    } else if (selectedMoods.length < 2) {
      selectedMoods.push(mood);
      button.classList.add('active');
    } else {
      toast('Choose up to two moods at a time.');
      return;
    }
    updateDetails();
    debounceSave();
  });
  tempo.addEventListener('input', () => { invalidatePolish(); updateDetails(); debounceSave(); });
  $('#time-signature').addEventListener('change', () => { invalidatePolish(); debounceSave(); });
  $('#vocal-style').addEventListener('change', () => { invalidatePolish(); debounceSave(); });
  $('#vocal-balance').addEventListener('change', () => { invalidatePolish(); debounceSave(); });
  tempo.addEventListener('input', invalidatePolish);
  $('#time-signature').addEventListener('change', invalidatePolish);

  $('#wrap-lyrics').addEventListener('click', () => {
    const result = wrapLyricsSelection(lyricsInput.value, lyricsInput.selectionStart, lyricsInput.selectionEnd);
    if (!result) {
      toast('Select some text or one or more full lines to wrap.');
      lyricsInput.focus();
      return;
    }
    if (result.value.length > lyricsInput.maxLength) {
      toast('Wrapping this selection would exceed the 10,000-character lyrics limit.');
      lyricsInput.focus();
      return;
    }
    lyricsInput.value = result.value;
    lyricsInput.setSelectionRange(result.start, result.end);
    countLyrics();
    debounceSave();
    lyricsInput.focus();
  });
  $('#clear-lyrics').addEventListener('click', () => {
    lyricsInput.value = '';
    countLyrics();
    lyricsInput.focus();
    debounceSave();
  });
  $('#paste-sample').addEventListener('click', () => {
    lyricsInput.value = '[Verse 1]\nThe morning finds me wide awake\nA little braver than before\nI leave the old key by the door\nAnd let the light come pouring in\n\n[Chorus]\nI am learning how to begin again\nLike a river finding its way to the sea\nThere is a whole new world ahead of me\nAnd for the first time, I believe';
    countLyrics();
    debounceSave();
    toast('A fresh lyric idea is yours to edit.');
  });
  $('#lyric-idea').addEventListener('click', () => {
    if (lyricsInput.value.trim()) {
      toast('Try describing a moment, a memory, or a feeling.');
      lyricsInput.focus();
      return;
    }
    lyricsInput.value = '[Verse 1]\nThere is a story in the silence\nA little hope beneath the noise\n';
    lyricsInput.setSelectionRange(lyricsInput.value.length, lyricsInput.value.length);
    countLyrics();
    debounceSave();
    lyricsInput.focus();
    toast('A few lines to help you find your own.');
  });
  const directionIdeas = [
    'A sunlit city-pop daydream for the ride home at golden hour. Let a glassy electric piano and round bass set an easy, syncopated groove; add bright guitar accents and airy synth color without crowding the melody. Keep the vocal warm and conversational in the verse, then open into a buoyant, memorable chorus with light harmonies. Give the bridge a brief instrumental lift before a relaxed, glowing finish.',
    'An intimate indie-folk song that feels like finding an old photograph in a quiet room. Begin with close-miked fingerpicked acoustic guitar and a fragile, plainspoken vocal; leave plenty of natural space. Let soft cello and subtle room percussion enter gradually, saving gentle harmonies and a wider strum for the chorus. Keep the performance honest and unpolished, and end softly rather than reaching for a huge finale.',
    'A nocturnal, slow-burning neo-soul groove: deep pocket, soft rim clicks, rounded electric bass, and hazy Rhodes chords. Let the lead vocal sit close and expressive, with tasteful runs and restrained background harmonies answering between lines. Build tension through changing chord color and tiny percussion details, not sheer volume; let the final refrain feel weightless and then drift away.',
    'A kinetic, left-field dance track that feels like neon reflections on wet pavement. Start with a nimble electronic pulse, chopped percussive details, and a rubbery bass line; keep the verse lean and rhythmic. Let shimmering synth layers and a bold, singable hook burst into the chorus, then strip back to a playful breakdown before one last bright, high-energy return. Keep the low end tight and the transitions surprising.',
    'A windswept alternative-rock anthem about choosing a new beginning. Open with a restrained guitar figure and a vulnerable, slightly gritty vocal; let the drums enter with a steady, human push. Grow the verses into a wide chorus driven by ringing guitars, melodic bass, and natural kit, keeping the arrangement clear and the hook unmistakable. Give the bridge a moment of near-silence before a cathartic final chorus.',
    'A playful Afro-pop inspired groove built around interlocking hand percussion, a springy bass, and bright, clean guitar. Keep the rhythm buoyant and danceable without making it frantic; weave in short melodic responses and a confident, relaxed vocal. Let the chorus feel communal with layered harmonies and extra percussion, then drop to the core groove for a short instrumental passage before a joyful close.',
    'A cinematic piano ballad that starts in the stillness just before dawn. Use a sparse piano motif, gentle low strings, and a clear, intimate vocal with room to breathe. Add texture slowly through the second verse, letting the chorus bloom with warm strings and soft harmony rather than heavy drums. Build to one sincere emotional peak, then return to piano alone for a calm, resolved ending.',
    'A dusty, laid-back instrumental hip-hop beat for a slow rainy afternoon. Pair soft vinyl-like texture with mellow keys, a deep but gentle kick, loose swung drums, and small jazzy guitar fragments. Keep the loop musical and evolving through subtle fills, filtered changes, and occasional melodic replies; no aggressive drops. Make it feel lived-in and warm, with a clean, unhurried fade.',
    'A mischievous vintage-swing jazz number with a nimble walking bass, brushed kit, piano comping, and playful brass replies. Leave room for a charismatic, lightly theatrical vocal and let the rhythm breathe with a loose, live-room feel. The verses should bounce, the refrain should be instantly catchy, and a short instrumental break can trade melodic phrases before a crisp, smiling finish.',
    'A spacious ambient instrumental for watching clouds move across a mountain lake. Let slow, evolving synth pads and a few delicate piano notes create a patient, weightless atmosphere; keep percussion absent or almost imperceptible. Introduce gentle harmonic shifts and distant textural details over time without a conventional verse-chorus build. Resolve quietly, with the last tones fading into open space.',
  ];
  $$('[data-try-direction]').forEach((button) => button.addEventListener('click', () => {
    const choices = directionIdeas.map((_, index) => index).filter((index) => index !== lastDirectionIdeaIndex);
    lastDirectionIdeaIndex = choices[Math.floor(Math.random() * choices.length)];
    invalidatePolish();
    styleNotes.value = directionIdeas[lastDirectionIdeaIndex];
    countLyrics();
    styleNotes.focus();
    debounceSave();
    toast('Fresh direction added — make it your own.');
  }));

  function setNotice(title, copy, state = '') {
    $('#notice-title').textContent = title;
    $('#notice-copy').textContent = copy;
    $('#preview-notice').classList.toggle('notice-error', state === 'error');
    $('#preview-notice').classList.toggle('notice-success', state === 'success');
  }

  function setStatusNotice(title, copy, state = '') {
    setNotice(title, copy, state);
    $('#generation-status-title').textContent = title;
    $('#generation-stage').textContent = copy;
  }

  function setGenerationProgress(stage, progress = null) {
    const label = stage || 'Making your song…';
    const bar = $('#generation-progress-bar');
    $('#generation-stage').textContent = label;
    if (progress === null || Number.isNaN(Number(progress))) {
      bar.classList.add('indeterminate');
      $('#generation-percent').textContent = '…';
      return;
    }
    const percent = Math.max(2, Math.min(100, Number(progress) * 100));
    bar.classList.remove('indeterminate');
    bar.style.width = `${percent}%`;
    bar.parentElement.setAttribute('aria-valuenow', String(Math.round(percent)));
    $('#generation-percent').textContent = `${Math.round(percent)}%`;
  }

  function setGenerationVisible(visible, title = 'Generating locally') {
    $('#generation-status').hidden = !visible;
    $('#generation-status-title').textContent = title;
  }

  const stageNames = { write: 'Write', generate: 'Generate', edit: 'Edit', release: 'Release', library: 'Library', about: 'Licenses' };
  function stageFromHash() {
    const name = (location.hash || '#write').slice(1);
    return stageNames[name] ? name : 'write';
  }
  function setActiveView(view) {
    const stage = stageNames[view] ? view : 'write';
    contentMain.dataset.stage = stage;
    contentMain.classList.toggle('library-view', stage === 'library');
    $$('[data-stage]').forEach((link) => {
      if (!link.matches('a,button')) return;
      const active = link.dataset.stage === stage;
      link.classList.toggle('active', active);
      if (active) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });
    const crumb = $('.breadcrumb b');
    crumb.textContent = stageNames[stage];
    if (stage === 'library') refreshLibrary();
    window.SonoraStudio?.onStage?.(stage);
  }

  async function checkLocalStudio(attempt = 0) {
    try {
      const response = await fetch('/api/status', { cache: 'no-store' });
      const status = await response.json();
      applyEngineStatus(status);
      if (status.bridgeVersion && status.bridgeVersion < 17) {
        setNotice('Restart Sonora.', 'This page is newer than the local bridge. Close Sonora and open it again.');
        return;
      }
      if (status.readiness === 'starting' && attempt < 90) {
        setStatusNotice('Checking the music engine…', 'Sonora is reading the local engine in the background.');
        window.setTimeout(() => checkLocalStudio(attempt + 1), 1000);
        return;
      }
      if (status.ok && status.modelsInitialized) {
        setStatusNotice('Local studio ready.', `${status.engineName || status.model || 'Music engine'} · Running only on this computer.`);
      } else {
        const friendly = status.suggestion ? `${status.error || "The music engine isn't running."} ${status.suggestion}` : (status.error || "The music engine isn't running.");
        setStatusNotice(status.job ? 'Starting the music engine.' : "The music engine isn't running.", friendly, status.job ? '' : 'error');
      }
    } catch {
      setStatusNotice('Local studio isn’t connected.', 'Close this window and launch Sonora using start-sonora.bat.');
    }
  }

  function generationFailed(message) {
    clearTimeout(pollTimer);
    activeTaskId = null;
    $('#more-takes').hidden = true;
    setGenerationVisible(false);
    setGenerationProgress(message, 0);
    generateButton.disabled = false;
    generateButton.innerHTML = '<span class="render-spark">✦</span> Try again <span class="render-arrow">↗</span>';
    $('#draft-badge').textContent = 'DRAFT';
    setStatusNotice('Generation didn’t finish.', message, 'error');
    if ($('#engine-note')) $('#engine-note').textContent = message;
  }

  function selectGeneratedTake(index, autoplay = false) {
    const track = generationTracks[index];
    if (!track) return;
    audio.pause();
    audio.dataset.playbackSource = 'song';
    audio.src = track.audioUrl;
    audio.dataset.libraryTrack = 'false';
    audio.dataset.downloadName = track.downloadName;
    audio.load();
    $('#download-song').dataset.filename = track.downloadName;
    $('#take-picker').querySelectorAll('[data-take-index]').forEach((button) => {
      const active = Number(button.dataset.takeIndex) === index;
      button.classList.toggle('active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    $('#preview-title').textContent = generationTracks.length > 1 ? `${generationTitle || titleInput.value.trim() || 'Untitled song'} · Take ${index + 1}` : (generationTitle || titleInput.value.trim() || 'Untitled song');
    $('#draft-badge').textContent = generationTracks.length > 1 ? `TAKE ${index + 1}/${generationTracks.length}` : 'READY';
    if (autoplay) audio.play().catch((error) => toast(`Could not play this take: ${error.message}`));
  }

  function generationSucceeded(result) {
    clearTimeout(pollTimer);
    activeTaskId = null;
    generateButton.disabled = false;
    generateButton.innerHTML = '<span class="render-spark">✦</span> Generate another version <span class="render-arrow">↗</span>';
    generationTracks = Array.isArray(result.tracks) && result.tracks.length ? result.tracks : [result];
    if (lastGenerationBrief) {
      const brief = lastGenerationBrief;
      $('#preview-details').textContent = `${brief.genre || 'Any genre'}${brief.mood ? ` · ${brief.mood}` : ''} · ${brief.bpm || 'Auto'} BPM`;
    }
    $('#more-takes').hidden = !lastGenerationBrief;
    const takePicker = $('#take-picker');
    takePicker.replaceChildren();
    generationTracks.forEach((track, index) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'take-option';
      button.dataset.takeIndex = String(index);
      button.setAttribute('aria-pressed', 'false');
      button.textContent = `Take ${index + 1} · Listen`;
      takePicker.append(button);
    });
    takePicker.hidden = generationTracks.length < 2;
    selectGeneratedTake(0);
    const download = $('#download-song');
    download.href = '#';
    download.removeAttribute('download');
    download.textContent = '↓ Download MP3';
    download.hidden = false;
    $('#play-button').disabled = false;
    const count = generationTracks.length;
    setStatusNotice(count > 1 ? `${count} song takes are ready.` : 'Your song is ready.', 'Generated on this computer. Listen to the takes above or find them in your Library & Player.', 'success');
    setGenerationVisible(true, count > 1 ? `${count} takes are ready` : 'Your song is ready');
    setGenerationProgress(`Saved ${count} ${count === 1 ? 'take' : 'takes'} to Music\\Sonora · Ready to play`, 1);
    $('#player-rail').classList.add('ready');
    $('#album-art').classList.add('audio-ready');
    toast(count > 1 ? `${count} takes are ready. Choose one to listen.` : 'Your song is ready to listen to.');
    refreshLibrary();
  }

  async function pollGeneration(taskId, startedAt) {
    if (activeTaskId !== taskId) return;
    if (Date.now() - startedAt > 30 * 60 * 1000) {
      generationFailed('This generation took longer than expected. Check that the local music engine is still running, then try again.');
      return;
    }
    try {
      const response = await fetch(`/api/tasks/${encodeURIComponent(taskId)}`, { cache: 'no-store' });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || `Local studio returned HTTP ${response.status}.`);
      if (result.status === 'succeeded') {
        generationSucceeded(result);
        return;
      }
      if (result.status === 'failed') {
        generationFailed(result.error || 'The music engine couldn’t finish this song. Try a shorter length or a simpler direction.');
        return;
      }
      setGenerationProgress(result.progressText || result.stage || 'Composing music and vocals…', result.progress);
      setGenerationVisible(true, result.progressText || result.stage || 'Generating locally');
      setStatusNotice('Creating your song locally.', result.progressText || result.stage || 'Composing music and vocals…');
      $('#draft-badge').textContent = 'MAKING';
      pollTimer = setTimeout(() => pollGeneration(taskId, startedAt), 2000);
    } catch (error) {
      generationFailed(error.message || 'Lost the connection to the local studio.');
    }
  }

  async function submitGenerationBrief(brief) {
    const response = await fetch('/api/generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(brief),
    });
    return { response, result: await response.json() };
  }

  async function generateSong(briefOverride = null) {
    if (activeTaskId) {
      toast('A song is already generating in the background.');
      return;
    }
    const brief = briefOverride ? { ...briefOverride, takeCount: 2, mastering: { ...briefOverride.mastering } } : {
      title: titleInput.value.trim() || 'Untitled song',
      lyrics: lyricsInput.value.trim(),
      genre: selectedGenreText(),
      mood: selectedMoodText(),
      vocals: $('#vocal-style').value,
      vocalBalance: $('#vocal-balance').value,
      vocalDirection: $('#vocal-direction').value.trim(),
      vocalLanguage: $('#vocal-language').value.trim(),
      instrumentDirection: $('#instrument-direction').value.trim(),
      structureDirection: $('#structure-direction').value.trim(),
      bpm: Number(tempo.value),
      keyScale: $('#key-scale').value.trim(),
      timeSignature: $('#time-signature').value,
      stylePrompt: appliedPolishedCaption && appliedPolishedCaption === styleNotes.value.trim() ? appliedPolishedCaption : styleNotes.value.trim(),
      polishedCaption: Boolean(appliedPolishedCaption && appliedPolishedCaption === styleNotes.value.trim()),
      takeCount: Number($('#take-count').value) || 2,
      sampleReferenceEnabled: false,
      sampleIds: $('#sample-blend-enabled').checked ? [...selectedSampleIds] : [],
      sampleBlend: {
        enabled: $('#sample-blend-enabled').checked,
        level: Number($('#sample-blend-level').value) || 0,
        mode: $('#sample-blend-mode').value,
        role: $('#sample-blend-role').value,
        beats: Number($('#sample-beat-spacing').value) || 4,
      },
      mastering: {
        enabled: $('#mastering-enabled').checked,
        preset: $('#mastering-preset').value,
        intensity: Number($('#mastering-intensity').value),
      },
    };
    const briefLyrics = String(brief.lyrics || '').trim();
    if (briefLyrics.length > 10_000) {
      toast('Lyrics must be 10,000 characters or fewer.');
      if (!briefOverride) lyricsInput.focus();
      return;
    }
    if (String(brief.stylePrompt || '').length > 4_000) {
      toast('Music direction must be 4,000 characters or fewer.');
      if (!briefOverride) styleNotes.focus();
      return;
    }
    if (!briefLyrics && brief.vocals !== 'Instrumental') {
      toast('Add lyrics first, or choose Instrumental vocals.');
      if (!briefOverride) lyricsInput.focus();
      return;
    }
    generationTitle = brief.title || 'Untitled song';
    updateCover();
    updateDetails();
    $('#take-picker').hidden = true;
    $('#more-takes').hidden = true;
    const requestedTakes = Number(brief.takeCount) || 1;
    setGenerationVisible(true, requestedTakes > 1 ? `Starting ${requestedTakes} takes` : 'Starting song generation');
    setGenerationProgress('Sending your brief to the local studio…', 0);
    setStatusNotice('Creating your song locally.', `Sending your brief for ${requestedTakes} ${requestedTakes === 1 ? 'take' : 'takes'}…`);
    generateButton.disabled = true;
    generateButton.textContent = requestedTakes > 1 ? `Starting ${requestedTakes} local takes…` : 'Starting local generation…';
    $('#draft-badge').textContent = 'QUEUED';
    setStatusNotice('Creating your song locally.', 'Your lyrics stay on this computer. This may take a few minutes.');
    try {
      const { response, result } = await submitGenerationBrief(brief);
      if (!response.ok) {
        const failure = new Error(result.error || `Local studio returned HTTP ${response.status}.`);
        failure.actions = result.actions;
        throw failure;
      }
      if (!briefOverride) {
        lastGenerationBrief = { ...brief, sampleIds: [...brief.sampleIds], sampleBlend: { ...brief.sampleBlend }, mastering: { ...brief.mastering } };
      }
      activeTaskId = result.taskId;
      setGenerationProgress(`Queued ${requestedTakes} ${requestedTakes === 1 ? 'take' : 'takes'} locally${result.title ? ` · ${result.title}` : ''}`, 0);
      setGenerationVisible(true, requestedTakes > 1 ? `Generating ${requestedTakes} takes` : 'Generating locally');
      setStatusNotice('Creating your song locally.', `Queued ${requestedTakes} ${requestedTakes === 1 ? 'take' : 'takes'} locally${result.title ? ` · ${result.title}` : ''}`);
      generateButton.textContent = requestedTakes > 1 ? `Composing ${requestedTakes} takes on this computer…` : 'Composing on this computer…';
      pollGeneration(result.taskId, Date.now());
    } catch (error) {
      generationFailed(error.message || 'Could not reach the local music engine.');
    }
  }

  $('#render-button').addEventListener('click', () => generateSong());
  $('#more-takes').addEventListener('click', async () => {
    if (!lastGenerationBrief) return;
    generationTracks = [];
    const repeatBrief = { ...lastGenerationBrief, sampleIds: [...lastGenerationBrief.sampleIds], sampleBlend: { ...lastGenerationBrief.sampleBlend }, mastering: { ...lastGenerationBrief.mastering } };
    generateSong(repeatBrief);
  });
  $('#take-picker').addEventListener('click', (event) => {
    const button = event.target.closest('[data-take-index]');
    if (button) selectGeneratedTake(Number(button.dataset.takeIndex), true);
  });
  $('#download-song').addEventListener('click', async (event) => {
    event.preventDefault();
    const link = event.currentTarget;
    const filename = link.dataset.filename;
    if (!filename || link.dataset.downloading === 'true') return;
    link.dataset.downloading = 'true';
    link.textContent = 'Converting to MP3…';
    try {
      const saveMp3 = await waitForDesktopSaveApi();
      const result = await saveMp3(filename);
      if (result.cancelled) return;
      if (!result.ok) throw new Error(result.error || 'Could not convert this song to MP3.');
      setStatusNotice('MP3 saved locally.', `Converted and saved to ${result.savedTo}.`, 'success');
      toast('MP3 saved to your chosen location.');
    } catch (error) {
      setStatusNotice('MP3 download failed.', error.message || 'Could not convert this song to MP3.', 'error');
      toast(error.message || 'Could not convert this song to MP3.');
    } finally {
      delete link.dataset.downloading;
      link.textContent = '↓ Download MP3';
    }
  });
  document.addEventListener('click', (event) => {
    const link = event.target.closest('a[data-stage]');
    if (!link) return;
    event.preventDefault();
    const view = link.dataset.stage;
    setActiveView(view);
    history.replaceState(null, '', `#${view}`);
  });
  window.addEventListener('hashchange', () => setActiveView(stageFromHash()));
  setActiveView(stageFromHash());

  function escapeHtml(value) {
    return String(value).replace(/[&<>\"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '\"': '&quot;', "'": '&#39;' })[char]);
  }

  function visibleTracks() {
    if (selectedPlaylist === 'all') return libraryTracks;
    const playlist = playlists.find((item) => item.id === selectedPlaylist);
    return playlist ? libraryTracks.filter((track) => playlist.tracks.includes(track.filename)) : libraryTracks;
  }

  function updateQueue(tracks, preferredFilename = currentFilename) {
    playbackQueue = [...tracks];
    queueSourceKey = tracks.map((track) => track.filename).join('\\u0000');
    queueShuffleState = shuffleEnabled;
    playbackOrder = playbackQueue.map((_, index) => index);
    if (shuffleEnabled) {
      for (let i = playbackOrder.length - 1; i > 0; i -= 1) {
        const j = Math.floor(Math.random() * (i + 1));
        [playbackOrder[i], playbackOrder[j]] = [playbackOrder[j], playbackOrder[i]];
      }
    }
    queuePosition = playbackOrder.findIndex((index) => playbackQueue[index]?.filename === preferredFilename);
  }

  function persistPlaylists() {
    try {
      localStorage.setItem(playlistStorageKey, JSON.stringify(playlists));
      return true;
    } catch {
      toast('Could not save your playlist changes in browser storage.');
      return false;
    }
  }

  function setSelectedPlaylist(id) {
    selectedPlaylist = id;
    try { localStorage.setItem('sonora-selected-playlist-v1', id); } catch { /* Continue without restoring the last selection. */ }
  }

  function renderPlaylists() {
    const items = [{ id: 'all', name: 'All songs' }, ...playlists];
    $('#playlist-list').innerHTML = items.map((item) => `<button class="playlist-link${selectedPlaylist === item.id ? ' active' : ''}" data-playlist="${escapeHtml(item.id)}"><span>${item.id === 'all' ? '♫' : '▤'}</span><b>${escapeHtml(item.name)}</b><small>${item.id === 'all' ? libraryTracks.length : libraryTracks.filter((track) => item.tracks.includes(track.filename)).length}</small>${item.id !== 'all' ? '<i class="playlist-delete" title="Delete playlist">×</i>' : ''}</button>`).join('');
  }

  function renderLibrary() {
    renderPlaylists();
    const tracks = visibleTracks();
    $('#library-count').textContent = `${libraryTracks.length} ${libraryTracks.length === 1 ? 'song' : 'songs'} · Music\\Sonora`;
    const selector = `<option value="">Add to playlist…</option>${playlists.map((item) => `<option value="${escapeHtml(item.id)}">${escapeHtml(item.name)}</option>`).join('')}`;
    $('#track-list').innerHTML = tracks.length ? tracks.map((track) => {
      const active = track.filename === currentFilename;
      const date = new Date(track.modified * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
      const artist = track.artist ? `${escapeHtml(track.artist)} · ` : '';
      return `<article class="library-track${active ? ' playing' : ''}" data-track="${escapeHtml(track.filename)}"><button class="library-play" data-play="${escapeHtml(track.filename)}" aria-label="Play ${escapeHtml(track.title)}">${active && !audio.paused ? 'Ⅱ' : '▶'}</button><div class="library-track-info"><b title="${escapeHtml(track.title)}">${escapeHtml(track.title)}</b><small>${artist}${date} · ${(track.size / (1024 * 1024)).toFixed(1)} MB</small></div><select class="playlist-assignment" aria-label="Add ${escapeHtml(track.title)} to playlist">${selector}</select><button class="library-delete" type="button" data-delete-song="${escapeHtml(track.filename)}" aria-label="Delete ${escapeHtml(track.title)}">×</button></article>`;
    }).join('') : `<p class="library-empty">${selectedPlaylist === 'all' ? 'No songs found yet. Generate a song, or add audio files to your Music\\Sonora folder and refresh.' : 'This playlist is empty. Add tracks using the menu beside a song.'}</p>`;
    const sourceKey = tracks.map((track) => track.filename).join('\\u0000');
    if (sourceKey !== queueSourceKey || queueShuffleState !== shuffleEnabled) updateQueue(tracks);
    $('#previous-button').disabled = tracks.length < 2;
    $('#next-button').disabled = tracks.length < 2;
    $('#shuffle-button').classList.toggle('active', shuffleEnabled);
    $('#shuffle-button').setAttribute('aria-pressed', String(shuffleEnabled));
    $('#repeat-button').classList.toggle('active', repeatMode !== 'off');
    $('#repeat-button').dataset.mode = repeatMode;
    $('#repeat-button').title = `Repeat ${repeatMode}`;
    $('#repeat-button').querySelector('span').textContent = repeatMode === 'one' ? 'Repeat one' : repeatMode === 'all' ? 'Repeat all' : 'Repeat off';
  }

  async function refreshLibrary() {
    try {
      const response = await fetch('/api/library', { cache: 'no-store' });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not load the music folder.');
      libraryTracks = result.tracks || [];
      renderLibrary();
      window.dispatchEvent(new CustomEvent('sonora-library'));
      if (!libraryTracks.length) $('#recent-list').innerHTML = '<p class="sidebar-empty">No saved songs yet.</p>';
      else $('#recent-list').innerHTML = libraryTracks.slice(0, 4).map((track) => `<button class="recent-item" data-play="${escapeHtml(track.filename)}"><span class="mini-cover cover-one">♫</span><span><b>${escapeHtml(track.title)}</b><small>Saved song · ${new Date(track.modified * 1000).toLocaleDateString()}</small></span></button>`).join('');
    } catch (error) {
      $('#library-count').textContent = 'Library unavailable';
      $('#track-list').innerHTML = `<p class="library-empty">${escapeHtml(error.message)}</p>`;
    }
  }

  function playTrack(filename, autoplay = true) {
    generationTracks = [];
    $('#take-picker').hidden = true;
    const track = libraryTracks.find((item) => item.filename === filename);
    if (!track) return;
    const queue = visibleTracks();
    const sourceKey = queue.map((item) => item.filename).join('\\u0000');
    if (sourceKey !== queueSourceKey || queueShuffleState !== shuffleEnabled) updateQueue(queue, filename);
    else queuePosition = playbackOrder.findIndex((index) => playbackQueue[index]?.filename === filename);
    currentFilename = filename;
    audio.dataset.playbackSource = 'song';
    audio.src = `/api/audio/${encodeURIComponent(filename)}`;
    audio.dataset.libraryTrack = 'true';
    audio.dataset.downloadName = filename;
    audio.load();
    $('#download-song').dataset.filename = filename;
    $('#download-song').href = '#';
    $('#download-song').removeAttribute('download');
    $('#download-song').textContent = '↓ Download MP3';
    $('#download-song').hidden = false;
    $('#play-button').disabled = false;
    $('#draft-badge').textContent = 'LIBRARY';
    $('#preview-title').textContent = track.title;
    $('#cover-title').replaceChildren(document.createTextNode(track.title.toLocaleUpperCase()));
    const coverAccent = document.createElement('span');
    coverAccent.textContent = '✳';
    $('#cover-title').append(coverAccent);
    $('#album-art').classList.add('audio-ready');
    $('#player-rail').classList.add('ready');
    $('#previous-button').disabled = queue.length < 2;
    $('#next-button').disabled = queue.length < 2;
    setNotice('Playing from your library.', 'This saved track is playing locally on your PC.', 'success');
    renderLibrary();
    if (autoplay) audio.play().catch((error) => toast(`Could not play this file: ${error.message}`));
  }

  function stepTrack(direction) {
    if (!playbackQueue.length) return;
    if (direction < 0 && audio.currentTime > 3) { audio.currentTime = 0; return; }
    let nextPosition = queuePosition + direction;
    if (nextPosition < 0 || nextPosition >= playbackOrder.length) {
      if (repeatMode !== 'all') return;
      nextPosition = direction > 0 ? 0 : playbackOrder.length - 1;
    }
    const next = playbackQueue[playbackOrder[nextPosition]];
    if (next) playTrack(next.filename);
  }

  try {
    const savedPlaylists = JSON.parse(localStorage.getItem(playlistStorageKey) || '[]');
    if (Array.isArray(savedPlaylists)) playlists = savedPlaylists.filter((item) => item && typeof item.id === 'string' && typeof item.name === 'string' && Array.isArray(item.tracks)).map((item) => ({ ...item, tracks: item.tracks.filter((filename) => typeof filename === 'string') }));
    selectedPlaylist = localStorage.getItem('sonora-selected-playlist-v1') || 'all';
    if (selectedPlaylist !== 'all' && !playlists.some((item) => item.id === selectedPlaylist)) selectedPlaylist = 'all';
  } catch { playlists = []; }

  $('#library-refresh').addEventListener('click', refreshLibrary);
  $('#playlist-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const name = $('#playlist-name').value.trim();
    if (!name) { toast('Enter a playlist name first.'); return; }
    const playlist = { id: `${Date.now()}-${Math.random().toString(36).slice(2, 9)}`, name, tracks: [] };
    playlists.push(playlist);
    persistPlaylists();
    $('#playlist-name').value = '';
    setSelectedPlaylist(playlist.id);
    renderLibrary();
    toast(`Playlist “${name}” created.`);
  });
  $('#playlist-list').addEventListener('click', (event) => {
    const button = event.target.closest('.playlist-link');
    if (!button) return;
    const id = button.dataset.playlist;
    if (event.target.closest('.playlist-delete')) {
      event.stopPropagation();
      playlists = playlists.filter((item) => item.id !== id);
      if (selectedPlaylist === id) setSelectedPlaylist('all');
      persistPlaylists();
    } else setSelectedPlaylist(id);
    renderLibrary();
  });
  $('#track-list').addEventListener('change', (event) => {
    if (!event.target.matches('.playlist-assignment')) return;
    const playlist = playlists.find((item) => item.id === event.target.value);
    const filename = event.target.closest('.library-track').dataset.track;
    if (!playlist) return;
    if (!playlist.tracks.includes(filename)) playlist.tracks.push(filename);
    persistPlaylists();
    renderLibrary();
    toast(`Added to “${playlist.name}”.`);
  });
  document.addEventListener('click', (event) => {
    const target = event.target.closest('[data-play]');
    if (!target) return;
    const filename = target.dataset.play;
    if (filename === currentFilename && !audio.paused) audio.pause();
    else playTrack(filename);
  });
  $('#shuffle-button').addEventListener('click', () => {
    shuffleEnabled = !shuffleEnabled;
    queueShuffleState = !shuffleEnabled;
    renderLibrary();
    toast(shuffleEnabled ? 'Shuffle is on.' : 'Shuffle is off.');
  });
  $('#repeat-button').addEventListener('click', () => {
    repeatMode = repeatMode === 'off' ? 'all' : repeatMode === 'all' ? 'one' : 'off';
    renderLibrary();
    toast(`Repeat ${repeatMode}.`);
  });
  $('#previous-button').addEventListener('click', () => stepTrack(-1));
  $('#next-button').addEventListener('click', () => stepTrack(1));
  audio.addEventListener('ended', () => {
    if (repeatMode === 'one') { audio.currentTime = 0; audio.play().catch((error) => toast(error.message)); }
    else if (audio.dataset.libraryTrack === 'true') stepTrack(1);
  });

  $('#play-button').addEventListener('click', () => {
    if (!audio.src) return;
    if (audio.paused) audio.play().catch((error) => toast(error.message));
    else audio.pause();
  });
  audio.addEventListener('play', () => {
    $('#play-button').textContent = 'Ⅱ';
    $('#play-button').setAttribute('aria-label', 'Pause song');
    if (audio.dataset.playbackSource === 'sample') $('#sample-editor-preview').textContent = 'Ⅱ Stop preview';
    renderLibrary();
  });
  audio.addEventListener('pause', () => {
    $('#play-button').textContent = '▶';
    $('#play-button').setAttribute('aria-label', 'Play song');
    if (audio.dataset.playbackSource === 'sample') $('#sample-editor-preview').textContent = '▶ Preview cut';
    renderLibrary();
  });
  audio.addEventListener('loadedmetadata', () => {
    if (Number.isFinite(audio.duration)) $('#total-time').textContent = `${Math.floor(audio.duration / 60)}:${String(Math.floor(audio.duration % 60)).padStart(2, '0')}`;
  });
  audio.addEventListener('timeupdate', () => {
    const current = audio.currentTime || 0;
    $('#current-time').textContent = `${Math.floor(current / 60)}:${String(Math.floor(current % 60)).padStart(2, '0')}`;
    $('#player-progress').style.width = `${audio.duration ? (current / audio.duration) * 100 : 0}%`;
  });
  $('#player-rail').addEventListener('click', (event) => {
    if (!Number.isFinite(audio.duration) || !audio.src) return;
    const bounds = event.currentTarget.getBoundingClientRect();
    audio.currentTime = Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width)) * audio.duration;
  });
  $('#volume-button').addEventListener('click', () => {
    if (audio.muted || audio.volume === 0) {
      if (audio.volume === 0) setPlaybackVolume(lastAudibleVolume || 0.8);
      else { audio.muted = false; engineCall({ command: 'volume', value: audio.volume, muted: false }).catch(() => {}); syncVolumeButton(); }
    } else {
      lastAudibleVolume = audio.volume;
      audio.muted = true;
      engineCall({ command: 'volume', value: audio.volume, muted: true }).catch(() => {});
      syncVolumeButton();
    }
  });
  volumeSlider.addEventListener('input', () => setPlaybackVolume(Number(volumeSlider.value) / 100));
  audio.addEventListener('volumechange', syncVolumeButton);
  try {
    const storedVolume = localStorage.getItem(volumeStorageKey);
    const savedVolume = storedVolume === null ? NaN : Number(storedVolume);
    setPlaybackVolume(Number.isFinite(savedVolume) ? savedVolume : 0.8, false);
  } catch {
    setPlaybackVolume(0.8, false);
  }
  async function cancelGeneration() {
    if (!activeTaskId) return;
    const taskId = activeTaskId;
    try {
      await fetch(`/api/tasks/${encodeURIComponent(taskId)}/cancel`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    } catch { /* The next poll still stops if the bridge marked the task cancelled. */ }
    activeTaskId = null;
    clearTimeout(pollTimer);
    $('#cancel-generation').hidden = true;
    generateButton.disabled = false;
    generateButton.innerHTML = '<span class="render-spark">✦</span> Generate my song <span class="render-arrow">↗</span>';
    setGenerationVisible(false);
    setStatusNotice('Generation cancelled.', 'The take was not saved.', 'error');
    toast('Generation cancelled.');
  }
  function applyEngineStatus(status) {
    engineStatus = status;
    engineSupportsReference = Boolean(status.supportsSampleReference);
    const polish = $('#polish-prompt');
    if (polish) {
      polish.disabled = !status.supportsPolish;
      polish.textContent = status.supportsPolish ? 'Polish my music brief locally' : `Prompt polishing isn’t available on ${status.engineName || 'this engine'}`;
    }
    const badge = $('#engine-badge');
    if (badge) badge.textContent = status.engineName || 'Local studio';
    const select = $('#engine-select');
    if (select && status.engine && select.value !== status.engine) select.value = status.engine;
    const advanced = $('#advanced-tasks');
    if (advanced) advanced.hidden = !status.supportsAdvancedTasks;
    updateSampleBlendState();
    if (status.limits) {
      const captionLimit = status.limits.combinedChars || status.limits.captionChars || 4000;
      $('#direction-count').textContent = `${styleNotes.value.length.toLocaleString()} / ${Number(captionLimit).toLocaleString()}`;
    }
    const note = $('#engine-note');
    if (note) {
      const pieces = [status.ok ? `${status.engineName} is ready.` : (status.error || "The music engine isn't running.")];
      if (status.suggestion) pieces.push(status.suggestion);
      if (status.job?.stage) pieces.push(status.job.stage);
      note.textContent = pieces.join(' ');
    }
    const log = $('#engine-log');
    if (log) {
      log.hidden = !status.log;
      log.textContent = status.log || '';
    }
    const flashInstalled = Boolean(status.runtime?.flash?.installed);
    const aceInstalled = Boolean(status.runtime?.acestep?.installed);
    const start = $('#engine-start');
    const setup = $('#engine-setup');
    const flash = $('#engine-switch-flash');
    if (start) start.hidden = !aceInstalled || Boolean(status.runtime?.acestep?.ready);
    if (setup) setup.hidden = false;
    if (flash) flash.hidden = !flashInstalled;
  }
  setInterval(() => {
    engineCall({ command: 'state' }).then((state) => audio.note(state)).catch(() => {});
  }, 250);
  $('#cancel-generation').addEventListener('click', cancelGeneration);
  const originalSetVisible = setGenerationVisible;
  setGenerationVisible = (visible, title) => {
    originalSetVisible(visible, title);
    $('#cancel-generation').hidden = !visible || !activeTaskId;
  };
  refreshLibrary();
  refreshSampleLibrary();
  checkLocalStudio();
  function clearComposer() {
    clearTimeout(debounceSave.timer);
    invalidatePolish();
    titleInput.value = '';
    lyricsInput.value = '';
    styleNotes.value = '';
    clearInspirationReference();
    selectedGenre = 'Indie pop';
    selectedMoods = ['Dreamy'];
    $('#custom-genre').value = '';
    $('#mood-direction').value = '';
    $('#instrument-direction').value = '';
    $('#structure-direction').value = '';
    $('#vocal-style').value = 'Female vocals';
    $('#vocal-balance').value = 'balanced';
    $('#vocal-direction').value = '';
    $('#vocal-language').value = '';
    tempo.value = '96';
    $('#key-scale').value = '';
    $('#time-signature').value = '';
    $('#take-count').value = '2';
    $('#sample-reference-enabled').checked = true;
    $('#sample-blend-enabled').checked = false;
    $('#sample-blend-level').value = '25';
    $('#sample-blend-value').textContent = '25%';
    $('#sample-blend-role').value = 'beat';
    $('#sample-blend-mode').value = 'repeat';
    $('#sample-beat-spacing').value = '4';
    updateSampleBlendState();
    $('#mastering-enabled').checked = false;
    $('#mastering-preset').value = 'balanced';
    $('#mastering-intensity').value = '60';
    $('#mastering-value').textContent = '60%';
    $('#analysis-audio-file').value = '';
    latestAudioAnalysis = null;
    showAudioAnalysisState('Choose a track to estimate its tempo, key, meter, duration, style, and language. Analysis runs locally on this PC; treat results as estimates, especially for short or complex audio.');
    $$('.genre-card').forEach((button) => button.classList.toggle('selected', button.dataset.genre === selectedGenre));
    $$('.choice-chip').forEach((button) => button.classList.toggle('active', selectedMoods.includes(button.dataset.mood)));
    countLyrics();
    updateMasteringState();
    updateCover();
    updateDetails();
    saveDraft();
    titleInput.focus();
    toast('All song settings cleared. Your library and playlists are unchanged.');
  }

  $('#clear-all').addEventListener('click', clearComposer);
  $('.tiny-plus').addEventListener('click', clearComposer);
  $('#track-list').addEventListener('click', async (event) => {
    const button = event.target.closest('[data-delete-song]');
    if (!button) return;
    event.stopPropagation();
    const filename = button.dataset.deleteSong;
    const track = libraryTracks.find((item) => item.filename === filename);
    if (!track || !window.confirm(`Delete “${track.title}” from this PC? This removes the audio file.`)) return;
    try {
      const response = await fetch(`/api/audio/${encodeURIComponent(filename)}`, { method: 'DELETE' });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not delete this song.');
      if (currentFilename === filename) {
        audio.pause();
        audio.removeAttribute('src');
        currentFilename = null;
      }
      playlists.forEach((playlist) => { playlist.tracks = playlist.tracks.filter((item) => item !== filename); });
      persistPlaylists();
      await refreshLibrary();
      toast(`Deleted ${track.title}.`);
    } catch (error) {
      toast(error.message || 'Could not delete this song.');
    }
  });

  window.SonoraStudio = {
    get tracks() { return libraryTracks; },
    get currentFilename() { return currentFilename || audio.dataset.downloadName || ''; },
    toast,
    refreshLibrary,
    escapeHtml,
    status: () => engineStatus,
    onStage(stage) {
      if (stage === 'edit' || stage === 'release' || stage === 'about') window.dispatchEvent(new CustomEvent('sonora-stage', { detail: stage }));
    },
  };
})();
