// Mobile menu toggle
const menuToggle = document.getElementById('menuToggle');
const mobileMenu = document.getElementById('mobileMenu');
menuToggle.addEventListener('click', () => {
  const isOpen = mobileMenu.classList.toggle('open');
  menuToggle.classList.toggle('open', isOpen);
  menuToggle.setAttribute('aria-expanded', String(isOpen));
});
mobileMenu.querySelectorAll('a').forEach(a => {
  a.addEventListener('click', () => {
    mobileMenu.classList.remove('open');
    menuToggle.classList.remove('open');
    menuToggle.setAttribute('aria-expanded', 'false');
  });
});

// The roster comes from the admin database now. Same shape the old
// hardcoded arrays produced: { name, logo, photos: [filename] } in page order.
const CLIENTS_ENDPOINT = '/api/clients';

let clients = [];
let currentPage = 0;
let pageCount = 0;
let viewState = 'loading';   // loading | ready | empty | error

// Client names and filenames are operator-entered and arrive over the
// network, so everything interpolated below is escaped first.
function esc(str){
  return String(str).replace(/[&<>"']/g, ch => (
    { '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[ch]
  ));
}

function t(key){
  return (window.RokoI18n && window.RokoI18n.t(key)) || '';
}

// Grid thumbnails and lightbox both use pre-optimized copies (see optimized/thumb
// and optimized/full) instead of the multi-MB originals — those stay on disk for
// print/archival use but are far too heavy to serve directly on page load.
function optimizedSrc(folder, name){
  const base = String(name).replace(/\.[^.]+$/, '');
  return `optimized/${folder}/${encodeURIComponent(base)}.jpg`;
}
function thumbSrc(name){ return optimizedSrc('thumb', name); }
function fullSrc(name){ return optimizedSrc('full', name); }

const clientsList = document.getElementById('clientsList');
const pagination = document.getElementById('clientsPagination');
const pagePrev = document.getElementById('clientsPagePrev');
const pageNext = document.getElementById('clientsPageNext');
const pageCountLabel = document.getElementById('clientsPageCount');
const PAGE_SIZE = 5;

function rowMarkup(client, clientIndex){
  const photosHtml = client.photos.map((src, i) => `
      <button type="button" class="cp-photo" data-client="${clientIndex}" data-photo="${i}">
        <img src="${esc(thumbSrc(src))}" alt="${esc(client.name)}" loading="lazy" decoding="async">
      </button>`).join('');
  const logoHtml = client.logo
    ? `<img src="${esc(client.logo)}" alt="${esc(client.name)} logo" class="client-logo">`
    : '';
  // A client with no photos yet still gets its row, rather than an
  // empty strip that collapses the layout.
  const photosBlock = client.photos.length
    ? `<div class="client-photos">${photosHtml}</div>`
    : `<div class="client-photos is-empty"><span class="client-photos-note">${esc(t('clientsNoPhotos'))}</span></div>`;

  return `
    <div class="client-row">
      <div class="client-row-header">
        <span class="client-name">${esc(client.name)}</span>
        ${logoHtml}
      </div>
      ${photosBlock}
    </div>`;
}

function statusMarkup(kind){
  if(kind === 'loading'){
    return `<div class="clients-status" role="status">
        <span class="clients-status-spinner" aria-hidden="true"></span>
        <p class="clients-status-text">${esc(t('clientsLoading'))}</p>
      </div>`;
  }
  if(kind === 'empty'){
    return `<div class="clients-status" role="status">
        <p class="clients-status-text">${esc(t('clientsEmpty'))}</p>
      </div>`;
  }
  return `<div class="clients-status" role="alert">
      <p class="clients-status-text">${esc(t('clientsError'))}</p>
      <button type="button" class="rk-pill clients-retry" id="clientsRetry">${esc(t('clientsRetry'))}</button>
    </div>`;
}

function render(scroll){
  if(viewState !== 'ready'){
    clientsList.innerHTML = statusMarkup(viewState);
    pagination.hidden = true;
    return;
  }

  const start = currentPage * PAGE_SIZE;
  const pageClients = clients.slice(start, start + PAGE_SIZE);
  clientsList.innerHTML = pageClients.map((c, i) => rowMarkup(c, start + i)).join('');

  // One page of clients needs no pager; with the current roster this stays
  // visible exactly as before.
  pagination.hidden = pageCount <= 1;
  pageCountLabel.textContent = `${currentPage + 1} / ${pageCount}`;
  pagePrev.disabled = currentPage === 0;
  pageNext.disabled = currentPage === pageCount - 1;

  if(scroll) window.scrollTo({ top: clientsList.offsetTop - 100, behavior: 'smooth' });
}

function loadClients(){
  viewState = 'loading';
  render(false);

  return fetch(CLIENTS_ENDPOINT, { headers: { 'Accept': 'application/json' } })
    .then(res => {
      if(!res.ok) throw new Error(`HTTP ${res.status}`);
      return res.json();
    })
    .then(data => {
      // Tolerate a half-filled record rather than throwing mid-render.
      clients = (data.clients || []).map(c => ({
        name: typeof c.name === 'string' ? c.name : '',
        logo: typeof c.logo === 'string' && c.logo ? c.logo : null,
        photos: Array.isArray(c.photos) ? c.photos.filter(p => typeof p === 'string' && p) : []
      }));
      pageCount = Math.ceil(clients.length / PAGE_SIZE);
      currentPage = Math.min(currentPage, Math.max(pageCount - 1, 0));
      viewState = clients.length ? 'ready' : 'empty';
      render(false);
    })
    .catch(err => {
      console.error('Could not load clients:', err);
      clients = [];
      pageCount = 0;
      viewState = 'error';
      render(false);
    });
}

pagePrev.addEventListener('click', () => {
  if(currentPage === 0) return;
  currentPage--;
  render(true);
});
pageNext.addEventListener('click', () => {
  if(currentPage === pageCount - 1) return;
  currentPage++;
  render(true);
});

// Re-render on language switch so the loading/empty/error copy follows it.
document.addEventListener('rokoshots:langchange', () => render(false));

// Lightbox — Close (left) / Company name (center) / Count (right)
const clientLightbox = document.getElementById('clientLightbox');
const clImg = document.getElementById('clImg');
const clName = document.getElementById('clName');
const clCount = document.getElementById('clCount');
const clClose = document.getElementById('clClose');
const clPrev = document.getElementById('clPrev');
const clNext = document.getElementById('clNext');

let activeClient = null;
let activePhoto = 0;

function openClientLightbox(clientIndex, photoIndex){
  const client = clients[clientIndex];
  if(!client || !client.photos.length) return;
  activeClient = client;
  activePhoto = photoIndex;
  updateClientLightbox();
  clientLightbox.classList.add('open');
}
function updateClientLightbox(){
  clImg.style.animation = 'none';
  clImg.offsetHeight; // restart animation
  clImg.style.animation = '';
  clImg.src = fullSrc(activeClient.photos[activePhoto]);
  clImg.alt = activeClient.name;
  clName.textContent = activeClient.name;
  clCount.textContent = `${activePhoto + 1} / ${activeClient.photos.length}`;
}
function closeClientLightbox(){
  clientLightbox.classList.remove('open');
  activeClient = null;
}

clientsList.addEventListener('click', (e) => {
  if(e.target.closest('#clientsRetry')){
    loadClients();
    return;
  }
  const btn = e.target.closest('.cp-photo');
  if(!btn) return;
  openClientLightbox(Number(btn.dataset.client), Number(btn.dataset.photo));
});

clClose.addEventListener('click', closeClientLightbox);
clientLightbox.addEventListener('click', (e) => { if(e.target === clientLightbox) closeClientLightbox(); });
clPrev.addEventListener('click', () => {
  if(!activeClient) return;
  activePhoto = (activePhoto - 1 + activeClient.photos.length) % activeClient.photos.length;
  updateClientLightbox();
});
clNext.addEventListener('click', () => {
  if(!activeClient) return;
  activePhoto = (activePhoto + 1) % activeClient.photos.length;
  updateClientLightbox();
});
document.addEventListener('keydown', (e) => {
  if(!clientLightbox.classList.contains('open')) return;
  if(e.key === 'Escape') closeClientLightbox();
  if(e.key === 'ArrowLeft') clPrev.click();
  if(e.key === 'ArrowRight') clNext.click();
});

loadClients();
