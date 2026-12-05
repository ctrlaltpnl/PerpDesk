// Black starry sky behind a promo page: the same stars every render (seeded), kept faint so text stays easy to read.
(() => {
  const W = innerWidth, H = innerHeight, c = document.createElement("canvas");
  c.className = "sky"; c.width = W; c.height = H; document.body.prepend(c);
  const g = c.getContext("2d");
  let seed = 7_1202; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const n = Math.round(W * H / 3200);
  for (let i = 0; i < n; i++) {
    const x = rnd() * W, y = rnd() * H, big = rnd() < .035;
    const r = big ? 1.1 + rnd() * 1.1 : .4 + rnd() * .8, a = big ? .7 : .18 + rnd() * .45;
    if (big) { const h = g.createRadialGradient(x, y, 0, x, y, r * 6); h.addColorStop(0, `rgba(255,255,255,${a * .3})`); h.addColorStop(1, "rgba(255,255,255,0)");
      g.fillStyle = h; g.beginPath(); g.arc(x, y, r * 6, 0, 7); g.fill(); }
    g.fillStyle = `rgba(255,255,255,${a})`; g.beginPath(); g.arc(x, y, r, 0, 7); g.fill();
  }
})();
