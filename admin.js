/* RokoShots admin dashboard — design prototype.
 *
 * Nothing here talks to a server yet. The roster lives in localStorage so the
 * layout can be clicked through with real data, and `Export JSON` dumps it in
 * the shape clients.html will eventually read. Wiring this to the Flask API in
 * server/app.py (plus real auth and real file uploads) is the next step.
 */
(function () {
  'use strict';

  var STORAGE_KEY = 'rokoshots.admin.clients.v1';

  /* ------------------------------------------------------------------ *
   * Seed data — mirrors the hardcoded roster in clients.js so the
   * dashboard opens on the site's actual 20 clients.
   * ------------------------------------------------------------------ */
  var SEED_POOL = [
    'star1.jpg', 'star2.jpg', 'star3.jpg', 'star4.jpg',
    'habtoor1.JPG', 'habtoor2.JPG', 'habtoor3.JPG', 'habtoor4.JPG',
    'velvet1.jpg', 'velvet2.jpg', 'velvet3.jpg', 'velvet4.jpg',
    'avalon1.jpeg', 'avalon2.jpeg', 'avalon3.jpeg', 'avalon4.jpeg',
    'gemini1.jpg', 'gemini2.jpg', 'gemini3.jpg', 'gemini4.jpg',
    'avalon22-1.jpg', 'avalon22-2.jpg', 'avalon22-3.jpg', 'avalon22-4.jpg', 'avalon22-5.jpg',
    '42-4.JPG', '42-1.JPG', '42-2.JPG', '42-3.JPG',
    'pizza1.JPG', 'pizza2.JPG', 'pizza3.JPG', 'pizza4.JPG',
    'sky1.jpeg', 'sky2.jpeg', 'sky3.jpeg', 'sky4.jpeg',
    'cortez1.JPG', 'cortez2.JPG', 'cortez3.JPG', 'cortez4.JPG',
    'simons.PNG',
    'merriott1.jpeg', 'merriott2.jpeg', 'merriott3.jpeg', 'merriott4.jpeg', 'merriott5.jpeg',
    'moss1.JPG', 'moss2.JPG', 'moss3.JPG', 'moss4.JPG', 'moss5.JPG',
    'tenebris1.JPG', 'tenebris2.JPG', 'tenebris3.JPG', 'tenebris4.JPG', 'tenebris5.JPG',
    'muse1.jpg', 'muse2.jpg', 'muse3.jpg', 'muse4.jpg',
    'valley1.jpeg', 'valley2.jpeg', 'valley3.jpeg', 'valley4.jpeg', 'valley5.jpeg',
    'sauska1.JPG', 'sauska2.JPG', 'sauska3.JPG', 'sauska4.JPG',
    'yacht1.JPG', 'yacht2.JPG', 'yacht3.JPG', 'yacht4.JPG',
    'infinity1.jpg', 'infinity2.jpg', 'infinity3.jpg', 'infinity4.jpg',
    'furia1.JPG', 'furia2.JPG', 'furia3.JPG', 'furia4.JPG'
  ];
  var SEED_NAMES = [
    'Starbucks', 'Al Habtoor Palace', 'Velvet Bar & Cafe', 'Avalon Hotel & Spa',
    'Gemini Bar', 'The Club Avalon', '42 Restaurant (Michelin star)', 'PizzaMe',
    'SkyRose Bar', 'Cortez Restaurant', 'Simon’s burger', 'Marriott Hotel',
    'The Moss', 'Tenebris vodka', 'Cafe Muse', 'Valley Budapest', 'Sauska Tokaj',
    'Avalon Yacht', 'Infinity Hotel', 'Furia Restaurant'
  ];
  var SEED_COUNTS = [4, 4, 4, 4, 4, 5, 4, 4, 4, 4, 1, 5, 5, 5, 4, 5, 4, 4, 4, 4];
  var SEED_LOGOS = { 'Starbucks': 'starbucks-logo.svg', 'Marriott Hotel': 'marriott-logo.svg' };

  function thumbSrc(file) {
    return 'optimized/thumb/' + file.replace(/\.[^.]+$/, '') + '.jpg';
  }

  function buildSeed() {
    var out = [];
    var offset = 0;
    SEED_NAMES.forEach(function (name, i) {
      var files = SEED_POOL.slice(offset, offset + SEED_COUNTS[i]);
      offset += SEED_COUNTS[i];
      out.push({
        id: uid(),
        name: name,
        logo: SEED_LOGOS[name] || null,
        photos: files.map(function (f) {
          return { id: uid(), src: thumbSrc(f), file: f, pending: false };
        })
      });
    });
    return out;
  }

  /* ------------------------------------------------------------------ *
   * State
   * ------------------------------------------------------------------ */
  var clients = [];
  var selectedId = null;   // client being edited
  var draft = null;        // working copy of the selected client
  var isNew = false;
  var dirty = false;
  var searchTerm = '';
  var pendingFiles = {};   // photo id -> File, for the eventual real upload

  function uid() {
    return 'c' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
  }

  /* ------------------------------------------------------------------ *
   * Elements
   * ------------------------------------------------------------------ */
  var $ = function (id) { return document.getElementById(id); };

  var gate = $('admGate');
  var shell = $('admShell');
  var loginForm = $('admLoginForm');
  var loginNote = $('admLoginNote');

  var list = $('admList');
  var emptyMsg = $('admEmpty');
  var noResults = $('admNoResults');
  var search = $('admSearch');
  var statClients = $('admStatClients');
  var statPhotos = $('admStatPhotos');
  var saveState = $('admSaveState');

  var editorIdle = $('admEditorIdle');
  var editorForm = $('admEditorForm');
  var editorTitle = $('admEditorTitle');
  var nameInput = $('admName');
  var positionSelect = $('admPosition');
  var logoPreview = $('admLogoPreview');
  var logoInput = $('admLogoInput');
  var logoRemove = $('admLogoRemove');
  var dropzone = $('admDropzone');
  var photoInput = $('admPhotoInput');
  var thumbs = $('admThumbs');
  var photoChip = $('admPhotoChip');

  var modal = $('admModal');
  var modalTitle = $('admModalTitle');
  var modalText = $('admModalText');
  var modalConfirm = $('admModalConfirm');
  var modalCancel = $('admModalCancel');
  var toast = $('admToast');

  /* ------------------------------------------------------------------ *
   * Persistence
   * ------------------------------------------------------------------ */
  function load() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY);
      if (raw) {
        var parsed = JSON.parse(raw);
        if (Array.isArray(parsed) && parsed.length) return parsed;
      }
    } catch (err) {
      console.warn('Could not read saved roster, falling back to seed.', err);
    }
    return buildSeed();
  }

  function save() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(clients));
    } catch (err) {
      // Uploaded previews are downscaled before storage, but a very large
      // roster can still fill the quota. The page keeps working in memory.
      console.warn('Roster too large for localStorage — kept in memory only.', err);
      showToast('Saved for this session only (storage full)');
    }
  }

  function setDirty(value) {
    dirty = value;
    saveState.classList.toggle('is-dirty', value);
    saveState.textContent = value ? 'Unsaved changes in editor' : 'All changes saved';
  }

  /* ------------------------------------------------------------------ *
   * API helper
   *
   * The session lives in an HttpOnly cookie, so there is no token for this
   * script to hold — the browser attaches it and JS cannot read it. What we
   * do track is the CSRF token, which every state-changing call echoes back
   * in a header.
   * ------------------------------------------------------------------ */
  var csrfToken = null;

  function api(path, method, body) {
    var headers = { 'Accept': 'application/json' };
    if (body) headers['Content-Type'] = 'application/json';
    if (csrfToken) headers['X-CSRF-Token'] = csrfToken;

    return fetch(path, {
      method: method || 'GET',
      credentials: 'same-origin',
      headers: headers,
      body: body ? JSON.stringify(body) : undefined
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (data.csrfToken) csrfToken = data.csrfToken;
        return { ok: res.ok, status: res.status, data: data };
      });
    });
  }

  function setLoginNote(message, isError) {
    loginNote.textContent = message || '';
    loginNote.classList.toggle('error', !!isError);
  }

  /* ------------------------------------------------------------------ *
   * Login gate
   * ------------------------------------------------------------------ */
  function unlock(skipAnimation) {
    shell.hidden = false;
    if (skipAnimation) {
      gate.hidden = true;
    } else {
      gate.classList.add('is-open');
      setTimeout(function () { gate.hidden = true; }, 450);
    }
  }

  function lock() {
    gate.hidden = false;
    gate.classList.remove('is-open');
    shell.hidden = true;
    $('admPassword').value = '';
  }

  var loginBtn = loginForm.querySelector('button[type="submit"]');

  loginForm.addEventListener('submit', function (e) {
    e.preventDefault();
    var email = $('admEmail').value.trim();
    var password = $('admPassword').value;

    if (!email || !password) {
      setLoginNote('Enter an email and a password to continue.', true);
      return;
    }

    loginBtn.disabled = true;
    setLoginNote('Signing in…', false);

    api('/api/login', 'POST', { email: email, password: password })
      .then(function (res) {
        if (res.ok && res.data.authenticated) {
          setLoginNote('', false);
          $('admPassword').value = '';
          unlock(false);
          showToast('Signed in');
          return;
        }
        if (res.status === 429) {
          var mins = Math.ceil((res.data.retryAfter || 900) / 60);
          setLoginNote('Too many failed attempts. Try again in ' + mins + ' minute(s).', true);
        } else if (res.status === 503) {
          setLoginNote(res.data.error || 'Admin login is not configured yet.', true);
        } else if (res.status === 403) {
          setLoginNote('Session expired. Reload the page and try again.', true);
        } else {
          var note = res.data.error || 'Sign in failed.';
          if (typeof res.data.attemptsRemaining === 'number') {
            note += ' ' + res.data.attemptsRemaining + ' attempt(s) left.';
          }
          setLoginNote(note, true);
        }
      })
      .catch(function () {
        setLoginNote('Cannot reach the server. Is it running on this address?', true);
      })
      .then(function () { loginBtn.disabled = false; });
  });

  $('admLogout').addEventListener('click', function () {
    api('/api/logout', 'POST').then(function () {
      location.reload();
    }).catch(function () {
      location.reload();
    });
  });

  /* ------------------------------------------------------------------ *
   * Roster list
   * ------------------------------------------------------------------ */
  function visibleClients() {
    if (!searchTerm) return clients;
    var q = searchTerm.toLowerCase();
    return clients.filter(function (c) { return c.name.toLowerCase().indexOf(q) !== -1; });
  }

  function renderList() {
    var shown = visibleClients();

    emptyMsg.hidden = clients.length !== 0;
    noResults.hidden = !(clients.length !== 0 && shown.length === 0);
    list.innerHTML = '';

    shown.forEach(function (client) {
      var index = clients.indexOf(client);
      var li = document.createElement('li');
      li.className = 'adm-row' + (client.id === selectedId ? ' is-active' : '');
      li.dataset.id = client.id;
      li.draggable = !searchTerm;

      var cover = client.photos[0];
      var photoLabel = client.photos.length === 1 ? '1 photo' : client.photos.length + ' photos';

      li.innerHTML =
        '<button type="button" class="adm-handle" aria-label="Drag to reorder ' + esc(client.name) + '"' +
          (searchTerm ? ' disabled' : '') + '>&#8942;&#8942;</button>' +
        '<span class="adm-row-index">' + pad(index + 1) + '</span>' +
        '<span class="adm-row-thumb">' +
          (cover ? '<img src="' + esc(cover.src) + '" alt="" loading="lazy">' : '<span>&#9671;</span>') +
        '</span>' +
        '<span class="adm-row-body">' +
          '<span class="adm-row-name">' + esc(client.name) + '</span>' +
          '<span class="adm-row-meta">' +
            '<span' + (client.photos.length ? '' : ' class="adm-warn"') + '>' + photoLabel + '</span>' +
            '<span class="adm-dot">&middot;</span>' +
            '<span>' + (client.logo ? 'Logo set' : 'No logo') + '</span>' +
          '</span>' +
        '</span>' +
        '<span class="adm-row-actions">' +
          '<button type="button" class="adm-icon-btn" data-move="up" aria-label="Move up"' +
            (index === 0 || searchTerm ? ' disabled' : '') + '>&#9650;</button>' +
          '<button type="button" class="adm-icon-btn" data-move="down" aria-label="Move down"' +
            (index === clients.length - 1 || searchTerm ? ' disabled' : '') + '>&#9660;</button>' +
          '<button type="button" class="adm-icon-btn adm-danger" data-action="delete" aria-label="Delete ' +
            esc(client.name) + '">&#10005;</button>' +
        '</span>';

      list.appendChild(li);
    });

    statClients.textContent = clients.length;
    statPhotos.textContent = clients.reduce(function (sum, c) { return sum + c.photos.length; }, 0);
  }

  function pad(n) { return n < 10 ? '0' + n : String(n); }

  function esc(str) {
    return String(str).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  list.addEventListener('click', function (e) {
    var row = e.target.closest('.adm-row');
    if (!row) return;
    var id = row.dataset.id;

    var moveBtn = e.target.closest('[data-move]');
    if (moveBtn) {
      move(id, moveBtn.dataset.move === 'up' ? -1 : 1);
      return;
    }
    if (e.target.closest('[data-action="delete"]')) {
      askDelete(id);
      return;
    }
    if (e.target.closest('.adm-handle')) return;
    selectClient(id);
  });

  function move(id, delta) {
    var from = clients.findIndex(function (c) { return c.id === id; });
    var to = from + delta;
    if (from < 0 || to < 0 || to >= clients.length) return;
    clients.splice(to, 0, clients.splice(from, 1)[0]);
    save();
    renderList();
    // Any reorder shifts the edited client's slot, not just its own move.
    if (draft) syncPositionSelect();
    showToast('Order updated');
  }

  /* ---------- row drag and drop ---------- */
  var dragId = null;

  list.addEventListener('dragstart', function (e) {
    var row = e.target.closest('.adm-row');
    if (!row || searchTerm) return;
    dragId = row.dataset.id;
    row.classList.add('is-dragging');
    e.dataTransfer.effectAllowed = 'move';
    // Firefox needs payload set for the drag to start at all.
    e.dataTransfer.setData('text/plain', dragId);
  });

  list.addEventListener('dragover', function (e) {
    if (!dragId) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    var row = e.target.closest('.adm-row');
    list.querySelectorAll('.is-drop-target').forEach(function (el) {
      el.classList.remove('is-drop-target');
    });
    if (row && row.dataset.id !== dragId) row.classList.add('is-drop-target');
  });

  list.addEventListener('drop', function (e) {
    if (!dragId) return;
    e.preventDefault();
    var row = e.target.closest('.adm-row');
    if (row && row.dataset.id !== dragId) {
      var from = clients.findIndex(function (c) { return c.id === dragId; });
      var to = clients.findIndex(function (c) { return c.id === row.dataset.id; });
      if (from > -1 && to > -1) {
        clients.splice(to, 0, clients.splice(from, 1)[0]);
        save();
        showToast('Order updated');
      }
    }
    endRowDrag();
  });

  list.addEventListener('dragend', endRowDrag);

  function endRowDrag() {
    dragId = null;
    renderList();
    if (draft) syncPositionSelect();
  }

  /* ------------------------------------------------------------------ *
   * Editor
   * ------------------------------------------------------------------ */
  function selectClient(id) {
    var client = clients.find(function (c) { return c.id === id; });
    if (!client) return;
    selectedId = id;
    isNew = false;
    draft = cloneClient(client);
    editorTitle.textContent = 'Edit Client';
    openEditor();
  }

  function newClient() {
    selectedId = null;
    isNew = true;
    draft = { id: uid(), name: '', logo: null, photos: [] };
    editorTitle.textContent = 'New Client';
    openEditor();
    nameInput.focus();
  }

  function cloneClient(c) {
    return {
      id: c.id,
      name: c.name,
      logo: c.logo,
      photos: c.photos.map(function (p) { return { id: p.id, src: p.src, file: p.file, pending: p.pending }; })
    };
  }

  function openEditor() {
    editorIdle.hidden = true;
    editorForm.hidden = false;
    nameInput.value = draft.name;
    renderLogo();
    renderThumbs();
    syncPositionSelect();
    setDirty(false);
    renderList();
  }

  function closeEditor() {
    draft = null;
    selectedId = null;
    isNew = false;
    editorForm.hidden = true;
    editorIdle.hidden = false;
    setDirty(false);
    renderList();
  }

  function syncPositionSelect() {
    // For an existing client the options span the current list; for a new one
    // there's one extra slot at the end.
    var total = isNew ? clients.length + 1 : clients.length;
    var current = isNew
      ? total
      : clients.findIndex(function (c) { return c.id === draft.id; }) + 1;

    positionSelect.innerHTML = '';
    for (var i = 1; i <= Math.max(total, 1); i++) {
      var opt = document.createElement('option');
      opt.value = String(i);
      opt.textContent = i + ' of ' + Math.max(total, 1) + (i === 1 ? '  — shows first' : '');
      positionSelect.appendChild(opt);
    }
    positionSelect.value = String(Math.max(current, 1));
  }

  nameInput.addEventListener('input', function () {
    if (!draft) return;
    draft.name = nameInput.value;
    setDirty(true);
  });
  positionSelect.addEventListener('change', function () { setDirty(true); });

  /* ---------- logo ---------- */
  function renderLogo() {
    if (draft.logo) {
      logoPreview.innerHTML = '<img src="' + esc(draft.logo) + '" alt="">';
      logoRemove.hidden = false;
    } else {
      logoPreview.innerHTML = '<span class="adm-logo-placeholder">No logo</span>';
      logoRemove.hidden = true;
    }
  }

  logoInput.addEventListener('change', function () {
    var file = logoInput.files && logoInput.files[0];
    if (!file || !draft) return;
    readDownscaled(file, 240, function (dataUrl) {
      draft.logo = dataUrl;
      pendingFiles['logo:' + draft.id] = file;
      renderLogo();
      setDirty(true);
    });
    logoInput.value = '';
  });

  logoRemove.addEventListener('click', function () {
    if (!draft) return;
    draft.logo = null;
    delete pendingFiles['logo:' + draft.id];
    renderLogo();
    setDirty(true);
  });

  /* ---------- photos ---------- */
  function renderThumbs() {
    thumbs.innerHTML = '';
    draft.photos.forEach(function (photo, i) {
      var li = document.createElement('li');
      li.className = 'adm-thumb';
      li.draggable = true;
      li.dataset.id = photo.id;
      li.innerHTML =
        '<img src="' + esc(photo.src) + '" alt="" loading="lazy">' +
        (i === 0 ? '<span class="adm-thumb-lead">Lead</span>' : '') +
        '<button type="button" class="adm-thumb-remove" data-remove="' + esc(photo.id) +
          '" aria-label="Remove photo ' + (i + 1) + '">&#10005;</button>';
      thumbs.appendChild(li);
    });
    photoChip.textContent = draft.photos.length;
  }

  function addFiles(fileList) {
    var images = Array.prototype.filter.call(fileList, function (f) {
      return f.type && f.type.indexOf('image/') === 0;
    });
    if (!images.length) {
      showToast('Only image files can be added');
      return;
    }
    var remaining = images.length;
    images.forEach(function (file) {
      readDownscaled(file, 560, function (dataUrl) {
        var photo = { id: uid(), src: dataUrl, file: file.name, pending: true };
        pendingFiles[photo.id] = file;
        draft.photos.push(photo);
        if (--remaining === 0) {
          renderThumbs();
          setDirty(true);
          showToast(images.length === 1 ? 'Photo added' : images.length + ' photos added');
        }
      });
    });
  }

  /* Uploads are previewed from a downscaled copy: the originals here run to
   * 20 MB+, which would blow the localStorage quota instantly. The real file
   * is kept in `pendingFiles` for whatever upload endpoint comes next. */
  function readDownscaled(file, maxEdge, done) {
    var reader = new FileReader();
    reader.onload = function () {
      var img = new Image();
      img.onload = function () {
        var scale = Math.min(1, maxEdge / Math.max(img.width, img.height));
        var canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(img.width * scale));
        canvas.height = Math.max(1, Math.round(img.height * scale));
        canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
        try {
          done(canvas.toDataURL('image/jpeg', 0.72));
        } catch (err) {
          done(reader.result); // tainted canvas / odd format — use the raw read
        }
      };
      img.onerror = function () { done(reader.result); };
      img.src = reader.result;
    };
    reader.onerror = function () { showToast('Could not read that file'); };
    reader.readAsDataURL(file);
  }

  dropzone.addEventListener('click', function () { photoInput.click(); });
  dropzone.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); photoInput.click(); }
  });
  photoInput.addEventListener('change', function () {
    if (photoInput.files.length && draft) addFiles(photoInput.files);
    photoInput.value = '';
  });

  ['dragenter', 'dragover'].forEach(function (type) {
    dropzone.addEventListener(type, function (e) {
      e.preventDefault();
      dropzone.classList.add('is-over');
    });
  });
  ['dragleave', 'drop'].forEach(function (type) {
    dropzone.addEventListener(type, function (e) {
      e.preventDefault();
      dropzone.classList.remove('is-over');
    });
  });
  dropzone.addEventListener('drop', function (e) {
    if (draft && e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
  });

  // The browser opens a dropped image as a page otherwise.
  window.addEventListener('dragover', function (e) { e.preventDefault(); });
  window.addEventListener('drop', function (e) {
    if (!e.target.closest('.adm-dropzone')) e.preventDefault();
  });

  thumbs.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-remove]');
    if (!btn || !draft) return;
    var id = btn.dataset.remove;
    draft.photos = draft.photos.filter(function (p) { return p.id !== id; });
    delete pendingFiles[id];
    renderThumbs();
    setDirty(true);
  });

  /* ---------- thumbnail drag and drop ---------- */
  var dragPhotoId = null;

  thumbs.addEventListener('dragstart', function (e) {
    var thumb = e.target.closest('.adm-thumb');
    if (!thumb) return;
    dragPhotoId = thumb.dataset.id;
    thumb.classList.add('is-dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', dragPhotoId);
  });

  thumbs.addEventListener('dragover', function (e) {
    if (!dragPhotoId) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    var thumb = e.target.closest('.adm-thumb');
    thumbs.querySelectorAll('.is-drop-target').forEach(function (el) {
      el.classList.remove('is-drop-target');
    });
    if (thumb && thumb.dataset.id !== dragPhotoId) thumb.classList.add('is-drop-target');
  });

  thumbs.addEventListener('drop', function (e) {
    if (!dragPhotoId || !draft) return;
    e.preventDefault();
    e.stopPropagation(); // don't let the dropzone handler see this
    var thumb = e.target.closest('.adm-thumb');
    if (thumb && thumb.dataset.id !== dragPhotoId) {
      var from = draft.photos.findIndex(function (p) { return p.id === dragPhotoId; });
      var to = draft.photos.findIndex(function (p) { return p.id === thumb.dataset.id; });
      if (from > -1 && to > -1) {
        draft.photos.splice(to, 0, draft.photos.splice(from, 1)[0]);
        setDirty(true);
      }
    }
    dragPhotoId = null;
    renderThumbs();
  });

  thumbs.addEventListener('dragend', function () {
    dragPhotoId = null;
    renderThumbs();
  });

  /* ---------- save / cancel / delete ---------- */
  editorForm.addEventListener('submit', function (e) {
    e.preventDefault();
    if (!draft) return;

    var name = draft.name.trim();
    if (!name) {
      nameInput.focus();
      showToast('Give the customer a name first');
      return;
    }
    draft.name = name;

    var target = Math.max(1, parseInt(positionSelect.value, 10) || 1) - 1;

    if (isNew) {
      clients.splice(Math.min(target, clients.length), 0, draft);
    } else {
      var current = clients.findIndex(function (c) { return c.id === draft.id; });
      if (current > -1) {
        clients.splice(current, 1);
        clients.splice(Math.min(target, clients.length), 0, draft);
      }
    }

    selectedId = draft.id;
    isNew = false;
    draft = cloneClient(draft);
    save();
    setDirty(false);
    renderList();
    syncPositionSelect();
    showToast('"' + name + '" saved');
  });

  $('admCancelBtn').addEventListener('click', function () {
    if (isNew) { closeEditor(); return; }
    selectClient(selectedId);   // re-clone from the stored copy, discarding edits
    showToast('Changes discarded');
  });

  $('admEditorClose').addEventListener('click', closeEditor);
  $('admDeleteBtn').addEventListener('click', function () {
    if (isNew) { closeEditor(); return; }
    askDelete(selectedId);
  });
  $('admAddBtn').addEventListener('click', newClient);
  $('admAddBtnEmpty').addEventListener('click', newClient);

  search.addEventListener('input', function () {
    searchTerm = search.value.trim();
    renderList();
  });

  /* ------------------------------------------------------------------ *
   * Confirm modal
   * ------------------------------------------------------------------ */
  var confirmAction = null;

  function openModal(title, text, label, action) {
    modalTitle.textContent = title;
    modalText.textContent = text;
    modalConfirm.textContent = label;
    confirmAction = action;
    modal.hidden = false;
    modalConfirm.focus();
  }

  function closeModal() {
    modal.hidden = true;
    confirmAction = null;
  }

  modalCancel.addEventListener('click', closeModal);
  modal.addEventListener('click', function (e) { if (e.target === modal) closeModal(); });
  modalConfirm.addEventListener('click', function () {
    var action = confirmAction;
    closeModal();
    if (action) action();
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !modal.hidden) closeModal();
  });

  function askDelete(id) {
    var client = clients.find(function (c) { return c.id === id; });
    if (!client) return;
    openModal(
      'Delete this client?',
      '"' + client.name + '" and its ' + client.photos.length +
        ' photo(s) will be removed from the Clients page.',
      'Delete',
      function () {
        client.photos.forEach(function (p) { delete pendingFiles[p.id]; });
        clients = clients.filter(function (c) { return c.id !== id; });
        if (selectedId === id) {
          closeEditor();
        } else if (draft) {
          syncPositionSelect(); // the list shrank under the open editor
        }
        save();
        renderList();
        showToast('Client deleted');
      }
    );
  }

  /* ------------------------------------------------------------------ *
   * Hand-off actions
   * ------------------------------------------------------------------ */
  $('admExportBtn').addEventListener('click', function () {
    var payload = clients.map(function (c, i) {
      return {
        order: i + 1,
        name: c.name,
        logo: c.logo && c.logo.indexOf('data:') === 0 ? '(uploaded file)' : c.logo,
        photos: c.photos.map(function (p) {
          return p.pending ? { file: p.file, status: 'awaiting upload' } : { file: p.file };
        })
      };
    });
    var blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'rokoshots-clients.json';
    a.click();
    URL.revokeObjectURL(a.href);
    showToast('Exported rokoshots-clients.json');
  });

  $('admResetBtn').addEventListener('click', function () {
    openModal(
      'Reset the roster?',
      'Every change made here is discarded and the list goes back to the 20 clients currently on the site.',
      'Reset',
      function () {
        clients = buildSeed();
        pendingFiles = {};
        closeEditor();
        save();
        renderList();
        showToast('Roster reset');
      }
    );
  });

  /* ------------------------------------------------------------------ *
   * Toast
   * ------------------------------------------------------------------ */
  var toastTimer = null;
  function showToast(message) {
    toast.textContent = message;
    toast.classList.add('is-visible');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.classList.remove('is-visible'); }, 2200);
  }

  /* ------------------------------------------------------------------ *
   * Boot
   * ------------------------------------------------------------------ */
  clients = load();
  renderList();

  // Ask the server who we are. This also seeds the CSRF token that the
  // login POST has to echo back, so it must finish before a sign-in works.
  api('/api/session')
    .then(function (res) {
      if (res.data.authenticated) {
        unlock(true);
      } else {
        lock();
        if (res.data.configured === false) {
          setLoginNote('No admin password is set on the server yet.', true);
        }
      }
    })
    .catch(function () {
      lock();
      setLoginNote(
        'Cannot reach the server. Start it with: server/venv/bin/python server/app.py --dev',
        true
      );
    });
})();
