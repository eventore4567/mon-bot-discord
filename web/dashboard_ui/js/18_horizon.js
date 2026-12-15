/* Le belvédère, dessiné à la taille du bandeau. Une seule scène par écran.
   Aucun appel réseau, ni horloge d'animation. */
function horizon() {
  let seed = 193;
  const rand = () => (seed = seed * 16807 % 2147483647) / 2147483647;
  const stars = Array.from({length: 100}, () =>
    `<circle cx="${Math.floor(rand()*950)}" cy="${Math.floor(rand()*110)}" r="${rand()>.86?1:.5}" opacity="${(.2+rand()*.7).toFixed(1)}"/>`).join('');
  function ridge(points, color, trees) {
    let path = '', woods = '';
    for (let i=1; i<points.length; i++) {
      const [x0,y0]=points[i-1], [x1,y1]=points[i];
      for(let x=x0; x<x1; x+=trees ? 5 : 3) {
        const y=Math.round(y0+(y1-y0)*(x-x0)/(x1-x0)+rand()*4);
        path += x+' '+y+' ';
        if(trees && rand()>.19) {
          const h = Math.round(trees*(.28+rand()*.8));
          woods += `<use href="#fir" x="${x- h/4}" y="${y-h+4}" width="${h/2}" height="${h}"/>`;
        }
      }
    }
    return `<g fill="${color}"><path d="M0 250 L${path}960 144 960 250Z"/>${woods}</g>`;
  }
  return `<svg class="horizon" viewBox="0 0 960 240" preserveAspectRatio="xMaxYMid slice" aria-hidden="true" focusable="false">
    <defs>
      <linearGradient id="sky" x2="0" y2="1"><stop stop-color="#292657"/><stop offset=".32" stop-color="#7664bd"/><stop offset=".65" stop-color="#eca2bc"/><stop offset="1" stop-color="#ffbe94"/></linearGradient>
      <radialGradient id="dawn"><stop stop-color="#ffd995"/><stop offset=".47" stop-color="#f9989f" stop-opacity=".76"/><stop offset="1" stop-color="#ff7c91" stop-opacity="0"/></radialGradient>
      <linearGradient id="lake" x2="0" y2="1"><stop stop-color="#fda5aa"/><stop offset="1" stop-color="#594b98"/></linearGradient>
      <symbol id="fir" viewBox="0 0 50 100"><path d="M25 0 17 26 21 24 11 43 17 40 7 59 13 57 4 76 10 72 0 91 22 86 23 100 27 100 28 87 49 93 39 73 46 77 35 56 42 60 32 41 38 44 29 24 33 26Z"/></symbol>
    </defs>
    <path fill="url(#sky)" d="M0 0H960V240H0Z"/>
    <ellipse cx="631" cy="142" rx="290" ry="176" fill="url(#dawn)"/>
    <g fill="#fff5ec">${stars}<path d="M480 46h4l1-5 1 5h4l-4 1-1 5-1-5ZM853 26h3l1-4 1 4h3l-3 1-1 4-1-4Z"/></g>
    <circle cx="631" cy="115" r="51" fill="#ffe5b5"/>
    <g fill="#ffd7cc" opacity=".48"><path d="m443 88 71-5 22 1 14 2 77 2ZM697 64l88-5 39-7 32 3 104-17v17ZM260 64l131 4 45 4-62-2ZM527 107l124 3-44 2-38-1Z"/></g>
    ${ridge([[0,94],[284,64],[358,105],[387,94],[447,118],[506,85],[527,100],[544,96],[620,142],[689,112],[707,119],[813,82],[960,66]],'#9868a3')}
    <path fill="#f3a5ab" d="m506 85 21 15 17-4 32 20-30-13 12 13-27-13-3 6-16-13 5 10Z"/>
    ${ridge([[0,75],[317,87],[397,120],[470,99],[547,145],[644,163],[719,126],[756,129],[886,65],[960,92]],'#674e96')}
    ${ridge([[0,118],[310,106],[419,137],[462,140],[582,170],[646,171],[733,149],[820,118],[960,72]],'#463b80',12)}
    <path d="M391 166H805L721 240H506Z" fill="url(#lake)"/>
    <path fill="#ffe1b7" opacity=".72" d="M579 167h109l-47 2h-31zm24 5h58l-22 2h-31zm19 5h42l-16 2h-25zm-20 6h44l-9 2h-41zm-10 7h65l-10 2h-67zm8 7h27l-5 2h-29z"/>
    ${ridge([[0,63],[255,109],[370,122],[420,150],[501,167],[542,185],[602,212],[666,210],[706,174],[791,151],[854,126],[930,140],[960,115]],'#292655',24)}
    <g fill="#17172f" stroke="#17172f" stroke-linejoin="round">
      <path d="m744 171 10-74h30l9 66h-4l-9-64h-22l-10 72Z"/>
      <path d="M754 104l30 25-35 27m33-52-30 25 36 23m-37-23h36" fill="none" stroke-width="2.8"/>
      <path d="M739 93h59v6h-59zM747 76h43v17h-43zM740 76l26-11 30 11Z"/>
      <path stroke-width="1.5" d="M739 93v-7h59v7m-17-23V42m-3 9h6m-6 7h6m-25 21V56"/>
      <path fill="#ffbf74" stroke="none" d="M750 78h34v9h-34z"/>
      <path d="M758 77v11m8-11v11m9-11v11" stroke-width="2"/>
      <circle cx="781" cy="42" r="2" fill="#ff9f91" stroke="none"/>
      <path d="M791 82Q864 123 919 67M791 82Q864 138 919 67" fill="none" opacity=".8"/>
    </g>
    ${ridge([[0,86],[301,119],[406,174],[515,207],[600,226],[659,206],[701,187],[734,159],[782,154],[824,169],[914,117],[960,136]],'#16162f')}
    ${ridge([[0,100],[243,92],[400,202],[537,236],[632,245],[719,217],[785,202],[840,179],[917,146],[960,134]],'#101123',62)}
    <g fill="#101123"><use href="#fir" x="901" y="46" width="64" height="128"/><use href="#fir" x="860" y="90" width="46" height="92"/><use href="#fir" x="666" y="134" width="32" height="64"/></g>
    <path d="M555 65q5-2 9 2 4-6 10-6m-39 17q4-1 7 2 3-4 7-5m25 5q3-1 5 1 3-4 6-4" fill="none" stroke="#39335c" stroke-width="1.5"/>
  </svg>`;
}
