// The interest map as a star chart (UI spec section 6, interest; owner, 2026-11-30): a star per
// tag in its polarity's fill, a hairline per pair of tags that co-occur, and an --accent halo
// that breathes on each tag suppressed now, as wide as the share of its clock left. Pointing at
// a star lights it, its neighbours and their edges, recedes the rest, and opens a panel whose
// lines the page worded from the catalog (`tips`). Positions come from `interestLayout` and never
// move: the entrance and the hover change opacity and stroke only. Under reduced motion nothing
// enters, breathes or recedes. Without script the SVG stays hidden and the table is the map.
(() => {
    const svg = document.querySelector('.graph-map');
    const source = document.getElementById('interest-map-data');
    if (!svg || !source) return;
    const {nodes, edges, tips} = JSON.parse(source.textContent);
    const {width: W, height: H} = svg.viewBox.baseVal;
    const pos = interestLayout(nodes.map((node) => node.tag), edges, W, H);
    const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;

    // grade A: the prototype's drawing, in viewBox units (owner, 2026-11-30). A star's radius,
    // a tied tag's ring, and the halo's radius at no time left, which a full clock doubles to 14,
    // the circle the layout keeps clear around every centre.
    const STAR = 3, RING_STAR = 2.5, HALO = 7;
    // The hovered star's ring, and each tag's hit circle, the layout's clear circle.
    const RING = 8, HIT = 14;
    // A label's baseline below its star; on the bottom row, where it would leave the frame, it
    // sits beside the star instead, this far from its centre and this far down.
    const LABEL_BELOW = 15, BOTTOM_ROW = 24, LABEL_BESIDE = 7, LABEL_RAISE = 3, EDGE_GAP = 2;
    // The panel: its padding, its three baselines, its height, its distance from the star and
    // the frame, and how far above or below the star its top sits.
    const PAD = 8, LINES = [15, 28, 40], TIP_H = 46, TIP_GAP = 16, FRAME_GAP = 4;
    const TIP_BELOW = 8, TIP_ABOVE = 54;
    // The spec's numbers for the motion (section 4, Interaction; owner, 2026-11-30): the sweep
    // outward from the centre that delays each star, a star's and label's fade, an edge's draw,
    // and the brand square's 2.4s pulse, which each halo starts at its own point of.
    const SWEEP = 420, FADE = 260, DRAW = 300, BREATH = 2400;

    const NS = 'http://www.w3.org/2000/svg';
    const add = (parent, name, attrs = {}) => {
        const el = document.createElementNS(NS, name);
        for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
        return parent.appendChild(el);
    };
    // A tag's point in the breath, from its name, so a tag breathes the same on every load.
    const phase = (tag) => {
        let h = 0x811c9dc5;
        for (let i = 0; i < tag.length; i++) h = Math.imul(h ^ tag.charCodeAt(i), 0x01000193) >>> 0;
        return h % BREATH;
    };

    // A label sits centred under its star, moved along to stay in the frame; on the bottom row it
    // sits beside the star, on whichever side it fits.
    const place = (label, x, y) => {
        const w = label.getComputedTextLength();
        const [lx, ly] = y <= H - BOTTOM_ROW
            ? [Math.min(Math.max(x - w / 2, EDGE_GAP), W - EDGE_GAP - w), y + LABEL_BELOW]
            : [x + LABEL_BESIDE + w <= W - EDGE_GAP ? x + LABEL_BESIDE : x - LABEL_BESIDE - w, y + LABEL_RAISE];
        label.setAttribute('x', lx);
        label.setAttribute('y', ly);
    };

    // Shown first: a label is measured to keep it in the frame, and a hidden SVG measures nothing.
    // An SVG element has no `hidden` property, so the attribute itself goes.
    svg.removeAttribute('hidden');
    const gEdges = add(svg, 'g'), gHalos = add(svg, 'g'), gStars = add(svg, 'g');
    const ring = add(svg, 'circle', {class: 'graph-ring', r: RING, visibility: 'hidden'});
    const gLabels = add(svg, 'g'), gHits = add(svg, 'g');

    const near = new Map(nodes.map((node) => [node.tag, new Set()]));
    for (const [a, b] of edges) { near.get(a).add(b); near.get(b).add(a); }
    const edgeEls = edges.map(([a, b]) => add(gEdges, 'line', {
        class: 'graph-line', x1: pos[a][0], y1: pos[a][1], x2: pos[b][0], y2: pos[b][1], pathLength: 1,
    }));

    const parts = new Map();
    nodes.forEach((node, i) => {
        const [x, y] = pos[node.tag];
        const part = {lines: tips[i]};
        if (node.brightness > 0) {
            part.halo = add(gHalos, 'g', {class: 'graph-halo-wrap'});
            const halo = add(part.halo, 'circle', {class: 'graph-halo', cx: x, cy: y, r: HALO + HALO * node.brightness});
            halo.style.setProperty('--b', node.brightness);
            halo.style.animationDelay = `-${phase(node.tag)}ms`;
        }
        part.star = add(gStars, 'circle', {
            class: `graph-node ${node.polarity}`, cx: x, cy: y, r: node.polarity === 'mixed' ? RING_STAR : STAR,
        });
        part.star.style.setProperty('--b', node.brightness);
        part.label = add(gLabels, 'text', {class: 'graph-name', lang: ''});
        part.label.textContent = node.tag;
        place(part.label, x, y);
        const hit = add(gHits, 'circle', {class: 'graph-hit', cx: x, cy: y, r: HIT});
        hit.addEventListener('pointerenter', () => focus(node.tag));
        // A touch leaves as soon as it lifts; its star stays lit until a tap elsewhere.
        hit.addEventListener('pointerleave', (event) => { if (event.pointerType !== 'touch') focus(null); });
        parts.set(node.tag, part);
    });
    // Measured again once the web font is in, since the fallback face is another width.
    document.fonts.ready.then(() => { for (const [name, part] of parts) place(part.label, ...pos[name]); });
    svg.addEventListener('pointerdown', (event) => { if (!event.target.classList.contains('graph-hit')) focus(null); });

    // The panel is square, as every container is: the tag, then the votes and the clock.
    const tip = add(svg, 'g', {class: 'graph-tip', visibility: 'hidden'});
    const tipBox = add(tip, 'rect', {class: 'graph-tip-box', height: TIP_H});
    const tipLines = LINES.map((y, i) => add(tip, 'text', {
        class: i ? 'graph-tip-data' : 'graph-tip-tag', x: PAD, y, ...(i ? {} : {lang: ''}),
    }));

    let current = null;
    const focus = (tag) => {
        if (tag === current) return;
        current = tag;
        svg.classList.toggle('focus', tag !== null);
        const lit = tag === null ? new Set() : near.get(tag);
        for (const [name, part] of parts) {
            const on = name === tag || lit.has(name);
            for (const el of [part.star, part.label, part.halo]) el?.classList.toggle('dim', tag !== null && !on);
            part.label.classList.toggle('lit', tag !== null && on);
            part.star.classList.toggle('hover', name === tag);
        }
        edges.forEach(([a, b], i) => {
            const touches = a === tag || b === tag;
            edgeEls[i].classList.toggle('lit', touches);
            edgeEls[i].classList.toggle('dim', tag !== null && !touches);
        });
        if (tag === null) {
            ring.setAttribute('visibility', 'hidden');
            tip.setAttribute('visibility', 'hidden');
            return;
        }
        const [x, y] = pos[tag];
        ring.setAttribute('cx', x);
        ring.setAttribute('cy', y);
        ring.setAttribute('visibility', 'visible');
        [tag, ...parts.get(tag).lines].forEach((line, i) => { tipLines[i].textContent = line; });
        const w = PAD * 2 + Math.max(...tipLines.map((line) => line.getComputedTextLength()));
        tipBox.setAttribute('width', w);
        // The panel goes on the side away from the star's neighbours, to cover as few as it can.
        let mx = 0, my = 0;
        for (const other of lit) { mx += pos[other][0] - x; my += pos[other][1] - y; }
        const right = mx <= 0 ? x + TIP_GAP + w <= W - FRAME_GAP : x - TIP_GAP - w < FRAME_GAP;
        const tx = right ? x + TIP_GAP : x - TIP_GAP - w;
        const ty = Math.min(Math.max(my <= 0 ? y + TIP_BELOW : y - TIP_ABOVE, FRAME_GAP), H - TIP_H - FRAME_GAP);
        tip.setAttribute('transform', `translate(${tx},${ty})`);
        tip.setAttribute('visibility', 'visible');
    };

    // The entrance sweeps outward from the centre: stars and labels fade in, edges draw
    // themselves, and the halos start breathing once it is over.
    const ready = () => svg.classList.add('ready');
    if (reduced) { ready(); return; }
    const far = Math.max(1, ...nodes.map((node) => Math.hypot(pos[node.tag][0] - W / 2, pos[node.tag][1] - H / 2)));
    const delay = (tag) => SWEEP * Math.hypot(pos[tag][0] - W / 2, pos[tag][1] - H / 2) / far;
    const runs = [];
    for (const [name, part] of parts) {
        for (const el of [part.star, part.label]) {
            runs.push(el.animate([{opacity: 0}, {opacity: 1}], {duration: FADE, delay: delay(name), easing: 'ease-out', fill: 'backwards'}).finished);
        }
    }
    edges.forEach(([a, b], i) => {
        const frames = [{strokeDasharray: 1, strokeDashoffset: 1}, {strokeDasharray: 1, strokeDashoffset: 0}];
        runs.push(edgeEls[i].animate(frames, {duration: DRAW, delay: Math.max(delay(a), delay(b)), easing: 'ease-out', fill: 'backwards'}).finished);
    });
    Promise.all(runs).then(ready, ready);
})();
