/* =============================================================================
 *  geradores.js — Modelos 3D paramétricos ("Geradores") do TinkerCAD3D
 *  -----------------------------------------------------------------------------
 *  Carregado pelo TinkerCAD3D.html (mantenha os dois arquivos na mesma pasta).
 *  Depende apenas do THREE global (já embutido no HTML).
 *
 *  Cada gerador é registrado com:  gerador(id, nome, cor, parametros, build, icone)
 *    id         identificador único (é o "type" salvo nos projetos — não renomeie)
 *    nome       texto exibido no catálogo
 *    cor        cor padrão ao inserir
 *    parametros lista de sliders: { key, label, def, min, max, step, nullish? }
 *               nullish: true  → o valor 0 é válido (usa ?? em vez de ||)
 *    build(p)   recebe os parâmetros e devolve a THREE.BufferGeometry
 *               (base em y = 0, centrada em x/z, unidades em mm)
 *    icone(c, stripe)  devolve o SVG (48x48) usado no catálogo
 *
 *  Convenções para impressão 3D em filamento (FDM)
 *    · Todos os sólidos são fechados (sem bordas abertas) e assentam em y = 0.
 *    · "Folga de impressão" (tol, padrão 0,2 mm; roscas 0,3) é somada ao RAIO de furos e
 *      encaixes e afina os dentes das engrenagens (backlash). Furos são em Ø (diâmetro).
 *    · Roscas reais, flancos a 45° (sem suporte); passo 0 = automático (ISO, mínimo 1 mm).
 *    · Furos horizontais dos suportes NEMA em "gota"; chanfro 45° sob flanges.
 *    · Rolamento e corrente saem articulados (print-in-place), com folga entre as peças móveis.
 *
 *  API exposta:  window.TKGeradores = { list(), get(id), has(id) }
 * ========================================================================== */
(function () {
  'use strict';

  // ---------------------------------------------------------------- utilitários
  function createExtrudeFromShape(shape, depth = 10, bevel = false) {
    const geom = new THREE.ExtrudeGeometry(shape, {
      depth,
      bevelEnabled: bevel,
      bevelThickness: bevel ? 0.5 : 0,
      bevelSize: bevel ? 0.5 : 0,
      bevelSegments: bevel ? 2 : 1,
      curveSegments: 24
    });
    geom.rotateX(-Math.PI / 2);
    geom.computeBoundingBox();
    const bb = geom.boundingBox;
    const cx = (bb.min.x + bb.max.x) / 2;
    const cz = (bb.min.z + bb.max.z) / 2;
    geom.translate(-cx, -bb.min.y, -cz);
    return geom;
  }

  function genRing(ro, ri, h) {
    const s = new THREE.Shape();
    s.absarc(0, 0, ro, 0, Math.PI * 2, false);
    if (ri > 0.2) { const hl = new THREE.Path(); hl.absarc(0, 0, ri, 0, Math.PI * 2, true); s.holes.push(hl); }
    return createExtrudeFromShape(s, h);
  }

  const clampN = (v, a, b) => Math.max(a, Math.min(b, v));
  function hole2(sh, x, y, r) { const h = new THREE.Path(); h.absarc(x, y, r, 0, Math.PI * 2, true); sh.holes.push(h); }
  function slot2(sh, x, y, len, r) {
    const h = new THREE.Path();
    h.absarc(x, y, r, Math.PI, Math.PI * 2, false); h.absarc(x, y + len, r, 0, Math.PI, false); h.closePath();
    sh.holes.push(h);
  }
  function rectShape(x0, y0, x1, y1) {
    const s = new THREE.Shape(); s.moveTo(x0, y0); s.lineTo(x1, y0); s.lineTo(x1, y1); s.lineTo(x0, y1); s.closePath(); return s;
  }
  function rectHole(sh, x0, y0, x1, y1) {
    const h = new THREE.Path(); h.moveTo(x0, y0); h.lineTo(x1, y0); h.lineTo(x1, y1); h.lineTo(x0, y1); h.closePath(); sh.holes.push(h);
  }
  function hexPts(R, rot = 0) { return [0, 1, 2, 3, 4, 5].map(i => [Math.cos(rot + i * Math.PI / 3) * R, Math.sin(rot + i * Math.PI / 3) * R]); }
  function polyShape(pts) { const s = new THREE.Shape(); pts.forEach(([x, y], i) => i ? s.lineTo(x, y) : s.moveTo(x, y)); s.closePath(); return s; }
  function polyHole(sh, pts) { const h = new THREE.Path(); pts.forEach(([x, y], i) => i ? h.lineTo(x, y) : h.moveTo(x, y)); h.closePath(); sh.holes.push(h); }
  function extr(sh, d) { return new THREE.ExtrudeGeometry(sh, { depth: d, bevelEnabled: false, curveSegments: 24 }); }
  function latheGeo(pr, seg = 48) { return new THREE.LatheGeometry(pr.map(([x, y]) => new THREE.Vector2(x, y)), seg); }

  // ---------- impressão 3D (FDM): folga, roscas imprimíveis, furos em gota ----------
  // Folga de impressão: somada ao RAIO de furos/encaixes (FDM costuma "fechar" furos ~0,1–0,2 mm)
  const TOL = { key: 'tol', label: 'Folga de impressão (mm)', def: 0.2, min: 0, max: 0.6, step: 0.05, nullish: true };
  const tolOf = (p) => clampN(p.tol ?? 0.2, 0, 0.6);
  const TOL_ROSCA = { key: 'tol', label: 'Folga da rosca (mm)', def: 0.3, min: 0, max: 0.6, step: 0.05, nullish: true };
  const PITCH = { key: 'pitch', label: 'Passo da rosca (0 = auto p/ impressão)', def: 0, min: 0, max: 3, step: 0.05, nullish: true };
  const ISO_PITCH = (d) => d <= 3 ? 0.5 : d <= 4 ? 0.7 : d <= 5 ? 0.8 : d <= 6 ? 1 : d <= 8 ? 1.25 : d <= 10 ? 1.5 : 1.75;
  const AF_NUT = (d) => d <= 3 ? 5.5 : d <= 4 ? 7 : d <= 5 ? 8 : d <= 6 ? 10 : d <= 7 ? 11 : d <= 8 ? 13 : d <= 9 ? 14 : d <= 10 ? 17 : d <= 11 ? 18 : 19;
  // passo 0 = automático: ISO, mas nunca menor que 1 mm (roscas finas não saem bem com bico 0,4)
  const pitchOf = (d, p) => p.pitch > 0 ? clampN(p.pitch, 0.5, 3) : Math.max(ISO_PITCH(d), 1.0);

  // Perfil de rosca com flancos a 45° (imprime em pé sem suporte): u = fração do passo (0..1)
  function threadProfile(u) {
    u = u - Math.floor(u);
    if (u < 0.05) return 0;
    if (u < 0.45) return (u - 0.05) / 0.4;
    if (u < 0.55) return 1;
    if (u < 0.95) return 1 - (u - 0.55) / 0.4;
    return 0;
  }
  // Seção transversal (polígono) de uma rosca de "starts" entradas na altura z.
  // grow: folga somada ao raio (rosca interna) · f: 1 = rosca plena, <1 = chanfro da ponta
  function threadSection(starts, rMinor, depth, lead, K, z, grow = 0, f = 1) {
    const ph = Math.PI * 2 * z / lead, o = [];
    for (let i = 0; i < K; i++) {
      const a = i / K * Math.PI * 2;
      const r = rMinor + grow - 0.6 * depth * (1 - f) + depth * f * threadProfile(starts * (a - ph) / (Math.PI * 2));
      o.push([Math.cos(a) * r, Math.sin(a) * r]);
    }
    return o;
  }
  const circlePts = (r, K) => Array.from({ length: K }, (_, i) => [Math.cos(i / K * Math.PI * 2) * r, Math.sin(i / K * Math.PI * 2) * r]);
  // Furo horizontal em "gota": ponta a 45° em cima, imprime sem suporte (peça em pé)
  function teardrop(sh, x, y, r) {
    const h = new THREE.Path();
    h.absarc(x, y, r, Math.PI / 4, Math.PI * 3 / 4, true);
    h.lineTo(x, y + r * Math.SQRT2); h.closePath();
    sh.holes.push(h);
  }
  // Junta geometrias preservando as normais suaves (usado nas molas)
  function mergeKeep(geoms) {
    const list = geoms.map(g => g.index ? g.toNonIndexed() : g);
    list.forEach(g => { if (!g.attributes.normal) g.computeVertexNormals(); });
    const total = list.reduce((a, g) => a + g.attributes.position.array.length, 0);
    const P = new Float32Array(total), N = new Float32Array(total);
    let o = 0;
    list.forEach(g => { P.set(g.attributes.position.array, o); N.set(g.attributes.normal.array, o); o += g.attributes.position.array.length; });
    const m = new THREE.BufferGeometry();
    m.setAttribute('position', new THREE.BufferAttribute(P, 3));
    m.setAttribute('normal', new THREE.BufferAttribute(N, 3));
    return m;
  }
  // Tubo com as duas pontas tampadas (sólido fechado, aceito por qualquer fatiador)
  function tubeWithCaps(path, tubular, radius, radial) {
    const tube = new THREE.TubeGeometry(path, tubular, radius, radial, false), pos = tube.attributes.position;
    const ring = (i) => Array.from({ length: radial }, (_, j) => { const k = i * (radial + 1) + j; return new THREE.Vector3(pos.getX(k), pos.getY(k), pos.getZ(k)); });
    const center = (r) => r.reduce((a, v) => a.add(v), new THREE.Vector3()).divideScalar(r.length);
    const cap = (r0, r1) => {
      const c = center(r0), out = c.clone().sub(center(r1)).normalize(), pts = [];
      for (let j = 0; j < r0.length; j++) {
        const a = r0[j], b = r0[(j + 1) % r0.length];
        const n = new THREE.Vector3().subVectors(a, c).cross(new THREE.Vector3().subVectors(b, c));
        if (n.dot(out) >= 0) pts.push(c, a, b); else pts.push(c, b, a);
      }
      const g = new THREE.BufferGeometry().setFromPoints(pts); g.computeVertexNormals(); return g;
    };
    return mergeKeep([tube, cap(ring(0), ring(1)), cap(ring(tubular), ring(tubular - 1))]);
  }
  // Mola de fio com argolas planas (extremidades "esmerilhadas"): base plana para aderir à mesa
  function springWithFlatEnds(curve, tubular, wireR, rBottom, rTop) {
    const g = tubeWithCaps(curve, tubular, wireR, 10);
    g.computeBoundingBox();
    const y0 = g.boundingBox.min.y, y1 = g.boundingBox.max.y;
    g.translate(0, -y0, 0);
    const hr = 1.0;
    return mergeKeep([g, genRing(rBottom + wireR, rBottom - wireR, hr), genRing(rTop + wireR, rTop - wireR, hr).translate(0, y1 - y0 - hr, 0)]);
  }

  // --- Suportes NEMA 17: padrão 31 mm, piloto Ø22,4, furos M3 ---
  function nemaFace(W, H, cy, t, tol) {
    const s = rectShape(-W / 2, 0, W / 2, H);
    teardrop(s, 0, cy, 11 + tol);                                   // piloto Ø22 + folga
    for (const sx of [-15.5, 15.5]) for (const sy of [-15.5, 15.5]) teardrop(s, sx, cy + sy, 1.5 + tol);   // M3 + folga
    return extr(s, t);
  }
  function nemaWall(shape, th, xr) { const g = extr(shape, th); g.rotateY(-Math.PI / 2); g.translate(xr, 0, 0); return g; }
  function nemaL(t, tension, tol) {
    const tb = t, cy = tb + 22.5, H = cy + 23, W = 48, Db = tension ? 56 : 50, Wb = tension ? 76 : W, gt = Math.max(4, t * 0.8);
    const bs = rectShape(-Wb / 2, -Db, Wb / 2, 0);
    if (tension) for (const sx of [-31, 31]) slot2(bs, sx, -Db + 8, 26, 2 + tol);
    else for (const sx of [-16, 16]) for (const z of [12, 38]) hole2(bs, sx, -z, 2 + tol);
    const base = extr(bs, tb); base.rotateX(-Math.PI / 2);
    const gs = new THREE.Shape(); gs.moveTo(0, tb); gs.lineTo(Db - 6, tb); gs.lineTo(0, cy + 14); gs.closePath();
    const geo = mergeGeometriesSimple([nemaFace(W, H, cy, t, tol), base, nemaWall(gs, gt, -W / 2 + gt), nemaWall(gs, gt, W / 2)]);
    return geo.translate(0, 0, -Db / 2);
  }
  function nemaU(t, tol) {
    const wt = Math.max(4, t), W = 43.4 + 2 * wt, tb = t, cy = tb + 22.5, H = cy + 23, Db = 50, Wb = W + 24;
    const bs = rectShape(-Wb / 2, -Db, Wb / 2, 0);
    for (const sx of [-1, 1]) for (const z of [12, 38]) hole2(bs, sx * (W / 2 + 6), -z, 2 + tol);
    const base = extr(bs, tb); base.rotateX(-Math.PI / 2);
    const ws = new THREE.Shape(); ws.moveTo(0, 0); ws.lineTo(Db, 0); ws.lineTo(Db, 16); ws.lineTo(0, H); ws.closePath();
    const geo = mergeGeometriesSimple([nemaFace(W, H, cy, t, tol), base, nemaWall(ws, wt, -W / 2 + wt), nemaWall(ws, wt, W / 2)]);
    return geo.translate(0, 0, -Db / 2);
  }
  function nemaPlate(t, tol) {
    const s = rectShape(-32, -28, 32, 28);
    hole2(s, 0, 0, 11 + tol);
    for (const sx of [-15.5, 15.5]) for (const sy of [-15.5, 15.5]) hole2(s, sx, sy, 1.5 + tol);
    for (const sx of [-25, 25]) for (const y0 of [-17, 7]) slot2(s, sx, y0, 10, 2.5 + tol);
    const rim = rectShape(-32, -28, 32, 28); rectHole(rim, -29, -25, 29, 25);
    const boss = new THREE.Shape(); boss.absarc(0, 0, 15.5, 0, Math.PI * 2, false); hole2(boss, 0, 0, 11 + tol);
    const parts = [extr(s, t), extr(rim, t + 3), extr(boss, t + 2)];
    parts.forEach(g => g.rotateX(-Math.PI / 2));
    return mergeGeometriesSimple(parts);
  }

  // --- Conjunto planetário (sol 12 · planetas 12 · coroa 36 · módulo 1) com fase de engrenamento calculada ---
  // shrink: afinamento (mm) da espessura do dente = folga entre engrenagens (backlash)
  function gearPts(N, rTip, rRoot, rot, shrink = 0) {
    const pts = [], st = Math.PI * 2 / N, rp = (rTip + rRoot) / 2, k = shrink > 0 ? (shrink / 2) / (rp * st) : 0;
    const wr = Math.max(0.1, 0.27 - k), wt = Math.max(0.03, 0.14 - k);
    for (let i = 0; i < N; i++) for (const [da, r] of [[-wr, rRoot], [-wt, rTip], [wt, rTip], [wr, rRoot], [0.5, rRoot]]) {
      const a = rot + (i + da) * st; pts.push([Math.cos(a) * r, Math.sin(a) * r]);
    }
    return pts;
  }
  function planetary(h, tol) {
    const S = 12, P = 12, R = 36, orbit = 12, fr = x => x - Math.floor(x), parts = [];
    const sun = polyShape(gearPts(S, 7, 4.75, 0, tol)); hole2(sun, 0, 0, 2.5 + tol); parts.push(extr(sun, h));
    let ringRot = 0;
    for (let k = 0; k < 3; k++) {
      const phi = k * Math.PI * 2 / 3, ts = fr(phi * S / (Math.PI * 2));
      const rho = phi + Math.PI - (Math.PI * 2 / P) * (ts + 0.5);
      if (k === 0) ringRot = phi - (Math.PI * 2 / R) * (fr((phi - rho) * P / (Math.PI * 2)) + 0.5);
      const pl = polyShape(gearPts(P, 7, 4.75, rho, tol).map(([x, y]) => [x + Math.cos(phi) * orbit, y + Math.sin(phi) * orbit]));
      hole2(pl, Math.cos(phi) * orbit, Math.sin(phi) * orbit, 1.6 + tol); parts.push(extr(pl, h));
    }
    const ring = new THREE.Shape(); ring.absarc(0, 0, 23, 0, Math.PI * 2, false); polyHole(ring, gearPts(R, 17, 19.25, ringRot, tol)); parts.push(extr(ring, h));
    parts.forEach(g => g.rotateX(-Math.PI / 2));
    return mergeGeometriesSimple(parts);
  }

  // Extrusão por fatias: cada fatia pode ter escala/rotação própria (helicoidal, cônica, sem-fim...)
  // Extrusão por fatias (cada fatia com forma própria): helicoidal, cônica, roscas...
  // hole: 0 | raio (furo redondo fixo) | função(t) -> polígono (furo que varia, p.ex. rosca interna)
  function loftGeo(outlineFn, hole, h, n) {
    const pos = [], push = (...v) => pos.push(...v), S = [];
    const fixed = typeof hole === 'number' && hole > 0;
    let holeFn = null;
    if (typeof hole === 'function') holeFn = hole;
    else if (fixed) { const c = circlePts(hole, 24); holeFn = () => c; }
    for (let i = 0; i <= n; i++) S.push({ z: h * i / n, pts: outlineFn(i / n), hp: holeFn ? holeFn(i / n) : null });
    const M = S[0].pts.length;
    for (let i = 0; i < n; i++) for (let j = 0; j < M; j++) {
      const k = (j + 1) % M, A = S[i], B = S[i + 1];
      const p0 = [...A.pts[j], A.z], p1 = [...A.pts[k], A.z], p2 = [...B.pts[k], B.z], p3 = [...B.pts[j], B.z];
      push(...p0, ...p1, ...p2, ...p0, ...p2, ...p3);
    }
    if (holeFn) {
      const M2 = S[0].hp.length, spans = fixed ? [[S[0], S[n]]] : S.slice(0, n).map((A, i) => [A, S[i + 1]]);
      for (const [A, B] of spans) for (let j = 0; j < M2; j++) {
        const k = (j + 1) % M2;
        const q0 = [...A.hp[j], A.z], q1 = [...A.hp[k], A.z], q2 = [...B.hp[k], B.z], q3 = [...B.hp[j], B.z];
        push(...q0, ...q2, ...q1, ...q0, ...q3, ...q2);
      }
    }
    const cap = (pts, hp, z, flip) => {
      const sh = polyShape(pts); if (hp) polyHole(sh, hp);
      const g = new THREE.ShapeGeometry(sh, 24), pp = g.attributes.position;
      const ix = g.index ? Array.from(g.index.array) : Array.from({ length: pp.count }, (_, i) => i);
      for (let i = 0; i < ix.length; i += 3) {
        const t = flip ? [ix[i], ix[i + 2], ix[i + 1]] : [ix[i], ix[i + 1], ix[i + 2]];
        for (const v of t) push(pp.getX(v), pp.getY(v), z);
      }
    };
    cap(S[0].pts, S[0].hp, 0, true); cap(S[n].pts, S[n].hp, h, false);
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    g.computeVertexNormals();
    return g.rotateX(-Math.PI / 2);
  }

  function mergeGeometriesSimple(geoms) {
    const positions = [], normals = [];
    for (const raw of geoms) {
      const g = raw.index ? raw.toNonIndexed() : raw;
      g.computeVertexNormals();
      const pos = g.attributes.position, norm = g.attributes.normal;
      for (let i = 0; i < pos.count; i++) {
        positions.push(pos.getX(i), pos.getY(i), pos.getZ(i));
        normals.push(norm.getX(i), norm.getY(i), norm.getZ(i));
      }
    }
    const out = new THREE.BufferGeometry();
    out.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
    out.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3));
    out.computeBoundingBox();
    return out;
  }

  // Parafuso decorativo (compatível com projetos antigos): agora com rosca REAL de flancos a 45°
  function buildScrewGeometry(turns = 6, headScale = 1.5) {
    const shaftR = 4.2, shaftH = 21, headH = 5.2, headR = shaftR * Math.max(1.2, Math.min(2.2, headScale));
    const head = new THREE.CylinderGeometry(headR * 0.94, headR, headH, 6).translate(0, headH / 2, 0);   // cabeça sextavada na mesa
    const collar = new THREE.CylinderGeometry(headR * 1.08, headR * 1.08, 1.1, 24).translate(0, headH + 0.55, 0);
    const tCount = Math.max(2, Math.min(12, Math.round(turns)));
    const lead = (shaftH - 3) / tCount, depth = Math.min(1.4, 0.4 * lead), rMin = shaftR - depth, ch = Math.min(shaftH * 0.3, depth * 2.5);
    const shaft = loftGeo(t => { const z = t * shaftH, f = Math.min(1, (shaftH - z) / ch); return threadSection(1, rMin, depth, lead, 48, z, 0, f); },
      0, shaftH, Math.max(16, Math.ceil(shaftH / lead * 16))).translate(0, headH + 1.1, 0);
    return mergeGeometriesSimple([head, collar, shaft]);
  }

  // ------------------------------------------------------------------- registro
  const LISTA = [];
  const POR_ID = {};
  function gerador(id, nome, cor, parametros, build, icone) {
    const g = { id, name: nome, color: cor, params: parametros, build, icon: icone };
    LISTA.push(g);
    POR_ID[id] = g;
  }

  // ------------------------------------------------------------------ geradores
  gerador('screw', 'Parafuso', '#78909c',
    [
      { key: 'turns', label: 'Voltas da Rosca', def: 6, min: 2, max: 12, step: 1 },
      { key: 'headScale', label: 'Tamanho da Cabeça', def: 1.5, min: 1.2, max: 2.2, step: 0.1 }
    ],
    (p) => {
      let geom;
        geom = buildScrewGeometry(p.turns || 6, p.headScale || 1.5);
        return geom;
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><rect x="19" y="8" width="10" height="24" rx="2" fill="${c}" ${stripe}/><path d="M18,12 l12,3 M18,17 l12,3 M18,22 l12,3 M18,27 l12,3" stroke="#fff" stroke-width="1.6"/><polygon points="12,32 36,32 33,41 15,41" fill="${c}" ${stripe}/></svg>`
  );

  gerador('nut', 'Porca', '#90a4ae',
    [
      { key: 'size', label: 'Tamanho (M)', def: 5, min: 3, max: 12, step: 1 },
      PITCH,
      TOL_ROSCA
    ],
    (p) => {
      const d = clampN(Math.round(p.size || 5), 3, 12), tol = clampN(p.tol ?? 0.3, 0, 0.6), pitch = pitchOf(d, p), depth = 0.4 * pitch;
      const rMin = d / 2 - 0.1 - depth, m = Math.max(2.4, d * 0.8), R = AF_NUT(d) / Math.sqrt(3), hex = hexPts(R, Math.PI / 6);
      return loftGeo(() => hex, t => threadSection(1, rMin, depth, pitch, 48, t * m, tol), m, Math.max(12, Math.ceil(m / pitch * 16)));
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><polygon points="24,8 38,16 38,32 24,40 10,32 10,16" fill="${c}" ${stripe}/><circle cx="24" cy="24" r="6.5" fill="#f8fafc" stroke="rgba(0,0,0,0.22)"/></svg>`
  );

  gerador('gear', 'Engrenagem', '#fb8c00',
    [
      { key: 'teeth', label: 'Dentes', def: 12, min: 6, max: 28, step: 1 },
      { key: 'bore', label: 'Furo Central', def: 3.2, min: 0, max: 6, step: 0.2, nullish: true }
    ],
    (p) => {
      let geom;
        const teeth = Math.max(6, Math.min(28, Math.round(p.teeth || 12)));
        const bore = Math.max(0, Math.min(6, p.bore || 3.2));
        const rOut = 11, rIn = 8.4;
        const s = new THREE.Shape();
        for (let i = 0; i < teeth; i++) {
          const a0 = (i / teeth) * Math.PI * 2;
          const step = (Math.PI * 2) / teeth;
          const p1 = [Math.cos(a0) * rIn, Math.sin(a0) * rIn];
          const p2 = [Math.cos(a0 + step * 0.18) * rOut, Math.sin(a0 + step * 0.18) * rOut];
          const p3 = [Math.cos(a0 + step * 0.45) * rOut, Math.sin(a0 + step * 0.45) * rOut];
          const p4 = [Math.cos(a0 + step * 0.63) * rIn, Math.sin(a0 + step * 0.63) * rIn];
          if (i === 0) s.moveTo(p1[0], p1[1]); else s.lineTo(p1[0], p1[1]);
          s.lineTo(p2[0], p2[1]); s.lineTo(p3[0], p3[1]); s.lineTo(p4[0], p4[1]);
        }
        s.closePath();
        if (bore > 0.5) {
          const h = new THREE.Path();
          h.absarc(0, 0, bore, 0, Math.PI * 2, true);
          s.holes.push(h);
        }
        geom = createExtrudeFromShape(s, 5);
        return geom;
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><circle cx="24" cy="24" r="13" fill="none" stroke="${c}" stroke-width="7" stroke-dasharray="4.5 2.5"/><circle cx="24" cy="24" r="9" fill="${c}" ${stripe}/><circle cx="24" cy="24" r="4" fill="#f8fafc"/></svg>`
  );

  gerador('spring', 'Mola', '#26a69a',
    [
      { key: 'turns', label: 'Voltas', def: 5, min: 2, max: 12, step: 1 }
    ],
    (p) => {
      const turns = Math.max(2, Math.min(12, Math.round(p.turns || 5)));
      const pts = [], total = turns * 20;
      for (let i = 0; i <= total; i++) { const t = i / 20, a = t * Math.PI * 2; pts.push(new THREE.Vector3(Math.cos(a) * 7, t * 4.2, Math.sin(a) * 7)); }
      return springWithFlatEnds(new THREE.CatmullRomCurve3(pts), total * 2, 1.3, 7, 7);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><path d="M14,12 C34,12 34,19 14,19 C34,19 34,26 14,26 C34,26 34,33 14,33 C34,33 34,39 24,39" fill="none" stroke="${c}" stroke-width="3.5" stroke-linecap="round"/></svg>`
  );

  gerador('gear_smooth', 'Engren. Suave', '#cbd5e1',
    [
      { key: 'teeth', label: 'Dentes', def: 18, min: 8, max: 32, step: 1 },
      { key: 'depth', label: 'Profundidade', def: 1.25, min: 0.5, max: 2.4, step: 0.05 },
      { key: 'bore', label: 'Furo Central', def: 2.8, min: 0, max: 6, step: 0.2, nullish: true }
    ],
    (p) => {
      let geom;
        const teeth = Math.max(8, Math.min(32, Math.round(p.teeth || 18)));
        const amp = Math.max(0.5, Math.min(2.4, p.depth || 1.25));
        const bore = Math.max(0, Math.min(6, p.bore ?? 2.8));
        const rBase = 10;
        const ptsCount = teeth * 14;
        const s = new THREE.Shape();
        for (let i = 0; i <= ptsCount; i++) {
          const a = (i / ptsCount) * Math.PI * 2;
          // Smooth rounded involute-like wave (slightly flattened crests & roots)
          const wave = Math.tanh(1.55 * Math.cos(teeth * a)) / Math.tanh(1.55);
          const r = rBase + amp * wave;
          const x = Math.cos(a) * r, y = Math.sin(a) * r;
          if (i === 0) s.moveTo(x, y); else s.lineTo(x, y);
        }
        s.closePath();
        if (bore > 0.4) {
          const h = new THREE.Path();
          h.absarc(0, 0, bore, 0, Math.PI * 2, true);
          s.holes.push(h);
        }
        geom = createExtrudeFromShape(s, 14);
        return geom;
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><circle cx="24" cy="24" r="14" fill="none" stroke="${c}" stroke-width="5.5" stroke-dasharray="3.2 2.2"/><circle cx="24" cy="24" r="11.5" fill="${c}" ${stripe}/><circle cx="24" cy="24" r="4" fill="#f8fafc" stroke="rgba(0,0,0,0.2)"/></svg>`
  );

  gerador('bearing', 'Rolamento', '#94a3b8',
    [
      { key: 'balls', label: 'Esferas', def: 10, min: 6, max: 13, step: 1 },
      TOL
    ],
    (p) => {
      const tol = tolOf(p), H = 7, ym = H / 2, rb = 1.5, rc = 7.1, rg = rb + tol, N = 10;
      const maxB = Math.floor(Math.PI / Math.asin((2 * rb + tol + 0.1) / (2 * rc)));
      const nb = clampN(Math.round(p.balls || 10), 6, maxB), th0 = Math.acos(1 / rg);
      const arc = (a0, a1) => Array.from({ length: N + 1 }, (_, i) => { const a = a0 + (a1 - a0) * i / N; return [rc + rg * Math.cos(a), ym + rg * Math.sin(a)]; });
      // pistas com canal circular (raio da esfera + folga): as esferas ficam presas e o conjunto gira solto, impresso de uma vez
      const outer = [[8.1, 0], [11, 0], [11, H], [8.1, H]].concat(arc(th0, -th0), [[8.1, 0]]);
      const ri = 4 + tol;                                           // furo para eixo Ø8
      const inner = [[ri, 0], [6.1, 0]].concat(arc(Math.PI + th0, Math.PI - th0), [[6.1, H], [ri, H], [ri, 0]]);
      const parts = [latheGeo(outer, 64), latheGeo(inner, 64)];
      for (let i = 0; i < nb; i++) { const a = i / nb * Math.PI * 2; parts.push(new THREE.SphereGeometry(rb, 16, 12).translate(Math.cos(a) * rc, ym, Math.sin(a) * rc)); }
      return mergeGeometriesSimple(parts);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><circle cx="24" cy="24" r="14" fill="none" stroke="${c}" stroke-width="3.5"/><circle cx="24" cy="24" r="6" fill="none" stroke="${c}" stroke-width="3.5"/><circle cx="24" cy="14" r="2" fill="${c}"/><circle cx="34" cy="24" r="2" fill="${c}"/><circle cx="24" cy="34" r="2" fill="${c}"/><circle cx="14" cy="24" r="2" fill="${c}"/></svg>`
  );

  gerador('rack', 'Cremalheira', '#ff7043',
    [
      { key: 'teeth', label: 'Dentes', def: 8, min: 4, max: 16, step: 1 }
    ],
    (p) => {
      let geom;
        const teeth = Math.max(4, Math.min(16, Math.round(p.teeth || 8)));
        const totalW = 36;
        const step = totalW / teeth;
        const s = new THREE.Shape();
        s.moveTo(-totalW / 2, 0);
        s.lineTo(totalW / 2, 0);
        s.lineTo(totalW / 2, 4);
        for (let i = teeth - 1; i >= 0; i--) {
          const x0 = -totalW / 2 + i * step;
          s.lineTo(x0 + step * 0.85, 4);
          s.lineTo(x0 + step * 0.65, 7);
          s.lineTo(x0 + step * 0.35, 7);
          s.lineTo(x0 + step * 0.15, 4);
        }
        s.lineTo(-totalW / 2, 4);
        s.closePath();
        geom = new THREE.ExtrudeGeometry(s, { depth: 8, bevelEnabled: false });
        geom.translate(0, 0, -4);
        return geom;
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><polygon points="6,32 6,24 10,24 12,18 16,18 18,24 22,24 24,18 28,18 30,24 34,24 36,18 40,18 42,24 42,32" fill="${c}" ${stripe}/></svg>`
  );

  gerador('pulley', 'Polia GT2', '#455a64',
    [
      { key: 'teeth', label: 'Dentes', def: 20, min: 12, max: 40, step: 1 },
      { key: 'bore', label: 'Furo (Ø mm)', def: 5, min: 3, max: 10, step: 0.5 },
      TOL
    ],
    (p) => {
      const teeth = clampN(Math.round(p.teeth || 20), 12, 40), tol = tolOf(p);
      const rOut = teeth / Math.PI - 0.38, bR = Math.min(clampN(p.bore || 5, 3, 10) / 2 + tol, rOut - 1.2);
      const prof = new THREE.Shape(), n = teeth * 10;
      for (let i = 0; i < n; i++) {
        const a = (i / n) * Math.PI * 2, r = rOut - 0.75 * (0.5 - 0.5 * Math.cos(teeth * a));
        if (i === 0) prof.moveTo(Math.cos(a) * r, Math.sin(a) * r); else prof.lineTo(Math.cos(a) * r, Math.sin(a) * r);
      }
      prof.closePath(); hole2(prof, 0, 0, bR);
      const body = createExtrudeFromShape(prof, 7).translate(0, 1.2, 0);
      const fl = genRing(rOut + 1.4, bR, 1.2), fu = genRing(rOut + 1.4, bR, 1.2).translate(0, 8.2, 0);
      const cone = latheGeo([[bR, 6.8], [rOut, 6.8], [rOut + 1.4, 8.2], [bR, 8.2], [bR, 6.8]], 48);    // chanfro 45° sob a flange superior (sem suporte)
      const hub = genRing(bR + 2.6, bR, 6).translate(0, 9.4, 0);
      return mergeGeometriesSimple([fl, body, cone, fu, hub]);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><rect x="10" y="9" width="28" height="4" rx="1.5" fill="${c}" ${stripe}/><rect x="14" y="13" width="20" height="12" fill="${c}" fill-opacity="0.78" ${stripe}/><path d="M17,16 v6 M21,16 v6 M25,16 v6 M29,16 v6" stroke="#fff" stroke-opacity="0.55" stroke-width="1.4"/><rect x="10" y="25" width="28" height="4" rx="1.5" fill="${c}" ${stripe}/><rect x="19" y="29" width="10" height="10" rx="1.5" fill="${c}" fill-opacity="0.9" ${stripe}/></svg>`
  );

  gerador('standoff', 'Espaçador Hex', '#b0bec5',
    [
      { key: 'height', label: 'Altura', def: 15, min: 6, max: 40, step: 1 },
      { key: 'bore', label: 'Furo (Ø mm)', def: 3, min: 1.5, max: 6, step: 0.1 },
      TOL
    ],
    (p) => {
      const h = clampN(p.height || 15, 6, 40), r = Math.min(clampN(p.bore || 3, 1.5, 6) / 2 + tolOf(p), 3.4), s = polyShape(hexPts(5, Math.PI / 6));
      hole2(s, 0, 0, r);
      return createExtrudeFromShape(s, h);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><rect x="17" y="10" width="14" height="30" rx="1.5" fill="${c}" ${stripe}/><path d="M24,10 v30" stroke="#fff" stroke-opacity="0.4"/><ellipse cx="24" cy="10" rx="7" ry="2.6" fill="#f8fafc" stroke="rgba(0,0,0,0.25)"/></svg>`
  );

  gerador('knob', 'Botão Serrilhado', '#37474f',
    [
      { key: 'lobes', label: 'Lóbulos', def: 8, min: 4, max: 16, step: 1 },
      { key: 'bore', label: 'Furo (Ø mm)', def: 5, min: 0, max: 8, step: 0.5, nullish: true },
      TOL
    ],
    (p) => {
      const lobes = clampN(Math.round(p.lobes || 8), 4, 16), bore = clampN(p.bore ?? 5, 0, 8), bR = bore > 0.4 ? bore / 2 + tolOf(p) : 0;
      const s = new THREE.Shape(), n = lobes * 12;
      for (let i = 0; i < n; i++) {
        const a = (i / n) * Math.PI * 2, r = 11 + 1.5 * Math.cos(lobes * a);
        if (i === 0) s.moveTo(Math.cos(a) * r, Math.sin(a) * r); else s.lineTo(Math.cos(a) * r, Math.sin(a) * r);
      }
      s.closePath(); if (bR > 0) hole2(s, 0, 0, bR);
      return mergeGeometriesSimple([createExtrudeFromShape(s, 12), genRing(6.5, bR, 5).translate(0, 12, 0)]);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><circle cx="24" cy="24" r="14" fill="${c}" ${stripe}/><circle cx="24" cy="24" r="14" fill="none" stroke="rgba(255,255,255,0.5)" stroke-width="3" stroke-dasharray="3 3.5"/><circle cx="24" cy="24" r="4.5" fill="#f8fafc"/></svg>`
  );

  gerador('nema_l', 'Suporte NEMA L', '#455a64',
    [
      { key: 'thick', label: 'Espessura', def: 6, min: 4, max: 10, step: 0.5 },
      TOL
    ],
    (p) => {
      return nemaL(clampN(p.thick || 6, 4, 10), false, tolOf(p));
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><polygon points="10,8 18,8 18,32 38,32 38,38 10,38" fill="${c}" ${stripe}/><polygon points="18,20 18,32 30,32" fill="${c}" fill-opacity="0.65"/><circle cx="14" cy="18" r="3" fill="#f8fafc"/></svg>`
  );

  gerador('nema_tensor', 'Suporte NEMA Tensor', '#546e7a',
    [
      { key: 'thick', label: 'Espessura', def: 6, min: 4, max: 10, step: 0.5 },
      TOL
    ],
    (p) => {
      return nemaL(clampN(p.thick || 6, 4, 10), true, tolOf(p));
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><polygon points="10,8 18,8 18,32 40,32 40,38 8,38 8,32 10,32" fill="${c}" ${stripe}/><rect x="12" y="34" width="6" height="2" rx="1" fill="#f8fafc"/><rect x="30" y="34" width="6" height="2" rx="1" fill="#f8fafc"/><circle cx="14" cy="18" r="3" fill="#f8fafc"/></svg>`
  );

  gerador('nema_u', 'Suporte NEMA U', '#37474f',
    [
      { key: 'thick', label: 'Espessura', def: 6, min: 4, max: 10, step: 0.5 },
      TOL
    ],
    (p) => {
      return nemaU(clampN(p.thick || 6, 4, 10), tolOf(p));
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><path d="M9,10 h7 v22 h16 v-22 h7 v28 H9z" fill="${c}" ${stripe}/><circle cx="24" cy="19" r="4" fill="#f8fafc"/></svg>`
  );

  gerador('nema_plate', 'Placa NEMA 2020', '#607d8b',
    [
      { key: 'thick', label: 'Espessura', def: 6, min: 4, max: 10, step: 0.5 },
      TOL
    ],
    (p) => {
      return nemaPlate(clampN(p.thick || 6, 4, 10), tolOf(p));
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><rect x="8" y="12" width="32" height="24" rx="2" fill="${c}" ${stripe}/><circle cx="24" cy="24" r="6" fill="#f8fafc"/><circle cx="17" cy="17" r="1.3" fill="#f8fafc"/><circle cx="31" cy="17" r="1.3" fill="#f8fafc"/><circle cx="17" cy="31" r="1.3" fill="#f8fafc"/><circle cx="31" cy="31" r="1.3" fill="#f8fafc"/></svg>`
  );

  gerador('bolt', 'Parafuso Métrico', '#90a4ae',
    [
      { key: 'size', label: 'Tamanho (M)', def: 5, min: 3, max: 12, step: 1 },
      { key: 'length', label: 'Comprimento', def: 20, min: 6, max: 80, step: 1 },
      { key: 'head', label: 'Cabeça (0 Allen · 1 Sextavada)', def: 0, min: 0, max: 1, step: 1, nullish: true },
      PITCH
    ],
    (p) => {
      const d = clampN(Math.round(p.size || 5), 3, 12), L = clampN(p.length || 20, 6, 80), hex = Math.round(p.head ?? 0) === 1;
      const pitch = pitchOf(d, p), depth = 0.4 * pitch, rMin = d / 2 - 0.1 - depth, ch = Math.min(L * 0.3, depth * 2.2);
      const hh = hex ? d * 0.65 : d, parts = [];
      // cabeça na mesa (sem overhang) e rosca para cima com ponta chanfrada
      parts.push(loftGeo(t => { const z = t * L, f = Math.min(1, (L - z) / ch); return threadSection(1, rMin, depth, pitch, 48, z, 0, f); },
        0, L, Math.max(16, Math.ceil(L / pitch * 16))).translate(0, hh, 0));
      if (hex) parts.push(createExtrudeFromShape(polyShape(hexPts(d * 0.924)), hh));
      else {
        const rh = d * 0.75, sock = new THREE.Shape();
        sock.absarc(0, 0, rh, 0, Math.PI * 2, false); polyHole(sock, hexPts(d * 0.462 + 0.1));   // sextavado voltado para a mesa
        parts.push(createExtrudeFromShape(sock, d * 0.6), new THREE.CylinderGeometry(rh, rh, d * 0.4, 32).translate(0, d * 0.8, 0));
      }
      return mergeGeometriesSimple(parts);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><polygon points="14,8 34,8 36,14 12,14" fill="${c}" ${stripe}/><rect x="20" y="14" width="8" height="26" fill="${c}" fill-opacity="0.85" ${stripe}/><path d="M20,20 l8,2 M20,26 l8,2 M20,32 l8,2" stroke="#fff" stroke-opacity="0.6" stroke-width="1.3"/></svg>`
  );

  gerador('leadscrew', 'Fuso T8', '#b0bec5',
    [
      { key: 'length', label: 'Comprimento', def: 60, min: 20, max: 150, step: 5 },
      { key: 'starts', label: 'Entradas', def: 4, min: 1, max: 4, step: 1 }
    ],
    (p) => {
      const L = clampN(p.length || 60, 20, 150), starts = clampN(Math.round(p.starts || 4), 1, 4), lead = 2 * starts;
      const depth = 0.9, rMin = 3.95 - depth, K = Math.max(48, 24 * starts), ch = 1.6;
      return loftGeo(t => { const z = t * L, f = Math.min(1, z / ch, (L - z) / ch); return threadSection(starts, rMin, depth, lead, K, z, 0, f); },
        0, L, Math.ceil(L / lead * 18));
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><rect x="19" y="6" width="10" height="36" rx="2" fill="${c}" ${stripe}/><path d="M19,12 l10,3 M19,18 l10,3 M19,24 l10,3 M19,30 l10,3 M19,36 l10,3" stroke="rgba(0,0,0,0.35)" stroke-width="1.5"/></svg>`
  );

  gerador('leadnut', 'Porca T8', '#cfa14b',
    [
      { key: 'length', label: 'Comprimento', def: 15, min: 8, max: 30, step: 1 },
      { key: 'starts', label: 'Entradas (igual ao fuso)', def: 4, min: 1, max: 4, step: 1 },
      TOL_ROSCA
    ],
    (p) => {
      const L = clampN(p.length || 15, 8, 30), starts = clampN(Math.round(p.starts || 4), 1, 4), lead = 2 * starts, tol = clampN(p.tol ?? 0.3, 0, 0.6);
      const depth = 0.9, rMin = 3.95 - depth, K = Math.max(48, 24 * starts), ring = circlePts(6.1, 48);
      const fl = new THREE.Shape(); fl.absarc(0, 0, 11, 0, Math.PI * 2, false); hole2(fl, 0, 0, 3.95 + tol + 0.1);
      for (let i = 0; i < 4; i++) { const a = Math.PI / 4 + i * Math.PI / 2; hole2(fl, Math.cos(a) * 8, Math.sin(a) * 8, 1.5 + tol); }
      const body = loftGeo(() => ring, t => threadSection(starts, rMin, depth, lead, K, t * L, tol), L, Math.ceil(L / lead * 18)).translate(0, 3.5, 0);
      return mergeGeometriesSimple([createExtrudeFromShape(fl, 3.5), body]);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><ellipse cx="24" cy="32" rx="16" ry="6" fill="${c}" ${stripe}/><rect x="18" y="14" width="12" height="18" fill="${c}" fill-opacity="0.88" ${stripe}/><ellipse cx="24" cy="14" rx="6" ry="2.4" fill="#f8fafc" stroke="rgba(0,0,0,0.25)"/></svg>`
  );

  gerador('shaft', 'Eixo Escalonado', '#cbd5e1',
    [
      { key: 'dia', label: 'Diâmetro', def: 10, min: 5, max: 25, step: 1 },
      { key: 'length', label: 'Comprimento', def: 80, min: 40, max: 200, step: 5 }
    ],
    (p) => {
      let geom;
        const r = clampN(p.dia || 10, 5, 25) / 2, L = clampN(p.length || 80, 40, 200), r2 = r * 0.8, r3 = r * 0.65, c = Math.min(0.8, r * 0.12);
        const a = L * 0.14, b = L * 0.78, e = L * 0.9;
        geom = latheGeo([[0, 0], [r3 - c, 0], [r3, c], [r3, a], [r, a], [r, b], [r - 0.6, b], [r - 0.6, b + 1.4], [r, b + 1.4], [r, e], [r2, e], [r2, L - c], [r2 - c, L], [0, L]], 48);
        return geom;
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><rect x="6" y="19" width="8" height="10" fill="${c}" ${stripe}/><rect x="14" y="14" width="20" height="20" fill="${c}" fill-opacity="0.9" ${stripe}/><rect x="34" y="17" width="8" height="14" fill="${c}" ${stripe}/></svg>`
  );

  gerador('vpulley', 'Roldana V', '#455a64',
    [
      { key: 'dia', label: 'Diâmetro', def: 30, min: 20, max: 60, step: 1 },
      { key: 'bore', label: 'Furo (Ø mm)', def: 8, min: 3, max: 12, step: 1 },
      TOL
    ],
    (p) => {
      const R = clampN(p.dia || 30, 20, 60) / 2, ri = clampN(p.bore || 8, 3, 12) / 2 + tolOf(p);
      return latheGeo([[ri, 0], [R - 1, 0], [R, 1], [R, 2.5], [R - 3.6, 6], [R, 9.5], [R, 11], [R - 1, 12], [ri, 12], [ri, 0]], 64);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><path d="M10,12 h28 v4 l-8,8 8,8 v4 H10 v-4 l8,-8 -8,-8z" fill="${c}" ${stripe}/><circle cx="24" cy="24" r="3" fill="#f8fafc"/></svg>`
  );

  gerador('linbearing', 'Rolamento Linear', '#94a3b8',
    [
      { key: 'bore', label: 'Eixo (Ø mm)', def: 8, min: 6, max: 12, step: 2 },
      TOL
    ],
    (p) => {
      const tbl = { 6: [12, 19], 8: [15, 24], 10: [19, 29], 12: [21, 30] };
      const b = clampN(Math.round((p.bore || 8) / 2) * 2, 6, 12), [od, L] = tbl[b], ri = b / 2 + tolOf(p), ro = od / 2, g = L * 0.12;
      return latheGeo([[ri, 0], [ro - 0.6, 0], [ro, 0.6], [ro, g], [ro - 0.7, g], [ro - 0.7, g + 1.2], [ro, g + 1.2], [ro, L - g - 1.2], [ro - 0.7, L - g - 1.2], [ro - 0.7, L - g], [ro, L - g], [ro, L - 0.6], [ro - 0.6, L], [ri, L], [ri, 0]], 64);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><rect x="10" y="14" width="28" height="20" rx="3" fill="${c}" ${stripe}/><path d="M16,14 v20 M32,14 v20" stroke="rgba(0,0,0,0.35)" stroke-width="1.5"/><ellipse cx="38" cy="24" rx="2.4" ry="6" fill="#f8fafc" stroke="rgba(0,0,0,0.25)"/></svg>`
  );

  gerador('planetary', 'Planetário', '#fb8c00',
    [
      { key: 'height', label: 'Altura', def: 8, min: 4, max: 20, step: 1 },
      TOL
    ],
    (p) => {
      return planetary(clampN(p.height || 8, 4, 20), tolOf(p));
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><circle cx="24" cy="24" r="17" fill="none" stroke="${c}" stroke-width="4.5" stroke-dasharray="3 2.2"/><circle cx="24" cy="24" r="5" fill="${c}" ${stripe}/><circle cx="24" cy="14" r="3.6" fill="${c}" ${stripe}/><circle cx="32.7" cy="29" r="3.6" fill="${c}" ${stripe}/><circle cx="15.3" cy="29" r="3.6" fill="${c}" ${stripe}/></svg>`
  );

  gerador('helical', 'Eng. Helicoidal', '#f59e0b',
    [
      { key: 'teeth', label: 'Dentes', def: 20, min: 12, max: 48, step: 1 },
      { key: 'height', label: 'Altura', def: 14, min: 6, max: 30, step: 1 },
      { key: 'angle', label: 'Ângulo da Hélice (°)', def: 25, min: 5, max: 40, step: 1 },
      { key: 'bore', label: 'Furo (Ø mm)', def: 5, min: 0, max: 10, step: 0.5, nullish: true },
      { key: 'herring', label: 'Espinha de peixe (0 não · 1 sim)', def: 0, min: 0, max: 1, step: 1, nullish: true },
      TOL
    ],
    (p) => {
      const N = clampN(Math.round(p.teeth || 20), 12, 48), h = clampN(p.height || 14, 6, 30), beta = clampN(p.angle || 25, 5, 40) * Math.PI / 180, tol = tolOf(p);
      const herr = Math.round(p.herring ?? 0) === 1, rp = N / 2, base = gearPts(N, rp + 1, rp - 1.25, 0, tol);
      const twAll = h * Math.tan(beta) / rp, bore = clampN(p.bore ?? 5, 0, 10), bR = bore > 0.4 ? Math.min(bore / 2 + tol, rp - 2.75) : 0;
      const tw = t => herr ? (twAll / 2) * (1 - Math.abs(2 * t - 1)) : twAll * t;
      return loftGeo(t => { const a = tw(t), c = Math.cos(a), sn = Math.sin(a); return base.map(([x, y]) => [x * c - y * sn, x * sn + y * c]); }, bR, h, herr ? 24 : 16);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><circle cx="24" cy="24" r="13" fill="none" stroke="${c}" stroke-width="7" stroke-dasharray="4.5 2.5"/><circle cx="24" cy="24" r="9" fill="${c}" fill-opacity="0.85" ${stripe}/><path d="M16,30 L32,18" stroke="#fff" stroke-opacity="0.6" stroke-width="1.6"/><circle cx="24" cy="24" r="3" fill="#f8fafc"/></svg>`
  );

  gerador('bevel', 'Eng. Cônica', '#ef6c00',
    [
      { key: 'teeth', label: 'Dentes', def: 20, min: 10, max: 40, step: 1 },
      { key: 'height', label: 'Altura', def: 12, min: 6, max: 24, step: 1 },
      { key: 'cone', label: 'Cone (escala do topo)', def: 0.6, min: 0.35, max: 0.9, step: 0.05 },
      { key: 'bore', label: 'Furo (Ø mm)', def: 5, min: 0, max: 10, step: 0.5, nullish: true },
      TOL
    ],
    (p) => {
      const N = clampN(Math.round(p.teeth || 20), 10, 40), h = clampN(p.height || 12, 6, 24), sc = clampN(p.cone || 0.6, 0.35, 0.9), rp = N / 2, tol = tolOf(p);
      const base = gearPts(N, rp + 1, rp - 1.25, 0, tol), bore = clampN(p.bore ?? 5, 0, 10);
      const bR = bore > 0.4 ? Math.max(0.8, Math.min(bore / 2 + tol, (rp - 1.25) * sc - 1.5)) : 0;
      return loftGeo(t => { const k = 1 - (1 - sc) * t; return base.map(([x, y]) => [x * k, y * k]); }, bR, h, 2);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><polygon points="12,34 36,34 30,14 18,14" fill="${c}" ${stripe}/><path d="M15,28 l-3,-1 M19,24 l-3,-1 M33,28 l3,-1 M29,24 l3,-1" stroke="${c}" stroke-width="3"/><ellipse cx="24" cy="14" rx="6" ry="2" fill="#f8fafc" stroke="rgba(0,0,0,0.25)"/></svg>`
  );

  gerador('worm', 'Sem-fim', '#b0bec5',
    [
      { key: 'starts', label: 'Entradas', def: 1, min: 1, max: 3, step: 1 },
      { key: 'length', label: 'Comprimento', def: 40, min: 20, max: 80, step: 5 },
      { key: 'lead', label: 'Passo da Hélice', def: 10, min: 4, max: 20, step: 1 },
      { key: 'bore', label: 'Furo (Ø mm)', def: 5, min: 0, max: 6, step: 0.5, nullish: true },
      TOL
    ],
    (p) => {
      const S = clampN(Math.round(p.starts || 1), 1, 3), h = clampN(p.length || 40, 20, 80), lead = clampN(p.lead || 10, 4, 20);
      const bore = clampN(p.bore ?? 5, 0, 6), bR = bore > 0.4 ? Math.min(bore / 2 + tolOf(p), 3) : 0;
      const K = 96, R0 = 5.5, A = 1.7, n = clampN(Math.ceil(h / lead * 28), 14, 180), th = Math.tanh(1.4);
      return loftGeo(t => {
        const ph = 2 * Math.PI * (h * t) / lead, o = [];
        for (let i = 0; i < K; i++) { const a = i / K * Math.PI * 2, r = R0 + A * Math.tanh(1.4 * Math.cos(S * (a - ph))) / th; o.push([Math.cos(a) * r, Math.sin(a) * r]); }
        return o;
      }, bR, h, n);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><rect x="8" y="17" width="32" height="14" rx="6" fill="${c}" ${stripe}/><path d="M14,17 l4,14 M21,17 l4,14 M28,17 l4,14 M35,17 l3,11" stroke="rgba(0,0,0,0.35)" stroke-width="2"/></svg>`
  );

  gerador('ringgear', 'Coroa Interna', '#fb8c00',
    [
      { key: 'teeth', label: 'Dentes', def: 36, min: 24, max: 72, step: 1 },
      { key: 'height', label: 'Altura', def: 8, min: 4, max: 30, step: 1 },
      TOL
    ],
    (p) => {
      const N = clampN(Math.round(p.teeth || 36), 24, 72), h = clampN(p.height || 8, 4, 30), rp = N / 2;
      const sh = new THREE.Shape(); sh.absarc(0, 0, rp + 5.25, 0, Math.PI * 2, false); polyHole(sh, gearPts(N, rp - 1, rp + 1.25, 0, tolOf(p)));
      return extr(sh, h).rotateX(-Math.PI / 2);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><circle cx="24" cy="24" r="16" fill="${c}" ${stripe}/><circle cx="24" cy="24" r="11" fill="#f8fafc"/><circle cx="24" cy="24" r="11" fill="none" stroke="${c}" stroke-width="3" stroke-dasharray="3 3"/></svg>`
  );

  gerador('sprocket', 'Roda Dentada', '#78909c',
    [
      { key: 'teeth', label: 'Dentes', def: 16, min: 10, max: 40, step: 1 },
      { key: 'bore', label: 'Furo (Ø mm)', def: 5, min: 0, max: 12, step: 0.5, nullish: true },
      TOL
    ],
    (p) => {
      const N = clampN(Math.round(p.teeth || 16), 10, 40), bR = clampN(p.bore ?? 5, 3, 12) / 2 + tolOf(p), P = 9.525, rr = 2.6;
      const rp = P / (2 * Math.sin(Math.PI / N)), rt = P * (0.6 + 1 / Math.tan(Math.PI / N)) / 2, st = Math.PI * 2 / N, th = 0.125 * P / rt, pts = [];
      for (let i = 0; i < N; i++) {
        const ga = (i + 0.5) * st, cx = rp * Math.cos(ga), cy = rp * Math.sin(ga);
        for (let k = 0; k <= 8; k++) { const a = ga + Math.PI + 1.15 - 2.3 * k / 8; pts.push([cx + rr * Math.cos(a), cy + rr * Math.sin(a)]); }
        const ta = (i + 1) * st;
        pts.push([rt * Math.cos(ta - th), rt * Math.sin(ta - th)], [rt * Math.cos(ta + th), rt * Math.sin(ta + th)]);
      }
      const plate = polyShape(pts); hole2(plate, 0, 0, bR);
      if (rp * 0.48 > bR + 5) for (let i = 0; i < 5; i++) { const a = i * Math.PI * 2 / 5; hole2(plate, Math.cos(a) * rp * 0.62, Math.sin(a) * rp * 0.62, rp * 0.14); }
      return mergeGeometriesSimple([extr(plate, 4).rotateX(-Math.PI / 2), genRing(bR + 4, bR, 8)]);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><circle cx="24" cy="24" r="14" fill="none" stroke="${c}" stroke-width="6" stroke-dasharray="3.2 2.8"/><circle cx="24" cy="24" r="10" fill="${c}" fill-opacity="0.85" ${stripe}/><circle cx="24" cy="24" r="3.5" fill="#f8fafc"/><circle cx="24" cy="17" r="1.6" fill="#f8fafc"/><circle cx="30" cy="27" r="1.6" fill="#f8fafc"/><circle cx="18" cy="27" r="1.6" fill="#f8fafc"/></svg>`
  );

  gerador('spline', 'Eixo Estriado', '#cbd5e1',
    [
      { key: 'splines', label: 'Estrias', def: 10, min: 6, max: 24, step: 1 },
      { key: 'dia', label: 'Diâmetro', def: 16, min: 8, max: 30, step: 1 },
      { key: 'length', label: 'Comprimento', def: 40, min: 20, max: 100, step: 5 }
    ],
    (p) => {
      let geom;
        const N = clampN(Math.round(p.splines || 10), 6, 24), R = clampN(p.dia || 16, 8, 30) / 2, L = clampN(p.length || 40, 20, 100);
        geom = extr(polyShape(gearPts(N, R, R * 0.82, 0)), L).rotateX(-Math.PI / 2);
        return geom;
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><rect x="17" y="8" width="14" height="32" rx="2" fill="${c}" ${stripe}/><path d="M20,8 v32 M24,8 v32 M28,8 v32" stroke="rgba(0,0,0,0.3)" stroke-width="1.6"/></svg>`
  );

  gerador('cam', 'Came', '#8d6e63',
    [
      { key: 'lift', label: 'Elevação', def: 6, min: 2, max: 12, step: 0.5 },
      { key: 'thick', label: 'Espessura', def: 10, min: 6, max: 20, step: 1 },
      { key: 'bore', label: 'Furo (Ø mm)', def: 5, min: 0, max: 10, step: 0.5, nullish: true },
      TOL
    ],
    (p) => {
      const rb = 11, lift = clampN(p.lift || 6, 2, 12), th = clampN(p.thick || 10, 6, 20), bR = Math.min(clampN(p.bore ?? 5, 2, 10) / 2 + tolOf(p), 6);
      const sm = x => { x = Math.max(0, Math.min(1, x)); return x * x * (3 - 2 * x); }, pts = [];
      for (let i = 0; i < 180; i++) { const u = i / 180, a = u * Math.PI * 2, r = rb + lift * (sm((u - 0.15) / 0.3) - sm((u - 0.65) / 0.3)); pts.push([Math.cos(a) * r, Math.sin(a) * r]); }
      const sh = polyShape(pts); hole2(sh, 0, 0, bR);
      return extr(sh, th).rotateX(-Math.PI / 2);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><path d="M24,8 C34,8 40,16 38,26 C36,36 28,40 20,38 C12,36 10,26 14,18 C16,12 20,8 24,8z" fill="${c}" ${stripe}/><circle cx="22" cy="26" r="4" fill="#f8fafc"/></svg>`
  );

  gerador('spiral', 'Mola Espiral', '#90a4ae',
    [
      { key: 'turns', label: 'Voltas', def: 4, min: 2, max: 8, step: 1 },
      { key: 'thk', label: 'Espessura da Lâmina', def: 1.2, min: 0.8, max: 3, step: 0.2 },
      { key: 'height', label: 'Altura', def: 8, min: 4, max: 20, step: 1 }
    ],
    (p) => {
      let geom;
        const turns = clampN(p.turns || 4, 2, 8), thk = clampN(p.thk || 1.2, 0.8, 3), h = clampN(p.height || 8, 4, 20), r0 = 4, b = thk * 2.4 / (Math.PI * 2);
        const K = Math.round(turns * 48), out = [], inn = [];
        for (let i = 0; i <= K; i++) { const a = i / K * turns * Math.PI * 2, r = r0 + b * a; out.push([Math.cos(a) * (r + thk), Math.sin(a) * (r + thk)]); inn.push([Math.cos(a) * r, Math.sin(a) * r]); }
        geom = extr(polyShape(out.concat(inn.reverse())), h).rotateX(-Math.PI / 2);
        return geom;
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><path d="M24,24 m0,-2 a2,2 0 1,1 2,2 a4,4 0 1,1 -4,-4 a7,7 0 1,1 7,7 a10,10 0 1,1 -10,-10 a13,13 0 1,1 13,13" fill="none" stroke="${c}" stroke-width="2.6" stroke-linecap="round"/></svg>`
  );

  gerador('conespring', 'Mola Cônica', '#607d8b',
    [
      { key: 'turns', label: 'Voltas', def: 6, min: 3, max: 12, step: 1 },
      { key: 'dia', label: 'Diâmetro da Base', def: 24, min: 12, max: 40, step: 1 }
    ],
    (p) => {
      const turns = clampN(Math.round(p.turns || 6), 3, 12), R0 = clampN(p.dia || 24, 12, 40) / 2, steps = turns * 24, pts = [];
      for (let i = 0; i <= steps; i++) { const f = i / steps, a = f * turns * Math.PI * 2, r = R0 * (1 - 0.68 * f); pts.push(new THREE.Vector3(Math.cos(a) * r, f * turns * 4.2, Math.sin(a) * r)); }
      return springWithFlatEnds(new THREE.CatmullRomCurve3(pts), steps * 2, 1.1, R0, R0 * 0.32);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><path d="M10,38 C40,38 40,33 10,33 C36,33 36,28 14,28 C34,28 34,23 16,23 C30,23 30,18 19,18 C27,18 27,13 22,13" fill="none" stroke="${c}" stroke-width="3.2" stroke-linecap="round"/></svg>`
  );

  gerador('chain', 'Corrente', '#546e7a',
    [
      { key: 'links', label: 'Elos (ímpar)', def: 11, min: 3, max: 21, step: 2 },
      TOL
    ],
    (p) => {
      let n = clampN(Math.round(p.links || 11), 3, 21); if (n % 2 === 0) n += 1;     // começa e termina em elo externo
      const P = 9.525, tol = tolOf(p), t = 1.2, tz = tol + 0.05, hp = 4.1, rh = 5.2, rp = 1.3, ro = 2.6, parts = [];
      const a = t + tz, zLI = a, zR = a + t, zUI = a + t + rh, zUO = a + 2 * t + rh + tz, pinH = zUO + t;
      const plate = (x0, x1, z0, holes) => {
        const sh = new THREE.Shape();
        sh.absarc(x1, 0, hp, -Math.PI / 2, Math.PI / 2, false); sh.absarc(x0, 0, hp, Math.PI / 2, Math.PI * 1.5, false); sh.closePath();
        if (holes) { hole2(sh, x0, 0, rp + tol); hole2(sh, x1, 0, rp + tol); }
        return extr(sh, t).translate(0, 0, z0);
      };
      for (let i = 0; i < n; i++) {
        const x0 = i * P, x1 = (i + 1) * P;
        if (i % 2 === 0) parts.push(plate(x0, x1, 0, false), plate(x0, x1, zUO, false));      // elo externo: placas presas aos pinos
        else parts.push(plate(x0, x1, zLI, true), plate(x0, x1, zUI, true));                  // elo interno: gira nos pinos (folga)
      }
      for (let k = 0; k <= n; k++) {
        parts.push(new THREE.CylinderGeometry(rp, rp, pinH, 16).rotateX(Math.PI / 2).translate(k * P, 0, pinH / 2));
        if (k > 0 && k < n) parts.push(genRing(ro, rp + tol, rh).rotateX(Math.PI / 2).translate(k * P, 0, zR));
      }
      parts.forEach(g => g.translate(-n * P / 2, 0, 0).rotateX(-Math.PI / 2));
      return mergeGeometriesSimple(parts);
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><rect x="5" y="19" width="14" height="10" rx="5" fill="${c}" ${stripe}/><rect x="17" y="19" width="14" height="10" rx="5" fill="${c}" fill-opacity="0.7" ${stripe}/><rect x="29" y="19" width="14" height="10" rx="5" fill="${c}" ${stripe}/><circle cx="11" cy="24" r="1.6" fill="#f8fafc"/><circle cx="24" cy="24" r="1.6" fill="#f8fafc"/><circle cx="37" cy="24" r="1.6" fill="#f8fafc"/></svg>`
  );

  gerador('tslot', 'Perfil 2020', '#9aa5b1',
    [
      { key: 'length', label: 'Comprimento', def: 40, min: 10, max: 100, step: 5 }
    ],
    (p) => {
      let geom;
        const len = Math.max(10, Math.min(100, p.length || 40));
        const top = [[10, 10], [3.1, 10], [3.1, 8.2], [5.4, 8.2], [5.4, 6], [2.5, 3.6], [-2.5, 3.6], [-5.4, 6], [-5.4, 8.2], [-3.1, 8.2], [-3.1, 10]];
        const s = new THREE.Shape();
        let first = true;
        for (let k = 0; k < 4; k++) for (const [x, y] of top) {
          let X = x, Y = y;
          for (let r = 0; r < k; r++) { const t = X; X = -Y; Y = t; }
          if (first) { s.moveTo(X, Y); first = false; } else s.lineTo(X, Y);
        }
        s.closePath();
        const hl = new THREE.Path(); hl.absarc(0, 0, 2.1, 0, Math.PI * 2, true); s.holes.push(hl);
        geom = createExtrudeFromShape(s, len);
        return geom;
    },
    (c, stripe) => `<svg viewBox="0 0 48 48" class="w-11 h-11"><rect x="10" y="10" width="28" height="28" rx="2" fill="${c}" ${stripe}/><path d="M20,10 h8 v5 h-8z M20,33 h8 v5 h-8z M10,20 h5 v8 h-5z M33,20 h5 v8 h-5z" fill="#f8fafc"/><circle cx="24" cy="24" r="3.4" fill="#f8fafc"/></svg>`
  );

  window.TKGeradores = {
    list: () => LISTA.slice(),
    get: (id) => POR_ID[id] || null,
    has: (id) => !!POR_ID[id]
  };
})();
