"""Landing publique SentriX (refonte éditoriale du 04/11/2026).

Surface publique uniquement. Le dashboard canonique reste /app et n'est jamais
réimplémenté ici. La landing reprend volontairement la palette et les principes
visuels du dashboard existant (graphite + bleu SentriX) sans exposer de données privées.
"""
from __future__ import annotations

import html


PAGE_TEMPLATE = r'''<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#13111c">
<meta name="color-scheme" content="light dark">
<title>SentriX — le bot qui garde votre serveur Discord en ordre</title>
<meta name="description" content="SentriX modère, protège contre les raids et les nukes, gère tickets, logs, musique et économie. Réglages avec /setup ou depuis le dashboard. Gratuit.">
<meta name="robots" content="index,follow,max-image-preview:large,max-snippet:-1">
<link rel="canonical" href="__CANONICAL__">
<meta property="og:type" content="website">
<meta property="og:site_name" content="SentriX">
<meta property="og:title" content="SentriX — le bot qui garde votre serveur Discord en ordre">
<meta property="og:description" content="Modération, anti-raid, anti-nuke, tickets, logs, musique. Gratuit, en français.">
<meta property="og:url" content="__CANONICAL__">
<meta name="twitter:card" content="summary_large_image">
<style>
/* 30/11/2026 : palette « Violet Discord », choisie par Jayden (l'ambre « Phare »
   était jugé moche). Le bouton est en violet profond (#6d5ae6, texte blanc
   4,9:1) ; le violet clair (#a99bff) sert aux accents. Polices système (CSP). */
:root{
  --nuit:#13111c;--coque:#1c1830;--coque2:#231e3b;--trait:#2e2848;
  --texte:#edeaf7;--brume:#9d97bd;--doux:#c7c2de;
  --phare:#6d5ae6;--phare-encre:#ffffff;--phare-texte:#a99bff;
  --vert:#4cc38a;--rouge:#f0616d;--bleu:#6aa8ff;
  --discord:#313338;--discord2:#2b2d31;--discord-text:#dbdee1;--discord-muted:#949ba4;
  --titre:"Avenir Next","Avenir","Segoe UI Variable Display","Segoe UI",ui-sans-serif,system-ui,sans-serif;
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
}
@media(prefers-color-scheme:light){:root{
  --nuit:#f6f4fc;--coque:#ffffff;--coque2:#efebfa;--trait:#e3def3;
  --texte:#1a1530;--brume:#5e577a;--doux:#3d3657;--phare-texte:#5b47d6;
}}
*{box-sizing:border-box}
html{background:var(--nuit);color-scheme:dark light}
body{margin:0;color:var(--texte);background:var(--nuit);font:16px/1.6 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased}
a{color:inherit}
code,kbd{font:500 .9em/1.4 var(--mono)}
.skip{position:absolute;left:-999px;top:8px;background:var(--phare);color:var(--phare-encre);padding:8px 12px;border-radius:6px;z-index:10}
.skip:focus{left:8px}
.wrap{width:min(1120px,calc(100% - 40px));margin:0 auto}
header.top{border-bottom:1px solid var(--trait)}
.nav{display:flex;align-items:center;gap:28px;height:68px}
.brand{display:flex;align-items:center;gap:10px;font:700 18px/1 var(--titre);text-decoration:none;letter-spacing:-.01em}
.brand img{width:30px;height:30px;border-radius:8px}
.nav-links{display:flex;gap:24px;margin-left:auto;font-size:15px}
.nav-links a{text-decoration:none;color:var(--brume)}
.nav-links a:hover{color:var(--texte)}
.menu{display:none;margin-left:auto;background:none;border:1px solid var(--trait);border-radius:8px;padding:6px 10px;color:var(--texte);font:inherit}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:46px;padding:0 20px;border-radius:10px;border:1px solid var(--trait);color:var(--texte);background:transparent;text-decoration:none;font-weight:650;font-size:15px;white-space:nowrap}
.btn.primary{background:var(--phare);border-color:var(--phare);color:var(--phare-encre)}
.btn.ghost{color:var(--doux)}
.btn:hover{border-color:var(--brume)}
.btn.primary:hover{filter:brightness(1.1)}
.btn:focus-visible,.nav-links a:focus-visible,summary:focus-visible,a:focus-visible{outline:2px solid var(--phare);outline-offset:3px}
.auth-notice{width:min(1120px,calc(100% - 40px));margin:14px auto 0;padding:10px 14px;border:1px solid var(--trait);border-left:3px solid var(--phare);border-radius:8px;background:var(--coque);font-size:14px}
.hero{display:grid;grid-template-columns:1fr 1fr;gap:64px;align-items:center;padding:84px 0 76px}
h1,h2,h3{font-family:var(--titre);font-weight:700;letter-spacing:-.025em;line-height:1.05;margin:0}
h1{font-size:clamp(40px,5vw,64px)}
h2{font-size:clamp(28px,3.2vw,40px)}
h3{font-size:20px;letter-spacing:-.01em}
.lead{font-size:19px;color:var(--doux);margin:22px 0 30px;max-width:32em}
.actions{display:flex;flex-wrap:wrap;gap:12px}
.proof{margin:24px 0 0;color:var(--brume);font-size:15px}
.proof strong{color:var(--texte);font-variant-numeric:tabular-nums}
/* Journal de garde : ce que SentriX fait pendant un raid, minute par minute. */
.garde{background:var(--coque);border:1px solid var(--trait);border-radius:16px;overflow:hidden}
.garde-tete{display:flex;align-items:center;gap:10px;padding:14px 18px;border-bottom:1px solid var(--trait);font:650 14px/1 var(--titre)}
.garde-tete .feu{width:10px;height:10px;border-radius:50%;background:var(--vert);box-shadow:0 0 0 4px rgba(76,195,138,.18)}
.garde-tete span:last-child{margin-left:auto;color:var(--brume);font:500 13px/1 var(--mono)}
.garde ol{list-style:none;margin:0;padding:6px 0}
.garde li{display:grid;grid-template-columns:72px 1fr;gap:14px;padding:12px 18px;border-left:3px solid transparent}
.garde li+li{border-top:1px solid var(--trait)}
.garde time{color:var(--brume);font:500 13px/1.5 var(--mono);font-variant-numeric:tabular-nums}
.garde b{display:block;font-weight:650}
.garde small{color:var(--brume);font-size:14px}
.garde li.alerte{border-left-color:var(--rouge)}
.garde li.action{border-left-color:var(--phare-texte)}
.garde li.calme{border-left-color:var(--vert)}
/* Conversation Discord : le vrai rendu de SentriX. */
.chat{background:var(--discord);color:var(--discord-text);border-radius:12px;padding:18px 18px 20px;font-size:15px;line-height:1.45}
.msg{display:grid;grid-template-columns:40px 1fr;gap:12px}
.msg+.msg{margin-top:16px}
.avatar{width:40px;height:40px;border-radius:50%;display:grid;place-items:center;font-weight:700;color:#fff}
.avatar.user{background:#5865f2}
.avatar.bot{background:#1a2437;overflow:hidden}
.avatar.bot img{width:100%;height:100%}
.who{font-weight:600;color:#f2f3f5}
.who .tag{display:inline-block;margin-left:6px;padding:0 5px;border-radius:4px;background:#5865f2;color:#fff;font-size:11px;font-weight:700;vertical-align:2px}
.who time{margin-left:8px;color:var(--discord-muted);font-size:12px;font-weight:400}
.slash{color:var(--discord-muted);font-size:13px}
.slash b{color:#c9cdfb;font-weight:600}
.mention{background:rgba(88,101,242,.3);color:#c9cdfb;border-radius:3px;padding:0 2px}
.card{margin-top:6px;background:var(--discord2);border-radius:8px;border-left:4px solid var(--rouge);padding:12px 14px}
.card.blue{border-left-color:#5865f2}
.card h4{margin:0 0 4px;font:600 16px/1.3 ui-sans-serif,system-ui,sans-serif;color:#f2f3f5}
.card p{margin:4px 0;color:var(--discord-text)}
.card small{color:var(--discord-muted)}
.card hr{border:0;border-top:1px solid #3f4147;margin:10px 0}
section.block{padding:80px 0;border-top:1px solid var(--trait)}
.intro{max-width:40em;color:var(--doux);margin:14px 0 0}
.intro a,details a{color:var(--phare-texte)}
.commands{margin-top:36px;border:1px solid var(--trait);border-radius:14px;overflow:hidden}
.commands div{display:grid;grid-template-columns:minmax(230px,.8fr) 1.2fr;gap:24px;padding:18px 22px;background:var(--coque)}
.commands div+div{border-top:1px solid var(--trait)}
.commands code{font-size:15px;color:var(--phare-texte)}
.commands p{margin:0;color:var(--doux)}
.facts{display:grid;grid-template-columns:repeat(3,1fr);gap:40px;margin-top:40px}
.facts>div{border-top:2px solid var(--phare-texte);padding-top:18px}
.facts p{color:var(--doux);margin:10px 0 0}
.split{display:grid;grid-template-columns:1fr 1fr;gap:56px;align-items:start;margin-top:48px}
.list{margin:0;padding:0;list-style:none}
.list li{padding:13px 0 13px 22px;border-bottom:1px solid var(--trait);position:relative}
.list li::before{content:"";position:absolute;left:2px;top:22px;width:8px;height:8px;border-radius:2px;background:var(--phare-texte)}
.list li:first-child{border-top:1px solid var(--trait)}
details{border-bottom:1px solid var(--trait);padding:18px 0}
details:first-of-type{border-top:1px solid var(--trait);margin-top:32px}
summary{cursor:pointer;font:650 18px/1.4 var(--titre);list-style:none}
summary::-webkit-details-marker{display:none}
summary::after{content:"+";float:right;color:var(--phare-texte);font-weight:400}
details[open] summary::after{content:"–"}
details p{color:var(--doux);margin:12px 0 0;max-width:46em}
.final{padding:88px 0;border-top:1px solid var(--trait)}
.final .wrap{border:1px solid var(--trait);border-radius:18px;padding:48px;background:var(--coque)}
.final p{color:var(--doux);margin:14px 0 26px;max-width:36em}
footer{border-top:1px solid var(--trait);padding:28px 0 40px;color:var(--brume);font-size:14px}
footer .wrap{display:flex;flex-wrap:wrap;gap:12px 24px;justify-content:space-between}
footer nav{display:flex;flex-wrap:wrap;gap:8px 20px}
footer a{text-decoration:none}
footer a:hover{color:var(--texte)}
@media(max-width:1180px){.hero{gap:40px}}
@media(max-width:900px){.hero,.split{grid-template-columns:1fr}.facts{grid-template-columns:1fr;gap:28px}.hero{padding:52px 0}}
@media(max-width:720px){
  .nav-links{display:none;position:absolute;left:0;right:0;top:68px;flex-direction:column;gap:0;background:var(--nuit);border-bottom:1px solid var(--trait);padding:6px 20px 14px;z-index:5}
  .nav-links.open{display:flex}
  .nav-links a{padding:10px 0}
  .menu{display:inline-flex}
  header.top{position:relative}
  .nav .btn{display:none}
  .commands div{grid-template-columns:1fr;gap:6px}
  section.block{padding:60px 0}
  .final .wrap{padding:28px 22px}
}
@media(max-width:430px){.wrap{width:calc(100% - 32px)}.lead{font-size:17px}.actions .btn{flex:1 1 100%}.garde li{grid-template-columns:1fr;gap:2px}}
@media(max-width:380px){h1{font-size:36px}.chat{padding:14px}}
@media(pointer:coarse){.nav-links a{min-height:44px;display:flex;align-items:center}}
@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important}}
</style>
</head>
<body>
<a class="skip" href="#main">Aller au contenu</a>
<header class="top">
  <div class="wrap nav">
    <a class="brand" href="/"><img src="/sentrix-avatar.png?v=55" alt="" width="28" height="28">SentriX</a>
    <button class="menu" type="button" aria-expanded="false" aria-controls="navLinks">Menu</button>
    <nav class="nav-links" id="navLinks" aria-label="Navigation principale">
      <a href="#commandes">Commandes</a>
      <a href="#securite">Sécurité</a>
      <a href="#dashboard">Dashboard</a>
      <a href="/docs">Documentation</a>
      <a href="/support">Support</a>
    </nav>
    <a class="btn primary" href="/app" data-dashboard-entry>Dashboard</a>
  </div>
</header>
<p id="sxAuthNotice" class="auth-notice" hidden></p>
<main id="main">
<div class="wrap hero">
  <div>
    <h1>Le bot qui garde votre serveur Discord en ordre.</h1>
    <p class="lead">SentriX modère, bloque les raids et les nukes, gère les tickets, les logs, la musique et l'économie. Tout se règle avec <code>/setup</code> ou depuis le dashboard. C'est gratuit.</p>
    <div class="actions">
      <a class="btn primary" href="__INVITE__" target="_blank" rel="noopener">Ajouter à Discord</a>
      <a class="btn" href="/app" data-dashboard-entry>Ouvrir le dashboard</a>
    </div>
    <p class="proof">Actif sur <strong id="publicGuilds">—</strong> serveurs, pour <strong id="publicMembers">—</strong> membres.</p>
  </div>
  <section class="garde" aria-label="Journal de garde : SentriX pendant un raid">
    <div class="garde-tete"><span class="feu" aria-hidden="true"></span><span>Journal de garde</span><span>#général</span></div>
    <ol>
      <li class="alerte"><time>16:22:04</time><div><b>Raid détecté</b><small>8 comptes arrivés en 10 secondes</small></div></li>
      <li class="action"><time>16:22:04</time><div><b>Mode raid activé</b><small>Les nouveaux venus sont exclus automatiquement</small></div></li>
      <li class="action"><time>16:22:05</time><div><b>12 messages de spam supprimés</b><small>Liens d'invitation et mentions en masse</small></div></li>
      <li class="action"><time>16:22:06</time><div><b>8 comptes exclus</b><small>Un dossier par compte dans vos logs</small></div></li>
      <li class="calme"><time>16:32:06</time><div><b>Retour au calme</b><small>Mode raid désactivé après 10 minutes sans arrivée suspecte</small></div></li>
    </ol>
  </section>
</div>

<section class="block" id="commandes">
  <div class="wrap">
    <h2>Ce que vous tapez, ce qui se passe.</h2>
    <p class="intro">Toutes les commandes existent en <code>/</code> et avec le préfixe <code>+</code>. La liste complète est sur la page <a href="/commands">Commandes</a>.</p>
    <div class="commands">
      <div><code>/moderation ban @membre</code><p>Le membre est banni, un dossier numéroté part dans vos logs et il reçoit un message privé.</p></div>
      <div><code>/security strict</code><p>Le propriétaire soumet aussi les administrateurs à l'AutoMod.</p></div>
      <div><code>+music saif</code><p>Le bon titre est retrouvé même mal écrit, puis joué dans votre salon vocal.</p></div>
      <div><code>/role menu</code><p>Un panneau de rôles en deux clics, avec des modèles prêts : couleurs, jeux, notifications.</p></div>
      <div><code>/setup</code><p>Tous les réglages au même endroit, sans quitter Discord.</p></div>
      <div><code>/bot bug</code><p>Votre signalement arrive directement chez le développeur.</p></div>
    </div>
  </div>
</section>

<section class="block" id="securite">
  <div class="wrap">
    <h2>Pensé pour les vraies attaques.</h2>
    <div class="facts">
      <div><h3>Anti-spam</h3><p>Les rafales sont comptées à l'heure d'envoi : même un compte qui lag est sanctionné, dès la première fois. Majuscules, pings répétés et liens d'invitation aussi.</p></div>
      <div><h3>Anti-nuke</h3><p>Un compte qui supprime des salons ou des rôles en masse est sanctionné, puis tout est recréé : noms, catégories, positions et permissions.</p></div>
      <div><h3>Logs lisibles</h3><p>Qui, quoi, où, avec la bonne mention. Les messages supprimés, les rôles déplacés, les arrivées et les départs.</p></div>
    </div>
    <div class="split">
      <div class="chat" aria-label="Exemple de modération dans Discord">
        <div class="msg">
          <div class="avatar user" aria-hidden="true">T</div>
          <div><div class="who">tomioka<time>aujourd'hui à 16:22</time></div>
            <div class="slash">a utilisé <b>/moderation ban</b></div>
            <div>membre : <span class="mention">@raider</span> raison : spam de liens</div></div>
        </div>
        <div class="msg">
          <div class="avatar bot" aria-hidden="true"><img src="/sentrix-avatar.png?v=55" alt=""></div>
          <div><div class="who">SentriX<span class="tag">APP</span><time>aujourd'hui à 16:22</time></div>
            <div class="card"><h4>Bannissement effectué</h4>
              <p>raider · <span class="mention">@raider</span></p><hr>
              <p><b>Motif</b><br>spam de liens</p>
              <small>Par tomioka · Dossier #42 · visible par vous seul</small></div></div>
        </div>
      </div>
      <ul class="list">
        <li>Anti-raid, anti-bot et filtre des nouveaux comptes.</li>
        <li>Mode strict : seul le propriétaire peut l'activer.</li>
        <li>Les réponses de modération ne sont visibles que par le staff.</li>
        <li>Chaque filtre se règle salon par salon, avec des rôles exemptés.</li>
      </ul>
    </div>
  </div>
</section>

<section class="block" id="dashboard">
  <div class="wrap split" style="margin-top:0">
    <div>
      <h2>Les mêmes réglages, sur grand écran.</h2>
      <p class="intro">Le dashboard reprend ce que fait <code>/setup</code> : modules, logs, AutoMod, tickets, bienvenue, niveaux et économie. Vous vous connectez avec Discord et vous ne voyez que les serveurs que vous gérez.</p>
      <div class="actions" style="margin-top:26px"><a class="btn primary" href="/app" data-dashboard-entry>Ouvrir le dashboard</a><a class="btn ghost" href="/support">Support</a></div>
    </div>
    <ul class="list">
      <li>Activer ou couper une commande pour tout le serveur.</li>
      <li>Choisir un salon de logs par catégorie d'événements.</li>
      <li>Préparer les messages de bienvenue et de départ.</li>
      <li>Suivre les sanctions et les tickets.</li>
    </ul>
  </div>
</section>

<section class="block" id="faq">
  <div class="wrap">
    <h2>Questions fréquentes.</h2>
    <details><summary>C'est vraiment gratuit ?</summary><p>Oui. La modération, la sécurité, les logs, les tickets, la musique et l'économie sont gratuits. La page <a href="/premium">Premium</a> détaille les options en plus.</p></details>
    <details><summary>De quelles permissions SentriX a-t-il besoin ?</summary><p>Celles des modules que vous activez. Pour sanctionner, son rôle doit être placé au-dessus des membres concernés.</p></details>
    <details><summary>Le bot parle-t-il français ?</summary><p>Oui, par défaut. Un administrateur peut passer le serveur en anglais : les messages et l'IA suivent.</p></details>
    <details><summary>Que faites-vous de nos données ?</summary><p>SentriX garde ce qu'il faut pour fonctionner (réglages, sanctions, logs). Tout est expliqué dans la <a href="/privacy">politique de confidentialité</a>.</p></details>
  </div>
</section>

<section class="final">
  <div class="wrap">
    <h2>Essayez-le sur votre serveur.</h2>
    <p>L'ajout prend une minute. Ensuite, lancez <code>/setup</code> et choisissez ce que vous voulez activer.</p>
    <div class="actions"><a class="btn primary" href="__INVITE__" target="_blank" rel="noopener">Ajouter à Discord</a><a class="btn ghost" href="/support">Support</a></div>
  </div>
</section>
</main>
<footer>
  <div class="wrap">
    <span>SentriX</span>
    <nav aria-label="Liens du site">
      <a href="/commands">Commandes</a><a href="/docs">Documentation</a><a href="/support">Support</a><a href="/premium">Premium</a><a href="/privacy">Confidentialité</a><a href="/terms">Conditions</a>
    </nav>
  </div>
</footer>
<script>
const $=s=>document.querySelector(s),$$=s=>Array.from(document.querySelectorAll(s));
const nombre=v=>Number(v||0).toLocaleString("fr-FR");
async function loadPublic(){try{const r=await fetch("/api/public",{cache:"no-store",credentials:"same-origin"});if(!r.ok)return;const d=await r.json();if(Number(d.guilds)>0){$("#publicGuilds").textContent=nombre(d.guilds);$("#publicMembers").textContent=nombre(d.members)}}catch(_){}}
let opening=false;
async function openDashboard(e){if(opening)return;e.preventDefault();opening=true;let target="/login";try{const r=await fetch("/api/me",{cache:"no-store",credentials:"same-origin"});if(r.ok)target="/app"}catch(_){}location.assign(target)}
$$("[data-dashboard-entry]").forEach(a=>a.addEventListener("click",openDashboard));
const menu=$(".menu"),links=$("#navLinks");
if(menu&&links){menu.addEventListener("click",()=>{const ouvert=links.classList.toggle("open");menu.setAttribute("aria-expanded",ouvert?"true":"false")});links.addEventListener("click",e=>{if(e.target.closest("a")){links.classList.remove("open");menu.setAttribute("aria-expanded","false")}})}
const params=new URLSearchParams(location.search);
if(params.get("auth")==="missing"){const notice=$("#sxAuthNotice");if(notice){notice.textContent="Connexion Discord momentanément indisponible. Réessayez ou consultez le support.";notice.hidden=false}history.replaceState(null,"",location.pathname)}
loadPublic();
</script>
</body>
</html>
'''


def render(request, dashboard) -> str:
    bot = request.app.get("bot")
    base = str(dashboard._public_url(request)).rstrip("/")
    invite = dashboard._invite_url(bot) or "/login"
    canonical = base + "/"
    return (
        PAGE_TEMPLATE
        .replace("__INVITE__", html.escape(str(invite), quote=True))
        .replace("__CANONICAL__", html.escape(canonical, quote=True))
    )
