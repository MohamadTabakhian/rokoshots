/* RokoShots admin dashboard.
 *
 * Talks to the Flask API in server/app.py. The roster lives in SQLite; this
 * file holds no persistent state of its own. Photo *uploads* are not wired
 * up yet — existing photos can be reordered and removed, but new files need
 * the upload endpoint that comes next.
 */
(function () {
  'use strict';

  /* ------------------------------------------------------------------ *
   * State
   * ------------------------------------------------------------------ */
  var clients = [];        // as returned by GET /api/clients
  var selectedId = null;   // id of the client being edited
  var draft = null;        // working copy: { id, name, logo, photos: [filename] }
  var isNew = false;
  var searchTerm = '';
  var csrfToken = null;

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
  var thumbs = $('admThumbs');
  var photoChip = $('admPhotoChip');

  var modal = $('admModal');
  var modalTitle = $('admModalTitle');
  var modalText = $('admModalText');
  var modalConfirm = $('admModalConfirm');
  var modalCancel = $('admModalCancel');
  var toast = $('admToast');

  /* ------------------------------------------------------------------ *
   * API
   *
   * The session is an HttpOnly cookie the browser attaches on its own, so
   * there is no token to keep here. The CSRF token is the exception: every
   * write echoes it back in a header.
   * ------------------------------------------------------------------ */
  function api(path, method, body) {
    var headers = { 'Accept': 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (csrfToken) headers['X-CSRF-Token'] = csrfToken;

    return fetch(path, {
      method: method || 'GET',
      credentials: 'same-origin',
      headers: headers,
      body: body !== undefined ? JSON.stringify(body) : undefined
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (data.csrfToken) csrfToken = data.csrfToken;
        return { ok: res.ok, status: res.status, data: data };
      });
    });
  }

  /* Shared failure handling for writes. Returns true if it handled it. */
  function handleWriteError(res) {
    if (res.ok) return false;
    if (res.status === 401) {
      showToast('Session expired — sign in again');
      lock();
      return true;
    }
    if (res.status === 403) {
      showToast('Security token expired — reload the page');
      return true;
    }
    showToast(res.data.error || 'Something went wrong');
    return true;
  }

  function networkFailed() {
    showToast('Cannot reach the server');
  }

  /* ------------------------------------------------------------------ *
   * Login gate
   * ------------------------------------------------------------------ */
  function setLoginNote(message, isError) {
    loginNote.textContent = message || '';
    loginNote.classList.toggle('error', !!isError);
  }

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
    // The token we were holding belongs to the session that just ended, so
    // pull a fresh one. Without this the next sign-in posts a stale token
    // and fails with 403 until the page is reloaded by hand.
    csrfToken = null;
    api('/api/session').catch(function () { /* the form reports this */ });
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
          return loadClients();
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
    api('/api/logout', 'POST')
      .then(function () { location.reload(); })
      .catch(function () { location.reload(); });
  });

  /* ------------------------------------------------------------------ *
   * Loading the roster
   * ------------------------------------------------------------------ */
  function thumbSrc(filename) {
    return 'optimized/thumb/' + String(filename).replace(/\.[^.]+$/, '') + '.jpg';
  }

  function loadClients() {
    return api('/api/clients')
      .then(function (res) {
        if (!res.ok) {
          showToast('Could not load clients');
          return;
        }
        clients = res.data.clients || [];
        renderList();
        if (draft) syncPositionSelect();
      })
      .catch(networkFailed);
  }

  function setSaveState(message, dirty) {
    saveState.classList.toggle('is-dirty', !!dirty);
    saveState.textContent = message;
  }

  function setDirty(value) {
    setSaveState(value ? 'Unsaved changes in editor' : 'All changes saved', value);
  }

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
          (cover ? '<img src="' + esc(thumbSrc(cover)) + '" alt="" loading="lazy">' : '<span>&#9671;</span>') +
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
    var id = Number(row.dataset.id);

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

  /* Reorder is saved immediately — the list is the order, so there is
     nothing to "apply". The editor form is the only thing with a Save. */
  function commitOrder(previousOrder) {
    renderList();
    if (draft) syncPositionSelect();

    api('/api/clients/reorder', 'POST', {
      order: clients.map(function (c) { return c.id; })
    }).then(function (res) {
      if (!res.ok) {
        clients = previousOrder;          // put it back
        renderList();
        handleWriteError(res);
        return;
      }
      clients = res.data.clients;
      renderList();
      showToast('Order updated');
    }).catch(function () {
      clients = previousOrder;
      renderList();
      networkFailed();
    });
  }

  function move(id, delta) {
    var from = clients.findIndex(function (c) { return c.id === id; });
    var to = from + delta;
    if (from < 0 || to < 0 || to >= clients.length) return;
    var previous = clients.slice();
    clients.splice(to, 0, clients.splice(from, 1)[0]);
    commitOrder(previous);
  }

  /* ---------- row drag and drop ---------- */
  var dragId = null;

  list.addEventListener('dragstart', function (e) {
    var row = e.target.closest('.adm-row');
    if (!row || searchTerm) return;
    dragId = Number(row.dataset.id);
    row.classList.add('is-dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', String(dragId));
  });

  list.addEventListener('dragover', function (e) {
    if (dragId === null) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    var row = e.target.closest('.adm-row');
    list.querySelectorAll('.is-drop-target').forEach(function (el) {
      el.classList.remove('is-drop-target');
    });
    if (row && Number(row.dataset.id) !== dragId) row.classList.add('is-drop-target');
  });

  list.addEventListener('drop', function (e) {
    if (dragId === null) return;
    e.preventDefault();
    var row = e.target.closest('.adm-row');
    if (row && Number(row.dataset.id) !== dragId) {
      var from = clients.findIndex(function (c) { return c.id === dragId; });
      var to = clients.findIndex(function (c) { return c.id === Number(row.dataset.id); });
      if (from > -1 && to > -1) {
        var previous = clients.slice();
        clients.splice(to, 0, clients.splice(from, 1)[0]);
        dragId = null;
        commitOrder(previous);
        return;
      }
    }
    dragId = null;
    renderList();
  });

  list.addEventListener('dragend', function () {
    dragId = null;
    renderList();
  });

  /* ------------------------------------------------------------------ *
   * Editor
   * ------------------------------------------------------------------ */
  function selectClient(id) {
    var client = clients.find(function (c) { return c.id === id; });
    if (!client) return;
    selectedId = id;
    isNew = false;
    draft = {
      id: client.id,
      name: client.name,
      logo: client.logo,
      photos: client.photos.slice()
    };
    editorTitle.textContent = 'Edit Client';
    openEditor();
  }

  function newClient() {
    selectedId = null;
    isNew = true;
    draft = { id: null, name: '', logo: null, photos: [] };
    editorTitle.textContent = 'New Client';
    openEditor();
    nameInput.focus();
  }

  function openEditor() {
    editorIdle.hidden = true;
    editorForm.hidden = false;
    clearUploadErrors();   // stale messages from the previous client
    hideProgress();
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

  logoRemove.addEventListener('click', function () {
    if (!draft) return;
    draft.logo = null;
    renderLogo();
    setDirty(true);
  });

  logoInput.addEventListener('change', function () {
    var file = logoInput.files && logoInput.files[0];
    logoInput.value = '';
    if (!file || !draft) return;

    var problem = preflight(file);
    if (problem) { showUploadErrors([{ name: file.name, error: problem }]); return; }

    clearUploadErrors();
    showProgress(file.name, 1, 1, 0);
    uploadFile('/api/uploads/logo', file, function (fraction) {
      showProgress(file.name, 1, 1, fraction);
    }).then(function (data) {
      draft.logo = data.logo;
      renderLogo();
      setDirty(true);
      showToast('Logo uploaded');
    }).catch(function (err) {
      if (err.status === 401) { showToast('Session expired — sign in again'); lock(); return; }
      showUploadErrors([{ name: file.name, error: err.error }]);
    }).then(hideProgress);
  });

  /* ------------------------------------------------------------------ *
   * Uploading
   *
   * One file per request, awaited in turn. Sending them in parallel would
   * have the server decoding several 30 MP images at once, which is what
   * actually exhausts memory on a small VPS.
   * ------------------------------------------------------------------ */
  var MAX_UPLOAD_BYTES = 40 * 1024 * 1024;
  var ACCEPTED_TYPES = ['image/jpeg', 'image/png', 'image/webp'];

  var uploadProgress = $('admUploadProgress');
  var uploadName = $('admUploadName');
  var uploadCount = $('admUploadCount');
  var uploadFill = $('admUploadFill');
  var uploadErrors = $('admUploadErrors');

  /* Catch the obvious rejects before spending a 40 MB round trip on them.
     The server re-checks everything regardless — this is only for speed. */
  function preflight(file) {
    if (file.size === 0) return 'The file is empty.';
    if (file.size > MAX_UPLOAD_BYTES) {
      return 'Larger than 40 MB (' + (file.size / 1048576).toFixed(1) + ' MB).';
    }
    if (/\.svgz?$/i.test(file.name) || file.type === 'image/svg+xml') {
      return 'SVG files are not accepted. Use a PNG or WebP instead.';
    }
    if (file.type && ACCEPTED_TYPES.indexOf(file.type) === -1) {
      return 'Unsupported file type. Use JPEG, PNG or WebP.';
    }
    return null;
  }

  function uploadFile(path, file, onProgress) {
    return new Promise(function (resolve, reject) {
      var xhr = new XMLHttpRequest();
      xhr.open('POST', path, true);
      xhr.withCredentials = true;
      if (csrfToken) xhr.setRequestHeader('X-CSRF-Token', csrfToken);

      xhr.upload.addEventListener('progress', function (e) {
        if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total);
      });
      xhr.addEventListener('load', function () {
        var data = {};
        try { data = JSON.parse(xhr.responseText || '{}'); } catch (err) { /* non-JSON */ }
        if (xhr.status >= 200 && xhr.status < 300) {
          if (data.csrfToken) csrfToken = data.csrfToken;
          resolve(data);
        } else {
          reject({
            status: xhr.status,
            error: data.error || (xhr.status === 413
              ? 'File is too large for the server.'
              : 'Upload failed (' + xhr.status + ').')
          });
        }
      });
      xhr.addEventListener('error', function () {
        reject({ status: 0, error: 'Network error during upload.' });
      });
      xhr.addEventListener('abort', function () {
        reject({ status: 0, error: 'Upload cancelled.' });
      });
      var form = new FormData();
      form.append('file', file, file.name);
      xhr.send(form);
    });
  }

  function showProgress(name, index, total, fraction) {
    uploadProgress.hidden = false;
    uploadName.textContent = name;
    uploadCount.textContent = total > 1 ? index + ' of ' + total : '';
    uploadFill.style.width = Math.round((fraction || 0) * 100) + '%';
  }

  function hideProgress() {
    uploadProgress.hidden = true;
    uploadFill.style.width = '0%';
  }

  function clearUploadErrors() {
    uploadErrors.innerHTML = '';
    uploadErrors.hidden = true;
  }

  function showUploadErrors(list) {
    if (!list.length) { clearUploadErrors(); return; }
    uploadErrors.innerHTML = list.map(function (item) {
      return '<li><strong>' + esc(item.name) + '</strong> ' + esc(item.error) + '</li>';
    }).join('');
    uploadErrors.hidden = false;
  }

  var uploading = false;

  function addFiles(fileList) {
    if (uploading || !draft) return;
    var files = Array.prototype.slice.call(fileList);
    if (!files.length) return;

    var failures = [];
    var queue = [];
    files.forEach(function (file) {
      var problem = preflight(file);
      if (problem) failures.push({ name: file.name, error: problem });
      else queue.push(file);
    });

    if (!queue.length) { showUploadErrors(failures); return; }

    uploading = true;
    clearUploadErrors();
    dropzone.classList.add('is-busy');
    var added = 0;

    // Sequential chain rather than Promise.all — see the note above.
    var chain = Promise.resolve();
    queue.forEach(function (file, i) {
      chain = chain.then(function () {
        if (!draft) return;                       // editor closed mid-run
        showProgress(file.name, i + 1, queue.length, 0);
        return uploadFile('/api/uploads/photo', file, function (fraction) {
          showProgress(file.name, i + 1, queue.length, fraction);
        }).then(function (data) {
          if (!draft) return;
          draft.photos.push(data.filename);
          renderThumbs();
          setDirty(true);
          added++;
        }).catch(function (err) {
          if (err.status === 401) {
            failures.push({ name: file.name, error: 'Session expired.' });
            throw err;                            // stop the rest of the queue
          }
          failures.push({ name: file.name, error: err.error });
        });
      });
    });

    chain.catch(function (err) {
      if (err && err.status === 401) { showToast('Session expired — sign in again'); lock(); }
    }).then(function () {
      uploading = false;
      dropzone.classList.remove('is-busy');
      hideProgress();
      showUploadErrors(failures);
      if (added) {
        showToast(added === 1 ? 'Photo added — press Save' : added + ' photos added — press Save');
      }
    });
  }

  /* ---------- photos ---------- */
  function renderThumbs() {
    thumbs.innerHTML = '';
    draft.photos.forEach(function (filename, i) {
      var li = document.createElement('li');
      li.className = 'adm-thumb';
      li.draggable = true;
      li.dataset.index = i;
      li.innerHTML =
        '<img src="' + esc(thumbSrc(filename)) + '" alt="' + esc(filename) + '" loading="lazy">' +
        (i === 0 ? '<span class="adm-thumb-lead">Lead</span>' : '') +
        '<button type="button" class="adm-thumb-remove" data-remove="' + i +
          '" aria-label="Remove ' + esc(filename) + '">&#10005;</button>';
      thumbs.appendChild(li);
    });
    photoChip.textContent = draft.photos.length;
  }

  thumbs.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-remove]');
    if (!btn || !draft) return;
    draft.photos.splice(Number(btn.dataset.remove), 1);
    renderThumbs();
    setDirty(true);
  });

  /* ---------- thumbnail drag and drop ---------- */
  var dragPhotoIndex = null;

  thumbs.addEventListener('dragstart', function (e) {
    var thumb = e.target.closest('.adm-thumb');
    if (!thumb) return;
    dragPhotoIndex = Number(thumb.dataset.index);
    thumb.classList.add('is-dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', String(dragPhotoIndex));
  });

  thumbs.addEventListener('dragover', function (e) {
    if (dragPhotoIndex === null) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    var thumb = e.target.closest('.adm-thumb');
    thumbs.querySelectorAll('.is-drop-target').forEach(function (el) {
      el.classList.remove('is-drop-target');
    });
    if (thumb && Number(thumb.dataset.index) !== dragPhotoIndex) {
      thumb.classList.add('is-drop-target');
    }
  });

  thumbs.addEventListener('drop', function (e) {
    if (dragPhotoIndex === null || !draft) return;
    e.preventDefault();
    e.stopPropagation();
    var thumb = e.target.closest('.adm-thumb');
    if (thumb) {
      var to = Number(thumb.dataset.index);
      if (to !== dragPhotoIndex) {
        draft.photos.splice(to, 0, draft.photos.splice(dragPhotoIndex, 1)[0]);
        setDirty(true);
      }
    }
    dragPhotoIndex = null;
    renderThumbs();
  });

  thumbs.addEventListener('dragend', function () {
    dragPhotoIndex = null;
    renderThumbs();
  });

  var photoInput = $('admPhotoInput');

  dropzone.addEventListener('click', function () {
    if (!uploading) photoInput.click();
  });
  dropzone.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); dropzone.click(); }
  });
  photoInput.addEventListener('change', function () {
    if (photoInput.files.length) addFiles(photoInput.files);
    photoInput.value = '';
  });

  ['dragenter', 'dragover'].forEach(function (type) {
    dropzone.addEventListener(type, function (e) {
      e.preventDefault();
      if (!uploading) dropzone.classList.add('is-over');
    });
  });
  ['dragleave', 'drop'].forEach(function (type) {
    dropzone.addEventListener(type, function (e) {
      e.preventDefault();
      dropzone.classList.remove('is-over');
    });
  });
  dropzone.addEventListener('drop', function (e) {
    if (e.dataTransfer && e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
  });

  // Otherwise the browser navigates away to show a file dropped off-target.
  window.addEventListener('dragover', function (e) { e.preventDefault(); });
  window.addEventListener('drop', function (e) {
    if (!e.target.closest('.adm-dropzone')) e.preventDefault();
  });

  /* ---------- save / cancel / delete ---------- */
  var saveBtn = editorForm.querySelector('button[type="submit"]');

  editorForm.addEventListener('submit', function (e) {
    e.preventDefault();
    if (!draft) return;

    var name = draft.name.trim();
    if (!name) {
      nameInput.focus();
      showToast('Give the customer a name first');
      return;
    }

    var payload = {
      name: name,
      logo: draft.logo,
      photos: draft.photos,
      position: Math.max(0, (parseInt(positionSelect.value, 10) || 1) - 1)
    };

    saveBtn.disabled = true;
    setSaveState('Saving…', true);

    var request = isNew
      ? api('/api/clients', 'POST', payload)
      : api('/api/clients/' + draft.id, 'PUT', payload);

    request.then(function (res) {
      if (!res.ok) {
        setDirty(true);
        handleWriteError(res);
        return;
      }
      var saved = res.data.client;
      return loadClients().then(function () {
        selectClient(saved.id);
        showToast('"' + saved.name + '" saved');
      });
    }).catch(function () {
      setDirty(true);
      networkFailed();
    }).then(function () { saveBtn.disabled = false; });
  });

  $('admCancelBtn').addEventListener('click', function () {
    if (isNew) { closeEditor(); return; }
    selectClient(selectedId);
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
        api('/api/clients/' + id, 'DELETE').then(function (res) {
          if (!res.ok) { handleWriteError(res); return; }
          if (selectedId === id) closeEditor();
          return loadClients().then(function () { showToast('Client deleted'); });
        }).catch(networkFailed);
      }
    );
  }

  /* ------------------------------------------------------------------ *
   * Export
   * ------------------------------------------------------------------ */
  $('admExportBtn').addEventListener('click', function () {
    var payload = clients.map(function (c, i) {
      return { order: i + 1, name: c.name, slug: c.slug, logo: c.logo, photos: c.photos };
    });
    var blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'rokoshots-clients.json';
    a.click();
    URL.revokeObjectURL(a.href);
    showToast('Exported rokoshots-clients.json');
  });

  $('admRefreshBtn').addEventListener('click', function () {
    loadClients().then(function () { showToast('Reloaded from server'); });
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
  api('/api/session')
    .then(function (res) {
      if (res.data.authenticated) {
        unlock(true);
        return loadClients();
      }
      lock();
      if (res.data.configured === false) {
        setLoginNote('No admin password is set on the server yet.', true);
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
