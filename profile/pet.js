// Profile Pet renderer: plain state in, one self-contained animated SVG out.
// Works in the browser and in Node. No scripts inside the SVG, so a README can show it.
(function (root) {
  const esc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const DAILY_FOOD = 6; // extra commits in a day give no extra food

  const SKINS = {
    python: { body: '#4a6be0', dark: '#3450b8', light: '#7f9bff', belly: '#ffcf4d', bellyDark: '#eeb02c', fin: '#ff7f6b' },
    guest: { body: '#f0705a', dark: '#c94d3e', light: '#ff9d86', belly: '#fff0d0', bellyDark: '#f0d5a0', fin: '#2fa89a' }
  };

  function moodOf(s) {
    if (s.away >= 3) return 'asleep';
    return s.fed > 0 && s.away === 0 ? 'happy' : 'waiting';
  }

  function egg(c) {
    return `<g class="wob"><path d="M0-104C38-104 54-54 54-34 54-8 30 4 0 4S-54-8-54-34C-54-54-38-104 0-104Z" fill="${c.body}"/>
    <path d="M22-94C44-74 54-48 54-34 54-8 30 4 0 4-16 4-30 1-40-6 20-4 42-34 22-94Z" fill="${c.dark}"/>
    <path d="M-53-42l16 11 16-13 17 14 17-14 17 13 22-14 2 13C54-8 30 4 0 4S-54-8-54-34Z" fill="${c.belly}"/>
    <ellipse cx="-22" cy="-74" rx="8" ry="12" transform="rotate(24 -22 -74)" fill="${c.light}"/><circle cx="10" cy="-62" r="5" fill="${c.light}"/></g>`;
  }

  function face(mood, c) {
    const eye = x => mood === 'asleep'
      ? `<path d="M${x - 11}-104q11 10 22 0" fill="none" stroke="#1d2450" stroke-width="4.5" stroke-linecap="round"/>`
      : `<g class="eye"><ellipse cx="${x}" cy="-106" rx="12" ry="15" fill="#1d2450"/><circle cx="${x + 4}" cy="-112" r="5" fill="#fff"/><circle cx="${x - 4}" cy="-100" r="2.4" fill="#fff"/></g>`;
    const mouth = mood === 'happy'
      ? `<path d="M-13-86q13 4 26 0-2 19-13 19t-13-19Z" fill="#7b2440"/><path d="M-7-73q7-7 14 0-3 6-7 6t-7-6Z" fill="#ff8d92"/>`
      : mood === 'asleep' ? `<ellipse cx="0" cy="-83" rx="5" ry="4" fill="#7b2440"/>`
        : `<path d="M-10-86q5 7 10 0 5 7 10 0" fill="none" stroke="#1d2450" stroke-width="3.6" stroke-linecap="round"/><path class="tongue" d="M0-82v11m0 0l-4 6m4-6l4 6" fill="none" stroke="#ff5f78" stroke-width="3.2" stroke-linecap="round"/>`;
    return `${eye(-24)}${eye(24)}<ellipse cx="-41" cy="-88" rx="9" ry="6" fill="#ff9aa0" opacity=".75"/><ellipse cx="41" cy="-88" rx="9" ry="6" fill="#ff9aa0" opacity=".75"/>${mouth}`;
  }

  function snake(stage, mood, c) {
    const grown = stage === 'grown';
    const lift = grown ? -26 : 0;
    const coil = (y, rx, ry) => `<ellipse cy="${y}" rx="${rx}" ry="${ry}" fill="${c.dark}"/><ellipse cx="-3" cy="${y - 5}" rx="${rx - 3}" ry="${ry - 5}" fill="${c.body}"/>
      ${[-0.55, -0.1, 0.35].map(k => `<ellipse cx="${rx * k}" cy="${y + ry * .28}" rx="9" ry="5" fill="${c.belly}"/>`).join('')}`;
    return `<g class="tail"><path d="M54-12C92-8 100-34 88-48" fill="none" stroke="${c.dark}" stroke-width="17" stroke-linecap="round"/><path d="M54-15C88-12 96-34 87-47" fill="none" stroke="${c.body}" stroke-width="10" stroke-linecap="round"/><circle cx="87" cy="-51" r="9" fill="${c.belly}"/></g>
    ${coil(-14, grown ? 78 : 66, 23)}${grown ? coil(-38, 60, 21) : ''}
    <g class="${mood === 'asleep' ? 'snore' : 'breathe'}"><g transform="translate(0 ${lift})">
      <path d="M-29-26C-31-54-27-70-25-84H25C27-70 31-54 29-26 18-15-18-15-29-26Z" fill="${c.body}"/>
      <path d="M-17-24C-18-46-17-60-15-74H15C17-60 18-46 17-24 9-17-9-17-17-24Z" fill="${c.belly}"/>
      <path d="M-17-42q17 8 34 0M-17-29q17 8 34 0" fill="none" stroke="${c.bellyDark}" stroke-width="3"/>
      <path class="finl" d="M-48-112C-${grown ? 92 : 76}-134-${grown ? 90 : 76}-92-${grown ? 76 : 66}-80-62-74-52-80-46-88Z" fill="${c.fin}"/>
      <path class="finr" d="M48-112C${grown ? 92 : 76}-134 ${grown ? 90 : 76}-92 ${grown ? 76 : 66}-80 62-74 52-80 46-88Z" fill="${c.fin}"/>
      ${grown ? `<path d="M-20-140q-4-26-16-32 20 0 28 20 2-22 16-32 0 16 2 30 8-14 24-14-12 10-14 28Z" fill="${c.fin}"/>` : `<path d="M-2-142q-6-18 8-26 10 14 2 27Z" fill="${c.fin}"/>`}
      <path d="M0-148C40-148 58-124 57-99 56-74 32-64 0-64S-56-74-57-99C-58-124-40-148 0-148Z" fill="${c.body}"/>
      <path d="M31-139C50-129 58-114 57-99 56-74 32-64 0-64-16-64-30-66-40-72 22-68 54-88 31-139Z" fill="${c.dark}" opacity=".55"/>
      <ellipse cx="-24" cy="-134" rx="15" ry="7" transform="rotate(-24 -24 -134)" fill="${c.light}"/>
      <circle cx="12" cy="-136" r="4" fill="${c.belly}"/><circle cx="24" cy="-130" r="3" fill="${c.belly}"/><circle cx="1" cy="-131" r="2.6" fill="${c.belly}"/>
      ${face(mood, c)}</g></g>`;
  }

  const tree = (x, y, k, a, b) => `<g transform="translate(${x} ${y}) scale(${k})"><path d="M-5 0q3-30 0-46h10q-3 20 0 46Z" fill="#8a4f3d"/><circle cy="-66" r="31" fill="${a}"/><circle cx="-20" cy="-50" r="20" fill="${a}"/><path d="M12-94a31 31 0 0 1-14 59q34-14 14-59Z" fill="${b}"/></g>`;

  function flower(x, n, i) {
    if (!n) return `<path d="M${x} 306q-5-7-8-5m8 5q4-8 8-6" fill="none" stroke="#2c7a55" stroke-width="3" stroke-linecap="round"/>`;
    const h = 14 + Math.min(n, 8) * 4, y = 306 - h, col = ['#ffcf4d', '#ff7f6b', '#fff4dc'][i % 3];
    return `<g class="sway" style="animation-delay:-${(i * .37).toFixed(2)}s;transform-origin:${x}px 306px"><path d="M${x} 308V${y}" stroke="#2c7a55" stroke-width="3.4"/><path d="M${x} ${308 - h * .4}q9-9 12-2-4 6-12 2Z" fill="#2c7a55"/>
      ${[0, 72, 144, 216, 288].map(a => `<ellipse cx="${x}" cy="${y - 6}" rx="4.6" ry="6.4" transform="rotate(${a} ${x} ${y})" fill="${col}"/>`).join('')}<circle cx="${x}" cy="${y}" r="4" fill="#8a3d3d"/></g>`;
  }

  function render(o) {
    const s = Object.assign({ name: 'Mittu', user: 'you', stage: 'pup', today: 3, away: 0, visitor: '', days: [2, 0, 4, 1, 3, 0, 5, 2, 6, 1, 0, 3, 4] }, o);
    if (s.away > 0) s.today = s.fed = 0;
    if (s.fed == null) s.fed = s.today; // the daily run also counts yesterday as a meal
    const mood = moodOf(s), c = SKINS.python, night = mood === 'asleep';
    const days = s.days.slice(-13).concat(s.today).map((n, i, a) => i >= a.length - s.away ? 0 : n);
    const food = s.stage === 'egg' || night ? 0 : Math.min(s.fed, DAILY_FOOD);
    const line = s.stage === 'egg' ? (s.fed ? 'Something is moving in there' : 'Waiting to hatch')
      : { asleep: 'Sleeping until you are back', happy: s.fed >= DAILY_FOOD ? 'Completely full of commits' : s.today ? 'Eating today’s commits' : 'Eating yesterday’s commits', waiting: 'Hungry for a commit' }[mood];
    const sky = night ? ['#26305f', '#7a5a86'] : ['#ff9f7c', '#ffe3a6'];
    const hill = night ? ['#4c5688', '#2f6a72', '#24565c', '#1d4a48'] : ['#f0a17e', '#6fc09a', '#43a67f', '#2f8f6b'];
    const ink = night ? '#fff6e4' : '#3a1f3d';
    const py = 262, px = 420, headY = s.stage === 'grown' ? 78 : 104;
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 840 320" width="840" height="320" role="img" aria-label="${esc(s.name)}, a ${s.stage} python pet. ${line}.">
<style>
text{font-family:ui-rounded,'Segoe UI',system-ui,-apple-system,Roboto,sans-serif}
g,rect,path{transform-box:view-box}
.breathe{animation:br 2.6s ease-in-out infinite}.snore{animation:br 4.6s ease-in-out infinite}
@keyframes br{50%{transform:scale(1.025,.965)}}
.eye{animation:bl 4.4s infinite;transform-origin:0 -106px}@keyframes bl{0%,93%,100%{transform:scaleY(1)}96%{transform:scaleY(.08)}}
.tail{animation:wg 1.5s ease-in-out infinite alternate;transform-origin:54px -12px}@keyframes wg{from{transform:rotate(-7deg)}to{transform:rotate(9deg)}}
.tongue{animation:tg 3.2s infinite;transform-origin:0 -84px}@keyframes tg{0%,70%,100%{transform:scaleY(0)}76%,82%,90%{transform:scaleY(1)}79%,86%{transform:scaleY(.6)}}
.wob{animation:wo 2.8s ease-in-out infinite;transform-origin:0 0}@keyframes wo{0%,60%,100%{transform:rotate(0)}68%,84%{transform:rotate(-6deg)}76%,92%{transform:rotate(6deg)}}
.sway{animation:sw 3.4s ease-in-out infinite alternate}@keyframes sw{from{transform:rotate(-3deg)}to{transform:rotate(4deg)}}
.food{animation:fd 3.6s cubic-bezier(.5,0,.7,1) infinite;opacity:0}@keyframes fd{0%{opacity:0;transform:translate(-190px,-40px) rotate(-50deg)}10%{opacity:1}30%{transform:translate(-95px,-92px) rotate(60deg)}50%{opacity:1;transform:translate(0,0) rotate(180deg) scale(.8)}54%,100%{opacity:0;transform:translate(0,4px) rotate(180deg) scale(.1)}}
.zz{animation:zz 4.5s linear infinite;opacity:0}@keyframes zz{15%{opacity:1}100%{opacity:0;transform:translate(34px,-52px)}}
.hop{animation:hp 1.3s ease-in-out infinite alternate}@keyframes hp{from{transform:translateY(0)}to{transform:translateY(-9px)}}
.cloud{animation:cl 16s ease-in-out infinite alternate}@keyframes cl{to{transform:translateX(46px)}}
@media (prefers-reduced-motion:reduce){*{animation:none!important}.food,.zz{opacity:1}}
</style>
<defs><linearGradient id="s" x2="0" y2="1"><stop stop-color="${sky[0]}"/><stop offset="1" stop-color="${sky[1]}"/></linearGradient><clipPath id="k"><rect width="840" height="320" rx="22"/></clipPath></defs>
<g clip-path="url(#k)"><path fill="url(#s)" d="M0 0h840v320H0z"/>
${night ? `<circle cx="600" cy="66" r="30" fill="#fff0cf"/><circle cx="613" cy="58" r="26" fill="#303761"/>${[[330, 40], [402, 72], [500, 34], [560, 118], [690, 40], [770, 92], [300, 118], [722, 126]].map(p => `<circle cx="${p[0]}" cy="${p[1]}" r="2.4" fill="#fff0cf"/>`).join('')}`
        : `<circle cx="600" cy="96" r="46" fill="#fff3c9"/><g class="cloud" fill="#fff" opacity=".72"><path d="M668 74q4-22 26-18 12-20 34-8 22-4 24 18 18 2 14 16H664q-12-4 4-8Z"/><path d="M286 52q4-14 18-11 9-13 24-5 15-2 17 12 12 2 9 10H284q-8-3 2-6Z"/></g>`}
<path fill="${hill[0]}" d="M0 208Q90 128 190 190T400 172 610 184 840 150V320H0Z"/>
<path fill="${hill[1]}" d="M0 236Q130 168 280 222T560 206 840 200V320H0Z"/>
${tree(66, 240, .8, night ? '#37747a' : '#4fae86', night ? '#2a6066' : '#398f6d')}${tree(796, 226, .95, night ? '#37747a' : '#4fae86', night ? '#2a6066' : '#398f6d')}${tree(132, 246, .56, night ? '#37747a' : '#5cb98f', night ? '#2a6066' : '#43a07b')}
<path fill="${hill[2]}" d="M0 262Q210 214 420 244T840 236V320H0Z"/>
<ellipse cx="${px + 8}" cy="${py + 2}" rx="104" ry="13" fill="#143c3a" opacity=".3"/>
<g transform="translate(${px} ${py})">${s.stage === 'egg' ? egg(c) : snake(s.stage, mood, c)}</g>
${Array.from({ length: food }, (_, i) => `<rect class="food" x="${px - 9}" y="${py - 86 + (s.stage === 'grown' ? -26 : 0)}" width="18" height="18" rx="4.5" fill="${['#9be9a8', '#40c463', '#30a14e'][i % 3]}" stroke="#fff" stroke-width="2.5" style="animation-delay:${(i * .6).toFixed(1)}s;transform-origin:${px}px ${py - 77}px"/>`).join('')}
${night && s.stage !== 'egg' ? [0, 1.5, 3].map((d, i) => `<text class="zz" x="${px + 52}" y="${headY + 24}" font-size="${20 + i * 4}" font-weight="800" fill="#fff0cf" style="animation-delay:${d}s">z</text>`).join('') : ''}
${s.visitor ? `<ellipse cx="652" cy="264" rx="70" ry="9" fill="#143c3a" opacity=".3"/><g transform="translate(648 264) scale(.68)"><g class="hop">${snake('pup', night ? 'asleep' : 'happy', SKINS.guest)}</g></g><g transform="translate(648 128)"><rect x="-76" y="-15" width="152" height="28" rx="14" fill="#fff8e8"/><text text-anchor="middle" y="5" font-size="14" font-weight="700" fill="#3a1f3d">${esc(s.visitor)} is visiting</text></g>` : ''}
<path fill="${hill[3]}" d="M0 292Q220 270 440 288T840 280V320H0Z"/>
${days.map((n, i) => flower(44 + i * 57.8, n, i)).join('')}
<text x="32" y="58" font-size="38" font-weight="800" fill="${ink}">${esc(s.name)}</text>
<text x="33" y="84" font-size="16" font-weight="600" fill="${ink}">${esc(s.user)}’s ${{ egg: 'python egg', pup: 'python hatchling', grown: 'grown python' }[s.stage]}</text>
<text x="33" y="108" font-size="16" font-weight="600" fill="${ink}">${line}</text>
</g></svg>`;
  }
  root.ProfilePet = { render, moodOf, DAILY_FOOD };
  if (typeof module !== 'undefined') {
    module.exports = root.ProfilePet;
    // node pet.js  reads the pet's state as JSON on stdin and prints the SVG
    if (require.main === module) process.stdout.write(render(JSON.parse(require('fs').readFileSync(0, 'utf8'))) + '\n');
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);
