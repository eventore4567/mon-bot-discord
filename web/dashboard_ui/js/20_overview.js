/* ---------- Vue d'ensemble : une carte par module ---------- */
const MODULE_SWITCH = { welcome: 'welcome', goodbye: 'goodbye', levels: 'levels', economy: 'economy', logs: 'logs', roles: 'roles', tickets: 'tickets', notifications: 'notifications', automod: 'security', ai: 'ai', moderation: 'moderation' };
const OVERVIEW_CARDS = [
  { key: 'welcome', title: 'Accueil & Départs', page: 'welcome', info: () => { const s = settings(); return s.welcome_channel ? `Salon : ${channelName(s.welcome_channel) || 'introuvable'}` : 'Aucun salon choisi'; } },
  { key: 'levels', title: 'Niveaux', page: 'levels', info: () => { const s = settings(); return s.level_channel ? `Annonces : ${channelName(s.level_channel) || 'introuvable'}` : `${plural(metrics().profiles, 'membre')} avec une progression`; } },
  { key: 'economy', title: 'Économie', page: 'economy', info: () => plural(metrics().economy_accounts, 'compte') },
  { key: 'automod', title: 'Sécurité', page: 'security', info: () => { const a = state.guild?.automod || {}; const n = AUTOMOD.filter(([k]) => a[k]).length; return n ? `${plural(n, 'protection active', 'protections actives')}` : 'Aucune protection active'; } },
  { key: 'tickets', title: 'Tickets', page: 'tickets', info: (m) => m?.detail || '' },
  { key: 'logs', title: 'Logs', page: 'logs', info: () => { const s = settings(); const n = LOG_TYPES.filter(([, k]) => s[k]).length + (s.log_channel ? 1 : 0); return n ? `${n}/${LOG_TYPES.length + 1} salons choisis` : 'Aucun salon choisi'; } },
  { key: 'roles', title: 'Rôles', page: 'roles', info: () => { const s = settings(); return s.autorole ? `À l’arrivée : ${roleName(s.autorole) || 'rôle introuvable'}` : 'Aucun rôle automatique'; } },
  { key: 'notifications', title: 'Notifications', page: 'notifications', info: () => { const n = (state.guild?.social_notifications || []).filter(x => x.enabled !== 0).length; return n ? plural(n, 'source') : 'Aucune source suivie'; } },
];
const AUTOMOD = [
  ['antispam', 'Anti-spam', 'Bloque les rafales de messages.'],
  ['antilink', 'Anti-liens', 'Supprime les liens non autorisés.'],
  ['antilink_strict', 'Blocage total des liens', 'Refuse tous les liens hors exceptions.'],
  ['antiinvite', 'Anti-invitations', 'Filtre les invitations Discord.'],
  ['antimention', 'Anti-mentions', 'Limite les mentions de masse.'],
  ['anticaps', 'Anti-majuscules', 'Réduit les messages tout en majuscules.'],
  ['antiemoji', 'Anti-émojis', 'Limite les répétitions d’émojis.'],
  ['antiscam', 'Anti-scam', 'Filtre les contenus à risque.'],
  ['antiinsult', 'Anti-insultes', 'Filtre insultes et mots interdits.'],
  ['antiraid', 'Anti-raid', 'Réagit aux arrivées anormales.'],
  ['antibot', 'Anti-bots', 'Contrôle les ajouts de bots.'],
  ['antiaccount', 'Anti-comptes récents', 'Détecte les comptes trop récents.'],
  ['join_gate', 'Contrôle des arrivées', 'Évalue la confiance à l’arrivée.'],
  ['risk_engine', 'Analyse des risques', 'Combine les signaux de sécurité.'],
  ['antinuke', 'Protection anti-destruction', 'Protège salons, rôles et actions critiques.'],
  ['security_vanity', 'Lien personnalisé', 'Surveille le lien personnalisé.'],
  ['security_prune', 'Suppressions massives', 'Détecte les suppressions massives de membres.'],
  ['security_permissions', 'Permissions dangereuses', 'Bloque les élévations critiques.'],
  ['escalation', 'Sanctions progressives', '1re infraction : avertissement. Récidive sans une heure de calme : mute (5 min, puis 10 min, 30 min, 1 h, 2 h max). Jamais d’expulsion ni de ban.'],
];
const LOG_TYPES = [['Messages', 'log_messages'], ['Membres', 'log_members'], ['Vocal', 'log_voice'], ['Rôles', 'log_roles'], ['Serveur', 'log_server'], ['AutoMod', 'log_automod'], ['Modération', 'log_moderation'], ['Tickets', 'ticket_log_channel'], ['Erreurs', 'error_channel']];
const settings = () => state.guild?.settings || {};
const metrics = () => state.guild?.metrics || {};

function moduleStatus(m) {
  if (!m) return 'missing';
  if (m.code === 'active' && m.configured === false) return 'partial';
  return m.code;
}
async function toggleModule(module, action) {
  if (state.saving || hasDirty() || state.policyDirty) return toast('Enregistrez ou annulez vos modifications avant de changer l’état du module.',true);
  if (action === 'disable' && !await confirmDialog({title:'Désactiver ce module ?',body:`Cette modification prendra effet sur ${state.guild?.guild?.name}.`,confirm:'Désactiver',danger:true})) return;
  try {
    state.saving = true;
    $('dashboard').inert = true;
    await gpost('/modules', { module, action });
    toast(action === 'enable' ? 'Module activé.' : 'Module désactivé.');
    invalidate('diagnostics','guidance-v56','security-overview');
    await reloadGuild();
    await render();
  } catch (e) { toast(e.message, true); }
  finally { state.saving = false; $('dashboard').inert = false; }
}
function bindModuleButtons(root = content()) {
  root.querySelectorAll('[data-module]').forEach(b => b.onclick = () => toggleModule(b.dataset.module, b.dataset.action));
  root.querySelectorAll('[data-go]').forEach(b => b.onclick = () => go(b.dataset.go, b.dataset.goSub || ''));
}

/* Icônes au trait (24×24, currentColor) : une forme reconnaissable par domaine,
   à la place des abréviations « SE », « LG »… illisibles d'un coup d'œil. */
const SX_ICONS = {
  welcome: '<path d="M4 20V5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v15"/><path d="M14 8h4a1 1 0 0 1 1 1v11"/><path d="M2 20h20"/><circle cx="11" cy="12" r=".9" fill="currentColor"/>',
  levels: '<path d="M4 19h16"/><path d="M6 16v-3"/><path d="M11 16V9"/><path d="M16 16V5"/><path d="m14 7 2-2 2 2"/>',
  economy: '<circle cx="12" cy="12" r="8"/><path d="M14.5 9.5c-.5-1-1.4-1.5-2.5-1.5-1.5 0-2.5.8-2.5 2s1 1.7 2.5 2 2.5.8 2.5 2-1 2-2.5 2c-1.1 0-2-.5-2.5-1.5"/><path d="M12 6.5v1.5M12 16v1.5"/>',
  automod: '<path d="M12 3 5 6v5c0 4.4 3 8.3 7 9.5 4-1.2 7-5.1 7-9.5V6l-7-3Z"/><path d="m9 12 2 2 4-4"/>',
  tickets: '<path d="M4 8a2 2 0 0 0 2-2h12a2 2 0 0 0 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 0-2 2H6a2 2 0 0 0-2-2v-2a2 2 0 0 0 0-4V8Z"/><path d="M14 6v12" stroke-dasharray="2 2"/>',
  logs: '<path d="M7 4h10a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z"/><path d="M9 9h6M9 13h6M9 17h3"/>',
  roles: '<path d="M3 12V4h8l9 9-8 8-9-9Z"/><circle cx="7.5" cy="8.5" r="1.3"/>',
  notifications: '<path d="M6 16V11a6 6 0 1 1 12 0v5l2 2H4l2-2Z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
  activity: '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
  live: '<circle cx="12" cy="12" r="3"/><path d="M5.6 5.6a9 9 0 0 0 0 12.8M18.4 5.6a9 9 0 0 1 0 12.8"/>',
  alert: '<path d="M12 4 2.5 20h19L12 4Z"/><path d="M12 10v4"/><circle cx="12" cy="17" r=".9" fill="currentColor"/>',
  sanction: '<path d="m14 4 6 6M12 6l6 6M4 20l7-7M9 9l6 6"/>',
  arrival: '<circle cx="10" cy="8" r="3.5"/><path d="M3.5 20a6.5 6.5 0 0 1 13 0"/><path d="M19 8v6M16 11h6"/>',
  ticket: '<path d="M4 8a2 2 0 0 0 2-2h12a2 2 0 0 0 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 0-2 2H6a2 2 0 0 0-2-2v-2a2 2 0 0 0 0-4V8Z"/>',
  command: '<path d="m5 7 5 5-5 5"/><path d="M12 17h7"/>',
};
function sxIcon(name, cls = 'sx-icon') {
  return `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${SX_ICONS[name] || SX_ICONS.activity}</svg>`;
}
const MODULE_VISUAL = {
  welcome: ['welcome', 'Communauté'], levels: ['levels', 'Progression'],
  economy: ['economy', 'Progression'], automod: ['automod', 'Protection'],
  tickets: ['tickets', 'Assistance'], logs: ['logs', 'Surveillance'],
  roles: ['roles', 'Communauté'], notifications: ['notifications', 'Automatisation'],
};
function moduleCard({ key, title, page, info }, m) {
  const code = moduleStatus(m);
  const sw = MODULE_SWITCH[key];
  const off = code === 'missing' || code === 'inactive';
  const toggle = sw ? (off ? `<button class="btn sm" type="button" data-module="${sw}" data-action="enable">Activer</button>` : `<button class="btn sm ghost" type="button" data-module="${sw}" data-action="disable">Désactiver</button>`) : '';
  const visual = MODULE_VISUAL[key] || ['activity', 'Outil'];
  let line = ''; try { line = info(m) || ''; } catch (_) {}
  return `<article class="module-card sx-module-card" data-sx-module="${esc(key)}" data-sx-status="${esc(code)}">
    <div class="sx-module-heading">
      <span class="sx-module-icon" aria-hidden="true">${sxIcon(visual[0])}</span>
      <div class="sx-module-copy"><span class="sx-module-category">${esc(visual[1])}</span><h3>${esc(title)}</h3></div>
      ${badge(code)}
    </div>
    <p class="info">${esc(line)}</p>
    <div class="toolbar"><button class="btn sm primary" type="button" data-go="${page}">${off ? 'Configurer' : 'Gérer'} <span aria-hidden="true">↗</span></button>${toggle}</div>
  </article>`;
}
/* En-tête de module réutilisé par chaque page : titre + statut + Activer/Désactiver. */
async function moduleHead(key, copy, title) {
  let m = null; try { m = (await diagnostics()).modules?.[key] || null; } catch (_) {}
  const code = moduleStatus(m);
  const sw = MODULE_SWITCH[key];
  const off = code === 'missing' || code === 'inactive';
  const toggle = sw ? (off ? `<button class="btn primary" type="button" data-module="${sw}" data-action="enable">Activer</button>` : `<button class="btn" type="button" data-module="${sw}" data-action="disable">Désactiver</button>`) : '';
  const problem = code === 'error' && m?.detail ? `<div class="notice bad">${esc(m.detail)}</div>` : '';
  return `<section class="card full"><div class="card-head"><div><h2>${esc(title || pageMeta(state.page)[0])}</h2>${copy ? `<p>${esc(copy)}</p>` : ''}</div><div class="toolbar">${badge(code)}${toggle}</div></div>${problem}</section>`;
}

/* ---------- Centre de commande ----------
   Une seule source par chiffre : santé = score de l'assistant (repli : diagnostic),
   modules actifs = les cartes affichées plus bas, activité = /activity (lignes
   réellement enregistrées par SentriX). */
const activityData = (force = false) => cached('activity', () => gget('/activity'), { force, ttl: 30000 });

function relativeTime(ts) {
  const diff = Math.max(0, Math.round(Date.now() / 1000 - Number(ts || 0)));
  if (diff < 60) return 'à l’instant';
  if (diff < 3600) return `il y a ${Math.floor(diff / 60)} min`;
  if (diff < 86400) return `il y a ${Math.floor(diff / 3600)} h`;
  const d = Math.floor(diff / 86400);
  return d === 1 ? 'hier' : `il y a ${d} j`;
}
function healthState(score, bad) {
  if (bad || score < 50) return ['bad', 'Critique'];
  if (score < 80) return ['warn', 'À surveiller'];
  return ['ok', 'Excellent'];
}

function healthRing(score, kind, label) {
  const valid = Number.isFinite(score);
  const value = valid ? Math.max(0, Math.min(100,score)) : 0;
  return `<div class="cc-ring ${valid?kind:''}">
    <div><strong>${valid ? value : '—'}</strong><small> / 100</small><b>${valid ? esc(label) : 'Indisponible'}</b></div>
    <div class="meter" aria-hidden="true"><i style="width:${value}%"></i></div>
  </div>`;
}

const ACTIVITY_SERIES = [
  ['commands', 'Commandes'], ['arrivals', 'Arrivées'], ['automod', 'Blocages AutoMod'],
  ['sanctions', 'Sanctions'], ['tickets', 'Tickets créés'],
];
function activityChart(a) {
  return `<div class="obs-title"><h2>Activité du serveur</h2>
    <div class="obs-range"><button aria-pressed="true" data-days="7">7 j</button><button aria-pressed="false" data-days="14">14 j</button></div></div>
    <div class="obs-metric"><select id="obsMetric" aria-label="Mesure affichée">${ACTIVITY_SERIES.map(([k,l])=>`<option value="${k}">${l}</option>`).join('')}</select>
    <button id="obsTable" title="Afficher les données" aria-label="Afficher les données">${navIcon('table')}</button></div>
    <div id="obsPlot"></div>`;
}
function bindActivityChart(a) {
  const root = $('obsPlot'), metric = $('obsMetric');
  const end = a.generated_at ? a.generated_at*1000 : Date.now();
  const day = (i,opts={day:'numeric',month:'short'}) => new Date(end-i*86400000).toLocaleDateString('fr-FR',opts);
  const unavailable = k => a.unavailable?.includes(k) || !Array.isArray(a.series?.[k]);
  const cell = (k,i) => unavailable(k) ? '—' : number(a.series[k].at(-i-1));
  let days = 7;
  const sum = ys => ys.reduce((n,v)=>n+v,0);
  function paint() {
    const key = metric.value;
    if (unavailable(key)) {
      root.innerHTML = emptyState('Mesure indisponible','Essayez une autre mesure ou actualisez la page.');
      return;
    }
    const all = a.series[key].map(Number), points = all.slice(-days), old = days===7 ? all.slice(-14,-7) : [];
    const total = sum(points), prior = sum(old), pct = prior ? Math.round((total/prior-1)*100) : null;
    const max = Math.max(1,...points,...old);
    const step = Math.pow(10, Math.floor(Math.log10(max/4)));
    const ceiling = Math.max(4,4*Math.ceil(max/4/step)*step);
    const x = i => i*600/(days-1), y = v => 146-v*138/ceiling;
    const curve = values => values.map((v,i)=>{
      if (!i) return `M0 ${y(v)}`;
      const mid = (x(i-1)+x(i))/2;
      return `C${mid} ${y(values[i-1])} ${mid} ${y(v)} ${x(i)} ${y(v)}`;
    }).join(' ');
    const line = curve(points);
    root.innerHTML = `<div class="obs-total"><strong>${number(total)}</strong>
      ${pct !== null ? `<span>${pct>0?'↗ +':pct<0?'↘ ':''}${pct} %</span>` : ''}
      <small>${old.length?'7 jours précédents':'14 derniers jours'}</small></div>
      <div class="cc-chart">
        <div class="scale">${[4,3,2,1,0].map(i=>`<span>${number(i*ceiling/4)}</span>`).join('')}</div>
        <svg viewBox="0 0 600 150" preserveAspectRatio="none" aria-hidden="true">
          <defs><linearGradient id="tint" x2="0" y2="1"><stop stop-color="var(--blue)" stop-opacity=".38"/><stop offset="1" stop-color="var(--blue)" stop-opacity=".01"/></linearGradient></defs>
          ${[0,1,2,3,4].map(i=>`<path d="M0 ${y(i*ceiling/4)}h600" stroke="var(--line2)" stroke-dasharray="3 5"/>`).join('')}
          <path d="${line}V146H0Z" fill="url(#tint)"/>
          ${old.length?`<path d="${curve(old)}" fill="none" stroke="var(--muted)" stroke-width="1.6" stroke-dasharray="5 6" opacity=".8" vector-effect="non-scaling-stroke"/>`:''}
          <path d="${line}" fill="none" stroke="var(--blue)" stroke-width="3" vector-effect="non-scaling-stroke"/>
        </svg>
        ${points.map((v,i)=>`<button class="sample" style="left:${x(i)/6}%;--sample-y:${y(v)/1.5}%;width:${96/(days-1)}%" data-day="${days-1-i}" aria-label="${esc(day(days-1-i))}, ${number(v)}">${days===7 || i%2===1?`<span>${esc(day(days-1-i))}</span>`:''}</button>`).join('')}
        <div class="cc-tooltip hidden" role="status"></div>
      </div>`;
    const tip = root.querySelector('.cc-tooltip');
    for (const b of root.querySelectorAll('.sample')) {
      const i = Number(b.dataset.day);
      b.onmouseenter = b.onfocus = b.onclick = () => {
        tip.innerHTML = `<b>24 h au ${esc(day(i))}</b>${ACTIVITY_SERIES.map(([k,l])=>`<span>${l}<strong>${cell(k,i)}</strong></span>`).join('')}${old.length?`<span>7 jours avant<strong>${cell(key,i+7)}</strong></span>`:''}`;
        tip.classList.remove('hidden');
        tip.style.left = i < days/2 ? '0' : 'auto';
        tip.style.right = i < days/2 ? 'auto' : '0';
      };
      b.onblur = b.onmouseleave = () => tip.classList.add('hidden');
    }
  }
  $('obsTable').onclick = () => openModal({
    title:`Activité sur ${days} jours`,
    body:`<p>Tranches de 24 h se terminant à ${new Date(end).toLocaleTimeString('fr-FR',{hour:'2-digit',minute:'2-digit'})}. Un tiret indique une mesure indisponible.</p>
    <div class="table-wrap"><table><thead><tr><th>Fin</th>${ACTIVITY_SERIES.map(([,l])=>`<th>${l}</th>`).join('')}</tr></thead>
    <tbody>${Array.from({length:days},(_,i)=>`<tr><th scope="row">${esc(day(i))}</th>${ACTIVITY_SERIES.map(([k])=>`<td>${cell(k,i)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`,
    actions:[{label:'Fermer'}],
  });
  const ranges = content().querySelectorAll('[data-days]');
  ranges.forEach(b=>b.onclick=()=>{
    ranges.forEach(x=>x.setAttribute('aria-pressed',String(x===b)));
    days=Number(b.dataset.days); paint();
  });
  metric.onchange = paint;
  paint();
}

const FEED_ICON = { sanction: 'sanction', automod: 'automod', arrival: 'arrival', ticket: 'ticket' };
function feedItem(e) {
  const who = e.member?.name || (e.member?.id ? `Membre ${String(e.member.id).slice(-4)}` : 'Membre');
  const initial = esc(who.slice(0, 1).toUpperCase());
  // Avatar supprimé ou CDN injoignable : l'initiale reprend sa place.
  const avatar = initial + (e.member?.avatar_url ? `<img src="${esc(e.member.avatar_url)}" alt="" loading="lazy">` : '');
  const by = e.actor?.name ? (e.kind === 'arrival' ? ` · invité par ${esc(e.actor.name)}` : ` · par ${esc(e.actor.name)}`) : '';
  return `<li class="cc-event cc-${esc(e.kind)}">
    <span class="cc-avatar">${avatar}<i>${sxIcon(FEED_ICON[e.kind] || 'activity', 'sx-icon sm')}</i></span>
    <div class="cc-event-copy"><b>${esc(e.title)}</b><span>${esc(who)}${by}${e.detail ? ` — ${esc(e.detail)}` : ''}</span></div>
    <time datetime="${new Date(e.at * 1000).toISOString()}" title="${esc(when(e.at))}">${esc(relativeTime(e.at))}</time>
  </li>`;
}

function attentionItems(d, guide) {
  const items = [];
  for (const issue of (guide?.issues || [])) items.push({ page: issue.tab || 'diagnostic', title: issue.title, detail: issue.detail || issue.fix || '', kind: issue.severity === 'error' ? 'bad' : 'warn' });
  for (const [key, mod] of Object.entries(d.modules || {})) {
    const code = moduleStatus(mod);
    if (code !== 'error' && code !== 'partial') continue;
    const ref = OVERVIEW_CARDS.find(x => x.key === key);
    if (ref && !items.some(x => x.page === ref.page)) items.push({ page: ref.page, title: `${ref.title} à compléter`, detail: mod?.detail || 'Configuration incomplète.', kind: code === 'error' ? 'bad' : 'warn' });
  }
  for (const r of (d.invalid_resources || []).slice(0, 4)) items.push({ page: 'diagnostic', title: r.field || r.type || 'Ressource introuvable', detail: r.reason || 'Salon ou rôle supprimé.', kind: 'bad' });
  return items;
}

async function renderOverview() {
  const token = renderToken;
  const [d, guide, activity, live] = await Promise.all([
    diagnostics(), guidanceDiagnostic().catch(() => null),
    activityData().catch(() => null), liveMetrics().catch(() => null),
  ]);
  if (token !== renderToken) return;
  const mods = d.modules || {};
  const g = state.guild?.guild || {};
  const configured = Object.values(mods).some(m => m.configured || m.code === 'active');
  const activeCount = OVERVIEW_CARDS.filter(card => moduleStatus(mods[card.key]) === 'active').length;
  const protections = AUTOMOD.filter(([k]) => Boolean(state.guild?.automod?.[k])).length;
  const score = Number(guide?.score ?? d.score ?? NaN);
  const issues = attentionItems(d, guide).sort((a,b)=>Number(b.kind==='bad')-Number(a.kind==='bad'));
  const [kind, label] = healthState(score, issues.some(x => x.kind === 'bad'));
  const steps = guide?.onboarding || [];
  const done = steps.filter(x=>x.ready).length;
  const stats = [
    ['people','Membres',live?.members ?? g.members],
    ['hash','Salons',g.channels_count],
    ['ticket','Tickets ouverts',live?.open_tickets ?? metrics().open_tickets],
    ['command','Commandes · 24 h',live?.commands_24h],
  ];
  content().innerHTML = `<div class="observatory">
    <section class="cc-hero full" aria-label="Résumé du serveur">
      ${horizon()}
      <h2>${esc(g.name || 'Serveur')}</h2>
      <div class="horizon-stats">${stats.map(([icon,name,value])=>`<div><span>${navIcon(icon)}${name}</span><b>${value==null?'—':number(value)}</b></div>`).join('')}</div>
    </section>
    ${configured ? '' : `<section class="card full cc-welcome"><div class="card-head"><div><h2>Bienvenue dans SentriX</h2><p>Choisissez vos salons et vos premières protections.</p></div><button class="btn primary" type="button" id="startWizard">Commencer</button></div></section>`}
    <section class="card cc-activity">
      ${activity ? activityChart(activity) : emptyState('Activité indisponible', 'Actualisez la page pour réessayer.')}
    </section>
    <section class="card obs-health">
      <div class="obs-title"><h2>État du serveur</h2>${navIcon('automod')}</div>
      ${healthRing(score,kind,label)}
      <div class="obs-issues">
        ${issues.length ? issues.map(x=>`<button data-go="${esc(x.page)}" title="${esc(x.detail)}" class="${x.kind}">${navIcon('alert')}<span>${esc(x.title)}</span>${navIcon('arrow')}</button>`).join('') :
          `<p>${guide ? 'Aucun point à corriger.' : 'Diagnostic incomplet. Actualisez pour réessayer.'}</p>`}
      </div>
      <button class="obs-link" data-go="diagnostic">Diagnostic complet ${navIcon('jump')}</button>
    </section>
    <section class="card cc-feed">
      <div class="obs-title"><h2>Événements récents</h2><select aria-label="Filtrer les événements" id="feedFilter"><option value="">Tous</option><option value="arrival">Arrivées</option><option value="ticket">Tickets</option><option value="automod">AutoMod</option><option value="sanction">Sanctions</option></select></div>
      <div id="obsFeed"></div>
    </section>
    <section class="card obs-checks">
      <div class="obs-title"><h2>Configuration</h2>${navIcon('settings')}</div>
      ${[['security','Protections actives',protections,AUTOMOD.length],['onboarding','Démarrage guidé',done,steps.length],['modules','Modules actifs',activeCount,OVERVIEW_CARDS.length]].map(([key,title,n,max])=>`<button ${key==='modules'?'id="showModules"':`data-go="${key}"`}><span>${title}</span><b>${max?`${n} / ${max}`:'—'}</b>${navIcon('arrow')}</button>`).join('')}
    </section>
    <section class="sx-module-section full" aria-labelledby="sx-modules-title">
      <div class="obs-title"><h2 id="sx-modules-title" tabindex="-1">Modules du serveur</h2><select id="moduleFilter" aria-label="Filtrer les modules"><option value="">Tous</option><option value="active">Actifs</option><option value="other">Autres</option></select></div>
      <div class="module-grid">${OVERVIEW_CARDS.map(card => moduleCard(card, mods[card.key])).join('')}</div>
      <p class="hidden" id="noModules">Aucun module dans cette sélection.</p>
    </section>
  </div>`;
  $('showModules').onclick = () => $('sx-modules-title').focus();
  $('moduleFilter').onchange = e => {
    const value = e.target.value;
    let visible = 0;
    for (const card of content().querySelectorAll('[data-sx-status]')) {
      const shown = !value || (card.dataset.sxStatus==='active') === (value==='active');
      card.classList.toggle('hidden',!shown);
      if (shown) visible++;
    }
    $('noModules').classList.toggle('hidden',visible>0);
  };
  const filterFeed = () => {
    const value = $('feedFilter').value;
    const items = (activity?.feed||[]).filter(x=>!value || value===x.kind);
    $('obsFeed').innerHTML = !activity ? '<p>Fil indisponible.</p>' : items.length ?
      `<ol class="cc-events" tabindex="0" aria-label="Événements récents">${items.map(feedItem).join('')}</ol>` : '<p>Aucun événement correspondant dans le fil récent.</p>';
    $('obsFeed').querySelectorAll('img').forEach(img=>img.onerror=()=>img.remove());
  };
  $('feedFilter').onchange = filterFeed;
  filterFeed();
  bindModuleButtons();
  if (activity) bindActivityChart(activity);
  const w = $('startWizard'); if (w) w.onclick = openWizard;
}

/* ---------- première configuration (assistant) ----------
   Les réponses sont gardées en mémoire et envoyées d'un bloc à la fin. */
const WIZARD_STEPS = [
  { id: 'welcome', title: 'Message de bienvenue', body: () => `<p>Un message envoyé quand quelqu’un rejoint le serveur.</p><div class="fields">${field('Salon', '', settings().welcome_channel, { id: 'wzWelcomeChannel', select: channelOptions(settings().welcome_channel), full: true })}${field('Message', '', settings().welcome_message || 'Bienvenue {user} sur {server} !', { id: 'wzWelcomeMessage', textarea: true, max: 2000, full: true })}</div>`,
    read: a => { const c = $('wzWelcomeChannel').value; if (c) { a.settings.welcome_channel = c; a.settings.welcome_message = $('wzWelcomeMessage').value; a.modules.push('welcome'); } } },
  { id: 'logs', title: 'Logs', body: () => `<p>Le salon où SentriX écrit ce qui se passe (messages supprimés, arrivées, sanctions…).</p><div class="fields">${field('Salon des logs', '', settings().log_channel, { id: 'wzLogChannel', select: channelOptions(settings().log_channel), full: true })}</div>`,
    read: a => { const c = $('wzLogChannel').value; if (c) { a.settings.log_channel = c; a.modules.push('logs'); } } },
  { id: 'staff', title: 'Rôle staff', body: () => `<p>Les membres de ce rôle peuvent utiliser les commandes de modération.</p><div class="fields">${field('Rôle modérateur', '', settings().mod_role, { id: 'wzModRole', select: roleOptions(settings().mod_role), full: true })}</div>`,
    read: a => { const r = $('wzModRole').value; if (r) a.settings.mod_role = r; } },
  { id: 'security', title: 'Sécurité', body: () => `<p>Protections recommandées. Vous pourrez affiner chaque règle plus tard.</p>${['antispam', 'antilink', 'antiinsult'].map(k => { const [, l, c] = AUTOMOD.find(x => x[0] === k); return `<label class="switch-row"><span class="switch-copy"><b>${esc(l)}</b><span>${esc(c)}</span></span><input class="switch" type="checkbox" data-wz-automod="${k}" checked></label>`; }).join('')}`,
    read: a => { document.querySelectorAll('[data-wz-automod]').forEach(el => { a.automod[el.dataset.wzAutomod] = el.checked; }); } },
  { id: 'tickets', title: 'Tickets', body: () => `<p>Les tickets s’ouvrent dans une catégorie dédiée.</p><div class="fields">${field('Catégorie des tickets', '', settings().ticket_category, { id: 'wzTicketCategory', select: channelOptions(settings().ticket_category, 'category', 'Aucune catégorie') })}${field('Salon des logs tickets', '', settings().ticket_log_channel, { id: 'wzTicketLog', select: channelOptions(settings().ticket_log_channel) })}</div>`,
    read: a => { const c = $('wzTicketCategory').value, l = $('wzTicketLog').value; if (c) { a.settings.ticket_category = c; a.modules.push('tickets'); } if (l) a.settings.ticket_log_channel = l; } },
];
async function openWizard() {
  const answers = { settings: {}, automod: {}, modules: [] };
  let i = 0;
  const show = () => {
    const step = WIZARD_STEPS[i], last = i === WIZARD_STEPS.length - 1;
    openModal({
      title: `${i + 1}/${WIZARD_STEPS.length} · ${step.title}`,
      body: step.body(),
      actions: [
        ...(i > 0 ? [{ label: 'Retour', keep: true, onClick: () => { i -= 1; show(); } }] : []),
        { label: 'Passer', keep: true, onClick: () => { if (last) return finish(); i += 1; show(); } },
        { label: last ? 'Terminer' : 'Continuer', kind: 'primary', keep: true, onClick: () => { step.read(answers); if (last) return finish(); i += 1; show(); } },
      ],
    });
  };
  const finish = async () => {
    closeModal();
    const changes = Object.keys(answers.settings).length + Object.keys(answers.automod).length;
    if (!changes) { toast('Aucune modification envoyée.'); return; }
    const ok = await confirmDialog({ title: 'Appliquer cette configuration ?', body: `${plural(changes, 'réglage')} seront enregistrés et ${answers.modules.length ? plural(answers.modules.length, 'module activé', 'modules activés') : 'aucun module activé'}.`, confirm: 'Appliquer' });
    if (!ok) return;
    try {
      await api(guildUrl('/settings'), { method: 'PUT', body: JSON.stringify({ settings: answers.settings, automod: answers.automod, ai: {} }) });
      const failed = [];
      for (const m of new Set(answers.modules)) {
        try { await gpost('/modules', { module: m, action: 'enable' }); }
        catch { failed.push(pageMeta(m)[0]); }
      }
      if (failed.length) toast(`Réglages enregistrés. Activation à vérifier pour ${failed.join(', ')}.`, true);
      else toast('Configuration appliquée.');
      invalidate('guidance-v56','security-overview');
      await reloadGuild();
      await render();
    } catch (e) { toast(e.message, true); }
  };
  show();
}
