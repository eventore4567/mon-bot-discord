/* ---------- rendu ---------- */
const PAGES = {
  profile: renderProfile, servers: renderServers, preferences: renderPreferences,
  overview: renderOverview, welcome: renderWelcome, levels: renderLevels, economy: renderEconomy, games: renderGames, music: renderMusic, roles: renderRoles,
  moderation: renderSanctions, security: renderSecurity, logs: renderLogs, tickets: renderTickets, notifications: renderNotifications, automation: renderAutomation,
  settings: renderSettings, access: renderAccess, embeds: renderEmbeds, ai: renderAI, invites: renderInvites, backups: renderBackups,
  dm: renderDM, advanced: renderAdvanced, diagnostic: renderGuidanceDiagnostic,
  onboarding: renderGuidanceOnboarding, feedback: renderGuidanceFeedback,
  botservers: renderBotServers,
};
const GLOBAL_PAGES = new Set(['profile', 'servers', 'preferences', 'botservers']);
let renderToken = 0;
const REDUCED_MOTION = () => Boolean(state.reduceMotion) || (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
const SKELETON = '<div class="grid" aria-hidden="true"><div class="skeleton full" style="min-height:72px"></div><div class="skeleton" style="min-height:180px"></div><div class="skeleton" style="min-height:180px"></div></div>';
/* render({navigation:true}) = vraie navigation utilisateur (go).
   Si une page est déjà affichée, on la garde visible pendant le chargement et on ne la
   remplace jamais par un squelette : cela évite le saut de mise en page. La transition
   ne touche qu'à l'opacité, jamais à la position du contenu. */
async function render({ navigation = false } = {}) {
  if (!state.guild && !GLOBAL_PAGES.has(state.page)) {
    state.page = 'servers';
    state.sub = '';
  }
  const token = ++renderToken;
  if (navigation) $('main').scrollTop = 0;
  setHead(); renderNav(); renderSubnav(); syncUrl();
  const el = content();
  const animate = navigation && !REDUCED_MOTION();
  const hadContent = el.children.length > 0;
  el.classList.remove('page-enter');
  if (animate && hadContent) el.classList.add('page-leave');
  let painted = false;
  // Le skeleton n'est autorisé que quand il n'y a encore aucune page à conserver.
  // En navigation normale, garder l'ancienne page évite le flash et le layout shift.
  const skeleton = navigation && !hadContent
    ? setTimeout(() => {
        if (!painted && token === renderToken && !el.children.length) {
          el.classList.remove('page-leave');
          el.innerHTML = SKELETON;
        }
      }, 150)
    : null;
  el.setAttribute('aria-busy', 'true');
  try {
    await (PAGES[state.page] || renderOverview)();
    if (token !== renderToken) return;
    if (typeof enhanceSentrixExperience === 'function') await enhanceSentrixExperience();
    painted = true; clearTimeout(skeleton);
    if (token !== renderToken) return;
    el.querySelectorAll('[data-go]').forEach(b => { if (!b.onclick) b.onclick = () => go(b.dataset.go, b.dataset.goSub || ''); });
    el.classList.remove('page-leave');
    if (animate) { el.classList.add('page-enter'); const clear = () => el.classList.remove('page-enter'); el.addEventListener('animationend', clear, { once: true }); setTimeout(clear, 260); }
  } catch (e) {
    painted = true; clearTimeout(skeleton);
    if (token === renderToken) { el.classList.remove('page-leave'); errorView(e); }
  } finally {
    if (token === renderToken) el.setAttribute('aria-busy', 'false');
  }
}

/* ---------- serveurs ---------- */
function renderServerRail() {
  const installed = state.guilds.filter(g => g.installed), missing = state.guilds.filter(g => !g.installed);
  const user = state.user || {};
  const avatar = user.avatar_url
    ? `<img src="${esc(user.avatar_url)}" alt="">`
    : esc(String(user.global_name || user.username || 'ME').slice(0, 2).toUpperCase());
  $('serverRail').innerHTML =
    `<button class="guild-btn account ${state.guildId ? '' : 'active'}" type="button" id="globalHomeRail" title="Mon espace SentriX" aria-label="Mon espace SentriX"><span aria-hidden="true">${avatar}</span></button>
     <span class="rail-separator" aria-hidden="true"></span>` +
    installed.map(g => `<button class="guild-btn ${String(g.id) === String(state.guildId) ? 'active' : ''}" type="button" data-guild="${esc(g.id)}" title="${esc(g.name)}" aria-label="${esc(g.name)}"><span aria-hidden="true">${g.icon_url ? `<img src="${esc(g.icon_url)}" alt="">` : esc((g.name || 'S').slice(0, 2).toUpperCase())}</span></button>`).join('') +
    ((state.inviteUrl || missing[0]?.invite_url) ? `<a class="guild-btn add" href="${esc(state.inviteUrl || missing[0].invite_url)}" title="Ajouter SentriX à un autre serveur">+</a>` : '');
  $('globalHomeRail').onclick = () => exitGuildToGlobal('profile');
  $('serverRail').querySelectorAll('[data-guild]').forEach(b => b.onclick = () => selectGuild(b.dataset.guild));
}
function openServerPicker() {
  const installed = state.guilds.filter(g => g.installed), missing = state.guilds.filter(g => !g.installed);
  openModal({
    title: 'Choisir un serveur',
    body: `<input class="input" id="pickSearch" type="search" placeholder="Rechercher un serveur…" autocomplete="off"><div class="options" id="pickOptions"></div>`,
    actions: [{ label: 'Fermer' }],
    onOpen: () => {
      const paint = q => {
        const n = String(q || '').toLocaleLowerCase('fr');
        const rows = g => g.filter(x => !n || x.name.toLocaleLowerCase('fr').includes(n));
        const item = (g, add) => `<${add ? 'a' : 'button'} ${add ? `href="${esc(g.invite_url || '#')}"` : `type="button" data-pick-guild="${esc(g.id)}"`}><span class="server-icon">${g.icon_url ? `<img src="${esc(g.icon_url)}" alt="">` : esc((g.name || 'S').slice(0, 2).toUpperCase())}</span><span class="row-main"><b>${esc(g.name)}</b><small>${add ? 'SentriX n’est pas encore sur ce serveur — inviter' : (String(g.id) === String(state.guildId) ? 'Serveur actuel' : 'Configurer')}</small></span></${add ? 'a' : 'button'}>`;
        $('pickOptions').innerHTML = `<div class="nav-group">Vos serveurs avec SentriX</div>${rows(installed).map(g => item(g)).join('') || '<div class="empty">Aucun serveur.</div>'}${rows(missing).length ? `<div class="nav-group">Ajouter SentriX</div>${rows(missing).map(g => item(g, true)).join('')}` : (state.inviteUrl ? `<div class="nav-group">Ajouter SentriX</div><a href="${esc(state.inviteUrl)}"><span class="server-icon">+</span><span>Ajouter SentriX à un serveur</span></a>` : '')}`;
        $('pickOptions').querySelectorAll('[data-pick-guild]').forEach(b => b.onclick = () => { closeModal(); selectGuild(b.dataset.pickGuild); });
      };
      paint(''); $('pickSearch').oninput = () => paint($('pickSearch').value);
    },
  });
}
async function exitGuildToGlobal(page = 'profile') {
  if (!(await guardDirty())) return;
  if (state.guildAbort) state.guildAbort.abort();
  state.guildAbort = null;
  stopLive();
  state.guildId = '';
  state.guild = null;
  state.guildOwner = false;
  state.cache.clear();
  state.ticketCreate = false;
  state.page = GLOBAL_PAGES.has(page) ? page : 'profile';
  state.sub = '';
  updateChrome();
  renderServerRail();
  closeSidebar();
  await render({ navigation: true });
}

async function selectGuild(value) {
  const preservePage = Boolean(state.preserveGuildPage);
  state.preserveGuildPage = false;
  if (!value || String(value) === String(state.guildId) && state.guild) { closeSidebar(); return; }
  if (!(await guardDirty())) return;
  if (!preservePage || GLOBAL_PAGES.has(state.page)) {
    state.page = 'overview';
    state.sub = '';
  }
  if (state.guildAbort) state.guildAbort.abort();
  ++renderToken;
  const controller = new AbortController();
  state.guildAbort = controller;
  const requested = String(value);
  closeSidebar();
  content().replaceChildren();
  state.guildId = requested; state.guild = null; state.cache.clear(); state.ticketCreate = false;
  const meta = state.guilds.find(g => String(g.id) === requested) || {};
  state.guildOwner = Boolean(meta.owner);
  renderServerRail();
  if (!content().children.length) content().innerHTML = '<div class="skeleton" aria-hidden="true"></div>';
  try {
    const data = await api(guildUrl(''), { signal: controller.signal });
    if (controller !== state.guildAbort || requested !== state.guildId) return;
    state.guild = data;
    try { localStorage.setItem('sentrix:guild', requested); } catch (_) {}
    updateChrome(); renderServerRail();
    await render({ navigation: true });
    startLive();
  } catch (e) {
    if (e?.name === 'AbortError' || controller !== state.guildAbort) return;
    if (e.status === 503) errorView({ message: 'Reconnexion Discord en cours. Réessayez dans quelques secondes.' }, () => selectGuild(requested));
    else if (e.status === 401) errorView({ message: 'Votre session Discord a expiré. Reconnectez-vous.' }, () => location.reload());
    else errorView(e, () => selectGuild(requested));
  } finally { if (controller === state.guildAbort) state.guildAbort = null; }
}
function isHardReloadNavigation() {
  try {
    const entry = performance?.getEntriesByType?.('navigation')?.[0];
    if (entry?.type) return entry.type === 'reload';
    // Compatibilité anciens navigateurs.
    return Number(performance?.navigation?.type) === 1;
  } catch (_) {
    return false;
  }
}

async function loadGuilds() {
  const payload = await api('/api/guilds');
  state.guilds = payload.guilds || [];
  state.inviteUrl = payload.invite_url || '';
  showOnly('dashboard');
  const installed = state.guilds.filter(g => g.installed);
  const hardReload = isHardReloadNavigation();
  const wanted = hardReload ? '' : (new URLSearchParams(location.search).get('guild') || '');
  renderServerRail();

  // Un lien direct vers une guild reste possible, mais F5 / ⌘R ramène toujours
  // à Mon profil. On évite ainsi qu'un rechargement restaure un serveur actif.
  if (wanted && installed.some(g => String(g.id) === String(wanted))) {
    state.preserveGuildPage = true;
    await selectGuild(wanted);
    return;
  }

  state.guildId = '';
  state.guild = null;
  state.guildOwner = false;
  state.page = 'profile';
  state.sub = '';
  state.ticketEditorOpen = false;
  state.ticketCreate = false;
  updateChrome();
  renderServerRail();
  await render({ navigation: true });
}

/* ---------- session & états de démarrage ----------
   booting → auth_required | error | loading_guilds → ready.
   Aucun état intermédiaire ne laisse la page vide : soit le dashboard, soit la page de
   connexion, soit un panneau d'erreur avec « Réessayer » / « Se reconnecter ». */
const boot = { state: 'booting', watchdog: null };
let startupSlowTimer = null;
let dashboardHealthTimer = null;
let dashboardHealthFailures = 0;
let dashboardHealthNotified = false;
function scheduleStartupSlowHint() {
  clearTimeout(startupSlowTimer);
  startupSlowTimer = setTimeout(() => {
    if (boot.state !== 'booting' && boot.state !== 'loading_guilds') return;
    const hint = $('startupHint');
    if (!hint) return;
    hint.textContent = 'Le chargement prend un peu plus de temps. SentriX vérifie la connexion au service…';
    hint.classList.add('visible');
  }, 6000);
}
function clearStartupSlowHint() {
  clearTimeout(startupSlowTimer);
  startupSlowTimer = null;
  const hint = $('startupHint');
  if (hint) hint.classList.remove('visible');
}
async function dashboardHealthTick({ manual = false } = {}) {
  if (boot.state !== 'ready' || (!manual && document.hidden)) return;
  try {
    // /ready vérifie aussi la connexion Discord locale. En HA, le standby est
    // volontairement passif et répond donc 503 alors que son dashboard HTTP
    // fonctionne normalement. Pour la bannière navigateur on teste uniquement
    // la liveness web ; les vraies erreurs API restent gérées par api().
    await api('/health', { background: true });
    dashboardHealthFailures = 0;
    dashboardHealthNotified = false;
    if (dashboardIssueKey === 'SXD-HEALTH') hideDashboardIssue('SXD-HEALTH');
  } catch (_) {
    dashboardHealthFailures += 1;
    if ((manual || dashboardHealthFailures >= 3) && !dashboardHealthNotified) {
      dashboardHealthNotified = true;
      announceDashboardIssue(
        'La connexion au dashboard est momentanément instable. La page reste ouverte et SentriX réessaie automatiquement.',
        { code: 'SXD-HEALTH', retry: () => dashboardHealthTick({ manual: true }), bad: true, sticky: false }
      );
    }
  }
}
function startDashboardHealthWatch() {
  clearInterval(dashboardHealthTimer);
  dashboardHealthFailures = 0;
  dashboardHealthNotified = false;
  dashboardHealthTimer = setInterval(() => dashboardHealthTick(), 30000);
  setTimeout(() => dashboardHealthTick(), 5000);
}

const startupStartedAt = performance.now();
let startupFinished = false;
let startupPercent = 4;
let startupTarget = 4;
let startupFrame = null;
let startupLastFrame = 0;
let startupDrip = null;

function paintStartupProgress(value) {
  startupPercent = Math.max(0, Math.min(100, Number(value) || 0));
  const bar = $('startupProgressBar');
  const wrap = $('startupProgress');
  if (bar) bar.style.width = `${startupPercent.toFixed(2)}%`;
  if (wrap) wrap.setAttribute('aria-valuenow', String(Math.round(startupPercent)));
}

function startupProgressFrame(now) {
  if (!startupLastFrame) startupLastFrame = now;
  const dt = Math.min(48, Math.max(0, now - startupLastFrame));
  startupLastFrame = now;
  const remaining = startupTarget - startupPercent;

  if (remaining > 0.015) {
    // Suivre les jalons réseau sans retarder un chargement rapide.
    // Les jalons réseau déplacent seulement la cible ; la barre n'effectue jamais de saut.
    const maxStep = (dt / 1000) * (startupTarget >= 100 ? 600 : 230);
    const easedStep = Math.max(0.035, Math.min(maxStep, remaining * 0.16));
    paintStartupProgress(Math.min(startupTarget, startupPercent + easedStep));
  } else if (startupPercent !== startupTarget) {
    paintStartupProgress(startupTarget);
  }

  if (!startupFinished || startupPercent < 99.98) {
    startupFrame = requestAnimationFrame(startupProgressFrame);
  } else {
    startupFrame = null;
  }
}

function ensureStartupProgressFrame() {
  if (startupFrame == null) {
    startupLastFrame = 0;
    startupFrame = requestAnimationFrame(startupProgressFrame);
  }
}

function setStartupProgress(value) {
  if (startupFinished && Number(value) < 100) return;
  startupTarget = Math.max(startupTarget, Math.min(100, Number(value) || 0));
  ensureStartupProgressFrame();
}

function startStartupProgress() {
  paintStartupProgress(4);
  startupTarget = 4;
  ensureStartupProgressFrame();
  clearInterval(startupDrip);
  startupDrip = setInterval(() => {
    if (startupFinished || startupTarget >= 90) return;
    const step = startupTarget < 35 ? 1.1 : startupTarget < 70 ? 0.75 : 0.38;
    setStartupProgress(Math.min(90, startupTarget + step));
  }, 180);
}

function finishStartupScreen({ immediate = false } = {}) {
  if (startupFinished) return;
  startupFinished = true;
  clearInterval(startupDrip);

  if (immediate || REDUCED_MOTION()) {
    startupTarget = 100;
    paintStartupProgress(100);
  } else {
    setStartupProgress(100);
  }

  const finishWhenSmooth = () => {
    const elapsed = performance.now() - startupStartedAt;
    // 30/11/2026 : l'écran restait au moins 2,2 s même tout prêt, et la barre
    // (requestAnimationFrame) se figeait dans un onglet en arrière-plan : le
    // dashboard ouvert en fond ne finissait jamais de charger. 0,3 s évite le flash.
    const visuallyComplete = startupPercent >= 99.7 || document.hidden;
    const minimumShown = elapsed >= 300;
    if (!immediate && (!visuallyComplete || !minimumShown)) {
      setTimeout(finishWhenSmooth, 45);
      return;
    }
    document.body.classList.remove('startup-loading');
    document.body.classList.add('startup-done');
    setTimeout(() => $('startupScreen')?.remove(), 450);
  };
  finishWhenSmooth();
}
function showOnly(id) {
  for (const k of ['landing', 'bootState', 'dashboard']) $(k).classList.toggle('hidden', k !== id);
  document.body.classList.toggle('dashboard-locked', id === 'dashboard');
  if (id === 'dashboard') finishStartupScreen();
  else if (id === 'landing' || id === 'bootState') finishStartupScreen({ immediate: true });
}
function setBootState(state, { title, message, ref, retry = true, reconnect = false } = {}) {
  boot.state = state;
  if (state === 'ready') { clearTimeout(boot.watchdog); clearStartupSlowHint(); showOnly('dashboard'); startDashboardHealthWatch(); return; }
  if (state === 'auth_required') { clearTimeout(boot.watchdog); clearStartupSlowHint(); showOnly('landing'); loadPublic(); return; }
  if (state === 'error') {
    clearTimeout(boot.watchdog); clearStartupSlowHint();
    $('bootTitle').textContent = title || 'Une erreur empêche le dashboard de charger.';
    $('bootMessage').textContent = message || '';
    $('bootRef').textContent = ref ? `Référence : ${ref}` : '';
    $('bootRetry').classList.toggle('hidden', !retry);
    $('bootLogin').classList.toggle('hidden', !reconnect);
    showOnly('bootState');
  }
}
function bootError(e, context) {
  const status = Number(e?.status || 0);
  if (status === 401) return setBootState('auth_required');
  if (status === 503) return setBootState('error', { title: 'SentriX se reconnecte à Discord.', message: 'Le dashboard sera de nouveau disponible dans quelques secondes.', ref: `SXD-${context}-503` });
  setBootState('error', {
    title: context === 'GUILDS' ? 'Impossible de charger vos serveurs.' : 'Impossible de charger votre session.',
    message: e?.message || 'Erreur inconnue.',
    ref: `SXD-${context}-${status || 'JS'}`,
    reconnect: true,
  });
}
async function loadPublic() {
  try {
    const p = await api('/api/public');
    $('publicGuilds').textContent = number(p.guilds); $('publicMembers').textContent = number(p.members);
    $('publicLatency').textContent = p.latency_ms == null ? '—' : `${p.latency_ms} ms`; $('publicUptime').textContent = age(p.uptime_seconds);
    $('publicBadge').textContent = p.online ? 'En ligne' : 'Connexion'; $('publicBadge').className = `badge ${p.online ? 'ok' : 'warn'}`;
    setRuntime(Boolean(p.online), p.latency_ms);
  } catch (_) { $('publicBadge').textContent = 'Indisponible'; $('publicBadge').className = 'badge bad'; }
}
function showLanding() { setBootState('auth_required'); }
async function loadSession() {
  setStartupProgress(18);
  let me;
  try { me = await api('/api/me'); }
  catch (e) {
    if (e.status === 401 && location.pathname.startsWith('/app')) { const n = $('authMessage'); n.textContent = 'Connectez-vous avec Discord pour ouvrir le dashboard.'; n.classList.remove('hidden'); }
    bootError(e, 'AUTH');
    return false;
  }
  setStartupProgress(43);
  state.user = me.user; state.csrf = me.csrf; state.developer = Boolean(me.developer);
  $('profileButton').classList.remove('hidden');
  $('userName').textContent = me.user?.username || 'Compte';
  $('userAvatar').textContent = (me.user?.username || 'S').slice(0,1).toUpperCase();
  if (me.user?.avatar_url) $('userAvatar').innerHTML = `<img src="${esc(me.user.avatar_url)}" alt="">`;
  renderNav();
  boot.state = 'loading_guilds';
  setStartupProgress(62);
  if (!state.developer && ['advanced','botservers'].includes(state.page)) state.page='overview';
  try { await loadGuilds(); }
  catch (e) { bootError(e, 'GUILDS'); return false; }
  setStartupProgress(92);
  setBootState('ready');
  return true;
}

/* ---------- métriques live : texte seul, jamais de re-rendu ---------- */
const liveMetrics = () => cached('live', () => api(guildUrl('/live/metrics'), { background: true }), { ttl: 5000 });
let liveAt = 0;
async function liveTick(force = false) {
  if (!state.guildId || (!force && document.hidden)) return;
  liveAt = Date.now();
  const guildId = state.guildId;
  try {
    const m = await liveMetrics();
    if (state.guildId !== guildId) return;
    if (m.preview) $('runtimeText').textContent = 'Aperçu local';
    else setRuntime(Boolean(m.online), m.latency_ms);
  }
  catch (e) { if (e.status === 401) stopLive(); }
}
function startLive() {
  stopLive();
  state.live = setInterval(() => liveTick(false), 30000);
  liveTick(true);
}
function stopLive() { if (state.live) clearInterval(state.live); state.live = null; }
document.addEventListener('visibilitychange', () => { if (!document.hidden && state.live && Date.now() - liveAt > 30000) liveTick(true); });

/* ---------- événements globaux ---------- */
$('mobileMenu').onclick = () => ($('sidebar').classList.contains('open') ? closeSidebar() : openSidebar());
$('mobileOverlay').onclick = closeSidebar;
$('serverSwitch').onclick = openServerPicker;
$('refreshButton').onclick = async () => {
    if (!(await guardDirty())) return;
    state.cache.clear();
    if (!state.guildId) {
      try {
        const payload = await api('/api/guilds');
        state.guilds = payload.guilds || [];
        state.inviteUrl = payload.invite_url || '';
        renderServerRail();
        await render();
        toast('Espace actualisé.');
      } catch (e) { toast(e.message, true); }
      return;
    }
    try {
      await reloadGuild();
      await render();
      toast('Données actualisées.');
    } catch (e) { toast(e.message,true); }
  };
$('healthNoticeClose').onclick = () => hideDashboardIssue();
$('healthNoticeRetry').onclick = async () => {
  const retry = dashboardIssueRetry;
  hideDashboardIssue();
  if (retry) await retry();
};
$('saveButton').onclick = saveDirty;
$('discardButton').onclick = async () => {
  if (state.saving) return;
  if (state.policyDirty && !await confirmDialog({title:'Annuler aussi les exceptions ?',body:'Les réglages et les exceptions modifiés seront abandonnés.',confirm:'Tout annuler',cancel:'Revenir'})) return;
  state.policyDirty = false;
  clearDirty();
  await render();
};
$('profileButton').onclick = () => exitGuildToGlobal('profile');
document.addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openPalette(); }
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
    e.preventDefault();
    if ($('modalBackdrop').classList.contains('hidden') && $('paletteBackdrop').classList.contains('hidden')) saveDirty();
  }
  if (e.key === 'Escape') { closePalette(); closeModal(); closeSidebar(); }
});
/* ---------- viewport mobile réel / clavier virtuel ---------- */
let visualViewportFrame = null;
function syncVisualViewport() {
  if (visualViewportFrame != null) cancelAnimationFrame(visualViewportFrame);
  visualViewportFrame = requestAnimationFrame(() => {
    visualViewportFrame = null;
    const vv = window.visualViewport;
    const width = Math.max(1, Math.round(vv?.width || window.innerWidth || document.documentElement.clientWidth || 1));
    const height = Math.max(1, Math.round(vv?.height || window.innerHeight || document.documentElement.clientHeight || 1));
    document.documentElement.style.setProperty('--visual-width', `${width}px`);
    document.documentElement.style.setProperty('--visual-height', `${height}px`);
    const baseHeight = Math.max(1, Math.round(window.innerHeight || height));
    const keyboardOpen = Boolean(vv && baseHeight - height > Math.max(120, baseHeight * 0.16));
    document.body.classList.toggle('keyboard-open', keyboardOpen);
  });
}
window.addEventListener('resize', syncVisualViewport, { passive: true });
if (window.visualViewport) {
  window.visualViewport.addEventListener('resize', syncVisualViewport, { passive: true });
  window.visualViewport.addEventListener('scroll', syncVisualViewport, { passive: true });
}
syncVisualViewport();

/* ---------- responsive universel : synchronisation menu ---------- */
const responsiveNavMq = typeof window.matchMedia === 'function' ? window.matchMedia('(max-width: 1024px)') : null;
function syncResponsiveNav() {
  if (responsiveNavMq && !responsiveNavMq.matches) closeSidebar();
}
if (responsiveNavMq) {
  if (typeof responsiveNavMq.addEventListener === 'function') responsiveNavMq.addEventListener('change', syncResponsiveNav);
  else if (typeof responsiveNavMq.addListener === 'function') responsiveNavMq.addListener(syncResponsiveNav);
}
window.addEventListener('orientationchange', () => setTimeout(() => { syncResponsiveNav(); syncVisualViewport(); }, 120));

window.addEventListener('beforeunload', e => { if (hasDirty() || state.policyDirty || state.saving) { e.preventDefault(); e.returnValue = ''; } });
window.addEventListener('offline', () => $('netNotice').classList.remove('hidden'));
window.addEventListener('online', () => $('netNotice').classList.add('hidden'));
window.addEventListener('popstate', () => { const q = new URLSearchParams(location.search); const p = q.get('tab'); if (p && p !== state.page) go(p, q.get('sub') || ''); });

async function bootstrap() {
  startStartupProgress();
  setStartupProgress(8);
  const q = new URLSearchParams(location.search);
  let page = q.get('tab') || '';
  if (!page) { try { page = localStorage.getItem('sentrix:page') || ''; } catch (_) {} }
  if (LEGACY[page]) { state.sub = LEGACY[page][1] || ''; page = LEGACY[page][0]; }
  if (!Object.hasOwn(META,page)) page = '';
  state.page = META[page] ? page : 'profile';
  if (q.get('sub')) state.sub = q.get('sub');
  try { state.toolsHidden = localStorage.getItem('sentrix:nav:more') === '0'; state.navMore = !state.toolsHidden; } catch (_) {}
  if (typeof applyGlobalPreferences === 'function') applyGlobalPreferences();
  if (q.get('auth') === 'missing') { const n = $('authMessage'); n.textContent = 'Connexion Discord indisponible pour le moment. Réessayez dans quelques instants ou contactez le support.'; n.classList.remove('hidden'); history.replaceState(null, '', location.pathname); }
  renderNav();
  // Petit avertissement avant le vrai timeout : l'utilisateur sait que SentriX travaille encore.
  scheduleStartupSlowHint();
  // Filet : si rien n'a abouti après 20 s (réseau muet, exception avalée), on le dit.
  boot.watchdog = setTimeout(() => { if (boot.state === 'booting' || boot.state === 'loading_guilds') setBootState('error', { title: 'Le dashboard met trop de temps à charger.', message: 'Le serveur ne répond pas. Réessayez, ou reconnectez-vous si le problème persiste.', ref: 'SXD-BOOT-TIMEOUT', reconnect: true }); }, 20000);
  await loadSession();
}
$('bootRetry').onclick = () => { boot.state = 'booting'; showOnly('bootState'); $('bootTitle').textContent = 'Nouvelle tentative…'; $('bootMessage').textContent = ''; $('bootRef').textContent = ''; loadSession(); };
window.addEventListener('error', e => {
  if (boot.state !== 'ready') {
    setBootState('error', { title: 'Une erreur empêche le dashboard de charger.', message: String(e?.message || 'Erreur JavaScript.'), ref: 'SXD-BOOT-JS', reconnect: true });
    return;
  }
  announceDashboardIssue(
    'SentriX a détecté un bug sur cette page. Vous pouvez réessayer sans quitter le dashboard.',
    { code: 'SXD-RUNTIME-JS', retry: () => render(), bad: true }
  );
});
window.addEventListener('unhandledrejection', e => {
  if (boot.state !== 'ready') {
    setBootState('error', { title: 'Une erreur empêche le dashboard de charger.', message: String(e?.reason?.message || e?.reason || 'Erreur inattendue.'), ref: 'SXD-BOOT-PROMISE', reconnect: true });
    return;
  }
  announceDashboardIssue(
    'Une action du dashboard a rencontré un problème. Réessayez ; SentriX garde la page ouverte.',
    { code: 'SXD-RUNTIME-PROMISE', retry: () => render(), bad: true }
  );
});
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bootstrap, { once: true });
else bootstrap();
