const lineIcons = {
  overview:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  onboarding:'M5 22V3m0 1q4-3 8 0t8 0v10q-4 3-8 0t-8 0',
  access:'M14 14a6 6 0 1 0-4-4l-7 7v4h4v-3h3zM16 8h.1',
  games:'M6 6h12q3 0 4 11 0 4-6-1H8q-6 5-6 1Q3 6 6 6zm2 3v4m-2-2h4m5 1h.1m3-2h.1',
  music:'M9 17V5l12-2v12M9 17a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0M21 15a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0',
  automation:'M14 2 4 14h7l-1 8 10-13h-7z',
  embeds:'m3 7 6 5-6 5m18-10-6 5 6 5',
  ai:'M10 3Q9 11 2 12q7 1 8 9 1-8 8-9-7-1-8-9Zm9-1v6m-3-3h6',
  settings:'M3 7h3m5 0h10M3 17h10m5 0h3M11 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0M18 17a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0',
  backups:'M4 10a8.5 8.5 0 1 1 2 8M4 4v6h6m2-3v6l4 2',
  feedback:'M4 4h16v13H9l-5 4zm4 5h8m-8 4h5',
  invites:'M3 21v-2q0-5 7-5t7 5v2M14 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0m3 4h6m-3-3v6',
  profile:'M3 21q0-7 9-7t9 7M16 7a4 4 0 1 0-8 0 4 4 0 0 0 8 0',
  servers:'M3 4h18v6H3zm0 10h18v6H3zM7 7h1m-1 10h1',
  pin:'m8 3 10 0-1 9 3 3H4l3-3 1-9m4 12v7',
  arrow:'m9 6 6 6-6 6',
  jump:'M5 12h14m-6-6 6 6-6 6',
  table:'M3 4h18v16H3zm0 5h18M3 14h18M10 9v11',
  hash:'M10 3 6 21M18 3l-4 18M4 9h17M3 15h17',
  people:'M2 20q0-6 7-6t7 6M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0m3-4a4 4 0 0 1 0 8m2 3q4 1 4 6',
};
for (const [k,d] of Object.entries(lineIcons)) SX_ICONS[k] = `<path d="${d}"/>`;
const navIcon = page => sxIcon(({preferences:'settings',diagnostic:'activity',security:'automod',moderation:'sanction',botservers:'servers'})[page] || page);
const pinKey = () => `sentrix:pins:${state.user?.id}:${state.guildId}`;
const canPin = page => page !== 'overview' && NAV_SERVER.some(([,rows])=>rows.some(([key])=>key===page));
function pinnedPages() {
  try {
    const pages = JSON.parse(localStorage.getItem(pinKey()) || '[]');
    return [...new Set(pages.filter(canPin))].slice(0,5);
  } catch { return []; }
}
function updatePin() {
  const button = $('pinPage'), on = pinnedPages().includes(state.page);
  button.setAttribute('aria-pressed',String(on));
  button.title = on ? 'Détacher du menu' : 'Épingler au menu';
  button.setAttribute('aria-label',button.title);
  button.innerHTML = navIcon('pin');
}
$('pinPage').onclick = () => {
  const list = pinnedPages(), page = state.page;
  if (!canPin(page)) return;
  if (!list.includes(page) && list.length === 5) return toast('Détachez d’abord une des cinq pages épinglées.',true);
  const next = list.includes(page) ? list.filter(p=>p!==page) : [...list,page];
  try { localStorage.setItem(pinKey(),JSON.stringify(next)); }
  catch { return toast('Le stockage local est indisponible.',true); }
  renderNav();
  toast(next.includes(page) ? 'Page épinglée sur cet appareil.' : 'Page détachée.');
};
$('quickLaunch').innerHTML = navIcon('automation')+' Actions rapides';
$('quickLaunch').onclick = () => {
  const actions = [
    ['embeds','Composer une annonce'], ['moderation','Rechercher un membre'],
    ['security','Régler les protections'], ['tickets','Créer un panneau de tickets'],
    ['backups','Sauvegarder la configuration'], ['welcome','Préparer un message de bienvenue'],
  ];
  openModal({ title:'Actions rapides', body:`<div class="jump-list">${actions.map(([key,label])=>
    `<button type="button" data-jump="${key}">${navIcon(key)}${label}${navIcon('jump')}</button>`).join('')}</div>`,
    onOpen: () => $('modalBody').querySelectorAll('[data-jump]').forEach(button=>button.onclick=()=>{
      closeModal(); go(button.dataset.jump);
    }),
  });
};
