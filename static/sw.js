const CACHE_NAME = 'dokumentor-cache-v1.7.0';  // Increment to force update
const SHARED_CACHE = 'dokumentor-shared-files';  // Kept across updates until the page has uploaded them
const urlsToCache = [
    '/static/css/style.css',
    '/static/js/app.js',
    '/static/js/dashboard.js',
    '/static/js/main.js',
    'https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css',
    'https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/js/bootstrap.bundle.min.js',
    'https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.0/font/bootstrap-icons.css'
];

// Install service worker
self.addEventListener('install', event => {
    console.log('[SW] Installing...');
    event.waitUntil(
        caches.open(CACHE_NAME)
            .then(cache => {
                console.log('[SW] Caching app shell');
                return cache.addAll(urlsToCache);
            })
            .then(() => {
                console.log('[SW] Installed successfully');
                return self.skipWaiting();
            })
    );
});

// Files from the phone's Share menu: keep them here, so they also survive a login first
async function receiveShare(request) {
    const files = (await request.formData()).getAll('files').filter(file => file.size);
    const cache = await caches.open(SHARED_CACHE);
    await Promise.all(files.map((file, i) => cache.put(`/shared/${Date.now()}-${i}`, new Response(file, {
        headers: { 'Content-Type': file.type, 'X-File-Name': encodeURIComponent(file.name) }
    }))));
    return Response.redirect('/', 303);
}

// Fetch from cache
self.addEventListener('fetch', event => {
    const url = new URL(event.request.url);
    
    if (event.request.method === 'POST' && url.origin === location.origin && url.pathname === '/share') {
        event.respondWith(receiveShare(event.request));
        return;
    }
    
    // Skip caching for:
    // - API calls
    // - Login/register pages
    // - Any authenticated requests
    if (url.pathname.includes('/api/') || 
        url.pathname.includes('/login') || 
        url.pathname.includes('/register') ||
        event.request.headers.get('Cookie')) {
        return;
    }
    
    if (event.request.method !== 'GET') return;
    
    if (url.origin === location.origin) {
        // Our own files: always the current version, cached copy only when offline
        event.respondWith(
            fetch(event.request).catch(() => caches.match(event.request, { ignoreSearch: true })
                .then(response => response || Response.error()))
        );
        return;
    }
    
    // Versioned libraries from the CDN never change
    event.respondWith(
        caches.match(event.request).then(response => response || fetch(event.request))
    );
});

// Update service worker
self.addEventListener('activate', event => {
    console.log('[SW] Activating...');
    event.waitUntil(
        caches.keys().then(cacheNames => {
            return Promise.all(
                cacheNames.map(cacheName => {
                    if (cacheName !== CACHE_NAME && cacheName !== SHARED_CACHE) {
                        console.log('[SW] Deleting old cache:', cacheName);
                        return caches.delete(cacheName);
                    }
                })
            );
        }).then(() => {
            console.log('[SW] Activated');
            return self.clients.claim();
        })
    );
});
