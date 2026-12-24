/* ---------- pages des modules (contenu repris tel quel au lot 1, refondu lot par lot) ---------- */
function messagePreviewBlock(key, fallback) {
  return `<div class="field full"><div class="label-row"><span class="label">Aperçu</span></div><div data-preview-for="${esc(key)}" data-fallback="${esc(fallback || '')}">${discordMessage({ content: fallback })}</div></div>`;
}
function bindPreviews(root = content()) {
  root.querySelectorAll('[data-preview-for]').forEach(box => {
    const src = root.querySelector(`[data-setting="${box.dataset.previewFor}"]`);
    if (!src) return;
    const paint = () => { box.innerHTML = discordMessage({ content: src.value || box.dataset.fallback }); };
    src.addEventListener('input', paint); paint();
  });
}

/* Accueil & Départs — même moteur que le bouton « Bienvenue » de /setup :
   guild_config (salon, message, image) + welcome_presentation_v2 (type, titre, avatar, compteur). */
const welcomePresentation = (force = false) => cached('welcome', () => gget('/welcome'), { force });
const GOODBYE_DEFAULT = 'Au revoir **{username}**. Merci d’avoir fait partie de **{server}**.';
const EVENT_BACKGROUND_CHOICES = [
  ['preset:sentrix', 'SentriX'],
  ['preset:dark', 'Sombre'],
  ['preset:gray', 'Gris Discord'],
  ['preset:light', 'Clair'],
  ['preset:custom', 'Votre image'],
];
function eventBackgroundPreset(value) {
  return EVENT_BACKGROUND_CHOICES.some(([key]) => key === String(value || '')) ? String(value) : 'preset:sentrix';
}
function eventBackgroundOptions(value) {
  const current = eventBackgroundPreset(value);
  return EVENT_BACKGROUND_CHOICES.map(([key, label]) =>
    `<option value="${esc(key)}" ${key === current ? 'selected' : ''}>${esc(label)}</option>`
  ).join('');
}

/* Le navigateur réduit l'image avant l'envoi : rapide, et jamais au-dessus de la limite du serveur. */
async function resizeBackground(file) {
  const bitmap = await createImageBitmap(file).catch(() => { throw new Error('Ce fichier n’est pas une image lisible.'); });
  const canvas = document.createElement('canvas'); canvas.width = 1200; canvas.height = 525;
  const scale = Math.max(1200 / bitmap.width, 525 / bitmap.height);
  const w = bitmap.width * scale, h = bitmap.height * scale;
  canvas.getContext('2d').drawImage(bitmap, (1200 - w) / 2, (525 - h) / 2, w, h);
  for (const quality of [.88, .7, .5]) {
    const blob = await new Promise(done => canvas.toBlob(done, 'image/jpeg', quality));
    if (blob && blob.size < 480 * 1024) return blob;
  }
  throw new Error('Cette image est trop lourde.');
}
function backgroundField(kind, value) {
  const key = `${kind}_image_url`;
  return `${field('Fond de la carte', key, eventBackgroundPreset(value), { select: eventBackgroundOptions(value), full: true })}<div class="field full"><span class="label">Votre image</span><label class="btn file-btn" for="backgroundFile">Envoyer une image</label><input class="visually-hidden" id="backgroundFile" type="file" accept="image/png,image/jpeg,image/webp,image/gif"><small>Idéal : 1200 × 525. L’image est enregistrée dès que vous la choisissez.</small></div>`;
}
function bindBackground(kind) {
  const input = $('backgroundFile'); if (!input) return;
  input.onchange = async () => {
    if (!input.files[0]) return;
    const guildId = state.guildId;
    input.disabled = true;
    try {
      const r = await api(guildUrl(`/welcome/background/${kind}`), { method: 'POST', body: await resizeBackground(input.files[0]), headers: { 'Content-Type': 'image/jpeg' } });
      // L'administrateur a pu changer de serveur pendant l'envoi : ne pas toucher à l'autre.
      if (state.guildId !== guildId) return toast(r.message);
      settings()[`${kind}_image_url`] = 'preset:custom';
      delete state.dirty.settings[`${kind}_image_url`];
      cardStamp = Date.now(); toast(r.message); if (input.isConnected) await render();
    } catch (e) { toast(e.message, true); input.disabled = false; }
  };
}
/* L'aperçu est la vraie carte, dessinée par le bot. ``v`` force le rechargement après un envoi. */
let cardStamp = Date.now();
function cardUrl(kind, pres) {
  const checked = key => content().querySelector(`[data-welcome="${key}"]`)?.checked ?? pres[key];
  const fond = content().querySelector(`[data-setting="${kind}_image_url"]`)?.value || 'preset:sentrix';
  return guildUrl(`/welcome/card/${kind}?fond=${encodeURIComponent(fond)}&avatar=${checked('show_avatar') ? 1 : 0}&compteur=${checked('show_member_count') ? 1 : 0}&v=${cardStamp}`);
}
function messageTypeSwitch(mode, key = 'mode') {
  return `<div class="field full"><span class="label">Type de message</span><div class="seg" role="radiogroup" aria-label="Type de message" data-mode-key="${esc(key)}"><button type="button" role="radio" aria-checked="${mode !== 'embed'}" data-mode="text" class="${mode !== 'embed' ? 'active' : ''}">Message texte</button><button type="button" role="radio" aria-checked="${mode === 'embed'}" data-mode="embed" class="${mode === 'embed' ? 'active' : ''}">Carte</button></div><small>${mode === 'embed' ? 'Votre message, puis une image avec l’avatar et le nom.' : 'Un message texte, comme un membre l’écrirait.'}</small></div>`;
}
function layoutComposer(id) {
  const block = $(id)?.closest('.field');
  if (!block) return;
  const editor = block.closest('.card'), grid = editor.parentElement;
  grid.classList.add('composer');
  editor.classList.add('compose-fields');
  const panel = document.createElement('aside');
  panel.className = 'card compose-preview';
  panel.append(block);
  const actions = editor.querySelector(':scope > .toolbar');
  if (actions) panel.append(actions);
  editor.after(panel);
}
async function renderWelcome() {
  const s = settings();
  const sv = key => (key in state.dirty.settings ? state.dirty.settings[key] : s[key]);  // brouillon non enregistré conservé au redessin
  let pres = { title: 'Bienvenue sur {server}', show_avatar: true, show_member_count: true, mode: 'embed', default_text: 'Bienvenue {member} !' };
  try { pres = { ...pres, ...(await welcomePresentation()) }; } catch (_) {}
  const draft = state.dirty.welcome || {};
  const goodbyeMode = draft.goodbye_mode || pres.goodbye_mode || 'embed';
  if (state.sub === 'departs') {
    const embedMode = goodbyeMode === 'embed';
    content().innerHTML = `<div class="grid">${await moduleHead('goodbye', 'Message envoyé quand un membre quitte le serveur.', 'Départs')}${card('', '', `<div class="fields">${channelField('Salon des départs', 'goodbye_channel', sv('goodbye_channel'), { full: true, embed: false, attach: embedMode, hint: 'Le message de départ est envoyé dans ce salon.' })}${messageTypeSwitch(goodbyeMode, 'goodbye_mode')}<div class="field full"><div class="label-row"><label for="f-goodbye_message">Message</label><span class="counter"></span>${variablesButton('f-goodbye_message')}</div><textarea id="f-goodbye_message" data-setting="goodbye_message" maxlength="1000" rows="4" placeholder="${esc(GOODBYE_DEFAULT)}">${esc(sv('goodbye_message') || GOODBYE_DEFAULT)}</textarea></div>${previewBlock('goodbyePreview')}</div>`, 'full')}${embedMode ? advanced(card('Carte', 'Choisissez un fond, ou envoyez votre image.', `<div class="fields">${backgroundField('goodbye', sv('goodbye_image_url'))}</div><label class="switch-row"><span class="switch-copy"><b>Afficher l’avatar du membre</b><span>Au centre de la carte.</span></span><input class="switch" data-welcome="show_avatar" type="checkbox" ${(draft.show_avatar ?? pres.show_avatar) ? 'checked' : ''}></label>`)) : ''}</div>`;
    bindEditable(); bindModuleButtons(); bindVariables(); bindChannelWarnings(); bindModeSwitch();
    layoutComposer('goodbyePreview'); bindBackground('goodbye');
    bindPreview(content(), 'goodbyePreview', () => {
      const text = $('f-goodbye_message').value || GOODBYE_DEFAULT;
      return { content: `{member}\n${text}`, image: embedMode ? cardUrl('goodbye', pres) : '' };
    });
    return;
  }
  const mode = draft.mode || pres.mode || 'embed';
  const embedMode = mode === 'embed';
  const channelChosen = Boolean(sv('welcome_channel') && channelName(sv('welcome_channel')));
  content().innerHTML = `<div class="grid">${await moduleHead('welcome', 'Message envoyé quand un membre arrive.', 'Bienvenue')}${card('', '', `<div class="fields">${channelField('Salon de bienvenue', 'welcome_channel', sv('welcome_channel'), { full: true, embed: false, attach: embedMode, hint: 'Le message est envoyé dans ce salon, avec une mention du nouveau membre.' })}${messageTypeSwitch(mode)}${embedMode ? `<div class="field full"><div class="label-row"><label for="f-welcome-title">Titre</label>${variablesButton('f-welcome-title')}</div><input id="f-welcome-title" data-welcome="title" maxlength="256" value="${esc(draft.title ?? (pres.title === pres.default_title ? '' : pres.title) ?? '')}" placeholder="Facultatif, en gras au-dessus du message"></div>` : ''}<div class="field full"><div class="label-row"><label for="f-welcome_message">Message</label><span class="counter"></span>${variablesButton('f-welcome_message')}</div><textarea id="f-welcome_message" data-setting="welcome_message" maxlength="2000" rows="4" placeholder="${esc(embedMode ? pres.card_text[1] : pres.default_text)}">${esc(embedMode && sv('welcome_message') === pres.default_text ? '' : sv('welcome_message') || (embedMode ? '' : pres.default_text))}</textarea></div>${previewBlock('welcomePreview')}</div><div class="toolbar"><button class="btn" type="button" id="welcomeTest" ${channelChosen ? '' : 'disabled'}>Envoyer un message test</button><small id="welcomeTestHint">${channelChosen ? `Envoyé dans ${esc(channelName(sv('welcome_channel')))}, visible de tous mais sans mention.` : 'Choisissez un salon et enregistrez pour pouvoir tester.'}</small></div>`, 'full')}${embedMode ? advanced(card('Carte', 'Choisissez un fond, ou envoyez votre image.', `<div class="fields">${backgroundField('welcome', sv('welcome_image_url'))}</div><label class="switch-row"><span class="switch-copy"><b>Afficher l’avatar du membre</b><span>Au centre de la carte.</span></span><input class="switch" data-welcome="show_avatar" type="checkbox" ${(draft.show_avatar ?? pres.show_avatar) ? 'checked' : ''}></label><label class="switch-row"><span class="switch-copy"><b>Afficher le nombre de membres</b><span>« Membre n°… » sur la carte.</span></span><input class="switch" data-welcome="show_member_count" type="checkbox" ${(draft.show_member_count ?? pres.show_member_count) ? 'checked' : ''}></label>`)) : ''}</div>`;
  bindEditable(); bindModuleButtons(); bindVariables(); bindChannelWarnings(); bindModeSwitch();
  const compute = () => {
    const raw = $('f-welcome_message').value || pres.default_text || '';
    const text = raw.replace(/\{(?:member|membre|mention|user)\}/gi, '{username}');
    if (!embedMode) return { content: '{member}\n' + text };
    const title = $('f-welcome-title').value.trim();
    const titled = title && title !== pres.default_title ? `**${title}**\n` : '';
    const count = content().querySelector('[data-welcome="show_member_count"]')?.checked ?? pres.show_member_count;
    const body = raw === pres.default_text
      ? pres.card_text[count ? 1 : 0]
      : /\{(?:member|membre|mention|user)\}/i.test(raw) ? raw : `{member}\n${raw}`;
    return { content: titled + body, image: cardUrl('welcome', pres) };
  };
  layoutComposer('welcomePreview'); bindBackground('welcome');
  bindPreview(content(), 'welcomePreview', compute);
  $('welcomeTest').onclick = async () => {
    if (hasDirty()) return toast('Enregistrez d’abord vos modifications, puis relancez le test.', true);
    if (!(await confirmDialog({ title: 'Envoyer un message test ?', body: `Le message de bienvenue sera envoyé dans ${channelName(sv('welcome_channel'))}, sans mentionner personne.`, confirm: 'Envoyer' }))) return;
    const b = $('welcomeTest'); b.disabled = true;
    try { const r = await gpost('/welcome/test', {}); toast(r.message || 'Message test envoyé.'); } catch (e) { toast(e.message, true); } finally { b.disabled = false; }
  };
}
/* Le type (simple / embed) change la forme du formulaire : on mémorise le brouillon puis on
   redessine la page ; l'enregistrement passe par la barre comme les autres champs. */
function bindModeSwitch(root = content()) {
  root.querySelectorAll('[data-mode]').forEach(b => b.onclick = async () => {
    if (b.classList.contains('active')) return;

    markDirty('welcome', b.closest('[data-mode-key]')?.dataset.modeKey || 'mode', b.dataset.mode);
    await render();
  });
}


/* SentriX MultiPicker V2 — navigation claire pour roles et salons Discord.
   Le <select multiple> reste la source de vérité utilisée par /security/filter-policies.
   Aucune exemption n'est enregistrée tant que l'utilisateur n'a pas cliqué Enregistrer. */
function mountSecurityMultiPicker(id, kind) {
  const select = $(id);
  if (!select || !select.multiple || select.dataset.sxPickerMounted) return;
  const options = Array.from(select.options).filter(option => !option.disabled && option.value);
  const role = kind === 'roles';
  const term = role ? 'rôle' : 'salon';
  const pluralTerm = role ? 'rôles' : 'salons';
  const prefix = role ? '@' : '#';
  select.dataset.sxPickerMounted = '1';
  select.classList.add('sx-picker-native');
  select.tabIndex = -1;
  select.setAttribute('aria-hidden', 'true');

  const root = document.createElement('div');
  root.className = 'sx-multi-picker';
  root.setAttribute('role', 'group');
  root.setAttribute('aria-label', role ? 'Choisir les rôles autorisés' : 'Choisir les salons stricts');

  const top = document.createElement('div');
  top.className = 'sx-picker-top';
  const count = document.createElement('span');
  count.className = 'sx-picker-count';
  count.setAttribute('aria-live', 'polite');
  const editState = document.createElement('span');
  editState.className = 'sx-picker-edited';
  editState.textContent = 'À enregistrer';
  editState.hidden = true;
  top.append(count, editState);

  const chips = document.createElement('div');
  chips.className = 'sx-picker-chips';
  chips.setAttribute('aria-label', role ? 'Rôles sélectionnés' : 'Salons sélectionnés');

  const details = document.createElement('details');
  details.className = 'sx-picker-details';
  const summary = document.createElement('summary');
  summary.textContent = role ? 'Choisir les rôles' : 'Choisir les salons';
  const inside = document.createElement('div');
  inside.className = 'sx-picker-inside';
  const search = document.createElement('input');
  search.type = 'search';
  search.autocomplete = 'off';
  search.className = 'sx-picker-search';
  search.setAttribute('aria-label', role ? 'Rechercher un rôle' : 'Rechercher un salon');
  search.placeholder = role ? 'Rechercher un rôle…' : 'Rechercher un salon…';

  const list = document.createElement('div');
  list.className = 'sx-picker-options';
  list.setAttribute('role', 'group');
  list.setAttribute('aria-label', role ? 'Rôles disponibles' : 'Salons disponibles');

  const rows = [];
  const itemByValue = new Map();
  options.forEach(option => {
    const label = document.createElement('label');
    label.className = 'sx-picker-option';
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.checked = option.selected;
    checkbox.value = option.value;
    const name = document.createElement('span');
    name.textContent = option.textContent.trim();
    label.append(checkbox, name);
    list.append(label);
    const entry = { option, checkbox, label, name: name.textContent };
    rows.push(entry);
    itemByValue.set(option.value, entry);
    checkbox.addEventListener('change', () => {
      option.selected = checkbox.checked;
      select.dispatchEvent(new Event('change', { bubbles: true }));
      refresh(true);
    });
  });

  const empty = document.createElement('p');
  empty.className = 'sx-picker-empty';
  empty.setAttribute('role', 'status');
  empty.hidden = true;
  inside.append(search, list, empty);
  details.append(summary, inside);
  root.append(top, chips, details);
  select.insertAdjacentElement('afterend', root);

  const normalized = value => String(value || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLocaleLowerCase('fr');
  const filter = () => {
    const query = normalized(search.value.trim());
    let visible = 0;
    rows.forEach(item => {
      const show = !query || normalized(item.name).includes(query);
      item.label.hidden = !show;
      if (show) visible += 1;
    });
    empty.hidden = visible !== 0;
    if (!visible) empty.textContent = options.length
      ? 'Aucun résultat. Essayez un autre nom.'
      : 'Aucun ' + term + ' disponible sur ce serveur.';
  };
  const refresh = (edited) => {
    const selected = options.filter(option => option.selected);
    count.textContent = selected.length === 0
      ? 'Aucun ' + term + ' sélectionné'
      : selected.length + ' ' + (selected.length === 1 ? term : pluralTerm) + ' sélectionné' + (selected.length > 1 ? 's' : '');
    if (edited) editState.hidden = false;
    chips.replaceChildren();
    if (!selected.length) {
      const note = document.createElement('span');
      note.className = 'sx-picker-placeholder';
      note.textContent = 'Aucune exception enregistrée pour cette sélection.';
      chips.append(note);
    } else {
      selected.forEach(option => {
        const item = itemByValue.get(option.value);
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'sx-picker-chip';
        chip.textContent = (item ? item.name : prefix + option.textContent.trim()) + ' ×';
        chip.setAttribute('aria-label', 'Retirer ' + option.textContent.trim());
        chip.addEventListener('click', () => {
          option.selected = false;
          if (item) item.checkbox.checked = false;
          select.dispatchEvent(new Event('change', { bubbles: true }));
          refresh(true);
        });
        chips.append(chip);
      });
    }
  };
  search.addEventListener('input', filter);
  details.addEventListener('toggle', () => {
    if (details.open) search.focus({ preventScroll: true });
  });
  filter();
  refresh(false);
}
/* fin SentriX MultiPicker V2 */

/* Sécurité : protections / vérification / sanctions */
const securityOverview = (force = false) => cached('security-overview', () => gget('/security/overview'), { force, ttl: 15000 });
const forbiddenWordsData = (force = false) => cached('forbidden-words', () => gget('/forbidden-words'), { force, ttl: 5000 });

async function renderSecurity() {
  if (state.sub === 'verification') return renderVerification();
  if (state.sub === 'sanctions') return renderSanctions();

  const a = state.guild?.automod || {}, s = settings();
  const token = renderToken;
  const isIncident = state.sub === 'incidents', isWords = state.sub === 'mots';
  const [forbidden,d,sec,policyBundle] = await Promise.all([
    isWords ? forbiddenWordsData() : {words:[]},
    diagnostics().catch(()=>null),
    securityOverview().catch(()=>null),
    isIncident || isWords ? { filters:{} } : gget('/security/filter-policies'),
  ]);
  if (token !== renderToken) return;
  const forbiddenWords = Array.isArray(forbidden?.words) ? forbidden.words : [];
  const securityProtectionOrder = [
    'antispam', 'antilink', 'antilink_strict', 'antiinvite', 'antimention',
    'anticaps', 'antiemoji', 'antiscam', 'antiinsult',
    'antiraid', 'antibot', 'antiaccount', 'join_gate', 'risk_engine',
    'antinuke', 'security_vanity', 'security_prune', 'security_permissions',
    'escalation'
  ];
  const securityPolicies = policyBundle?.filters || {};
  const requestedPolicyKey = String(state.securityPolicyFilter || 'antispam');
  const policyKey = securityPolicies[requestedPolicyKey]
    ? requestedPolicyKey
    : securityProtectionOrder.find(key => securityPolicies[key]) || 'antispam';
  state.securityPolicyFilter = policyKey;
  const policy = securityPolicies[policyKey] || {
    key: policyKey,
    label: 'Protection',
    group: 'Sécurité',
    description: 'Protection SentriX.',
    supports_policy: false,
    enabled: Boolean(a[policyKey]),
    role_ids: [],
    member_ids: [],
    member_labels: {},
    strict_channel_ids: [],
  };
  const selectedSecurityMembers = new Map(
    (policy.member_ids || []).map(id => [
      String(id),
      String((policy.member_labels || {})[String(id)] || ('Membre ' + id))
    ])
  );
  const policyRoleIds = new Set((policy.role_ids || []).map(String));
  const policyStrictChannelIds = new Set((policy.strict_channel_ids || []).map(String));
  const policyFilterOptions = securityProtectionOrder
    .filter(key => securityPolicies[key] || key === policyKey)
    .map(key => {
      const item = securityPolicies[key] || { label: key, group: 'Sécurité' };
      return `<option value="${esc(key)}" ${key === policyKey ? 'selected' : ''}>${esc(item.group || 'Sécurité')} · ${esc(item.label || key)}</option>`;
    })
    .join('');
  const securityCatalogGroups = ['Messages', 'Arrivées', 'Serveur', 'Réponse'];
  const securityCatalogHtml = securityCatalogGroups.map(group => {
    const items = securityProtectionOrder
      .map(key => securityPolicies[key])
      .filter(item => item && item.group === group);
    if (!items.length) return '';
    return `<section><h3>${esc(group)}</h3>${items.map(item => `
      <button type="button" class="rule" data-security-config="${esc(item.key)}"
        aria-pressed="${item.key===policyKey}" title="${esc(item.description)}">
        <span>${esc(item.label)}</span><small class="${item.enabled?'enabled':''}">${item.enabled?'Actif':'Inactif'}</small>${navIcon('arrow')}
      </button>`).join('')}</section>`;
  }).join('');
  const policyRoleOptions = roles()
    .filter(r => String(r.id) !== String(state.guildId))
    .map(r => `<option value="${esc(r.id)}" ${policyRoleIds.has(String(r.id)) ? 'selected' : ''}>@${esc(r.name)}</option>`)
    .join('');
  const policyChannelOptions = channels('text')
    .map(ch => `<option value="${esc(ch.id)}" ${policyStrictChannelIds.has(String(ch.id)) ? 'selected' : ''}>#${esc(ch.name)}</option>`)
    .join('');
  const missing = (sec?.permissions || d?.permissions || []).filter(p => !p.granted);
  const risk = sec?.risk || { score: 0, protection_score: 100, level: 'inconnu' };
  const coverage = sec?.coverage || { active: AUTOMOD.filter(([k]) => Boolean(a[k])).length, total: AUTOMOD.length };
  const panic = sec?.panic || { active: false, owner_controls: false };
  const scenarios = sec?.scenarios || [];
  const timeline = sec?.timeline || [];

  const riskBadge = risk.score >= 55 ? 'bad' : risk.score >= 25 ? 'warn' : 'ok';
  const riskLabel = risk.level === 'eleve' ? 'Élevé' : risk.level === 'moyen' ? 'Moyen' : risk.level === 'faible' ? 'Faible' : 'Inconnu';
  const simulationRows = scenarios.length ? scenarios.map(x => {
    const cls = x.result === 'bloque' ? 'ok' : x.result === 'detecte_sans_action' ? 'warn' : 'bad';
    const label = x.result === 'bloque' ? 'Bloqué' : x.result === 'detecte_sans_action' ? 'Détecté, action limitée' : 'Non couvert';
    const detail = x.missing_permissions?.length
      ? `Permission manquante : ${x.missing_permissions.join(', ')}`
      : x.detected ? `Protection ${x.filter} active.` : `Protection ${x.filter} désactivée.`;
    return `<div class="row"><div class="row-main"><b>${esc(x.label)}</b><small>${esc(detail)}</small></div><span class="badge ${cls}">${esc(label)}</span></div>`;
  }).join('') : emptyState('Simulation indisponible', 'La configuration actuelle n’a pas pu être évaluée.');

  const timelineRows = timeline.length ? timeline.map(item => `<div class="row">
    <div class="row-main">
      <b>${esc(item.label || item.type || 'Événement sécurité')}</b>
      <small>${esc(item.detail || 'Aucun détail')}${item.actor_id ? ' · acteur ' + esc(item.actor_id) : ''}${item.created_at ? ' · ' + esc(when(item.created_at)) : ''}</small>
    </div>
    <span class="badge ${item.source === 'incident' || item.type === 'panic_on' ? 'bad' : item.source === 'automod' ? 'blue' : ''}">${esc(item.source || 'security')}</span>
  </div>`).join('') : emptyState('Aucun incident récent', 'Les interceptions et incidents de sécurité apparaîtront ici.');

  content().innerHTML = `<div class="grid">
    ${isIncident ? `
    ${!sec ? '<div class="notice warn full">État de sécurité indisponible. Actualisez pour réessayer.</div>' : `
    <section class="card full">
      <div class="card-head">
        <div><h2>Posture de sécurité</h2><p>État réel des protections, permissions et incidents récents.</p></div>
        <div class="toolbar"><span class="badge ${riskBadge}">Risque ${esc(riskLabel)}</span><button class="btn sm ghost" type="button" id="securityRefresh">Actualiser</button></div>
      </div>
      <div class="kpis" style="margin-top:14px">
        <div class="kpi"><small>Risque</small><b>${number(risk.score)}/100</b><span>Plus bas = mieux</span></div>
        <div class="kpi"><small>Protection</small><b>${number(risk.protection_score)}/100</b><span>Score défensif</span></div>
        <div class="kpi"><small>Modules actifs</small><b>${number(coverage.active)}/${number(coverage.total)}</b><span>AutoMod / sécurité</span></div>
        <div class="kpi"><small>Événements · 24 h</small><b>${number(sec?.events_24h || 0)}</b><span>${number(sec?.severe_incidents_24h || 0)} incident(s) critique(s)</span></div>
      </div>
    </section>

    <section class="card full">
      <div class="card-head">
        <div><h2>Réponse d’urgence</h2><p>Le mode urgence active les protections recommandées et verrouille l’écriture @everyone avec une sauvegarde restaurable.</p></div>
        <span class="badge ${panic.active ? 'bad' : 'ok'}">${panic.active ? 'URGENCE ACTIVE' : 'URGENCE INACTIVE'}</span>
      </div>
      <div class="toolbar" style="margin-top:12px">
        <button class="btn ${panic.active ? '' : 'danger'}" type="button" id="securityPanic" ${panic.owner_controls ? '' : 'disabled'}>${panic.active ? 'Restaurer le serveur' : 'Activer PANIC'}</button>
        ${panic.active && panic.created_at ? `<small>Actif depuis ${esc(when(panic.created_at))}${panic.created_by ? ' · par ' + esc(panic.created_by) : ''}</small>` : ''}
        ${!panic.owner_controls ? '<small>Réservé au propriétaire du serveur ou du bot.</small>' : ''}
      </div>
    </section>

    <section class="card">
      <div class="card-head"><div><h2>Simulation / dry-run</h2><p>Aucune action Discord n’est exécutée : aperçu de ce que SentriX détecterait et pourrait bloquer maintenant.</p></div><span class="badge blue">Lecture seule</span></div>
      <div class="list" style="margin-top:12px">${simulationRows}</div>
    </section>

    <section class="card">
      <div class="card-head"><div><h2>Timeline sécurité</h2><p>Incidents graves, mode urgence, pièces dangereuses et actions automatiques récentes.</p></div><span class="badge">${plural(timeline.length, 'événement')}</span></div>
      <div class="list compact" style="margin-top:12px">${timelineRows}</div>
    </section>

    `}
    ${missing.length ? `<div class="notice warn full">SentriX n’a pas toutes les permissions nécessaires : ${esc(missing.map(p => p.name).join(', '))}. Certaines protections peuvent détecter un risque sans pouvoir agir.</div>` : ''}

    <section class="card full">
      <div class="card-head"><div><h2>Vocal et partage d’écran</h2><p>Limites réelles de Discord, sans promesse trompeuse.</p></div><span class="badge warn">Information</span></div>
      <div class="list compact" style="margin-top:12px">
        <div class="row"><div class="row-main"><b>Un salon vocal par serveur</b><small>Une même instance de SentriX ne peut être connectée qu’à un salon vocal à la fois dans un serveur. Elle peut toutefois être connectée simultanément dans plusieurs serveurs.</small></div></div>
        <div class="row"><div class="row-main"><b>Analyse de la voix non activée</b><small>La bibliothèque actuelle n’offre pas de réception audio officiellement prise en charge. Aucun son n’est enregistré ni transcrit. Une future version exigerait consentement visible, salon choisi, durée de conservation et recours.</small></div></div>
        <div class="row"><div class="row-main"><b>Streams non analysables</b><small>Discord fournit l’état « en stream » ou « caméra active », mais pas les images du partage d’écran via l’API bot publique. SentriX ne promet donc aucune modération du contenu vidéo.</small></div></div>
      </div>
    </section>

    ` : isWords ? `
    <section class="card full">
      <div class="card-head">
        <div><h2>Mots interdits</h2><p>Ajoutez les mots ou expressions que SentriX doit censurer immédiatement.</p></div>
        <span class="badge">${forbiddenWords.length} configuré(s)</span>
      </div>
      <div class="fields" style="margin-top:12px">
        <div class="field full">
          <label for="forbiddenWordInput">Nouveau mot ou expression</label>
          <input id="forbiddenWordInput" maxlength="80" placeholder="Ex. mot à censurer">
        </div>
      </div>
      <div class="toolbar">
        <button class="btn primary" type="button" id="forbiddenWordAdd">Ajouter aux mots interdits</button>
      </div>
      <div class="list" style="margin-top:14px">
        ${forbiddenWords.length ? forbiddenWords.map(word => `<div class="row"><div class="row-main"><b>${esc(word)}</b><small>Le message sera censuré et l’auteur averti.</small></div><button class="btn sm danger" type="button" data-forbidden-remove="${esc(word)}">Retirer</button></div>`).join('') : emptyState('Aucun mot interdit', 'Ajoutez un mot ci-dessus.')}
      </div>
    </section>

    ` : `
    ${panic.active ? '<button class="btn danger full" data-go="security" data-go-sub="incidents">Urgence en cours · Voir les options de restauration</button>' : ''}
    ${await moduleHead('automod', `${number(coverage.active)} protections actives sur ${number(coverage.total)}`, 'Centre de sécurité')}
    <div class="rule-layout full">
      <aside class="card rule-index">
        <input type="search" class="input" placeholder="Rechercher une protection…" id="ruleSearch" aria-label="Rechercher une protection">
        <div class="rule-list">${securityCatalogHtml}</div>
        <p id="noRule" class="hidden">Aucune protection trouvée.</p>
      </aside>
    <section class="card rule-editor" tabindex="-1">
      <div class="card-head">
        <div>
          <h2>${esc(policy.label || 'Protection')}</h2>
          <p>${esc(policy.description || 'Configuration de la protection SentriX.')}</p>
        </div>
        <span class="badge ${Boolean(policy.enabled) ? 'ok' : ''}">${Boolean(policy.enabled) ? 'ACTIF' : 'INACTIF'}</span>
      </div>
      <div class="fields" style="margin-top:12px">
        <div class="field full">
          <div class="label-row"><label for="securityPolicyFilter">Protection à configurer</label></div>
          <select id="securityPolicyFilter">${policyFilterOptions}</select>
          <small>Centre unique : messages, arrivées, protection du serveur et réponse automatique.</small>
        </div>
      </div>
      ${switchRow(`Activer ${policy.label || 'cette protection'}`, policyKey, Boolean(a[policyKey]), policy.description || '')}
      ${policy.supports_policy ? `
        <div class="notice" style="margin-top:12px">
          <b>Équipe de direction :</b> les membres ayant la permission Discord <b>Administrateur</b> ou <b>Gérer le serveur</b> contournent les filtres de messages SentriX (anti-spam, anti-arnaque, liens, mots interdits), même en salon strict. L’anti-nuke et les protections du serveur restent actifs. Un nom de rôle « Admin » ne suffit pas.
          <p>Pour les autres membres : <b>d’abord membre ou rôle exempté, puis salon strict, puis protection normale</b>. Les exemptions enregistrées restent valables même dans un salon strict. Les threads héritent du salon parent.</p>
        </div>
        <div class="fields" style="margin-top:12px">
          <div class="field full">
            <div class="label-row"><label for="securityPolicyMemberSearch">Membres autorisés à contourner</label></div>
            <input id="securityPolicyMemberSearch" type="search" autocomplete="off" maxlength="80" placeholder="Rechercher un pseudo ou un identifiant Discord">
            <small>Choisissez directement les personnes à exempter de <b>${esc(policy.label || policyKey)}</b>. Aucun rôle à créer.</small>
            <div id="securityPolicyMemberResults" class="list compact" style="margin-top:8px"></div>
            <div id="securityPolicySelectedMembers" class="list compact" style="margin-top:8px"></div>
          </div>
          <div class="field full">
            <div class="label-row"><label for="securityPolicyBypassRoles">Rôles autorisés à contourner (facultatif)</label></div>
            <select id="securityPolicyBypassRoles" multiple>${policyRoleOptions || '<option disabled>Aucun rôle disponible</option>'}</select>
            <small>Le bypass concerne uniquement <b>${esc(policy.label || policyKey)}</b>.</small>
          </div>
          <div class="field full">
            <div class="label-row"><label for="securityPolicyStrictChannels">Salons à surveillance stricte</label></div>
            <select id="securityPolicyStrictChannels" multiple>${policyChannelOptions || '<option disabled>Aucun salon textuel disponible</option>'}</select>
            <small>Les filtres sont appliqués aux membres non exemptés. Les exemptions de membres et de rôles restent valables, même dans ces salons.</small>
          </div>
        </div>
        <div class="toolbar">
          <button class="btn primary" type="button" id="securityPolicySave">Enregistrer les exceptions</button>
          <button class="btn ghost" type="button" id="securityPolicyClearMembers">Retirer les membres exemptés</button>
          <button class="btn ghost" type="button" id="securityPolicyClearRoles">Retirer les rôles bypass</button>
          <button class="btn ghost" type="button" id="securityPolicyClearStrict">Aucun salon strict</button>
        </div>
      ` : `
        <div class="notice" style="margin-top:12px">
          <b>Protection globale.</b> Cette sécurité agit sur le serveur, les arrivées, les rôles ou les permissions. Les salons stricts ne s'appliquent donc pas à ce module.
        </div>
      `}
    </section>

    </div>
    ${advanced(card('Politique de sécurité', '', `<div class="fields">${field('Niveau de sécurité', 'security_level', '', { select: ['faible', 'moyen', 'eleve'].map(v => `<option value="${v}" ${s.security_level === v ? 'selected' : ''}>${v === 'eleve' ? 'Élevé' : v[0].toUpperCase() + v.slice(1)}</option>`).join('') })}${field('Avertissements avant ban automatique', 'warn_ban_threshold', s.warn_ban_threshold ?? 0, { type: 'number', min: 0, max: 20, hint: '0 = jamais de ban automatique.' })}</div>` + switchRow('Escalade AutoMod', 'escalation', Boolean(a.escalation), '1re infraction : avertissement. Récidive sans une heure de calme : mute (5 min, puis 10 min, 30 min, 1 h, 2 h max). Jamais d’expulsion ni de ban.')))}
    `}
  </div>`;

  bindEditable();
  bindModuleButtons();

  if ($('ruleSearch')) {
    const input = $('ruleSearch');
    const filter = () => {
      const term = input.value.toLocaleLowerCase('fr').trim();
      let count = 0;
      for (const section of content().querySelectorAll('.rule-list section')) {
        let any = false;
        for (const b of section.querySelectorAll('button')) {
          const show = [b.textContent,b.dataset.securityConfig,b.title].join(' ').toLocaleLowerCase('fr').includes(term);
          b.classList.toggle('hidden',!show);
          if (show) { count++; any = true; }
        }
        section.classList.toggle('hidden',!any);
      }
      $('noRule').classList.toggle('hidden',count>0);
    };
    input.oninput = filter;
  }
  mountSecurityMultiPicker('securityPolicyBypassRoles', 'roles');
  mountSecurityMultiPicker('securityPolicyStrictChannels', 'channels');

  const selectedValues = select => [...(select?.selectedOptions || [])].map(option => option.value).filter(Boolean);

  function trackExceptions() {
    state.policyDirty = true;
    if ($('securityPolicySave')) $('securityPolicySave').textContent = 'Enregistrer les exceptions modifiées';
  }
  for (const id of ['securityPolicyBypassRoles','securityPolicyStrictChannels']) $(id)?.addEventListener('change',trackExceptions);
  const paintSecurityMembers = () => {
    const holder = $('securityPolicySelectedMembers');
    if (!holder) return;
    holder.innerHTML = selectedSecurityMembers.size
      ? [...selectedSecurityMembers.entries()].map(([id, name]) => `
          <div class="row">
            <div class="row-main"><b>${esc(name)}</b><small>ID : ${esc(id)}</small></div>
            <button class="btn sm ghost" type="button" data-security-remove-member="${esc(id)}">Retirer</button>
          </div>`).join('')
      : '<div class="notice">Aucun membre exempté pour cette protection.</div>';
    holder.querySelectorAll('[data-security-remove-member]').forEach(button => {
      button.onclick = () => {
        trackExceptions();
        selectedSecurityMembers.delete(button.dataset.securityRemoveMember);
        paintSecurityMembers();
      };
    });
  };
  paintSecurityMembers();

  const memberSearch = $('securityPolicyMemberSearch');
  if (memberSearch) {
    let timer = null;
    let searchVersion = 0;
    memberSearch.oninput = () => {
      clearTimeout(timer);
      const query = memberSearch.value.trim();
      const version = ++searchVersion;
      const results = $('securityPolicyMemberResults');
      if (!results) return;
      if (query.length < 2) {
        results.innerHTML = '';
        return;
      }
      results.innerHTML = '<div class="notice">Recherche en cours…</div>';
      timer = setTimeout(async () => {
        let members;
        try {
          const data = await gget('/moderation/members?q=' + encodeURIComponent(query));
          members = data.members || [];
        } catch (error) {
          if (version === searchVersion) results.innerHTML = '<div class="notice">Recherche indisponible.</div>';
          return;
        }
        if (version !== searchVersion) return;
        results.innerHTML = members.length
          ? members.map(m => `
            <div class="row">
              <div class="row-main"><b>${esc(m.display_name || m.username || m.id)}</b>
                <small>@${esc(m.username || '')} · ${esc(m.id)}</small></div>
              <button class="btn sm ghost" type="button"
                data-security-add-member="${esc(m.id)}"
                data-security-member-name="${esc(m.display_name || m.username || String(m.id))}">Ajouter</button>
            </div>`).join('')
          : '<div class="notice">Aucun membre trouvé.</div>';
        results.querySelectorAll('[data-security-add-member]').forEach(button => {
          button.onclick = () => {
            trackExceptions();
            selectedSecurityMembers.set(
              String(button.dataset.securityAddMember),
              String(button.dataset.securityMemberName)
            );
            paintSecurityMembers();
            memberSearch.value = '';
            results.innerHTML = '';
            ++searchVersion;
          };
        });
      }, 200);
    };
  }

  content().querySelectorAll('[data-security-config]').forEach(button => {
    button.onclick = async () => {
      if (button.getAttribute('aria-pressed')==='true' || !(await guardDirty())) return;
      const scroll = button.closest('.rule-list').scrollTop;
      const term = $('ruleSearch').value;
      state.securityPolicyFilter = button.dataset.securityConfig;
      await render();
      if (!$('ruleSearch')) return;
      $('ruleSearch').value = term;
      $('ruleSearch').oninput();
      content().querySelector('.rule-list').scrollTop = scroll;
      const editor = content().querySelector('.rule-editor');
      editor.focus({preventScroll:true});
      if (innerWidth <= 860) editor.scrollIntoView({block:'start'});
    };
  });

  if ($('securityPolicyFilter')) $('securityPolicyFilter').onchange = async () => {
    if (!(await guardDirty())) { $('securityPolicyFilter').value = policyKey; return; }
    state.securityPolicyFilter = $('securityPolicyFilter').value || 'antispam';
    await render();
  };

  const saveSecurityPolicy = async ({ clearRoles = false, clearMembers = false, clearStrict = false } = {}) => {
    if (state.saving) return;
    if (hasDirty() && (clearRoles || clearMembers || clearStrict || !state.policyDirty)) return toast('Enregistrez ou annulez les réglages en attente avant de modifier les exceptions.', true);
    if ((clearRoles || clearMembers || clearStrict) && !(await confirmDialog({
      title:'Retirer cette liste d’exceptions ?', body:`La liste sera vidée pour ${policy.label}. Les autres exceptions affichées seront enregistrées.`,confirm:'Retirer',danger:true,
    }))) return;
    const roleIds = clearRoles ? [] : selectedValues($('securityPolicyBypassRoles'));
    const memberIds = clearMembers ? [] : [...selectedSecurityMembers.keys()];
    const strictChannelIds = clearStrict ? [] : selectedValues($('securityPolicyStrictChannels'));
    const button = $('securityPolicySave');
    state.saving = true;
    $('dashboard').inert = true;
    if (button) button.disabled = true;
    try {
      const result = await gpost('/security/filter-policies', {
        filter_name: state.securityPolicyFilter || policyKey,
        role_ids: roleIds,
        member_ids: memberIds,
        strict_channel_ids: strictChannelIds,
      });
      state.policyDirty = false;
      toast(result.message || 'Exceptions de sécurité enregistrées.');
      invalidate('security-overview');
      if (hasDirty()) {
        button.textContent = 'Enregistrer les exceptions';
        button.disabled = false;
        return;
      }
      await render();
    } catch (e) {
      toast(e.message, true);
      if (button) button.disabled = false;
    } finally {
      state.saving = false;
      $('dashboard').inert = false;
    }
  };

  if ($('securityPolicySave')) $('securityPolicySave').onclick = () => saveSecurityPolicy();
  if ($('securityPolicyClearMembers')) $('securityPolicyClearMembers').onclick = () => saveSecurityPolicy({ clearMembers: true });
  if ($('securityPolicyClearRoles')) $('securityPolicyClearRoles').onclick = () => saveSecurityPolicy({ clearRoles: true });
  if ($('securityPolicyClearStrict')) $('securityPolicyClearStrict').onclick = () => saveSecurityPolicy({ clearStrict: true });

  if ($('forbiddenWordAdd')) $('forbiddenWordAdd').onclick = async () => {
    const input = $('forbiddenWordInput');
    const word = input?.value.trim();
    if (!word) return toast('Entrez un mot ou une expression.', true);
    try {
      const result = await gpost('/forbidden-words', { action: 'add', word });
      toast(result.message || 'Mot interdit ajouté.');
      invalidate('forbidden-words');
      await render();
    } catch (e) {
      toast(e.message, true);
    }
  };
  content().querySelectorAll('[data-forbidden-remove]').forEach(button => {
    button.onclick = async () => {
      const word = button.dataset.forbiddenRemove;
      try {
        const result = await gpost('/forbidden-words', { action: 'remove', word });
        toast(result.message || 'Mot interdit retiré.');
        invalidate('forbidden-words');
        await render();
      } catch (e) {
        toast(e.message, true);
      }
    };
  });

  if ($('securityRefresh')) $('securityRefresh').onclick = async () => {
    if (!(await guardDirty())) return;
    invalidate('security-overview', 'diagnostics');
    await render();
  };

  if ($('securityPanic')) $('securityPanic').onclick = async () => {
    if (!(await guardDirty())) return;
    const turningOn = !panic.active;
    const ok = await confirmDialog({
      title: turningOn ? 'Activer le mode PANIC ?' : 'Restaurer le serveur ?',
      body: turningOn
        ? 'SentriX va enregistrer l’état actuel, renforcer les protections puis verrouiller l’écriture @everyone dans les salons textuels.'
        : 'SentriX va restaurer exactement les valeurs d’écriture sauvegardées au moment de l’activation.',
      confirm: turningOn ? 'Activer PANIC' : 'Restaurer',
      cancel: 'Annuler',
      danger: turningOn,
    });
    if (!ok) return;
    const button = $('securityPanic');
    button.disabled = true;
    try {
      const result = await gpost('/security/panic', { action: turningOn ? 'on' : 'off' });
      toast(result.message || 'Action sécurité appliquée.', Boolean(result.partial));
      invalidate('security-overview', 'diagnostics');
      await reloadGuild();
      await render();
    } catch (e) {
      toast(e.message, true);
      button.disabled = false;
    }
  };
}

async function renderVerification() {
  let v; try { v = await cached('verification-v6', () => gget('/verification-v6')); } catch (e) { return errorView(e); }
  const s = settings();
  content().innerHTML = `<div class="grid">${card('Vérification Discord', 'Le membre lit le règlement, réussit le CAPTCHA et reçoit le rôle.', `<div class="fields">${field('Salon de vérification', '', '', { id: 'verifyChannel', select: channelOptions(v.channel_id || s.verification_channel || '') })}${field('Rôle après réussite', '', '', { id: 'verifyRole', select: roleOptions(v.role_id || s.verify_role || '') })}${field('Titre du panneau', '', v.title || '', { id: 'verifyTitle', full: true })}${field('Règlement', '', v.rules_text || '', { id: 'verifyRules', textarea: true, max: 4000, rows: 8, full: true })}${field('Image HTTPS (facultative)', '', v.image_url || '', { id: 'verifyImage', type: 'url', full: true, placeholder: 'https://…' })}${field('Tentatives CAPTCHA', '', s.verify_captcha_max_attempts ?? 3, { id: 'verifyTries', type: 'number', min: 1, max: 10 })}</div><label class="switch-row"><span class="switch-copy"><b>CAPTCHA obligatoire</b><span>Demande un code visuel avant d’attribuer le rôle.</span></span><input class="switch" id="verifyCaptcha" type="checkbox" ${v.captcha_enabled ?? s.verify_captcha_enabled ? 'checked' : ''}></label><div class="toolbar"><button class="btn" type="button" id="verifySave">Enregistrer</button><button class="btn primary" type="button" id="verifyPublish">Enregistrer et publier sur Discord</button>${v.jump_url ? `<a class="btn ghost" href="${esc(v.jump_url)}" target="_blank" rel="noopener">Voir le panneau</a>` : ''}<span class="badge ${v.published ? 'ok' : 'warn'}">${v.published ? 'Publié' : 'Pas encore publié'}</span></div>`, 'full')}${card('Aperçu', '', `<div id="verifyPreview"></div>`, 'full')}</div>`;
  const paint = () => { $('verifyPreview').innerHTML = discordMessage({ embed: { title: $('verifyTitle').value || 'Vérification', description: $('verifyRules').value || 'Votre règlement apparaîtra ici.', image: $('verifyImage').value, color: '#5865f2' } }); };
  ['verifyTitle', 'verifyRules', 'verifyImage'].forEach(id => $(id).addEventListener('input', paint)); paint();
  const save = async publish => {
    const b = $(publish ? 'verifyPublish' : 'verifySave'); b.disabled = true;
    try {
      await v62Action({ action: 'verification_save', channel_id: $('verifyChannel').value, role_id: $('verifyRole').value, rules_text: $('verifyRules').value, image_url: $('verifyImage').value, captcha_enabled: $('verifyCaptcha').checked, captcha_max_attempts: $('verifyTries').value, publish: false });
      if (publish) { const r = await gpost('/verification-v6/publish', { title: $('verifyTitle').value, rules_text: $('verifyRules').value, image_url: $('verifyImage').value }); toast(r.message || 'Vérification publiée.'); }
      invalidate('verification-v6');
      await reloadGuild();
      await render();
    } catch (e) { toast(e.message, true); } finally { b.disabled = false; }
  };
  $('verifySave').onclick = () => save(false);
  $('verifyPublish').onclick = () => save(true);
}

async function renderSanctions() {
  let data; try { data = await gget('/sanctions'); } catch (e) { return errorView(e); }
  const rows = data.sanctions || data.items || [];
  content().innerHTML = `<div class="grid"><section class="card full"><div class="card-head"><div><h2>Sanctions</h2><p>Historique des sanctions appliquées par SentriX.</p></div><span class="badge blue">${plural(rows.length, 'résultat')}</span></div><div class="toolbar"><input class="search-input" id="sanctionSearch" type="search" placeholder="Rechercher un ID, une action, une raison…"><select class="search-input" id="sanctionType"><option value="">Toutes les actions</option>${['ban', 'mute', 'warn', 'kick', 'unban', 'unmute'].map(x => `<option>${x}</option>`).join('')}</select><button class="btn ghost" type="button" data-go="dm">Envoyer un message privé</button></div><div class="list" id="sanctionList"></div></section></div>`;
  const draw = () => {
    const q = $('sanctionSearch').value.toLowerCase(), t = $('sanctionType').value;
    const items = rows.filter(x => (!t || String(x.action || x.type || '') === t) && (!q || JSON.stringify(x).toLowerCase().includes(q)));
    $('sanctionList').innerHTML = items.length ? items.map(x => {
      const uid = x.user_id || x.target_id || x.member_id || '—', action = x.action || x.type || 'action', reason = x.reason || 'Aucune raison';
      const reversible = action === 'ban' ? 'unban' : action === 'mute' ? 'unmute' : action === 'warn' ? 'clear-warnings' : '';
      const labels = { unban: 'Débannir', unmute: 'Lever le mute', 'clear-warnings': 'Effacer les avertissements' };
      return `<div class="row"><div class="row-main"><b>${esc(action)} · ${esc(uid)}</b><small>${esc(reason)}${x.created_at ? ' · ' + when(x.created_at) : ''}</small></div><div class="row-actions">${reversible ? `<button class="btn sm" type="button" data-sanction="${reversible}" data-user="${esc(uid)}">${labels[reversible]}</button>` : ''}</div></div>`;
    }).join('') : emptyState('Aucune sanction', 'Les sanctions appliquées par SentriX apparaîtront ici.');
    $('sanctionList').querySelectorAll('[data-sanction]').forEach(b => b.onclick = async () => {
      const reason = await promptDialog({ title: b.textContent, label: 'Raison', value: 'Action depuis le dashboard SentriX', confirm: b.textContent });
      if (!reason) return;
      try { const r = await gpost(`/sanctions/${encodeURIComponent(b.dataset.user)}/${encodeURIComponent(b.dataset.sanction)}`, { reason }); toast(r.message || 'Action appliquée.'); await renderSanctions(); } catch (e) { toast(e.message, true); }
    });
  };
  $('sanctionSearch').oninput = draw; $('sanctionType').onchange = draw; draw();
  bindModuleButtons();
}

/* Logs */
async function renderLogs() {
  const s = settings();
  content().innerHTML = `<div class="grid">${await moduleHead('logs', 'Tout ce qui se passe sur le serveur, écrit dans un salon.')}${card('', '', `<div class="fields">${field('Salon des logs', 'log_channel', '', { select: channelOptions(s.log_channel), full: true, hint: 'Reçoit tous les logs qui n’ont pas de salon dédié.' })}</div>`, 'full')}${advanced(card('Un salon par type', 'Vide = salon des logs général.', `<div class="fields">${LOG_TYPES.map(([l, k]) => field(l, k, '', { select: channelOptions(s[k]) })).join('')}</div>`))}</div>`;
  bindEditable(); bindModuleButtons();
}

/* Tickets — cohérence panneau ⇄ types (le redesign complet arrive au lot 5).
   Un type appartient à UN panneau ; la publication ne regarde que le panneau sélectionné. */
const BUTTON_STYLES = [['bleu', 'Bleu'], ['gris', 'Gris'], ['vert', 'Vert'], ['rouge', 'Rouge']];
async function renderTickets() {
  // Les types peuvent avoir été créés depuis Discord : on relit toujours l'état réel.
  let data; try { data = await v62(true); } catch (e) { return errorView(e); }
  const panels = data.tickets?.panels || [], types = data.tickets?.types || [];
  const countFor = id => types.filter(t => String(t.panel_id) === String(id)).length;
  const head = '';
  const editingPanel = Boolean(state.ticketEditorOpen || state.ticketCreate);

  if (!editingPanel && panels.length) {
    content().innerHTML = `<div class="grid ticket-page ticket-panels-home">
      <section class="card full ticket-panels-card">
        <div class="card-head">
          <div><h2>Panneaux de tickets</h2><p>Choisissez un panneau à modifier. Les réglages détaillés s’ouvrent dans une page interne séparée.</p></div>
          <button class="btn primary" id="ticketCreateOpen" type="button">Nouveau panneau</button>
        </div>
        <div class="ticket-panel-list">
          ${panels.map(p => {
            const n = countFor(p.id);
            const published = Boolean(p.message_id);
            const channel = channelName(p.channel_id) || (p.channel_id ? 'salon introuvable' : 'aucun salon');
            return `<article class="ticket-panel-row">
              <div class="ticket-panel-main">
                <b>${esc(p.title || p.name || 'Panneau')}</b>
                <small>${esc(p.name || 'Support')} · ${plural(n, 'type')} · ${esc(channel)}</small>
              </div>
              <span class="badge ${published ? 'ok' : 'warn'}">${published ? 'Publié' : 'Non publié'}</span>
              <button class="btn sm" type="button" data-ticket-panel-open="${esc(p.id)}">Configurer</button>
            </article>`;
          }).join('')}
        </div>
      </section>
    </div>`;
    $('ticketCreateOpen').onclick = () => {
      state.ticketPanelId = null;
      state.ticketCreate = true;
      state.ticketEditorOpen = true;
      render({ navigation: true });
    };
    content().querySelectorAll('[data-ticket-panel-open]').forEach(b => b.onclick = () => {
      state.ticketPanelId = b.dataset.ticketPanelOpen;
      state.ticketCreate = false;
      state.ticketEditorOpen = true;
      render({ navigation: true });
    });
    return;
  }

  if (!panels.length && !state.ticketCreate) {
    content().innerHTML = `<div class="grid ticket-page">${head}${emptyState('Vous n’avez pas encore configuré vos tickets', 'Créez un premier panneau : les membres cliqueront dessus pour ouvrir un ticket.', { id: 'ticketCreate', label: 'Créer mon premier panneau' })}</div>`;
    bindModuleButtons();
    content().querySelector('[data-empty-action="ticketCreate"]').onclick = () => {
      state.ticketPanelId = null;
      state.ticketCreate = true;
      state.ticketEditorOpen = true;
      render({ navigation: true });
    };
    return;
  }
  // Panneau sélectionné : celui mémorisé, sinon celui qui a le plus de types, sinon le premier.
  let selected = panels.find(p => String(p.id) === String(state.ticketPanelId));
  if (!selected && !state.ticketCreate) selected = [...panels].sort((a, b) => countFor(b.id) - countFor(a.id))[0] || null;
  const panel = selected || {};
  const panelTypes = selected ? types.filter(t => String(t.panel_id) === String(selected.id)) : [];
  const colorHex = p => p?.color ? '#' + Number(p.color).toString(16).padStart(6, '0') : '#4DA3FF';
  const canPublish = Boolean(selected?.id) && panelTypes.length > 0 && Boolean(panel.channel_id);
  const publishHint = !selected?.id ? 'Enregistrez d’abord le panneau.' : !panelTypes.length ? 'Ajoutez au moins un type à ce panneau pour pouvoir le publier.' : !panel.channel_id ? 'Choisissez le salon du panneau, puis enregistrez.' : panel.message_id ? `Publié dans ${channelName(panel.channel_id) || 'un salon'} · ${plural(panelTypes.length, 'type')}. Republiez après un changement.` : `Prêt à publier dans ${channelName(panel.channel_id) || 'un salon'} · ${plural(panelTypes.length, 'type')}.`;
  const editorHead = `<section class="ticket-editor-head full">
    <button class="btn sm" id="ticketEditorBack" type="button">Retour aux panneaux</button>
    <div><b>${esc(selected ? (panel.title || panel.name || 'Panneau') : 'Nouveau panneau')}</b><small>${selected ? 'Modification du panneau' : 'Création d’un panneau'}</small></div>
  </section>`;
  content().innerHTML = `<div class="grid ticket-page ticket-panel-editor">${head}${editorHead}${card('Panneau', 'Le message Discord sur lequel les membres cliquent pour ouvrir un ticket.', `<div class="fields"><div class="field"><label for="ticketName">Nom interne</label><input id="ticketName" value="${esc(panel.name || 'Support')}"></div><div class="field"><label for="ticketChannel">Salon du panneau</label><select id="ticketChannel">${channelOptions(panel.channel_id || '', 'text', 'Choisir un salon')}</select></div><div class="field full"><label for="ticketTitle">Titre affiché</label><input id="ticketTitle" value="${esc(panel.title || 'Support')}"></div><div class="field full"><label for="ticketDescription">Description</label><textarea id="ticketDescription" maxlength="2000" rows="2">${esc(panel.description || 'Choisissez une option ci-dessous pour ouvrir un ticket.')}</textarea></div><div class="field"><label for="ticketStyle">Affichage</label><select id="ticketStyle"><option value="select">Menu déroulant</option><option value="button" ${panel.style === 'button' ? 'selected' : ''}>Boutons</option></select></div><div class="field"><label for="ticketMax">Tickets ouverts par membre</label><input id="ticketMax" type="number" min="1" max="20" value="${Number(panel.max_per_member || 1)}"></div><div class="field"><label for="ticketColor">Couleur</label><input id="ticketColor" type="color" value="${colorHex(panel)}"></div></div><div class="toolbar"><button class="btn primary" type="button" id="ticketSave">${selected ? 'Enregistrer' : 'Créer le panneau'}</button><button class="btn" type="button" id="ticketPublish" ${canPublish ? '' : 'disabled'}>${panel.message_id ? 'Mettre à jour dans Discord' : 'Publier dans Discord'}</button>${selected ? `<button class="btn danger" type="button" id="ticketDelete">Supprimer</button>` : ''}<small id="ticketPublishHint">${esc(publishHint)}</small></div>`, 'full')}<section class="card full"><div class="card-head"><div><h2>Types de ce panneau</h2><p>${selected ? `Chaque type devient une option du panneau « ${esc(panel.name || 'Support')} ».` : 'Créez le panneau, puis ajoutez ses types.'}</p></div>${selected ? `<button class="btn primary" type="button" id="ticketTypeAdd">Ajouter un type</button>` : ''}</div><div class="list">${panelTypes.length ? panelTypes.map(t => `<div class="row"><div class="row-main"><b>${renderDiscordCustomEmojis(esc(t.emoji || '🎫'))} ${esc(t.name || 'Type')}</b><small>${esc(t.description || 'Sans description')}${t.staff_role_id ? ' · ' + esc(roleName(t.staff_role_id) || 'rôle supprimé') : ''}${t.use_form ? ' · formulaire' : ''}</small></div><div class="row-actions"><button class="btn sm" type="button" data-type-form="${esc(t.id)}">Formulaire</button><button class="btn sm" type="button" data-type-edit="${esc(t.id)}">Modifier</button><button class="btn sm danger" type="button" data-type-del="${esc(t.id)}">Retirer</button></div></div>`).join('') : emptyState('Aucun type sur ce panneau', 'Exemple : Support, Recrutement, Signalement.')}</div>${types.length > panelTypes.length ? `<p class="card-copy"><small>${plural(types.length - panelTypes.length, 'autre type existe', 'autres types existent')} sur d’autres panneaux.</small></p>` : ''}</section></div>`;
  bindModuleButtons();
  $('ticketEditorBack').onclick = () => {
    state.ticketEditorOpen = false;
    state.ticketCreate = false;
    render({ navigation: true });
  };
  $('ticketSave').onclick = async () => {
    try {
      const r = await v62Action({ action: 'ticket_panel_save', panel_id: selected?.id || null, name: $('ticketName').value, title: $('ticketTitle').value, description: $('ticketDescription').value, channel_id: $('ticketChannel').value, style: $('ticketStyle').value, max_per_member: $('ticketMax').value, color: $('ticketColor').value, enabled: true });
      if (r?.panel_id) state.ticketPanelId = String(r.panel_id);
      state.ticketCreate = false;
      state.ticketEditorOpen = true;
      await renderTickets();
    } catch (e) { toast(e.message, true); }
  };
  $('ticketPublish').onclick = async () => { if (!selected?.id) return; try { await v62Action({ action: 'ticket_send', panel_id: selected.id }); await renderTickets(); } catch (e) { toast(e.message, true); } };
  const del = $('ticketDelete'); if (del) del.onclick = async () => { if (!(await confirmDialog({ title: 'Supprimer ce panneau ?', body: `Le panneau « ${panel.name || 'Support'} » et ses ${plural(panelTypes.length, 'type')} seront supprimés. Les tickets déjà ouverts restent.`, confirm: 'Supprimer', danger: true }))) return; try { await v62Action({ action: 'ticket_panel_delete', panel_id: selected.id }); state.ticketPanelId = null; state.ticketCreate = false; state.ticketEditorOpen = false; await render({ navigation: true }); } catch (e) { toast(e.message, true); } };
  const typeEditor = (t) => {
    const plusieurs = panelTypes.length > (t ? 1 : 0);
    const save = async applyAll => {
      if (!$('ttName').value.trim()) return toast('Donnez un nom au type.', true);
      try { await v62Action({ action: 'ticket_type_save', type_id: t?.id || null, panel_id: selected.id, name: $('ttName').value, emoji: $('ttEmoji').value, description: $('ttDesc').value, staff_role_id: $('ttStaff').value, category_id: $('ttCategory').value, log_channel_id: $('ttLog').value, button_style: $('ttStyle').value, open_message: $('ttOpen').value, mention_staff: $('ttMention').checked, use_form: Boolean(t?.use_form), max_per_member: t?.max_per_member || 1, autoclose_hours: t?.autoclose_hours || 0, name_format: t?.name_format || 'ticket-{pseudo}', button_label: t?.button_label || $('ttName').value, apply_all: applyAll }); closeModal(); await renderTickets(); } catch (e) { toast(e.message, true); }
    };
    openModal({
      title: t ? `Modifier « ${t.name} »` : 'Ajouter un type de ticket',
      body: `<div class="fields"><div class="field"><label for="ttName">Nom</label><input id="ttName" maxlength="80" value="${esc(t?.name || '')}" placeholder="Support"></div><div class="field full"><label for="ttEmoji">Emoji</label>${emojiControl('ttEmoji', t?.emoji || '🎫')}</div><div class="field full"><label for="ttDesc">Description (visible par les membres)</label><input id="ttDesc" maxlength="150" value="${esc(t?.description || '')}" placeholder="Besoin d’aide ? Ouvrez un ticket."></div><div class="field"><label for="ttStaff">Rôle qui gère ces tickets</label><select id="ttStaff">${roleOptions(t?.staff_role_id || '', 'Rôle staff du serveur')}</select></div><div class="field"><label for="ttCategory">Catégorie des salons</label><select id="ttCategory">${channelOptions(t?.category_id || '', 'category', 'Catégorie par défaut')}</select></div><div class="field"><label for="ttLog">Salon des logs de ces tickets</label><select id="ttLog">${channelOptions(t?.log_channel_id || '', 'text', 'Logs tickets par défaut')}</select></div><div class="field"><label for="ttStyle">Couleur du bouton</label><select id="ttStyle">${BUTTON_STYLES.map(([v, l]) => `<option value="${v}" ${(t?.button_style || 'bleu') === v ? 'selected' : ''}>${l}</option>`).join('')}</select></div><div class="field full"><label for="ttOpen">Message envoyé à l’ouverture (facultatif)</label><textarea id="ttOpen" maxlength="1000" rows="3">${esc(t?.open_message || '')}</textarea></div></div><label class="switch-row"><span class="switch-copy"><b>Mentionner le rôle staff</b><span>À chaque ouverture de ticket.</span></span><input class="switch" id="ttMention" type="checkbox" ${t ? (t.mention_staff ? 'checked' : '') : 'checked'}></label>${plusieurs ? '<p class="card-copy"><small>« Appliquer à tous les types » copie le rôle, la catégorie, les logs, le message d’ouverture et la mention. Le nom, l’emoji, la description et la couleur de chaque type ne changent pas.</small></p>' : ''}`,
      actions: [{ label: 'Annuler' }, ...(plusieurs ? [{ label: 'Appliquer à tous les types', keep: true, onClick: () => save(true) }] : []), { label: t ? 'Enregistrer' : 'Ajouter', kind: 'primary', keep: true, onClick: () => save(false) }],
      onOpen: () => bindEmojiPickers($('modalBody')),
    });
  };
  const formEditor = (t) => {
    const MAX = 5; // limite de Discord
    let questions = (data.tickets?.questions || []).filter(q => String(q.ticket_type_id) === String(t.id)).slice(0, MAX).map(q => ({ ...q }));
    const read = () => $('tfList').querySelectorAll('[data-tf]').forEach(row => {
      const q = questions[Number(row.dataset.tf)];
      q.label = row.querySelector('[data-tf-label]').value; q.placeholder = row.querySelector('[data-tf-ph]').value;
      q.style = row.querySelector('[data-tf-style]').value; q.required = row.querySelector('[data-tf-req]').checked;
    });
    const draw = () => {
      $('tfList').innerHTML = questions.map((q, i) => `<div class="card ticket-question" data-tf="${i}"><div class="fields"><div class="field full"><label for="tfLabel${i}">Question ${i + 1}</label><input id="tfLabel${i}" data-tf-label maxlength="45" value="${esc(q.label || '')}" placeholder="Pseudo Roblox"></div><div class="field"><label for="tfPh${i}">Exemple affiché (facultatif)</label><input id="tfPh${i}" data-tf-ph maxlength="100" value="${esc(q.placeholder || '')}"></div><div class="field"><label for="tfStyle${i}">Réponse</label><select id="tfStyle${i}" data-tf-style><option value="court">Courte</option><option value="long" ${q.style === 'long' ? 'selected' : ''}>Longue</option></select></div></div><div class="toolbar"><label class="switch-row"><span class="switch-copy"><b>Obligatoire</b></span><input class="switch" data-tf-req type="checkbox" ${q.required ? 'checked' : ''}></label><button class="btn sm" type="button" data-tf-move="-1" aria-label="Monter la question ${i + 1}" ${i ? '' : 'disabled'}>Monter</button><button class="btn sm" type="button" data-tf-move="1" aria-label="Descendre la question ${i + 1}" ${i < questions.length - 1 ? '' : 'disabled'}>Descendre</button><button class="btn sm danger" type="button" data-tf-del aria-label="Supprimer la question ${i + 1}">Supprimer</button></div></div>`).join('') || '<div class="notice">Aucune question. Exemple : pseudo Roblox, caution proposée, paiement proposé.</div>';
      $('tfAdd').disabled = questions.length >= MAX;
      $('tfAdd').textContent = questions.length >= MAX ? '5 questions maximum' : 'Ajouter une question';
      $('tfList').querySelectorAll('[data-tf-move]').forEach(b => b.onclick = () => { read(); const i = Number(b.closest('[data-tf]').dataset.tf), j = i + Number(b.dataset.tfMove); [questions[i], questions[j]] = [questions[j], questions[i]]; draw(); });
      $('tfList').querySelectorAll('[data-tf-del]').forEach(b => b.onclick = () => { read(); questions.splice(Number(b.closest('[data-tf]').dataset.tf), 1); draw(); });
    };
    const save = async applyAll => {
      read();
      try {
        await v62Action({ action: 'ticket_form_save', type_id: t.id, apply_all: applyAll, enabled: $('tfEnabled').checked, title: $('tfTitle').value, questions });
        closeModal(); await renderTickets();
      } catch (e) { toast(e.message, true); }
    };
    openModal({
      title: `Formulaire « ${t.name} »`,
      body: `<label class="switch-row"><span class="switch-copy"><b>Demander un formulaire à l’ouverture</b><span>Le ticket n’est créé qu’une fois le formulaire envoyé. Désactivé : les questions sont conservées.</span></span><input class="switch" id="tfEnabled" type="checkbox" ${t.use_form ? 'checked' : ''}></label><div class="field"><label for="tfTitle">Titre du formulaire</label><input id="tfTitle" maxlength="45" value="${esc(t.form_title || '')}" placeholder="${esc(t.name || 'Support')}"></div><div id="tfList" class="ticket-questions"></div><button class="btn" type="button" id="tfAdd">Ajouter une question</button>`,
      actions: [{ label: 'Annuler' }, ...(panelTypes.length > 1 ? [{ label: 'Appliquer à tous les types', keep: true, onClick: () => save(true) }] : []), { label: 'Enregistrer', kind: 'primary', keep: true, onClick: () => save(false) }],
      onOpen: () => { draw(); $('tfAdd').onclick = () => { read(); questions.push({ label: '', placeholder: '', style: 'court', required: true }); if (questions.length === 1) $('tfEnabled').checked = true; draw(); $(`tfLabel${questions.length - 1}`).focus(); }; },
    });
  };
  content().querySelectorAll('[data-type-form]').forEach(b => b.onclick = () => formEditor(types.find(t => String(t.id) === b.dataset.typeForm)));
  const addBtn = $('ticketTypeAdd'); if (addBtn) addBtn.onclick = () => typeEditor(null);
  content().querySelectorAll('[data-type-edit]').forEach(b => b.onclick = () => typeEditor(types.find(t => String(t.id) === b.dataset.typeEdit)));
  content().querySelectorAll('[data-type-del]').forEach(b => b.onclick = async () => { const t = types.find(x => String(x.id) === b.dataset.typeDel); if (!(await confirmDialog({ title: `Retirer le type « ${t?.name || ''} » ?`, body: 'Il disparaîtra du panneau à la prochaine publication.', confirm: 'Retirer', danger: true }))) return; try { await v62Action({ action: 'ticket_type_delete', type_id: b.dataset.typeDel }); await renderTickets(); } catch (e) { toast(e.message, true); } });
}

/* Notifications */
async function renderNotifications() {
  const items = state.guild?.social_notifications || [];
  content().innerHTML = `<div class="grid">${await moduleHead('notifications', 'Annonce les nouvelles vidéos et lives dans un salon.')}<section class="card full"><div class="card-head"><div><h2>Sources suivies</h2><p>${plural(items.length, 'source')}</p></div><button class="btn primary" type="button" id="notifAdd">Ajouter une source</button></div><div class="list">${items.length ? items.map(n => `<div class="row"><div class="row-main"><b>${esc(n.platform || 'Source')} · ${esc(channelName(n.discord_channel_id) || 'salon introuvable')}</b><small>${esc(n.source_url || '')}${n.role_id ? ' · ' + esc(roleName(n.role_id)) : ''}</small></div><div class="row-actions">${badge(n.enabled === 0 ? 'inactive' : 'active')}<button class="btn sm danger" type="button" data-del-notif="${esc(n.id)}">Supprimer</button></div></div>`).join('') : emptyState('Aucune source suivie', 'Ajoutez une chaîne YouTube, Twitch, TikTok… SentriX annoncera chaque nouveauté.')}</div></section></div>`;
  bindModuleButtons();
  $('notifAdd').onclick = () => openModal({
    title: 'Ajouter une source',
    body: `<div class="fields"><div class="field full"><label for="notifUrl">Lien de la chaîne</label><input id="notifUrl" type="url" placeholder="https://www.youtube.com/@…"><small>YouTube, Twitch, TikTok, Instagram, X, Kick…</small></div><div class="field"><label for="notifChannel">Salon d’annonce</label><select id="notifChannel">${channelOptions('')}</select></div><div class="field"><label for="notifRole">Rôle à prévenir</label><select id="notifRole">${roleOptions('')}</select></div><div class="field full"><label for="notifText">Texte de l’annonce (facultatif)</label><textarea id="notifText" maxlength="1000" placeholder="Nouvelle vidéo !"></textarea></div><div class="field full"><label for="notifImage">Image HTTPS (facultative)</label><input id="notifImage" type="url" placeholder="https://…"></div></div>`,
    actions: [{ label: 'Annuler' }, { label: 'Ajouter', kind: 'primary', keep: true, onClick: async () => {
      try { await gpost('/notifications', { source_url: $('notifUrl').value, discord_channel_id: $('notifChannel').value, role_id: $('notifRole').value, custom_text: $('notifText').value, image_url: $('notifImage').value }); closeModal(); toast('Source ajoutée.'); await reloadGuild(); await render(); } catch (e) { toast(e.message, true); }
    } }],
  });
  content().querySelectorAll('[data-del-notif]').forEach(b => b.onclick = async () => {
    if (!(await confirmDialog({ title: 'Supprimer cette source ?', body: 'SentriX n’annoncera plus cette chaîne.', confirm: 'Supprimer', danger: true }))) return;
    try { await gdel(`/notifications/${encodeURIComponent(b.dataset.delNotif)}`); toast('Source supprimée.'); await reloadGuild(); await render(); } catch (e) { toast(e.message, true); }
  });
}

/* Automatisation : réactions automatiques (API growth V12) */
let reactEmojis = [];
async function renderAutomation() {
  let d; try { d = await gget('/automation/reactions'); } catch (e) { return errorView(e); }
  const items = d.items || [];
  content().innerHTML = `<div class="grid"><section class="card full"><div class="card-head"><div><h2>Réactions automatiques</h2><p>SentriX ajoute des emojis aux messages d’un salon, à tous ou selon un mot-clé.</p></div><button class="btn primary" type="button" id="reactCreate">Ajouter une règle</button></div><div class="list">${items.length ? items.map(r => `<div class="row"><div class="row-main"><b>${esc(channelName(r.channel_id) || '#' + (r.channel_name || r.channel_id))}</b><small>${r.mode === 'keyword' ? 'Mot-clé « ' + esc(r.keyword) + ' »' : 'Tous les messages'} · ${(r.emojis || []).map(esc).join(' ')}</small></div><div class="row-actions"><label class="switch-row" style="padding:4px 8px"><input class="switch" type="checkbox" data-react-toggle="${r.id}" ${r.enabled ? 'checked' : ''} aria-label="Activer la règle"></label><button class="btn sm danger" type="button" data-react-del="${r.id}">Supprimer</button></div></div>`).join('') : emptyState('Aucune réaction automatique', 'Exemple : ajouter 👍 et 👎 sous chaque suggestion.')}</div></section></div>`;
  $('reactCreate').onclick = () => {
    reactEmojis = [];
    const drawEmojis = () => { const box = $('reactEmojiList'); if (box) box.innerHTML = reactEmojis.length ? reactEmojis.map((x, i) => `<button class="btn sm" type="button" data-react-rm="${i}">${esc(x)} ×</button>`).join('') : '<small>Aucun emoji choisi.</small>'; box?.querySelectorAll('[data-react-rm]').forEach(b => b.onclick = () => { reactEmojis.splice(Number(b.dataset.reactRm), 1); drawEmojis(); }); };
    const readEmojis = () => { const el = $('reactEmojiInput'); for (const x of (el.value || '').trim().split(/[\s,]+/).filter(Boolean)) { if (reactEmojis.length >= 8) break; if (!reactEmojis.includes(x)) reactEmojis.push(x); } el.value = ''; drawEmojis(); };
    openModal({
      title: 'Nouvelle réaction automatique',
      body: `<div class="fields"><div class="field"><label for="reactChannel">Salon</label><select id="reactChannel">${channelOptions('')}</select></div><div class="field"><label for="reactMode">Quand ?</label><select id="reactMode"><option value="all">Tous les messages</option><option value="keyword">Si le message contient un mot</option></select></div><div class="field full"><label for="reactKeyword">Mot-clé (si nécessaire)</label><input id="reactKeyword" maxlength="80" placeholder="gg"></div><div class="field full"><label for="reactEmojiInput">Emojis (8 maximum)</label>${emojiControl('reactEmojiInput', '', 'Emoji Unicode ou personnalisé')}<div class="toolbar" style="margin-top:8px"><button class="btn" type="button" id="reactEmojiAdd">Ajouter</button></div><div class="toolbar" id="reactEmojiList"></div></div></div><label class="switch-row"><span class="switch-copy"><b>Ignorer les bots</b><span>Évite les boucles de réactions.</span></span><input class="switch" id="reactIgnoreBots" type="checkbox" checked></label>`,
      actions: [{ label: 'Annuler' }, { label: 'Créer la règle', kind: 'primary', keep: true, onClick: async () => {
        readEmojis();
        if (!$('reactChannel').value) return toast('Choisissez un salon.', true);
        if (!reactEmojis.length) return toast('Choisissez au moins un emoji.', true);
        try { await gpost('/automation/reactions', { action: 'create', channel_id: $('reactChannel').value, mode: $('reactMode').value, keyword: $('reactKeyword').value.trim(), emojis: reactEmojis, ignore_bots: $('reactIgnoreBots').checked }); closeModal(); toast('Réaction automatique créée.'); await renderAutomation(); } catch (e) { toast(e.message, true); }
      } }],
      onOpen: () => {
        drawEmojis();
        bindEmojiPickers($('modalBody'));
        $('reactEmojiAdd').onclick = readEmojis;
        $('reactEmojiInput').onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); readEmojis(); } };
      },
    });
  };
  content().querySelectorAll('[data-react-toggle]').forEach(x => x.onchange = async () => { try { await gpost('/automation/reactions', { action: 'toggle', id: Number(x.dataset.reactToggle), enabled: x.checked }); } catch (e) { x.checked = !x.checked; toast(e.message, true); } });
  content().querySelectorAll('[data-react-del]').forEach(x => x.onclick = async () => { if (!(await confirmDialog({ title: 'Supprimer cette règle ?', body: 'SentriX cessera d’ajouter ces réactions.', confirm: 'Supprimer', danger: true }))) return; try { await gpost('/automation/reactions', { action: 'delete', id: Number(x.dataset.reactDel) }); await renderAutomation(); } catch (e) { toast(e.message, true); } });
}
